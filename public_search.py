"""Public catalog only. Search literal text without interpolating PostgREST syntax."""
FIELDS = ("id", "status", "published_at", "title", "description", "property_type",
          "transaction_type", "neighborhood", "price_jod", "area_sqm")
DETAIL = FIELDS + ("bedrooms", "bathrooms", "floor", "disclosed_value_jod")


def catalog(sb, *, listing=None, kind=None, operation=None, district=None,
            price=(0, 0), size=(0, 0), words=""):
    if any(price) and operation not in ("sale", "rent"):
        raise ValueError("Choose a transaction first")
    for low, high in (price, size):
        if low < 0 or high < 0 or (high and low > high):
            raise ValueError("Invalid range")
    fields = DETAIL if listing else FIELDS
    exact = {"status":"approved", "id":listing, "transaction_type":operation,
             "property_type":kind, "neighborhood":district}
    bounds = {"price_jod":price, "area_sqm":size}
    needle = words.strip().casefold()
    results = {}
    start = 0
    while True:
        query = sb.table("published_properties").select(",".join(fields)).not_.is_("published_at","null")
        for key, value in exact.items():
            if value:
                query = query.eq(key, value)
        for key, (low, high) in bounds.items():
            if low:
                query = query.gte(key, low)
            if high:
                query = query.lte(key, high)
        query = query.order("published_at", desc=True).order("id")
        batch = query.range(start, start + 199).execute().data or []
        for row in batch:
            if not row.get("published_at") or any(v and row.get(k)!=v for k,v in exact.items()):
                continue
            if any((low or high) and (row.get(k) is None or float(row[k]) < low
                    or (high and float(row[k]) > high)) for k,(low,high) in bounds.items()):
                continue
            if needle and not any(needle in (row.get(k) or "").casefold()
                                  for k in ("title","description","neighborhood")):
                continue
            results[row["id"]] = {k:row.get(k) for k in fields}
            if len(results) == 201:
                break
        if listing or len(results) > 200 or len(batch) < 200:
            return list(results.values())
        start += len(batch)
