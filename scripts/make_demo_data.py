"""Generate the demo dataset: invented customers with realistic, made-up numbers.

Nothing here comes from company data. Customers, SKUs, warehouses, ship-tos, mills, prices,
freight rates, orders and inventory are all generated with a fixed random seed, in exactly the
prepared-table format the calculator loads (Dataset/<family> + manifest.json).

    python scripts/make_demo_data.py          # rewrite Dataset/Containerboard and Dataset/Paperboard
    python -m calculator build                # then rebuild the database

The warehouse is simulated week by week, so the three history lines agree:
    release (customers take stock)  ->  replenishment (the mill ships in batches every few weeks,
    covering what went out plus part of the gap to a wandering target)  ->  inventory = last inventory + replenishment - release.
"""

import csv
import hashlib
import json
import math
import random
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DATASET = ROOT / "Dataset"
CONTEXT = ROOT / "calculator" / "masters" / "demo_context.json"
SOURCE = "Demo data (synthetic)"
SEED = 2005  # The Office premiered in 2005.
START, END = date(2024, 1, 1), date(2026, 11, 27)

# Containerboard terms are 90 days (OK 0-60, at risk 61-90); Paperboard ages use the program
# report's start-of-bucket labels.
FAMILIES = {
    "Containerboard": dict(
        buckets=["0-60 days", "61-90 days", "91-120 days", "121-150 days", "151-180 days", "181-365 days",
                 "366-730 days"],
        over_split=[0.38, 0.24, 0.14, 0.18, 0.06],
        grades={"KL26": 820, "KL33": 865, "KL42": 905, "MD23": 760, "MD26": 785, "WTL35": 1010, "WTL42": 1060,
                "BKR40": 940},
        widths=["38.5", "42", "48.25", "54", "56.625", "60", "66.5", "72", "84.125", "96"],
        mill=("SCRANTON MILL", "SCRANTON, PA"),
    ),
    "Paperboard": dict(
        buckets=["0", "30", "60", "90", "120", "150", "180", "240", "300", "360+"],
        over_split=[0.30, 0.22, 0.16, 0.12, 0.10, 0.06, 0.04],
        grades={"PK": 1480, "AT": 1395, "QI": 1520, "CN": 1340, "DW": 1450, "EO": 1610, "BO": 1375},
        calipers=["14", "16", "18", "20", "24"],
        widths=["20.5", "23.75", "26.75", "29.375", "32.5", "38.5", "41", "47.5"],
        diameters=["60", "72"],
        programs=["VMI", "CMI", "CONSIGNMENT", "VMI BASESTOCK"],
        mill=("NASHUA MILL", "NASHUA, NH"),
    ),
}

