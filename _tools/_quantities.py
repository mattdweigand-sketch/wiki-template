"""Complete, literal wiki quantities. Read the source before comparing a proposed value."""

from __future__ import annotations

import re
from datetime import datetime

_MONTH = r"(?:Jan(?:uary)?|Feb(?:ruary)?|Mar(?:ch)?|Apr(?:il)?|May|Jun(?:e)?|Jul(?:y)?|Aug(?:ust)?|Sep(?:tember)?|Oct(?:ober)?|Nov(?:ember)?|Dec(?:ember)?)"
_DATE = rf"(?:{_MONTH} +\d{{1,2}},? +\d{{4}}|\d{{4}}[-/]\d{{1,2}}[-/]\d{{1,2}}|\d{{1,2}}/\d{{1,2}}/\d{{4}})"
_RANGE = r"(?: *[-–—] *| +(?:to|through) +)"
_DATES = rf"{_DATE}(?:{_RANGE}{_DATE})?"
PERIOD = rf"(?:{_DATES}|{_MONTH} +(?:[12]\d|3[01]|0?[1-9])\b|(?:{_MONTH}|Q[1-4])(?: +\d{{4}})?|(?:19|20)\d{{2}})"
STAMP = re.compile(rf"(?<![\w$£€¥/.-])({PERIOD})(?![\w/-]|[.,]\d)", re.I)
_DATE_TOKEN = re.compile(_DATE, re.I)
_MONTH_DAY = re.compile(rf"{_MONTH} +\d{{1,2}}", re.I)

_SMALL = r"(?:one|two|three|four|five|six|seven|eight|nine)"
_TENS = r"(?:twenty|thirty|forty|fifty|sixty|seventy|eighty|ninety)"
_WORDS = rf"(?:{_TENS}(?:[- ]{_SMALL})?|{_SMALL}|zero|ten|eleven|twelve|thirteen|fourteen|fifteen|sixteen|seventeen|eighteen|nineteen)\b"
_WRITTEN = rf"(?:{_SMALL} hundred(?: (?:and )?{_WORDS})?|{_WORDS})"
_NUMBER = rf"(?:\d+(?:,\d{{3}})*(?:\.\d+)?|{_WRITTEN})"
_MONEY = r"(?:[$£€¥₹]|(?:USD|GBP|EUR|JPY|CAD|AUD|CHF)\b)"
_PRICE = rf"(?:[+−-]{_MONEY} *|{_MONEY} *[+−-]?){_NUMBER}"
_AMOUNT = rf"(?:{_PRICE}|[+−-]?{_NUMBER})"
_SCALE = r"(?:hundred|thousand|million|billion|trillion|[kmb])\b"
# Unknown unit words stay attached. Only split well-defined prose boundaries.
_STOP = (
    r"on|in|at|and|or|for|as|to|by|from|per|of|over|under|across|after|before|during|with|plus|"
    r"is|was|were|are|but|via|if|including|through|front|total|paid|sold|offered|remaining|"
    r"billed|approved|reported|due|each|daily|weekly|monthly|annually|required|minimum|maximum|tiered|updated|ordered|needs?|requires?|into|become|reports"
)
_WORD = rf"(?!(?:{_STOP})\b)°?[^\W\d_]+"
_UNIT = rf"(?:most +)?{_WORD}(?: +{_WORD})?"
_RATE = rf"(?:(?: */ *| +per +){_UNIT})+"
_FREQUENCY = r"(?:hourly|daily|nightly|(?:bi)?weekly|monthly|quarterly|yearly|(?:semi)?annually)"
_BOUND = (
    r"(?:up to|at (?:most|least)|below|above|over|under|less than|more than|about|around|roughly|"
    r"approx(?:imate(?:ly)?)?|estimated?|projected|expected|forecast|proposed|limit|cap|ceiling|minimum|maximum)"
)
# One policy for exact money labels, source context and calculation inputs.
MONEY_QUALIFIER = re.compile(
    rf"\b(?:{_BOUND}|{_FREQUENCY}|per|each|every|(?:an?) (?:day|month|week|year|hour)|"
    r"if|unless|subject to|unit price|unit rate|recurring|times)\b|[~≈<>≤≥]", re.I,
)
FIXED_MONEY = re.compile(r"([+-]?)([$€£¥])(\d{1,3}(?:,\d{3})+|\d+)(\.\d{1,2})?")
# Monetary amounts take a scale or denomination, not the verb or object after them.
_CURRENCY = (
    rf"{_PRICE}(?:{_RANGE}{_AMOUNT})?(?: *{_SCALE})?(?: +{_MONEY})?"
    rf"(?: +(?:deductible|fee)(?= +per ))?(?:{_RATE}| +{_FREQUENCY}"
    rf"| +an? +{_UNIT}| +(?:for +)?(?:each|every)(?: +{_UNIT})?)?"
)
_PLAIN = rf"{_AMOUNT}(?:%?{_RANGE}{_AMOUNT})?\+?(?: *%|-{_WORD}| *{_UNIT})?(?:{_RATE})?"
# Atomic choice prevents a failed boundary from shortening the unit or a range.
QUANTITY = re.compile(
    rf"(?<![\w$£€¥₹+−–—.,/~≈-])[~≈]?(?>{_DATES}|\({_CURRENCY}\)|{_CURRENCY}|"
    rf"(?:v\d+(?:\.\d+)+|\d+(?:\.\d+){{2,}}|\d+\.\d+(?= or later))(?:\+| or later)?|{_PLAIN})(?![\w%/−–—+-]|[.,]\d)", re.I,
)
_EXTRA = re.compile(rf"[\d$£€¥₹+−±×÷%<>=^*/·‰≤≥≈~]|\b(?:{_WORDS}|per\b)", re.I)


