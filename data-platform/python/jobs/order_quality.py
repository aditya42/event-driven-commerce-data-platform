"""Deterministic, field-level reconciliation of orders against ingested events."""
from collections import Counter, defaultdict
from decimal import Decimal, InvalidOperation


def money(value):
    result = Decimal(str(value))
    if not result.is_finite():
        raise ValueError("Non-finite amount")
    return result


def items(rows):
    return Counter((r["productId"], int(r["quantity"]), money(r["unitPrice"])) for r in rows)


def reconcile(source, events):
    grouped = defaultdict(list)
    for order_id, payload in events:
        grouped[order_id].append(payload)
    missing = sorted(source.keys() - grouped.keys())
    unexpected = sorted(grouped.keys() - source.keys())
    duplicates = sorted(key for key, rows in grouped.items() if len(rows) > 1)
    discrepancies = []
    source_totals, event_totals = defaultdict(Decimal), defaultdict(Decimal)

    for key, expected in source.items():
        source_totals[expected["currency"]] += money(expected["totalAmount"])
        for actual in grouped.get(key, []):
            for field in ("customerId", "currency", "totalAmount", "items"):
                try:
                    convert = money if field == "totalAmount" else items if field == "items" else lambda x: x
                    equal = convert(expected[field]) == convert(actual[field])
                except (KeyError, TypeError, ValueError, InvalidOperation):
                    equal = False
                if not equal:
                    discrepancies.append({"order_id": key, "field": field})
            try:
                if sum(price * qty * count for (_, qty, price), count in items(actual["items"]).items()) != money(actual["totalAmount"]):
                    discrepancies.append({"order_id": key, "field": "item_total"})
            except (KeyError, TypeError, ValueError, InvalidOperation):
                discrepancies.append({"order_id": key, "field": "item_total"})
    for key, payload in events:
        try:
            event_totals[payload["currency"]] += money(payload["totalAmount"])
        except (KeyError, TypeError, ValueError, InvalidOperation):
            discrepancies.append({"order_id": key, "field": "invalid_monetary_total"})
    totals = {currency: {"source": str(source_totals[currency]),
                         "ingested": str(event_totals[currency]),
                         "match": source_totals[currency] == event_totals[currency]}
              for currency in sorted(source_totals.keys() | event_totals.keys())}
    return {
        "source_order_count": len(source),
        "ingested_order_event_count": len(events),
        "missing_order_events": missing,
        "unexpected_order_events": unexpected,
        "duplicate_order_events": duplicates,
        "field_discrepancies": discrepancies,
        "monetary_totals_by_currency": totals,
        "consistent": not (missing or unexpected or duplicates or discrepancies)
                      and all(t["match"] for t in totals.values()),
    }