# One scenario per customer. Every customer has inventory history from January 2024.
#   weekly / cv      typical weekly customer orders (tons) and how much they swing
#   stock            tons on hand today;  mix = today's age mix (young, middle, old)
#   orders_since     first week with customer orders (inventory still goes back to Jan 2024)
#   trend            extra yearly demand growth;  zero_share = share of weeks with no orders
#   price_coverage   share of products with any price on file (the rest use estimates)
CUSTOMERS = {
    "Containerboard": [
        # Big account, far more stock than it needs: the headline savings story.
        dict(name="Dunder Mifflin", weekly=1400, cv=0.28, stock=18500, mix=(0.58, 0.24, 0.18),
             markup=1.00, freight=118.0, shipto="DM SCRANTN", whse="SCRWHSE", skus=16),
        # Steady, overstocked, and its stock is getting old.
        dict(name="Wernham Hogg", weekly=520, cv=0.35, stock=6900, mix=(0.55, 0.21, 0.24),
             markup=1.06, freight=171.5, shipto="WH SLOUGH", whse="NJWHSE", skus=10),
        # Understocked: the recommendation says hold MORE, and running short is likely today.
        dict(name="Michael Scott Paper Company", weekly=480, cv=0.42, stock=3100, mix=(0.88, 0.09, 0.03),
             markup=0.94, freight=96.8, shipto="MSP SCRANTN", whse="SCRWHSE", skus=9),
        # Right-sized: recommendation is close to what is on hand.
        dict(name="Schrute Farms", weekly=300, cv=0.30, stock=2850, mix=(0.79, 0.12, 0.09),
             markup=0.97, freight=88.4, shipto="SCHRUTE HONSDL", whse="SCRWHSE", skus=7),
        # Lumpy orders: many quiet weeks, then big ones.
        dict(name="Prince Family Paper", weekly=150, cv=0.75, zero_share=0.3, stock=1900, mix=(0.66, 0.16, 0.18),
             markup=0.91, freight=74.2, shipto="PRINCE NASHUA", whse="NEWHSE", skus=6),
        # New ordering program in 2026: stock since 2024 but under a year of orders -> Medium.
        dict(name="Vance Refrigeration", weekly=210, cv=0.36, orders_since=date(2026, 1, 5), stock=2300,
             mix=(0.74, 0.17, 0.09), markup=1.01, freight=62.5, shipto="VANCE SCRANTN", whse="SCRWHSE", skus=5),
        # Expensive lane: freight is most of the cost to serve.
        dict(name="Athlead", weekly=250, cv=0.38, stock=2900, mix=(0.71, 0.18, 0.11),
             markup=1.03, freight=214.0, shipto="ATHLEAD PHILLY", whse="NJWHSE", skus=5),
        # Small but badly aged: almost half the stock is past terms.
        dict(name="Serenity by Jan", weekly=70, cv=0.55, stock=1400, mix=(0.36, 0.17, 0.47),
             markup=1.12, freight=145.0, shipto="SERENITY SCRANTN", whse="SCRWHSE", skus=4),
        # Prices on file for only part of its products: cost figures lean on labelled estimates.
        dict(name="Scranton White Pages", weekly=380, cv=0.33, price_coverage=0.1, stock=4200,
             mix=(0.69, 0.19, 0.12), markup=1.04, freight=104.0, shipto="SWP SCRANTN", whse="SCRWHSE", skus=8),
        # Growing fast: demand is up sharply since 2024.
        dict(name="Utica Paper Co.", weekly=280, cv=0.32, trend=0.35, stock=4900, mix=(0.75, 0.16, 0.09),
             markup=0.98, freight=131.0, shipto="UTICA NY", whse="NEWHSE", skus=7),
    ],
    "Paperboard": [
        # Largest folding-carton account, heavily overstocked: big savings.
        dict(name="Dunder Mifflin", weekly=780, cv=0.26, stock=14200, mix=(0.55, 0.27, 0.18),
             markup=1.00, freight=64.0, shipto="DM SCRANTON PLANT", whse="LOFTON WHSE", skus=14),
        # Right-sized and healthy.
        dict(name="Wernham Hogg", weekly=320, cv=0.30, stock=3450, mix=(0.78, 0.15, 0.07),
             markup=1.07, freight=118.5, shipto="WH SLOUGH PLANT", whse="NJ WHSE", skus=8),
        # Overstocked with old stock.
        dict(name="Michael Scott Paper Company", weekly=260, cv=0.40, stock=4300, mix=(0.42, 0.22, 0.36),
             markup=0.93, freight=57.3, shipto="MSP SCRANTON", whse="LOFTON WHSE", skus=7),
        # Understocked: should hold more.
        dict(name="Schrute Farms", weekly=240, cv=0.38, stock=1500, mix=(0.90, 0.08, 0.02),
             markup=0.96, freight=82.0, shipto="SCHRUTE HONESDALE", whse="LOFTON WHSE", skus=6),
        # New program in 2026 -> Medium confidence.
        dict(name="Scranton White Pages", weekly=190, cv=0.34, orders_since=date(2026, 1, 5), stock=2100,
             mix=(0.72, 0.18, 0.10), markup=1.02, freight=49.5, shipto="SWP SCRANTON", whse="LOFTON WHSE", skus=5),
        # Lumpy, seasonal print work, stocked for the peaks: overstocked and ageing.
        dict(name="Utica Paper Co.", weekly=150, cv=0.70, zero_share=0.25, stock=3600, mix=(0.52, 0.20, 0.28),
             markup=1.01, freight=96.0, shipto="UTICA NY PLANT", whse="NE WHSE", skus=6),
        # Long, expensive lane; prices on file for only some products (estimates show).
        dict(name="Prince Family Paper", weekly=130, cv=0.33, stock=1450, mix=(0.70, 0.18, 0.12), price_coverage=0.1,
             markup=0.92, freight=176.0, shipto="PRINCE NASHUA", whse="NE WHSE", skus=5),
        # Growing quickly.
        dict(name="Vance Refrigeration", weekly=110, cv=0.31, trend=0.4, stock=2150, mix=(0.80, 0.14, 0.06),
             markup=1.05, freight=71.0, shipto="VANCE SCRANTON", whse="LOFTON WHSE", skus=4),
    ],
}