def valid_dates(text: str) -> bool:
    """A date-shaped string must identify a day on the calendar."""
    # A month and day with no year may refer to a leap year.
    if _MONTH_DAY.fullmatch(text):
        text += " 2000"
    previous = None
    for match in _DATE_TOKEN.finditer(text):
        value = match[0].replace(",", "").replace("-", "/")
        if value[0].isalpha():
            fmt = "%b %d %Y" if len(value.split()[0]) == 3 else "%B %d %Y"
        else:
            fmt = "%Y/%m/%d" if len(value.split("/")[0]) == 4 else "%m/%d/%Y"
        try:
            current = datetime.strptime(value, fmt)
            if previous and current < previous:
                return False
            previous = current
        except ValueError:
            return False
    return True


def period_matches(stamp: str, period: str) -> bool:
    """Accept the full recorded period, or its year. Never match a day as a month."""
    if stamp and not valid_dates(stamp):
        raise ValueError("invalid calendar date or descending date range")
    if not period:
        return True
    if not stamp:
        return False
    if stamp.casefold() == period.casefold():
        return True
    return bool(re.fullmatch(r"\d{4}", period) and set(re.findall(r"\b\d{4}\b", stamp)) == {period})


def check_remainder(left: str, right: str, amount: str = "") -> None:
    """Reject partial values, arithmetic and unknown attached suffixes."""
    if FIXED_MONEY.fullmatch(amount) and MONEY_QUALIFIER.search(f"{left} {right}"):
        raise ValueError("preserve the rate, limit or estimate")
    if re.search(rf"\b{_BOUND}\s*$", left, re.I) or re.match(rf"[ ,()]*{_BOUND}\b", right, re.I):
        raise ValueError("preserve the limit or estimate in the label")
    if right and not right[0].isspace() and right[0] not in ",):":
        raise ValueError("unparsed quantity suffix")
    if re.match(r"\s*(?:\([a-zA-Z]{1,6}\)|\(?or\b|plus\b)", right, re.I) or left.strip() in {"-", "–", "—"}:
        raise ValueError("unclear sign or parenthesized qualifier")
    if _EXTRA.search(f"{left} {right}") or re.match(r"\s*[-–—•.]", right):
        raise ValueError("additional quantity or operator")


def measured_list(text: str, value: str) -> str | None:
    """Only disambiguate comma lists by distinct complete physical units."""
    parts = re.split(r",\s+", text)
    if len(parts) < 2:
        return None
    units: dict[str, str] = {}
    for part in parts:
        number = re.match(_NUMBER + r"(?: +|-)", part, re.I)
        if not number or not re.fullmatch(rf"{_NUMBER}(?: +|-){_UNIT}(?:{_RATE})?", part, re.I):
            return None
        unit = part[number.end():].casefold()
        if unit in units:
            return None
        units[unit] = part
    wanted = re.match(_NUMBER + r" +", value, re.I)
    return units.get(value[wanted.end():].casefold()) if wanted else None
