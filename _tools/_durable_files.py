#!/usr/bin/env python3
"""Atomic POSIX file/batch-replacement primitives and strict JSON parsing."""

from __future__ import annotations

import contextlib
import errno
import fcntl
import hashlib
import json
import os
import re
import secrets
import stat
from pathlib import Path
from typing import Iterable, Iterator

SHA256_RE = re.compile(r"[0-9a-f]{64}\Z")
_UNSET = object()


class DurableFileError(OSError):
    """A filesystem entry or atomic replacement violated the safety contract."""


class DuplicateJsonKeyError(ValueError):
    """A JSON object repeated a key that strict parsing must reject."""

    def __init__(self, key: str) -> None:
        self.key = key
        super().__init__(f"duplicate JSON key: {key}")


def reject_duplicate_json_keys(pairs: list[tuple[str, object]]) -> dict[str, object]:
    """Build one JSON object while rejecting repeated keys at every depth."""
    result: dict[str, object] = {}
    for key, value in pairs:
        if key in result:
            raise DuplicateJsonKeyError(key)
        result[key] = value
    return result


def load_strict_json_text(text: str) -> object:
    """Parse UTF-8 JSON text while rejecting duplicate keys at every depth."""
    return json.loads(text, object_pairs_hook=reject_duplicate_json_keys)


def load_strict_json(path: Path) -> object:
    """Read UTF-8 JSON from path, rejecting duplicate keys at every depth."""
    return load_strict_json_text(path.read_text(encoding="utf-8"))


def is_strict_int(value: object) -> bool:
    """Return True only for real ints (excluding bool)."""
    return isinstance(value, int) and not isinstance(value, bool)


def _validate_mode(mode: object) -> int:
    if not is_strict_int(mode) or not 0 <= mode <= 0o7777:  # type: ignore[operator]
        raise DurableFileError(f"invalid permission mode: {mode!r}")
    return int(mode)  # type: ignore[arg-type]


def sha256_bytes(content: bytes) -> str:
    return hashlib.sha256(content).hexdigest()


def sha256_file(path: Path, chunk_size: int = 1024 * 1024) -> str:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256", _bufsize=chunk_size).hexdigest()


def _open_nofollow_flags(base: int) -> int:
    if not hasattr(os, "O_NOFOLLOW"):
        raise DurableFileError("O_NOFOLLOW is unavailable on this platform")
    return base | getattr(os, "O_CLOEXEC", 0) | os.O_NOFOLLOW


def _check_real_dir(path: Path, label: str = "parent directory") -> None:
    try:
        info = path.lstat()
    except OSError as exc:
        raise DurableFileError(f"{label} missing or unreadable: {path}: {exc}") from exc
    if stat.S_ISLNK(info.st_mode) or not stat.S_ISDIR(info.st_mode):
        raise DurableFileError(f"{label} is a symlink or not a directory: {path}")


def require_safe_parent(path: Path, *, root: Path | None = None) -> Path:
    """Verify path.parent (and every ancestor below root, when given) is a real directory."""
    parent = Path(os.path.abspath(path)).parent
    if root is None:
        _check_real_dir(parent)
        return parent
    stop = Path(os.path.abspath(root))
    _check_real_dir(stop, "root directory")
    try:
        rel_parts = parent.relative_to(stop).parts
    except ValueError as exc:
        raise DurableFileError(f"path is outside root {stop}: {path}") from exc
    current = stop
    for part in rel_parts:
        current = current / part
        _check_real_dir(current)
    return parent


def require_single_link_regular(
    path: Path, *, allow_missing: bool = False, root: Path | None = None
) -> os.stat_result | None:
    """Require a non-symlink regular file with st_nlink == 1 (or None when missing and allowed)."""
    require_safe_parent(path, root=root)
    try:
        info = path.lstat()
    except FileNotFoundError:
        if allow_missing:
            return None
        raise DurableFileError(f"cannot stat regular file {path}: file does not exist") from None
    except OSError as exc:
        raise DurableFileError(f"cannot stat regular file {path}: {exc}") from exc
    if stat.S_ISLNK(info.st_mode) or not stat.S_ISREG(info.st_mode):
        raise DurableFileError(f"symlink or non-regular file is not permitted: {path}")
    if info.st_nlink != 1:
        raise DurableFileError(f"hardlinked file (link count {info.st_nlink}) is not permitted: {path}")
    return info