def mondays(first, last):
    d = first - timedelta(days=first.weekday())
    while d <= last:
        yield d
        d += timedelta(days=7)


def season(day):
    # A spring peak and a softer late summer, plus slow growth across the period.
    t = (day - START).days / 365.25
    return (1 + 0.14 * math.sin(2 * math.pi * (day.timetuple().tm_yday - 60) / 365.25)) * (1 + 0.04 * t)


def sku_key(attrs):
    order = ["grade", "width", "caliper", "diameter", "package_type"]
    return " | ".join(f"{k}={attrs[k]}" for k in order if attrs.get(k))


def make_skus(rng, family, spec, count):
    out, seen = [], set()
    grades = rng.sample(list(spec["grades"]), k=min(len(spec["grades"]), max(3, count // 2)))
    while len(out) < count:
        attrs = dict(grade=rng.choice(grades), width=rng.choice(spec["widths"]))
        if family == "Paperboard":
            attrs.update(caliper=rng.choice(spec["calipers"]), diameter=rng.choice(spec["diameters"]),
                         package_type="ROLLS")
        key = sku_key(attrs)
        if key not in seen:
            seen.add(key)
            out.append(attrs)
    return out


def mix_parts(mix, spec):
    # Young / middle / old shares spread over the family's age buckets.
    if len(spec["buckets"]) == 7:             # Containerboard: OK, at risk, then over terms
        return [mix[0], mix[1]] + [mix[2] * s for s in spec["over_split"]]
    return [mix[0] * 0.55, mix[0] * 0.45, mix[1]] + [mix[2] * s for s in spec["over_split"]]   # Paperboard


def generate(family, rng):
    spec = FAMILIES[family]
    rows = {k: [] for k in ("products", "orders", "inventory", "ages", "lanes", "sources", "prices", "freight",
                            "mills", "programs", "routes")}
    price_weights = []
    weeks = list(mondays(START, END))
    n = len(weeks)
    for c in CUSTOMERS[family]:
        name = c["name"]
        skus = make_skus(rng, family, spec, c["skus"])
        weights = [rng.paretovariate(1.6) for _ in skus]
        weights = [w / sum(weights) for w in weights]
        keys = [sku_key(a) for a in skus]
        for a, key in zip(skus, keys):
            rows["products"].append([family, name, key, a["grade"], a["width"], a.get("caliper", ""),
                                     a.get("diameter", ""), a.get("package_type", ""), ""])
            if family == "Paperboard":
                rows["programs"].append([family, name, key, rng.choice(spec["programs"]), SOURCE])

        orders_from = c.get("orders_since", START)
        target_end = c["stock"]
        # Each SKU runs its own little warehouse so its lines agree too.
        inventory = [target_end * w * 0.75 for w in weights]
        owed = [0.] * len(skus)          # released since the SKU's last mill shipment
        drift = 0.                       # slow wander in how much stock the warehouse keeps
        monthly, last = {}, None
        healthy = (0.80, 0.14, 0.06)
        for i, week in enumerate(weeks):
            progress = i / max(1, n - 1)
            closing = i >= n - 10        # last ten weeks: steer to today's stock
            drift = (0.25 if closing else 0.92) * drift + (0 if closing else rng.gauss(0, 0.05))
            demand = 0.
            if week >= orders_from:
                years = (week - START).days / 365.25
                demand = (c["weekly"] * season(week) * (1 + c.get("trend", 0.) * years)
                          * rng.lognormvariate(-0.5 * c["cv"] ** 2, c["cv"]))
                if rng.random() < 0.04:
                    demand *= rng.uniform(1.4, 1.9)          # the occasional big week
                if rng.random() < c.get("zero_share", 0.):
                    demand = 0.                              # a quiet week
            # The warehouse aims at a slowly moving target that ends at today's stock.
            target = (target_end * (0.75 + 0.25 * progress)
                      * (1 + (0.02 if closing else 0.12) * math.sin(i / 4.3) + drift))
            snap = week + timedelta(days=3)
            mix = [h + (m - h) * progress ** 1.5 for h, m in zip(healthy, c["mix"])]
            parts = mix_parts(mix, spec)
            for s, (a, key, share) in enumerate(zip(skus, keys, weights)):
                release = demand * share * rng.uniform(0.75, 1.25)
                gap = target * share - inventory[s]
                if week < orders_from:
                    restock = max(0., 0.3 * gap)             # holding stock before orders start
                else:
                    # The mill ships in batches every few weeks (sooner when stock runs low),
                    # covering what went out since the last truck, give or take.
                    owed[s] += release
                    low = inventory[s] - release < 0.45 * target * share
                    restock = 0.
                    if closing or low or rng.random() < 0.38:
                        restock = max(0., owed[s] * rng.uniform(0.65, 1.45)
                                      + (0.6 if closing else 0.12) * gap)
                        owed[s] = 0.
                    if not closing and rng.random() < 0.03:
                        restock += c["weekly"] * share * rng.uniform(2, 5)   # a build-ahead load
                inventory[s] = max(0., inventory[s] + restock - release)
                if i == n - 1:
                    inventory[s] = target_end * share
                for measure, tons in (("release", release), ("replenishment", restock)):
                    day = week + timedelta(days=rng.randrange(5))
                    if tons >= 0.5 and day <= END:
                        rows["orders"].append([family, name, key, day.isoformat(), measure, round(tons, 3)])
                        rows["sources"].append([family, name, key, day.isoformat(), measure, SOURCE])
                        if measure == "release":
                            mk = (key, a["grade"], a["width"], day.strftime("%Y-%m"))
                            monthly[mk] = monthly.get(mk, 0.) + tons
                if snap > END:
                    continue
                cells = [round(inventory[s] * p, 4) for p in parts]
                if sum(cells) <= 0:
                    continue
                for bucket, tons in zip(spec["buckets"], cells):
                    if tons > 0:
                        rows["ages"].append([family, name, key, snap.isoformat(), bucket, tons])
                        rows["lanes"].append([family, name, key, snap.isoformat(), bucket, tons, c["whse"],
                                              c["shipto"]])
                rows["inventory"].append([family, name, key, snap.isoformat(), "inventory", round(sum(cells), 4)])
                rows["sources"].append([family, name, key, snap.isoformat(), "inventory", SOURCE])
                last = snap.isoformat()

        # Selling prices: monthly, per product, with a gentle upward drift.
        # Partial coverage leaves the biggest products unpriced, so the estimates really show.
        coverage = c.get("price_coverage", 1.)
        by_size = [k for _, k in sorted(zip(weights, keys))]
        priced = set(by_size[:max(1, round(coverage * len(keys)))]) if coverage < 1 else set(keys)
        by_grade = {}
        for (key, grade, width, month), tons in monthly.items():
            if key not in priced:
                continue
            months_in = (int(month[:4]) - START.year) * 12 + int(month[5:]) - 1
            price = spec["grades"][grade] * c["markup"] * (1 + 0.0025 * months_in) * rng.uniform(0.97, 1.03)
            price_weights.append((tons, price))
            if family == "Containerboard":
                rows["prices"].append([name, "", grade, width, month, round(price * tons, 4), round(tons, 4)])
            else:
                g = by_grade.setdefault((grade, month), [0., 0.])
                g[0] += price * tons
                g[1] += tons
        for (grade, month), (sales, tons) in sorted(by_grade.items()):
            rows["prices"].append([name, grade, month, round(sales, 4), round(tons, 4)])

        rows["freight"].append([family, name, c["freight"], 1.0, "Demo data (synthetic Best Freight lane)"])
        mill, city = spec["mill"]
        for key, share in zip(keys, weights):
            if family == "Containerboard":
                rows["mills"].append([name, key, last, spec["buckets"][0], round(target_end * share * 0.5, 4),
                                      c["whse"], c["shipto"], mill, city])
            else:
                rows["routes"].append([name, key, last, round(c["weekly"] * share * 4, 4), city, c["whse"],
                                       c["shipto"]])

    # One row per customer/SKU/day/measure, as the prepared tables require.
    merged = {}
    for r in rows["orders"]:
        merged[tuple(r[:5])] = round(merged.get(tuple(r[:5]), 0.) + r[5], 3)
    rows["orders"] = [[*k, v] for k, v in sorted(merged.items())]
    seen, sources = set(), []
    for r in rows["sources"]:
        if tuple(r[:5]) not in seen:
            seen.add(tuple(r[:5]))
            sources.append(r)
    released = sum(r[5] for r in rows["orders"] if r[4] == "release")
    restocked = sum(r[5] for r in rows["orders"] if r[4] == "replenishment")
    kinds = ("DIRECT SHIPMENT", "WAREHOUSE REPLENISHMENT") if family == "Containerboard" else ("Y47", "Y46")
    files = {
        "sku_master.csv": rows["products"],
        "sources.csv": sources,
        "order_load_summary.csv": [
            [family, kinds[0], "loaded", sum(1 for r in rows["orders"] if r[4] == "release"), round(released, 3)],
            [family, kinds[1], "loaded", sum(1 for r in rows["orders"] if r[4] == "replenishment"),
             round(restocked, 3)]],
        "program_membership.csv": rows["programs"],
        "order_activity.csv": rows["orders"],
        "inventory_history.csv": rows["inventory"],
        "inventory_age_detail.csv": rows["ages"],
        "inventory_locations.csv": rows["lanes"],
        "mill_inventory_reference.csv": rows["mills"],
        "replenishment_routes.csv": rows["routes"],
        "selling_prices.csv": rows["prices"],
        "unresolved_activity.csv": [],
        "freight_rates.csv": rows["freight"],
    }
    weight = sum(t for t, _ in price_weights)
    return files, sum(t * p for t, p in price_weights) / weight


def write_family(family, files):
    folder = DATASET / family
    old = json.loads((folder / "manifest.json").read_text())
    tables = []
    for entry in old["tables"]:
        path = folder / entry["file"]
        with path.open("w", newline="", encoding="utf-8") as f:
            w = csv.writer(f, lineterminator="\n")
            w.writerow(entry["columns"])
            w.writerows(files[entry["file"]])
        tables.append(dict(entry, rows=len(files[entry["file"]]),
                           sha256=hashlib.sha256(path.read_bytes()).hexdigest()))
    manifest = dict(old, prepared_at=datetime.now(timezone.utc).isoformat(),
                    inputs={"generator": "scripts/make_demo_data.py", "seed": SEED}, tables=tables, masters={},
                    limitations=["All customers, products and numbers are invented demo data."])
    (folder / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n")


def main():
    rng = random.Random(SEED)
    prices = {}
    for family in FAMILIES:
        files, prices[family] = generate(family, rng)
        write_family(family, files)
        orders, ages = files["order_activity.csv"], files["inventory_age_detail.csv"]
        print(f"\n{family}: {len(CUSTOMERS[family])} customers, {len(orders):,} order rows, "
              f"{len(files['inventory_history.csv']):,} inventory rows")
        print(f"   {'customer':30} {'on hand':>9} {'released':>10} {'restocked':>10}")
        for c in CUSTOMERS[family]:
            mine = [r for r in ages if r[1] == c["name"]]
            day = max(r[3] for r in mine)
            total = sum(r[5] for r in mine if r[3] == day)
            rel = sum(r[5] for r in orders if r[1] == c["name"] and r[4] == "release")
            rep = sum(r[5] for r in orders if r[1] == c["name"] and r[4] == "replenishment")
            print(f"   {c['name']:30} {total:9,.0f} {rel:10,.0f} {rep:10,.0f}")
    first_week = START - timedelta(days=START.weekday())
    CONTEXT.write_text(json.dumps({"demand_coverage": [first_week.isoformat(), END.isoformat()],
                                   "delivery_coverage": [first_week.isoformat(), END.isoformat()],
                                   "family_price": prices["Containerboard"], "family_prices": prices}, indent=2) + "\n")


if __name__ == "__main__":
    main()
