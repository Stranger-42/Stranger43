"""Read-only, manager-selected WhatsApp evidence. No persistence or publishing."""
from dataclasses import replace
import re

from aqaba_catalog import PT
from whatsapp_suggestions import _clean, suggest_sources

FIELDS = {"price_jod": "السعر بالدينار", "area_sqm": "المساحة م²",
          "neighborhood": "الحي", "property_type": "نوع العقار"}
SCOPE = ("source_account_id", "source_phone_number_id", "sender_phone")
ACTIVE = ("received", "processing", "failed")


def eligible(row):
    return (row.get("id") and not row.get("property_id")
            and row.get("processing_status") in ACTIVE
            and row.get("source_kind") in ("text", "image", "audio")
            and all(isinstance(row.get(k), str) and row[k].strip() for k in SCOPE))


def _scope(row):
    return tuple(row[k] for k in SCOPE)


def _pricing(lines):
    text = " ".join(lines)
    sale = bool(re.search(r"(?<!\w)(?:للبيع|بيع)(?!\w)", text))
    rent = bool(re.search(r"إيجار|ايجار|تأجير|للايجار|للإيجار|أجرة", text))
    transaction = "متعارضة" if sale and rent else "بيع" if sale else "إيجار" if rent else "غير محددة"
    if re.search(r"(?<!\w)(?:ليس|ليست|مش|غير|لا) (?:للبيع|بيع|للإيجار|للايجار|إيجار)", text):
        transaction = "تحتاج مراجعة"
    if re.search(r"سعر المتر|للمتر|للدونم|سعر الدونم|المتر بسعر|للمتر|لكل م|/\s*(?:م|m|دونم)|كل متر|للمساحة", text):
        return transaction, "سعر وحدة مساحة", False
    if re.search(r"شهر|سنوي|سنة|أسبوع|اسبوع|يوم|ليلة|مدة|monthly|yearly", text):
        return transaction, "شهري" if "شهر" in text else "مدة تحتاج مراجعة", False
    # Accept only a standalone, explicit total in Jordanian dinars. The draft
    # RPC has no duration or unit-rate fields, so rent stays manual.
    clauses = [part.strip() for line in lines for part in re.split("[،؛;]", line)]
    prices = [part for part in clauses if re.search(r"دينار|jod|سعر|ثمن|مطلوب", part)]
    allowed = (transaction == "بيع" and prices
               and not re.search(r"دولار|ريال|درهم|يورو|جنيه|ليرة|شيكل|كويتي|عراقي|بحريني|[$€£]|قسط|دفعة|تقريب|حوالي|بدل|عربون", text)
               and all(not re.search("[0-9]", part) or part in prices
                       or re.fullmatch(r"(?:المساحة *[:=]? *)?[0-9.,]+ *(?:م2|m2|متر مربع|دونم(?:ات)?)", part)
                       for part in clauses)
               and all(word in ("jod", "villa") for word in re.findall("[a-z]+", text.replace("m2", "")))
               and all(re.fullmatch(
                   r"(?:(?:السعر|الثمن|سعر البيع|المطلوب)\s*[:=]?\s*)?[0-9.,]+\s*(?:[أا]لف\s*)?"
                   r"(?:jod|دينارا? أردني)", part) for part in prices))
    return transaction, "إجمالي البيع" if allowed else "يحتاج تحققاً يدوياً", bool(allowed)


def preview(rows, *, manager, confirmed, transcripts=()):
    if manager is not True or confirmed is not True:
        raise PermissionError
    if (not rows or not all(eligible(row) for row in rows)
            or len({_scope(row) for row in rows}) != 1
            or len({row["id"] for row in rows}) != len(rows)):
        raise ValueError
    lines = [_clean(row.get("message_text") or "") for row in rows]
    lines.extend(_clean(line) for line in transcripts)
    result = suggest_sources(lines)
    transaction, basis, allowed = _pricing(lines)
    if result.price_jod is not None and not allowed:
        result = replace(result, price_jod=None, ambiguous=(*result.ambiguous, "price_jod"))
    return result, transaction, basis


def selected_preview(rows, *, manager, confirmed, load):
    if manager is not True or confirmed is not True:
        raise PermissionError
    if not 1 <= len(rows) <= 20:
        raise ValueError
    ids = [row["id"] for row in rows]
    lines = load(ids)
    if (not isinstance(lines, list) or len(lines) != sum(r["source_kind"] == "audio" for r in rows)
            or not all(isinstance(line, str) and line.strip() for line in lines)):
        raise ValueError
    return preview(rows, manager=manager, confirmed=confirmed, transcripts=lines)


def review_widget(st, messages, *, manager, load):
    if manager is not True:
        return
    options = {row["id"]: row for row in messages if eligible(row)}
    if not options:
        return
    def label(mid):
        row = options[mid]
        return f"{row['source_kind']} · {row.get('received_at', '')} · {mid[:8]}"
    with st.expander("اختيار مصادر المسودة ومعاينة الاقتراحات الخاصة"):
        st.caption("اختر رسائل عقار واحد فقط. لا تُنسخ الاقتراحات إلى المسودة.")
        selected = st.multiselect("رسائل المصدر", list(options), format_func=label, default=[], max_selections=20)
        if not selected:
            return
        if not st.checkbox("أؤكد أن هذه الرسائل تخص عقاراً واحداً وأريد مراجعتها معاً",
                           key="wa_group_" + "_".join(sorted(selected))):
            return
        try:
            result, transaction, basis = selected_preview([options[k] for k in selected], load=load,
                                                 manager=manager, confirmed=True)
        except Exception:  # Fail closed without rendering server errors or raw transcripts.
            st.warning("تعذر التجميع. تحقّق من الحساب ورقم العمل والمرسل وحالة الرسائل واكتمال الوسائط.")
            return
        st.text(f"المعاملة المقترحة · {transaction} | أساس السعر · {basis}")
        for key, label_ar in FIELDS.items():
            value = getattr(result, key)
            if key == "property_type" and value:
                value = next(name for name, code in PT.items() if code == value)
            if value is not None:
                st.text(f"{label_ar} · {value}")
        for title, keys in (("ناقص", result.missing), ("متعارض", result.conflicts),
                            ("يحتاج مراجعة", result.ambiguous)):
            if keys:
                st.text(title + " · " + "، ".join(FIELDS[k] for k in keys))
        st.caption("تحقق يدوياً من العملة والمدة والسعر وإذن المالك. عند تعدد أنواع العقارات راجع كل عقار على حدة.")
        return sorted(selected)
