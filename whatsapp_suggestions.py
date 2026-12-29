"""Private suggestions for one explicitly grouped synthetic listing. No writes."""
from dataclasses import dataclass
from decimal import Decimal
import re
from unicodedata import normalize

from aqaba_catalog import AREAS, PT


@dataclass(frozen=True, repr=False)
class PrivateSuggestion:
    price_jod: Decimal | None
    area_sqm: Decimal | None
    neighborhood: str | None
    property_type: str | None
    missing: tuple[str, ...]
    conflicts: tuple[str, ...]
    ambiguous: tuple[str, ...]


def _clean(text):
    if not isinstance(text, str) or len(text) > 4096:
        raise ValueError("Invalid private input")
    text = normalize("NFKC", text).translate(str.maketrans("٠١٢٣٤٥٦٧٨٩٬٫", "0123456789,."))
    return " ".join(re.sub(r"[ـً-ْ]", "", text).lower().split())


def _choices(labels):
    return re.compile(r"(?<!\w)(?:" + "|".join(map(re.escape, sorted(labels, key=len, reverse=True))) + r")(?!\w)")


_AREAS = _choices(AREAS)
_TYPE_CODES = {**PT, "ارض": "land", **dict.fromkeys(
    ("الفيلا", "فيللا", "ڤيلا", "فلة", "villa"), "villa")}
_TYPES = _choices(_TYPE_CODES)
_AMOUNT = re.compile(
    r"(?<![\w.,])(?P<number>[0-9][0-9,.]*)\s*"
    r"(?P<unit>(?:[أا]لف\s*)?(?:دينارا?(?: أردني)?|jod)|دونم(?:ات)?|متر مربع|م2|m2)(?!\w)"
)
_VALID = re.compile(r"[1-9][0-9]*|[1-9][0-9]{0,2}(?:,[0-9]{3})+|0")
_UNCERTAIN = re.compile(
    r"(?:(?<![mم])[0-9]\s*(?:[-–—/]|إلى|الى|أو|او|و)?\s*|[+−-]\s*|"
    r"(?:بين|تقريبا|حوالي|نحو|من|أقل من|أكثر من|سعر المتر المربع|سعر المتر|سعر الدونم|للمتر|دفعة|قسط|هاتف|للتواصل|للاتصال|رقم|اتصال|واتساب)\s*[:=]?\s*)$"
)


def suggest(*, text="", caption="", transcript=""):
    """Combine only evidence selected for the same property by the caller."""
    return suggest_sources((text, caption, transcript))


def suggest_sources(sources):
    values = {key: set() for key in ("price_jod", "area_sqm", "neighborhood", "property_type")}
    uncertain = set()
    for source in sources:
        line = _clean(source)
        if re.search(r"فيلات|فلل|فيللات|villas", line) or (
                re.search(r"فيلا|فيللا|ڤيلا|فلة|villa", line)
                and not any(_TYPE_CODES[m.group()] == "villa" for m in _TYPES.finditer(line))):
            uncertain.add("property_type")
        for key, pattern in (("neighborhood", _AREAS), ("property_type", _TYPES)):
            for match in pattern.finditer(line):
                if re.search(r"(?:ليس|ليست|مش|غير|بالقرب من|قرب|بجانب|مقابل|قريب من|بدون) $", line[:match.start()]):
                    uncertain.add(key)
                label = match.group()
                values[key].add(_TYPE_CODES[label] if key == "property_type" else label)

        for match in _AMOUNT.finditer(line):
            unit, raw = match["unit"], match["number"]
            price = "دينار" in unit or "jod" in unit
            key = "price_jod" if price else "area_sqm"
            whole, dot, fraction = raw.partition(".")
            before, after = line[:match.start()], line[match.end():]
            digits = whole.replace(",", "")
            if (not _VALID.fullmatch(whole)
                    or (dot and not re.fullmatch("[0-9]{1,2}", fraction))
                    or len(digits) > 9 or re.fullmatch("7[789][0-9]{7}", digits)
                    or _UNCERTAIN.search(before)
                    or re.match(r"\s*(?:/|[-–—] *[0-9]|للمتر|للدونم|تقريبا|شهريا|للكيلو|إلى |الى |أو [0-9]|او [0-9]|كويتي|عراقي|بحريني)", after)):
                uncertain.add(key)
                continue
            amount = Decimal(raw.replace(",", ""))
            if unit.startswith(("دونم", "ألف", "الف")):
                amount *= 1000
            if not 0 < amount < (10**11 if price else 10**10):
                uncertain.add(key)
                continue
            values[key].add(amount)

    return PrivateSuggestion(
        **{k: next(iter(v)) if len(v) == 1 and k not in uncertain else None for k, v in values.items()},
        missing=tuple(k for k, v in values.items() if not v and k not in uncertain),
        conflicts=tuple(k for k, v in values.items() if len(v) > 1),
        ambiguous=tuple(sorted(uncertain)),
    )