def read_regular_bytes(
    path: Path, *, allow_missing: bool = False, root: Path | None = None
) -> tuple[bytes | None, os.stat_result | None]:
    """Read a single-link regular file without following symlinks."""
    require_safe_parent(path, root=root)
    flags = _open_nofollow_flags(os.O_RDONLY | getattr(os, "O_NONBLOCK", 0))
    try:
        fd = os.open(path, flags)
    except FileNotFoundError:
        if allow_missing:
            return None, None
        raise DurableFileError(f"file does not exist: {path}") from None
    except OSError as exc:
        if exc.errno == errno.ELOOP:
            raise DurableFileError(f"symlink is not permitted: {path}") from exc
        raise DurableFileError(f"cannot open regular file {path}: {exc}") from exc
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode):
            raise DurableFileError(f"not a regular file: {path}")
        if info.st_nlink != 1:
            raise DurableFileError(f"hardlinked file is not permitted: {path}")
        with os.fdopen(fd, "rb") as stream:
            fd = -1
            return stream.read(), info
    except OSError as exc:
        if isinstance(exc, DurableFileError):
            raise
        raise DurableFileError(f"cannot read regular file {path}: {exc}") from exc
    finally:
        if fd >= 0:
            os.close(fd)


def fsync_directory(path: Path) -> None:
    """Flush directory metadata updates to stable storage."""
    flags = _open_nofollow_flags(os.O_RDONLY | getattr(os, "O_DIRECTORY", 0))
    try:
        fd = os.open(path, flags)
    except OSError as exc:
        raise DurableFileError(f"cannot open directory for fsync {path}: {exc}") from exc
    try:
        os.fsync(fd)
    except OSError as exc:
        raise DurableFileError(f"directory fsync failed for {path}: {exc}") from exc
    finally:
        os.close(fd)


@contextlib.contextmanager
def stable_lock(lock_path: Path) -> Iterator[None]:
    """Hold an exclusive advisory flock on a persistent sidecar lockfile."""
    require_safe_parent(lock_path)
    flags = _open_nofollow_flags(os.O_RDWR | os.O_CREAT)
    try:
        fd = os.open(lock_path, flags, 0o600)
    except OSError as exc:
        raise DurableFileError(f"cannot open lockfile {lock_path}: {exc}") from exc
    locked = False
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
            raise DurableFileError(f"lockfile must be a single-link regular file: {lock_path}")
        fcntl.flock(fd, fcntl.LOCK_EX)
        locked = True
        try:
            after = lock_path.lstat()
        except OSError as exc:
            raise DurableFileError(f"lockfile unlinked while acquiring flock: {lock_path}") from exc
        if (after.st_dev, after.st_ino) != (info.st_dev, info.st_ino):
            raise DurableFileError(f"lockfile replaced while acquiring flock: {lock_path}")
        yield
    finally:
        try:
            if locked:
                fcntl.flock(fd, fcntl.LOCK_UN)
        finally:
            os.close(fd)


def _write_all_and_fsync(fd: int, path: Path, content: bytes, mode: int) -> None:
    os.fchmod(fd, mode)
    view = memoryview(content)
    while view:
        written = os.write(fd, view)
        if written <= 0:
            raise DurableFileError(f"zero-progress write for {path}")
        view = view[written:]
    os.fsync(fd)


def _unlink_quiet(path: Path | None) -> None:
    if path is not None:
        try:
            os.unlink(path)
        except OSError:
            pass


def exclusive_write_bytes(
    path: Path, content: bytes, *, mode: int = 0o600, root: Path | None = None
) -> str:
    """Exclusively create and fsync a new file at path without overwriting or following symlinks."""
    if not isinstance(content, bytes):
        raise TypeError("content must be bytes")
    mode = _validate_mode(mode)
    target = Path(os.path.abspath(path))
    require_safe_parent(target, root=root)
    flags = _open_nofollow_flags(os.O_WRONLY | os.O_CREAT | os.O_EXCL)
    try:
        fd = os.open(target, flags, mode)
    except FileExistsError as exc:
        raise DurableFileError(f"target already exists: {path}") from exc
    except OSError as exc:
        raise DurableFileError(f"cannot create {path}: {exc}") from exc
    try:
        _write_all_and_fsync(fd, target, content, mode)
    except BaseException:
        os.close(fd)
        _unlink_quiet(target)
        raise
    os.close(fd)
    fsync_directory(target.parent)
    return sha256_bytes(content)


