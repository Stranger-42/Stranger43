"""Pure, network-free helpers for sharing approved property listings."""
from urllib.parse import urlencode, urlsplit, urlunsplit
from uuid import UUID
import re
from aqaba_catalog import PT

TYPE_LABELS = {code: label for label, code in PT.items()}
TRANSACTION_LABELS = {"sale": "للبيع", "rent": "للإيجار"}


def listing_id(value):
    """Accept only canonical UUIDs; never interpret query text as a filter."""
    try:
        if not isinstance(value, str):
            return None
        normalized = str(UUID(value))
        return normalized if value.lower() == normalized else None
    except (ValueError, AttributeError):
        return None


def listing_url(base_url, value):
    """Require an explicitly configured HTTPS origin/path, without credentials or query."""
    ident = listing_id(value)
    if not ident or not isinstance(base_url, str):
        return None
    try:
        parts = urlsplit(base_url.strip())
        if (parts.scheme != "https" or not parts.hostname or parts.username or parts.password
                or parts.query or parts.fragment or any(c.isspace() for c in base_url)):
            return None
        if parts.port not in (None, 443):
            return None
    except ValueError:
        return None
    return urlunsplit((parts.scheme, parts.netloc, parts.path or "/", urlencode({"listing": ident}), ""))


def public_share_text(property_row, base_url):
    """Build only from an approved public-view row and an explicit field allowlist."""
    if property_row.get("status") != "approved":
        return None
    url = listing_url(base_url, property_row.get("id"))
    if not url:
        return None
    def clean(value, limit):
        return " ".join(str(value or "").split())[:limit]
    title = clean(property_row.get("title"), 100)
    location = clean(property_row.get("neighborhood"), 60) or "العقبة"
    price = property_row.get("price_jod")
    try:
        price_label = f"{float(price):,.0f} د.أ"
        if property_row.get("transaction_type") == "rent":
            price_label += " (مدة الإيجار تُحدّد بالتواصل)"
    except (TypeError, ValueError, OverflowError):
        price_label = "السعر عند التواصل"
    kind = TYPE_LABELS.get(property_row.get("property_type"), "عقار")
    operation = TRANSACTION_LABELS.get(property_row.get("transaction_type"), "")
    return "\n".join([
        "عقارات العقبة",
        f"{kind} {operation}".strip(),
        title or "عرض عقاري معتمد",
        f"المنطقة: {location}",
        f"السعر: {price_label}",
        url,
    ])


def whatsapp_share_url(message, number=None):
    """User-controlled sharing only; no messages are sent by the application."""
    if not message:
        return None
    if number is not None and (not isinstance(number, str) or not re.fullmatch(r"[1-9][0-9]{7,14}", number)):
        return None
    return "https://wa.me/" + (number or "") + "?" + urlencode({"text": message})
