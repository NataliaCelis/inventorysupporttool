# Rank customers, or one customer's SKUs, by how much could be saved per month by holding the
# recommended inventory instead of today's.

import math
from collections import defaultdict
from datetime import date

from .analysis import analyze, demand_confidence, demand_coverage, parse_day
from .distribution import DemandDistribution, complete_weeks, holding_periods, monday, observations
from .store import MEASURES


def customers(db, family, start, end, risk, horizon=1):
    # Every customer with inventory on record and some order history, analyzed on its own.
    names = [r[0] for r in db.execute("""SELECT customer FROM catalog WHERE family=?
        GROUP BY customer HAVING max(inventory_day) IS NOT NULL AND sum(demand_days) > 1""", (family,))]
    rows = []
    for name in names:
        try:
            r = analyze(db, family, [name], [], start, end, risk, horizon)
        except ValueError:
            continue
        s = r["cts"]["summary"]
        if r["inventory"] is None:
            continue
        rows.append(dict(customer=name, inventory=r["inventory"], recommended=r["recommended"],
                         difference=r["difference"], savings_month=s.get("savings_month"),
                         cost_month=s.get("current_month"), monthly_demand=r["monthly_demand"],
                         use=r["current_use"], observations=r["data_quality"]["observations"],
                         confidence=r["data_quality"]["confidence"], cost_confidence=s["confidence"],
                         estimated_share=s["estimated_share"], reason=r["reason"]))
    rows.sort(key=lambda x: -(x["savings_month"] if x["savings_month"] is not None else -math.inf))
    return rows


def group_key(family, row):
    # Inventory and orders share the full SKU in both families, so each SKU is ranked on its own.
    if family == "Containerboard":
        return row["sku"], f"{row['grade']} - {row['width']}\" roll"
    return row["sku"], (f"{row['grade']} - {row['caliper']} pt - {row['width']}\" roll - "
                        f"diameter {row['diameter'] or 'N/A'} - {row['package_type'] or 'N/A'}")


def skus(db, family, customer, start, end, risk, horizon=1):
    # Each SKU (Containerboard) or grade + caliper group (Paperboard) of one customer, fitted on
    # its own demand. Savings use the customer's average holding + delayed cash per ton per
    # month, which the response states.
    whole = analyze(db, family, [customer], [], start, end, risk, horizon)
    rate = whole["cts"]["summary"]["carrying_per_ton_month"]
    start, end = parse_day(start), parse_day(end)
    main = MEASURES[family][0]
    bounds = demand_coverage(db, family)
    weekly, latest = defaultdict(dict), {}
    inventory = defaultdict(dict)
    for sku, day, measure, tons in db.execute("""SELECT sku, day, measure, tons FROM series WHERE family=?
            AND customer=? AND day BETWEEN ? AND ? AND measure IN (?, 'inventory')""",
                                              (family, customer, start.isoformat(), end.isoformat(), main)):
        if measure == "inventory":
            inventory[sku][day] = tons
        else:
            week = monday(date.fromisoformat(day))
            weekly[sku][week] = weekly[sku].get(week, 0.) + tons
    last_day = max((d for days in inventory.values() for d in days), default=None)
    catalog_rows = {r["sku"]: r for r in db.execute("SELECT * FROM catalog WHERE family=? AND customer=?",
                                                    (family, customer))}
    unknown_stock = {(r['grade'], r['width'], r['caliper']) for sku, r in catalog_rows.items()
                     if family == 'Paperboard' and (not r['diameter'] or not r['package_type'])
                     and inventory.get(sku, {}).get(last_day, 0) > 0}
    groups, names, members = {}, {}, defaultdict(list)
    for sku, row in catalog_rows.items():
        key, name = group_key(family, row)
        groups[sku], names[key] = key, name
        members[key].append(sku)
    # Roll SKUs up into their groups.
    merged_weekly, merged_inventory = defaultdict(dict), defaultdict(dict)
    for sku, weeks in weekly.items():
        for week, tons in weeks.items():
            target = merged_weekly[groups[sku]]
            target[week] = target.get(week, 0.) + tons
    for sku, days in inventory.items():
        for day, tons in days.items():
            target = merged_inventory[groups[sku]]
            target[day] = target.get(day, 0.) + tons
    weekly, inventory = merged_weekly, merged_inventory
    rows = []
    unresolved_table = 'ppb_unresolved' if family == 'Paperboard' else 'ctb_unresolved'
    unresolved = [(monday(date.fromisoformat(d)), grade) for d, grade in db.execute(
        f'SELECT day,grade FROM {unresolved_table} WHERE customer=? AND day BETWEEN ? AND ? AND tons>0',
        (customer, start.isoformat(), end.isoformat()))]
    for sku in set(weekly) | {s for s, days in inventory.items() if last_day in days}:
        current = inventory.get(sku, {}).get(last_day, 0.) if last_day else None
        attrs = catalog_rows[sku]
        if last_day not in inventory.get(sku, {}) and (attrs['grade'], attrs['width'], attrs['caliper']) in unknown_stock:
            current = None
        row = dict(sku=sku, label=names[sku], members=sorted(members[sku]), inventory=current,
                   recommended=None, difference=None, savings_month=None, observations=0, confidence="Low")
        demand = weekly.get(sku)
        if demand and bounds[0]:
            coverage = tuple(map(date.fromisoformat, bounds))
            grades = {catalog_rows[s]['grade'] for s in members[sku]}
            excluded = {d for d, grade in unresolved if not grade or grade in grades}
            obs = [(d, t) for d, t in observations(family, demand, start, end, coverage) if d not in excluded]
            active = sum(1 for _, t in obs if t > 0)
            if horizon > 1:
                obs = holding_periods(obs, horizon, *complete_weeks(start, end, coverage), skip=excluded)
            try:
                target = DemandDistribution(family, obs, horizon).inventory(risk)
            except ValueError:
                target = None
            row.update(observations=active, confidence=demand_confidence(active, horizon))
            if target is not None:
                row.update(recommended=target, difference=None if current is None else target - current)
                if rate is not None and current is not None:
                    row["savings_month"] = (current - target) * rate
        rows.append(row)
    rows.sort(key=lambda x: -(x["savings_month"] if x["savings_month"] is not None else -math.inf))
    return dict(customer=customer, rate=rate, inventory_day=last_day, rows=rows,
                level="SKU",
                note=("Savings use this customer's average holding + delayed cash per ton per month "
                      "(an estimate: each product's own age mix and price can differ)."))