def _write_temp_sibling(path: Path, content: bytes, mode: int) -> Path:
    parent = path.parent
    flags = _open_nofollow_flags(os.O_WRONLY | os.O_CREAT | os.O_EXCL)
    for _ in range(64):
        candidate = parent / f".{path.name}.{secrets.token_hex(8)}.tmp"
        try:
            fd = os.open(candidate, flags, mode)
        except FileExistsError:
            continue
        except OSError as exc:
            raise DurableFileError(f"cannot create temporary file in {parent}: {exc}") from exc
        try:
            _write_all_and_fsync(fd, path, content, mode)
            return candidate
        except BaseException:
            _unlink_quiet(candidate)
            raise
        finally:
            os.close(fd)
    raise DurableFileError(f"cannot allocate unique temporary file for {path}")


def atomic_replace_bytes(
    path: Path,
    content: bytes,
    *,
    mode: int = 0o600,
    expected_sha256: str | None | object = _UNSET,
    root: Path | None = None,
    sync_parent: bool = True,
) -> str:
    """Atomically write and fsync bytes into path via a same-directory temp file."""
    if not isinstance(content, bytes):
        raise TypeError("content must be bytes")
    mode = _validate_mode(mode)
    target = Path(os.path.abspath(path))
    require_safe_parent(target, root=root)
    if expected_sha256 is not _UNSET:
        current, _ = read_regular_bytes(target, allow_missing=True)
        if expected_sha256 is None:
            if current is not None:
                raise DurableFileError(f"expected absent target already exists: {path}")
        elif current is None or sha256_bytes(current) != expected_sha256:
            raise DurableFileError(f"target preimage changed before write: {path}")
    else:
        require_single_link_regular(target, allow_missing=True)
    temp_path: Path | None = _write_temp_sibling(target, content, mode)
    try:
        os.replace(temp_path, target)
        temp_path = None
        if sync_parent:
            fsync_directory(target.parent)
        return sha256_bytes(content)
    except OSError as exc:
        if isinstance(exc, DurableFileError):
            raise
        raise DurableFileError(f"atomic replacement failed for {path}: {exc}") from exc
    finally:
        _unlink_quiet(temp_path)


def _normalize_create_parents(root: Path, repo_root: Path, create_parents: Iterable[Path] | None) -> set[Path]:
    allowed: set[Path] = set()
    if create_parents is None:
        return allowed
    raw_root = Path(os.path.abspath(root))
    for raw_parent in create_parents:
        candidate = Path(os.path.abspath(raw_parent))
        rel_path: Path | None = None
        for base in (raw_root, repo_root):
            try:
                rel_path = candidate.relative_to(base)
                break
            except ValueError:
                continue
        if rel_path is None:
            raise DurableFileError(f"create_parents path is outside root {repo_root}: {raw_parent}")
        if not rel_path.parts:
            raise DurableFileError(f"create_parents cannot target root: {raw_parent}")
        allowed.add(repo_root / rel_path)
    return allowed


