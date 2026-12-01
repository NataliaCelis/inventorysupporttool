# Cost to serve by calendar month and quarter, for any set of customer/SKU pairs.
#
# The project formula values a ton once, over its whole age:
#   holding      = $25 for the first 30 days + $17.50 for each later 30 days
#   delayed cash = price x (10% / 12) for every 30 days held
#   freight      = Best Freight $/ton, once, when the ton is delivered
# Spread over time, each 30 days (one month) a ton is held costs $25 if it is in its first
# block or $17.50 after that, plus price x 10%/12. Freight lands in the month it is delivered.
# Summing those monthly amounts over a ton's life reproduces the one-time formula, so months
# add into quarters. A month's inventory is the average of its weekly snapshots.
#
# Gaps are filled with ESTIMATES that are always reported as such:
#   - a ton without a price uses the nearest price tier from pricing.Prices (product in another
#     month, the customer's average, then the all-customer average);
#   - a ton with no usable age is charged the average holding rate of the aged tons that day,
#     or $17.50 when nothing that day has an age;
#   - a customer without a Best Freight lane uses the average lane rate of the family;
#   - a month without an inventory snapshot uses the nearest months with one;
#   - a month outside the order data uses the average freight of months inside it.
# Every amount carries the estimated dollars, so each result states how much is estimated.

from calendar import monthrange
from collections import defaultdict
from datetime import date
from math import ceil, fsum
import re

from .costs import ANNUAL_CAP_RATE, HOLD_FIRST_30, HOLD_PER_30_AFTER, bucket_days
from .pricing import ESTIMATE_KINDS, Prices

# Open-ended buckets such as "91+" or "360+" are at least this old: past the first block.
OPEN_BUCKET_DAYS = 105
# Release orders deliver to the customer, so freight follows them.
DELIVERED = {"Containerboard": "release", "Paperboard": "release"}
PARTS = ("holding", "delayed_cash", "freight")
# Share of a cost that is estimated -> how far to trust it.
CONFIDENCE = ((0.10, "High"), (0.40, "Medium"), (1.01, "Low"))


def confidence(share):
    if share is None:
        return None
    return next(label for limit, label in CONFIDENCE if share < limit)


def quarter(month):
    year, m = map(int, month.split("-"))
    return f"{year} Q{(m - 1) // 3 + 1}"