def atomic_write_batch(
    root: Path,
    outputs: dict[str, bytes],
    *,
    expected_preimages: dict[str, bytes | None] | None = None,
    expected_preimage_modes: dict[str, int | None] | None = None,
    output_modes: dict[str, int] | None = None,
    guard_preimages: dict[str, bytes] | None = None,
    lock_path: Path | None = None,
    create_parents: Iterable[Path] | None = None,
) -> None:
    """Stage and atomically install a multi-file batch with preimage checks and rollback."""
    if not outputs:
        return
    if output_modes:
        if extra := sorted(set(output_modes) - set(outputs)):
            raise DurableFileError(f"output_modes contains unknown target(s): {', '.join(extra)}")
        for mode in output_modes.values():
            _validate_mode(mode)
    repo_root = root.resolve()
    allowed_create_parents = _normalize_create_parents(root, repo_root, create_parents)
    ctx = stable_lock(lock_path) if lock_path is not None else contextlib.nullcontext()
    with ctx:
        recorded: dict[str, tuple[bytes | None, int | None]] = {}
        for rel in sorted(outputs):
            target = repo_root / rel
            target_parent = Path(os.path.abspath(target)).parent
            parent_absent = False
            if target_parent in allowed_create_parents:
                require_safe_parent(target_parent, root=repo_root)
                try:
                    pinfo = target_parent.lstat()
                except FileNotFoundError:
                    parent_absent = True
                except OSError as exc:
                    raise DurableFileError(f"parent directory unreadable: {target_parent}: {exc}") from exc
                else:
                    if stat.S_ISLNK(pinfo.st_mode) or not stat.S_ISDIR(pinfo.st_mode):
                        raise DurableFileError(f"parent is a symlink or not a directory: {target_parent}")
            if parent_absent:
                current, info = None, None
            else:
                current, info = read_regular_bytes(target, allow_missing=True, root=repo_root)
            current_mode = stat.S_IMODE(info.st_mode) if info is not None else None
            recorded[rel] = (current, current_mode)
            if expected_preimages is not None and rel in expected_preimages and current != expected_preimages[rel]:
                raise DurableFileError(f"destination preimage changed: {rel}")
            if (
                expected_preimage_modes is not None
                and rel in expected_preimage_modes
                and current_mode != expected_preimage_modes[rel]
            ):
                raise DurableFileError(f"destination preimage mode changed: {rel}")

        for rel, expected_bytes in sorted((guard_preimages or {}).items()):
            current, _ = read_regular_bytes(repo_root / rel, allow_missing=False, root=repo_root)
            if current != expected_bytes:
                raise DurableFileError(f"guard file changed before commit: {rel}")

        created_dirs: list[Path] = []
        staged: list[tuple[str, Path, Path]] = []
        installed: list[str] = []
        try:
            parents_to_create = sorted(
                {
                    Path(os.path.abspath(repo_root / rel)).parent
                    for rel in outputs
                    if Path(os.path.abspath(repo_root / rel)).parent in allowed_create_parents
                }
            )
            for parent in parents_to_create:
                require_safe_parent(parent, root=repo_root)
                try:
                    os.mkdir(parent, 0o755)
                except FileExistsError:
                    require_safe_parent(parent / "_probe", root=repo_root)
                else:
                    created_dirs.append(parent)
                    fsync_directory(parent.parent)

            for rel in sorted(outputs):
                target = repo_root / rel
                _, pre_mode = recorded[rel]
                mode = (
                    output_modes[rel]
                    if output_modes and rel in output_modes
                    else (pre_mode if pre_mode is not None else 0o644)
                )
                staged.append((rel, _write_temp_sibling(target, outputs[rel], mode), target))

            touched_parents: dict[Path, None] = {}
            for rel, temp_path, target in staged:
                os.replace(temp_path, target)
                installed.append(rel)
                touched_parents[target.parent] = None

            for parent in touched_parents:
                fsync_directory(parent)
        except BaseException as exc:
            for _rel, temp_path, _target in staged:
                _unlink_quiet(temp_path)
            rollback_errors: list[str] = []
            for rel in reversed(installed):
                target = repo_root / rel
                pre_bytes, pre_mode = recorded[rel]
                rb_tmp: Path | None = None
                try:
                    if pre_bytes is None:
                        os.unlink(target)
                    else:
                        rb_mode = pre_mode if pre_mode is not None else 0o644
                        rb_tmp = _write_temp_sibling(target, pre_bytes, rb_mode)
                        os.replace(rb_tmp, target)
                        rb_tmp = None
                    fsync_directory(target.parent)
                except (OSError, DurableFileError) as rb_exc:
                    rollback_errors.append(f"{rel}: {rb_exc}")
                    _unlink_quiet(rb_tmp)
            for created_dir in reversed(created_dirs):
                try:
                    os.rmdir(created_dir)
                    fsync_directory(created_dir.parent)
                except (OSError, DurableFileError) as rb_exc:
                    rollback_errors.append(f"{created_dir}: {rb_exc}")
            suffix = f" (rollback errors: {'; '.join(rollback_errors)})" if rollback_errors else ""
            if isinstance(exc, DurableFileError):
                if suffix:
                    raise DurableFileError(f"{exc}{suffix}") from exc
                raise
            if isinstance(exc, OSError):
                raise DurableFileError(f"cannot commit atomic write batch: {exc}{suffix}") from exc
            raise


__all__ = [
    "DuplicateJsonKeyError",
    "DurableFileError",
    "SHA256_RE",
    "atomic_replace_bytes",
    "atomic_write_batch",
    "exclusive_write_bytes",
    "fsync_directory",
    "is_strict_int",
    "load_strict_json",
    "load_strict_json_text",
    "read_regular_bytes",
    "reject_duplicate_json_keys",
    "require_safe_parent",
    "require_single_link_regular",
    "sha256_bytes",
    "sha256_file",
    "stable_lock",
]