def months_between(start, end):
    out, d = [], date(start.year, start.month, 1)
    while d <= end:
        out.append(d.strftime("%Y-%m"))
        d = date(d.year + d.month // 12, d.month % 12 + 1, 1)
    return out


def lower_age(bucket):
    # Days for a bucket: its midpoint, or 105 days for an open bucket past 30 days, else None.
    days = bucket_days(bucket)
    if days is None:
        lower = re.fullmatch(r"(\d+)\+", str(bucket).strip())
        if lower and int(lower[1]) > 30:
            days = OPEN_BUCKET_DAYS
    return days


def evaluate(db, family, pairs, start, end):
    # pairs: {(customer, sku): (grade, width)}
    prices = Prices.get(db, family)
    customers = {c for c, _ in pairs}
    rates = {c: r for c, r in db.execute("SELECT customer, rate FROM finance_freight WHERE family=?", (family,))}
    lane_rates = [r for r in rates.values() if r]
    family_freight = sum(lane_rates) / len(lane_rates) if lane_rates else None
    span = (start.isoformat(), end.isoformat())
    price_kinds = defaultdict(float)  # kind -> tons valued with it
    cache = {}

    # Per snapshot day: tons, holding, holding estimated, cash, cash estimated.
    snap = defaultdict(lambda: [0.] * 5)
    unknown = defaultdict(list)  # day -> tons without a usable age
    names = sorted(customers)
    # Limit reads to the selected customers unless the selection is very large.
    only = f" AND customer IN ({','.join('?' * len(names))})" if len(names) <= 500 else ""
    args = tuple(names) if only else ()
    for customer, sku, day, bucket, tons in db.execute(
            f"""SELECT customer, sku, day, bucket, SUM(tons) FROM finance_age WHERE family=?
               AND day BETWEEN ? AND ? {only} GROUP BY customer, sku, day, bucket""", (family, *span, *args)):
        if (customer, sku) not in pairs or not tons or tons <= 0:
            continue
        grade, width = pairs[(customer, sku)]
        days = lower_age(bucket)
        key = (customer, grade, width, day, days)
        if key not in cache:
            cache[key] = prices.lookup(customer, grade, width, day, days if days is not None else OPEN_BUCKET_DAYS)
        price, kind = cache[key]
        price_kinds[kind] += tons
        entry = snap[day]
        entry[0] += tons
        cash = tons * (price or 0.) * ANNUAL_CAP_RATE / 12
        entry[3] += cash
        entry[4] += cash if kind in ESTIMATE_KINDS else 0.
        if days is None:
            unknown[day].append(tons)
            continue
        entry[1] += tons * (HOLD_FIRST_30 if max(1, ceil(days / 30)) == 1 else HOLD_PER_30_AFTER)
    unknown_tons = 0.
    for day, lots in unknown.items():
        entry = snap[day]
        aged = entry[0] - sum(lots)
        rate = entry[1] / aged if aged > 0 else HOLD_PER_30_AFTER
        for tons in lots:
            entry[1] += tons * rate
            entry[2] += tons * rate
            unknown_tons += tons

    # Freight follows the tons delivered to each customer that month.
    covered = db.execute("SELECT min(day), max(day) FROM series WHERE family=? AND measure=?",
                         (family, DELIVERED[family])).fetchone()
    delivered = defaultdict(lambda: defaultdict(float))
    for customer, sku, day, tons in db.execute(
            f"""SELECT customer, sku, day, tons FROM series WHERE family=? AND measure=?
               AND day BETWEEN ? AND ? {only}""", (family, DELIVERED[family], *span, *args)):
        if (customer, sku) in pairs:
            delivered[day[:7]][customer] += tons
    no_lane = sorted(c for c in customers if not rates.get(c))

    by_month = defaultdict(list)
    for day, values in snap.items():
        by_month[day[:7]].append(values)
    months = []
    for month in months_between(start, end):
        year, m = map(int, month.split("-"))
        first, last = date(year, m, 1), date(year, m, monthrange(year, m)[1])
        snaps = by_month.get(month, [])
        row = dict(period=month, label=first.strftime("%b %Y"), partial=start > first or end < last,
                   snapshots=len(snaps), inventory_tons=None, holding=None, delayed_cash=None,
                   freight=None, total=None, delivered_tons=None, estimated=0., estimated_parts=[])
        if snaps:
            n = len(snaps)
            row.update(inventory_tons=fsum(s[0] for s in snaps) / n,
                       holding=fsum(s[1] for s in snaps) / n, delayed_cash=fsum(s[3] for s in snaps) / n)
            hold_est, cash_est = fsum(s[2] for s in snaps) / n, fsum(s[4] for s in snaps) / n
            row["estimated"] += hold_est + cash_est
            if hold_est:
                row["estimated_parts"].append("holding (inventory with unknown age)")
            if cash_est:
                row["estimated_parts"].append("delayed cash (estimated selling price)")
        recorded = bool(covered[0]) and covered[0] <= last.isoformat() and first.isoformat() <= covered[1]
        row["orders_recorded"] = recorded
        if recorded:
            tons = delivered.get(month, {})
            real = fsum(t * rates[c] for c, t in tons.items() if rates.get(c))
            guess = fsum(t * family_freight for c, t in tons.items() if not rates.get(c)) if family_freight else 0.
            row["freight"] = real + guess
            row["delivered_tons"] = fsum(tons.values())
            if guess:
                row["estimated"] += guess
                row["estimated_parts"].append("freight (no Best Freight lane; family average rate)")
        months.append(row)

    # Fill months without a snapshot from the nearest months with one (ESTIMATE).
    held = [i for i, r in enumerate(months) if r["snapshots"]]
    for i, row in enumerate(months):
        if row["snapshots"] or not held:
            continue
        before = [j for j in held if j < i]
        after = [j for j in held if j > i]
        sources = ([months[before[-1]]] if before else []) + ([months[after[0]]] if after else [])
        for key in ("inventory_tons", "holding", "delayed_cash"):
            row[key] = fsum(s[key] for s in sources) / len(sources)
        row["estimated"] += row["holding"] + row["delayed_cash"]
        row["estimated_parts"].append("inventory (no snapshot this month; nearest months used)")
    # Months outside the order data get the average freight of months inside it (ESTIMATE).
    inside = [r for r in months if r["freight"] is not None]
    real_freight = [r["freight"] for r in inside if not r["partial"]] or [r["freight"] for r in inside]
    for row in months:
        if row["freight"] is None and real_freight:
            row["freight"] = fsum(real_freight) / len(real_freight)
            row["estimated"] += row["freight"]
            row["estimated_parts"].append("freight (no order data this month; average month used)")
    for row in months:
        parts = [row[p] for p in PARTS if row[p] is not None]
        row["total"] = fsum(parts) if parts else None
        row["estimated_share"] = min(1., row["estimated"] / row["total"]) if row["total"] else None
        row["confidence"] = confidence(row["estimated_share"])

    quarters = []
    for label in dict.fromkeys(quarter(r["period"]) for r in months):
        part = [r for r in months if quarter(r["period"]) == label]
        row = dict(period=label, label=label, partial=any(r["partial"] for r in part) or len(part) < 3,
                   months=len(part), months_with_inventory=sum(1 for r in part if r["snapshots"]))
        for key in PARTS + ("total",):
            values = [r[key] for r in part if r[key] is not None]
            row[key] = fsum(values) if values else None
        tons = [r["inventory_tons"] for r in part if r["inventory_tons"] is not None]
        row["inventory_tons"] = fsum(tons) / len(tons) if tons else None
        row["estimated"] = fsum(r["estimated"] for r in part)
        row["estimated_parts"] = sorted({p for r in part for p in r["estimated_parts"]})
        row["estimated_share"] = min(1., row["estimated"] / row["total"]) if row["total"] else None
        row["confidence"] = confidence(row["estimated_share"])
        quarters.append(row)

    real = [months[i] for i in held]
    avg_tons = fsum(r["inventory_tons"] for r in real) / len(real) if real else None
    carrying = fsum(r["holding"] + r["delayed_cash"] for r in real) / len(real) if real else None
    rate = carrying / avg_tons if carrying is not None and avg_tons else None  # $ per ton per month
    full = [r for r in months if not r["partial"]] or months
    freight_month = fsum(r["freight"] or 0. for r in full) / len(full) if full else None
    total = fsum(r["total"] or 0. for r in months)
    estimated = fsum(r["estimated"] for r in months)
    share = min(1., estimated / total) if total else None

    valued = sum(price_kinds.values())
    notes = []
    if valued:
        for kind, text in (("product", "this product's price from another month"),
                           ("customer", "the customer's average price"),
                           ("family", f"the average {family} price across all customers")):
            if price_kinds.get(kind):
                notes.append(f"ESTIMATE: {100 * price_kinds[kind] / valued:.0f}% of inventory has no price on file "
                             f"for that month, so delayed cash uses {text}.")
    if unknown_tons:
        notes.append("ESTIMATE: some inventory has no recorded age, so it is charged the average holding "
                     "rate of the inventory that does.")
    if no_lane:
        who = no_lane[0] if len(no_lane) == 1 else f"{len(no_lane)} of the selected customers"
        notes.append(f"ESTIMATE: no Best Freight lane from a known mill for {who}, so freight uses the "
                     f"average {family} lane rate" + (f" (${family_freight:,.0f}/ton)." if family_freight else "."))
    if any("no snapshot" in p for r in months for p in r["estimated_parts"]):
        notes.append("ESTIMATE: months without an inventory snapshot use the nearest months that have one.")
    if any("no order data" in p for r in months for p in r["estimated_parts"]):
        notes.append(f"ESTIMATE: order data runs {covered[0]} to {covered[1]}; months outside it use the "
                     "average monthly freight.")
    with_lane = [rates[c] for c in customers if rates.get(c)]
    summary = dict(avg_inventory_tons=avg_tons, carrying_per_ton_month=rate, freight_per_month=freight_month,
                   freight_rate=fsum(with_lane) / len(with_lane) if with_lane else None,
                   estimated_share=share, confidence=confidence(share),
                   price_mix={(k or "none"): v / valued for k, v in price_kinds.items()} if valued else {})
    return dict(months=months, quarters=quarters, summary=summary, notes=notes)


def scenario_month(summary, tons):
    # Monthly cost to serve if the selection held `tons` on average.
    if summary["carrying_per_ton_month"] is None or tons is None:
        return None
    return tons * summary["carrying_per_ton_month"] + (summary["freight_per_month"] or 0.)
