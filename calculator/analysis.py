# Selection metadata, date-filtered activity, inventory valuation and weekly demand.

import math
from collections import defaultdict
from datetime import date

from . import periods
from .stockout import estimate as stockout_estimate
from .distribution import DemandDistribution, complete_weeks, holding_periods, monday, observations, weeks_of_data
from .store import DIMENSIONS, FAMILIES, MEASURES
from .sku import form


def family_value(value):
    if value not in FAMILIES:
        raise ValueError("Choose Containerboard or Paperboard.")
    return value


def summarize(row):
    result = {key: row[key] for key in ("customer", "sku", *DIMENSIONS, "grade_type", "first_day", "last_day")
              if row[key]}
    result["form"] = form(row["family"], row)
    return result


def demand_weeks(db, family):
    # Weeks with customer orders per customer, across all data.
    main = MEASURES[family][0]
    table = 'ppb_unresolved' if family == 'Paperboard' else 'ctb_unresolved'
    return dict(db.execute(f"""SELECT customer, count(DISTINCT strftime('%Y-%W', day)) FROM
        (SELECT customer,day FROM series WHERE family=? AND measure=? AND tons>0
         UNION SELECT customer,day FROM {table} WHERE tons>0) GROUP BY customer""", (family, main)))


def customer_weeks(db, family):
    # Weeks of order data per customer over all its data, for the low-data flag.
    coverage = demand_coverage(db, family)
    if not coverage[0]:
        return {}
    coverage = tuple(map(date.fromisoformat, coverage))
    weekly = defaultdict(lambda: defaultdict(float))
    for customer, day, tons in db.execute(
            "SELECT customer, day, SUM(tons) FROM series WHERE family=? AND measure=? GROUP BY customer, day",
            (family, MEASURES[family][0])):
        weekly[customer][monday(date.fromisoformat(day))] += tons
    table = 'ppb_unresolved' if family == 'Paperboard' else 'ctb_unresolved'
    for customer, day, tons in db.execute(f'SELECT customer,day,tons FROM {table} WHERE tons>0'):
        weekly[customer][monday(date.fromisoformat(day))] += tons
    result = {}
    for customer, start, end in db.execute(
            "SELECT customer, min(first_day), max(last_day) FROM catalog WHERE family=? GROUP BY customer", (family,)):
        # The same weeks the page analyzes by default: complete ones, up to today.
        first, last = complete_weeks(date.fromisoformat(start), min(date.fromisoformat(end), date.today()), coverage)
        ordered = [w for w, tons in weekly[customer].items() if tons > 0 and first <= w <= last]
        result[customer] = weeks_of_data(ordered)
    return result


def current_inventory(db, family, start=None, end=None):
    # {customer: (day, {sku: tons})} from each customer's latest snapshot in the dates (by
    # default, the latest up to today). A SKU absent from that snapshot held no stock.
    first = start.isoformat() if start else "0000-01-01"
    last = min(end, date.today()).isoformat() if end else date.today().isoformat()
    latest = {}
    for customer, sku, day, tons in db.execute(
            """SELECT s.customer, s.sku, s.day, s.tons FROM series s JOIN
               (SELECT customer, max(day) AS day FROM series
                WHERE family=? AND measure='inventory' AND day BETWEEN ? AND ? GROUP BY customer) l
               ON l.customer=s.customer AND l.day=s.day WHERE s.family=? AND s.measure='inventory'""",
            (family, first, last, family)):
        latest.setdefault(customer, (day, {}))[1][sku] = tons
    return latest


def catalog(db, family, customers, start=None, end=None):
    # Customers (with low-data flags) and the SKUs of the chosen customers. With no customer
    # chosen, every SKU in the family is offered. A SKU sold to several customers is one row.
    # Inventory is each customer's latest snapshot within the dates, when dates are given.
    family_value(family)
    start, end = (parse_day(start) if start else None), (parse_day(end) if end else None)
    weeks = demand_weeks(db, family)
    # Customers with no order history at all are left out of the list (and of "All customers").
    names = [r[0] for r in db.execute("SELECT DISTINCT customer FROM catalog WHERE family=? ORDER BY customer", (family,))
             if weeks.get(r[0])]
    if any(name not in names for name in customers):
        raise ValueError("Choose customers from the selected family.")
    inventory = {r[0] for r in db.execute(
        "SELECT DISTINCT customer FROM catalog WHERE family=? AND inventory_day IS NOT NULL", (family,))}
    available = customer_weeks(db, family)
    flags = {name: dict(weeks=available.get(name, 0), inventory=name in inventory) for name in names}
    selected = set(customers)
    stock = current_inventory(db, family, start, end)
    catalog_rows = list(db.execute('SELECT * FROM catalog WHERE family=? ORDER BY customer,sku', (family,)))
    unknown_stock = {(r['customer'], r['grade'], r['width'], r['caliper']) for r in catalog_rows
                     if family == 'Paperboard' and (not r['diameter'] or not r['package_type'])
                     and r['customer'] in stock and stock[r['customer']][1].get(r['sku'], 0) > 0}
    merged = {}
    unassigned = set()
    for row in catalog_rows:
        if (selected and row["customer"] not in selected) or not weeks.get(row["customer"]):
            continue
        entry = merged.get(row["sku"])
        if entry is None:
            entry = merged[row["sku"]] = summarize(row)
            entry.pop("customer", None)
            entry["customers"] = 0
            entry["inventory"] = entry["inventory_day"] = None
        entry["customers"] += 1
        if row["customer"] in stock:
            day, positions = stock[row["customer"]]
            if row['sku'] not in positions and (row['customer'], row['grade'], row['width'], row['caliper']) in unknown_stock:
                unassigned.add(row['sku'])
            entry["inventory"] = (entry["inventory"] or 0.) + positions.get(row["sku"], 0.)
            entry["inventory_day"] = max(entry["inventory_day"] or day, day)
        entry["first_day"] = min(entry.get("first_day") or row["first_day"], row["first_day"])
        entry["last_day"] = max(entry.get("last_day") or row["last_day"], row["last_day"])
    products = list(merged.values())
    for entry in products:
        if entry['sku'] in unassigned:
            entry['inventory'] = None
    if family == "Paperboard":
        # The inventory data records each position's program type, but not a program name.
        memberships = defaultdict(set)
        for customer, sku, kind in db.execute(
                "SELECT customer,sku,program_type FROM program_membership WHERE family=?", (family,)):
            if not selected or customer in selected:
                memberships[sku].add(kind)
        for product in products:
            product["program_type"] = sorted(memberships[product["sku"]]) or ["Unmapped"]
    hidden = [r[0] for r in db.execute("SELECT DISTINCT customer FROM catalog WHERE family=?", (family,))
              if not weeks.get(r[0])]
    return {"customers": names, "flags": flags, "hidden_customers": len(hidden),
            "extra_weeks": EXTRA_WEEKS, "products": products}


def default_pair(db, family):
    # The SKU with the most demand weeks that also has inventory on record; ties go to the
    # SKU with the most tons ordered.
    family_value(family)
    row = db.execute("""SELECT * FROM catalog c WHERE family=? AND demand_days>=3
                        ORDER BY inventory_day IS NULL, demand_days DESC,
                                 (SELECT sum(tons) FROM series s WHERE s.family=c.family AND s.customer=c.customer
                                  AND s.sku=c.sku AND s.measure<>'inventory') DESC, customer, sku LIMIT 1""",
                     (family,)).fetchone()
    return summarize(row) if row else None


def parse_day(value):
    try:
        return date.fromisoformat(value)
    except (TypeError, ValueError):
        raise ValueError("Enter a valid start and end date.") from None


MAX_HOLDING_WEEKS = 52
# The team's threshold: a replenishment frequency of n weeks needs at least n + EXTRA_WEEKS weeks of order
# data. Demand is aggregated over rolling periods (weeks 1 to n, 2 to n+1, and so on), so each
# week after the first n adds one more period.
EXTRA_WEEKS = 10


def data_quality(weekly, horizon, skip=()):
    # Judge how much history backs the demand distribution, in plain language.
    ordered = [week for week, tons in weekly if tons > 0]
    weeks = weeks_of_data(ordered, skip)
    needed = EXTRA_WEEKS + horizon
    enough = weeks >= needed
    message = "" if enough else (
        f"Not enough data: only {weeks} week{'' if weeks == 1 else 's'} of order data "
        f"(at least {needed} are needed for a {horizon}-week replenishment frequency). The recommended inventory "
        "and savings are rough estimates. Widen the date range"
        + (" or shorten the replenishment frequency" if horizon > 1 else "") + " to add data.")
    return dict(level="ok" if enough else "low", enough=enough, weeks=weeks, minimum=needed,
                observations=max(0, weeks - horizon + 1), active_weeks=len(ordered), message=message)


def holding_weeks(value):
    if value is None or value == "":
        return 1
    try:
        weeks = float(value)
    except (TypeError, ValueError):
        weeks = math.nan
    if not math.isfinite(weeks) or weeks != int(weeks) or not 1 <= weeks <= MAX_HOLDING_WEEKS:
        raise ValueError(f"Replenishment Frequency must be a whole number of weeks from 1 to {MAX_HOLDING_WEEKS}.")
    return int(weeks)


def positive_tons(value, name):
    # Optional chart setting in tons; blank means the model's default.
    if value is None or value == "":
        return None
    try:
        tons = float(value)
    except (TypeError, ValueError):
        tons = math.nan
    if not math.isfinite(tons) or tons <= 0:
        raise ValueError(f"{name} must be a positive number of tons.")
    return tons


# Recommendation confidence from the number of rolling periods behind the demand curve.
# Weeks of order history beyond the replenishment frequency that make a recommendation "High" confidence:
# a full year, so the demand curve has seen every season. Overlapping (rolling) replenishment periods
# reuse the same weeks, so confidence is judged on weeks of history, not on the period count.
HIGH_CONFIDENCE_WEEKS = 52


def demand_confidence(weeks, horizon=1):
    if weeks >= HIGH_CONFIDENCE_WEEKS + horizon:
        return "High"
    return "Medium" if weeks >= EXTRA_WEEKS + horizon else "Low"


WEEKS_PER_MONTH = 52 / 12


def money(value, name):
    if value is None or value == "":
        return None
    try:
        amount = float(value)
    except (TypeError, ValueError):
        amount = math.nan
    if not math.isfinite(amount) or amount < 0:
        raise ValueError(f"{name} must be a dollar amount of zero or more.")
    return amount


def sku_breakdown(pairs, positions, pair_demand, demand_weeks_used):
    # Per selected SKU: tons on hand at the latest snapshot, release tons in the weeks the demand
    # distribution uses (the basis for splitting the recommendation) and all release tons in the
    # dates (the basis for splitting freight, which follows delivered tons).
    rows = []
    for pair, attrs in pairs.items():
        weeks = pair_demand.get(pair, {})
        row = dict(customer=pair[0], sku=pair[1], current=positions.get(pair, 0.),
                   demand_tons=math.fsum(t for w, t in weeks.items() if w in demand_weeks_used),
                   delivered_tons=math.fsum(weeks.values()))
        if row["current"] or row["demand_tons"] or row["delivered_tons"]:
            row.update({k: attrs[k] for k in DIMENSIONS})
            rows.append(row)
    return rows


def selection(db, family, customers, skus):
    # The customer/SKU pairs to aggregate. No customers means every customer in the family;
    # no SKUs means every SKU of the chosen customers. SKU keys apply across customers.
    if isinstance(customers, str):
        customers = [customers] if customers else []
    if isinstance(skus, str):
        skus = [skus]
    customers, skus = set(customers or ()), set(skus or ())
    if not all(isinstance(c, str) for c in customers) or not all(isinstance(s, str) for s in skus):
        raise ValueError("Choose customers and SKUs from the lists.")
    # Customers without a single week of orders are not offered and not part of "All customers".
    active = set(demand_weeks(db, family))
    rows = [r for r in db.execute("SELECT * FROM catalog WHERE family=?", (family,))
            if r["customer"] in active
            and (not customers or r["customer"] in customers) and (not skus or r["sku"] in skus)]
    known = active
    if customers - known:
        raise ValueError("Choose customers from the selected family.")
    if not rows:
        raise ValueError("No SKU matches this selection.")
    return {(r["customer"], r["sku"]): r for r in rows}


# A week counts toward demand history only once the source is fully populated: the first week
# whose family-wide total reaches this share of a typical week. Earlier weeks are stragglers
# (the Containerboard shipment export holds a few 2024 lines before it really starts in
# November 2024) and would otherwise be read as weeks of zero demand.
FULL_WEEK_SHARE = 0.25


def demand_coverage(db, family):
    main = MEASURES[family][0]
    totals = defaultdict(float)
    for day, tons in db.execute("SELECT day, SUM(tons) FROM series WHERE family=? AND measure=? GROUP BY day",
                                (family, main)):
        totals[monday(date.fromisoformat(day))] += tons
    table = 'ppb_unresolved' if family == 'Paperboard' else 'ctb_unresolved'
    unknown_days = []
    for day, tons in db.execute(f'SELECT day,SUM(tons) FROM {table} GROUP BY day'):
        totals[monday(date.fromisoformat(day))] += tons
        unknown_days.append(day)
    if not totals:
        return None, None
    ordered = sorted(totals.values())
    typical = ordered[len(ordered) // 2]
    first = min(w for w, t in totals.items() if t >= FULL_WEEK_SHARE * typical)
    last = db.execute("SELECT max(day) FROM series WHERE family=? AND measure=?", (family, main)).fetchone()[0]
    return first.isoformat(), max([last or '', *unknown_days])


def customer_filter(customers):
    # SQL limiting rows to the selected customers, or nothing for very large selections
    # (rows are filtered in Python either way; this only avoids reading other customers).
    names = sorted(customers)
    if not names or len(names) > 500:
        return "", ()
    return f" AND customer IN ({','.join('?' * len(names))})", tuple(names)


def crossing(low, high, falling, steps=60):
    # Smallest x in [low, high] where falling(x) <= 0, for a non-increasing function (bisection).
    if falling(low) <= 0:
        return low
    if falling(high) > 0:
        return None
    for _ in range(steps):
        mid = (low + high) / 2
        if falling(mid) <= 0:
            high = mid
        else:
            low = mid
    return high


def analyze(db, family, customers, skus, start, end, risk, horizon=1, bandwidth=None, bin_size=None,
            max_loss=None):
    # Aggregate the activity and inventory of the selected customers and SKUs.
    # `max_loss` is the largest acceptable stockout loss per month, in dollars.
    family_value(family)
    start, end = parse_day(start), parse_day(end)
    if end < start:
        raise ValueError("End date must be on or after start date.")
    try:
        risk = float(risk)
    except (TypeError, ValueError):
        raise ValueError("Enter Stockout Risk as a percentage.") from None
    if not math.isfinite(risk) or not 0 < risk < 100:
        raise ValueError("Stockout Risk must be greater than 0 and less than 100%.")
    horizon = holding_weeks(horizon)
    bandwidth = positive_tons(bandwidth, "KDE bandwidth")
    bin_size = positive_tons(bin_size, "Histogram bin size")
    max_loss = money(max_loss, "Maximum stockout loss")
    pairs = selection(db, family, customers, skus)
    chosen = sorted({c for c, _ in pairs})
    span = (start.isoformat(), end.isoformat())
    main = MEASURES[family][0]
    weekly = defaultdict(dict)
    demand = {}
    snapshots = defaultdict(dict)
    release_pairs = set()
    # Release tons of each selected SKU by week, for the SKU breakdown.
    pair_demand = defaultdict(lambda: defaultdict(float))
    # Filter in Python: a selection can have more pairs than SQLite allows as parameters.
    only, names = customer_filter({c for c, _ in pairs}) if customers else ("", ())
    for customer, sku, day, measure, tons in db.execute(
            f"""SELECT customer, sku, day, measure, tons FROM series WHERE family=? AND day BETWEEN ? AND ?
               {only} ORDER BY day""", (family, *span, *names)):
        if (customer, sku) not in pairs:
            continue
        week = monday(date.fromisoformat(day))
        if measure == "inventory":
            snapshots[day][(customer, sku)] = tons
        else:
            weekly[week][measure] = weekly[week].get(measure, 0.0) + tons
            if measure == main:
                demand[week] = weekly[week][measure]
                pair_demand[(customer, sku)][week] += tons
                if tons > 0:
                    release_pairs.add((customer, sku))
    # Snapshots are taken on shared dates. A selected SKU absent from a snapshot held no stock.
    # A stock is measured at a point in time, so each week keeps its last dated snapshot.
    for day in sorted(snapshots):
        weekly[monday(date.fromisoformat(day))].update(
            inventory=math.fsum(snapshots[day].values()), inventory_day=day)
    inv_day = max(snapshots) if snapshots else None
    positions = snapshots[inv_day] if inv_day else {}
    current = math.fsum(positions.values()) if inv_day else None

    spans = defaultdict(lambda: [None, None])
    for customer, sku, measure, source, day in db.execute(
            f"""SELECT customer, sku, measure, source, day FROM provenance WHERE family=?
               AND day BETWEEN ? AND ? {only}""", (family, *span, *names)):
        if (customer, sku) in pairs:
            bounds_ = spans[(measure, source)]
            bounds_[0] = day if bounds_[0] is None or day < bounds_[0] else bounds_[0]
            bounds_[1] = day if bounds_[1] is None or day > bounds_[1] else bounds_[1]
    sources = [dict(measure=m, source=s, first_day=lo, last_day=hi) for (m, s), (lo, hi) in sorted(spans.items())]
    # Bounds refer to the activity extract, never the longer historical inventory series.
    bounds = demand_coverage(db, family)
    excluded = set()
    if family in ("Paperboard", "Containerboard"):
        # A release whose SKU could not be identified still belongs to its customer. When every SKU
        # of that customer is selected, its tons are counted. When only some are, it might belong to
        # a selected SKU, so the week is left out rather than understated.
        by_customer = defaultdict(list)
        for (customer, _), p in pairs.items():
            by_customer[customer].append(p)
        owned = defaultdict(int)
        for (customer,) in db.execute("SELECT customer FROM catalog WHERE family=?", (family,)):
            owned[customer] += 1
        whole = {c for c, ps in by_customer.items() if len(ps) == owned[c]}
        unresolved = defaultdict(float)
        unresolved_table = 'ppb_unresolved' if family == 'Paperboard' else 'ctb_unresolved'
        for customer, unknown_day, grade, tons in db.execute(
                f"""SELECT customer, day, grade, SUM(tons) FROM {unresolved_table}
                   WHERE day BETWEEN ? AND ? AND tons>0 {only} GROUP BY customer, day, grade""",
                (*span, *names)):
            week = monday(date.fromisoformat(unknown_day))
            if customer in whole:
                unresolved[week] += tons
            elif any(not grade or grade == p["grade"] for p in by_customer.get(customer, ())):
                excluded.add(week)
        for week, tons in unresolved.items():
            if week not in excluded:
                weekly[week][main] = weekly[week].get(main, 0.0) + tons
                demand[week] = weekly[week][main]
        for week in excluded:
            demand.pop(week, None)
            if week in weekly:
                weekly[week].pop(main, None)
                if not weekly[week]:
                    del weekly[week]
    obs = []
    weekly_obs = []
    span_weeks = 0
    eligible_weeks = 0
    if bounds[0]:
        coverage = tuple(map(date.fromisoformat, bounds))
        first, last = complete_weeks(start, end, coverage)
        span_weeks = max(0, (last - first).days // 7 + 1)
        eligible_weeks = span_weeks - sum(first <= w <= last for w in excluded)
        if demand:
            obs = weekly_obs = [(d, t) for d, t in observations(family, demand, start, end, coverage)
                                if d not in excluded]
            for day, qty in obs:
                weekly[day][main] = qty
            if horizon > 1:
                # The distribution describes demand over a replenishment period, not a single week.
                obs = holding_periods(obs, horizon, first, last, skip=excluded)
    # Average demand per month over every complete week in range (weeks without orders count as 0).
    weekly_demand = math.fsum(t for _, t in weekly_obs) / eligible_weeks if eligible_weeks else None
    monthly_demand = weekly_demand * WEEKS_PER_MONTH if weekly_demand is not None else None
    use = (lambda tons: 100 * monthly_demand / tons if monthly_demand is not None and tons else None)
    result = dict(customers=chosen, customer=chosen[0] if len(chosen) == 1 else None,
                  all_customers=not customers, customer_count=len(chosen),
                  skus=sorted({s for _, s in pairs}), sku_count=len(pairs), family=family,
                  start=start, end=end, risk=risk, horizon=horizon, max_loss=max_loss,
                  history=[dict(week=d.isoformat(), **v) for d, v in sorted(weekly.items())],
                  observations=[[d.isoformat(), n] for d, n in obs], inventory=current, inventory_day=inv_day,
                  inventory_skus=sum(1 for t in positions.values() if t > 0),
                  monthly_demand=monthly_demand, current_use=use(current),
                  recommended=None, difference=None, current_risk=None, current_stockout=None,
                  recommended_stockout=None, scenarios=[], chart=None, sources=sources,
                  excluded_weeks=len(excluded), reason="")
    result["sku_breakdown"] = sku_breakdown(pairs, positions, pair_demand, {d for d, _ in weekly_obs})
    quality = data_quality(weekly_obs, horizon, excluded)
    quality['observations'] = len(obs)
    quality['independent_observations'] = len(obs) // horizon
    quality["confidence"] = demand_confidence(quality["weeks"], horizon)
    # The cut-offs for this replenishment frequency, so the page can state them (6 weeks: High 58+, Medium 16-57).
    quality["high_weeks"] = HIGH_CONFIDENCE_WEEKS + horizon
    quality["medium_weeks"] = EXTRA_WEEKS + horizon
    warnings = []
    unmatched = math.fsum(t for pair, t in positions.items() if pair not in release_pairs)
    if unmatched > 0:
        warnings.append(f'{unmatched:,.1f} current inventory tons have no matched releases in the selected dates; '
                        'this may be inactive stock or unmatched SKUs.')
    if family == 'Paperboard' and any(t > 0 and (not pairs[pair]['diameter'] or not pairs[pair]['package_type'])
                                     for pair, t in positions.items()):
        warnings.append('Inventory has unknown diameter or package type; it does not inherit order history from known variants.')
    if any('inferred' in s['source'] for s in sources):
        warnings.append('Some order widths or grade aliases are inferred from inventory; see the SKU matching review.')
    if any('membership carried' in s['source'] for s in sources):
        warnings.append('Some blank program types use membership from the dated Program Summary.')
    if inv_day and (min(end, date.today()) - date.fromisoformat(inv_day)).days > 90:
        warnings.append(f'The latest inventory snapshot is {inv_day}; it is over 90 days old.')
    if excluded:
        warnings.append(f'{len(excluded)} weeks are excluded because release SKUs cannot be assigned safely.')
    quality.update(warnings=warnings, inventory_without_matched_release_tons=unmatched,
                   recommendation_basis='Stockout-risk percentile; not a minimum-cost inventory policy')
    result["data_quality"] = quality
    if not customers:
        # Customers with no order history are excluded from "All customers"; say how much stock that is.
        active = set(demand_weeks(db, family))
        left_out, tons = set(), 0.
        if inv_day:
            for customer, t in db.execute("""SELECT customer, SUM(tons) FROM series WHERE family=?
                    AND measure='inventory' AND day=? GROUP BY customer""", (family, inv_day)):
                if customer not in active:
                    left_out.add(customer)
                    tons += t or 0.
        everyone = {r[0] for r in db.execute("SELECT DISTINCT customer FROM catalog WHERE family=?", (family,))}
        result["excluded_customers"] = dict(count=len(everyone - active), with_inventory=len(left_out),
                                            inventory_tons=tons, inventory_day=inv_day)
    result["cts"] = periods.evaluate(db, family, {k: (r["grade"], r["width"]) for k, r in pairs.items()},
                                     start, end)
    monthly = result["cts"]["summary"]
    monthly["current_month"] = periods.scenario_month(monthly, current)
    try:
        model = DemandDistribution(family, obs, horizon, bandwidth, bin_size)
    except ValueError as exc:
        result["reason"] = str(exc)
        return result
    target = model.inventory(risk)

    def loss_month(tons):
        # Expected stockout loss per month at an inventory level (per period / weeks x weeks per month).
        loss = stockout_estimate(family, model.tons, tons, horizon)["expected_loss"]
        return loss / horizon * WEEKS_PER_MONTH

    result["current_stockout"] = stockout_estimate(family, model.tons, current, horizon)
    result["recommended_stockout"] = stockout_estimate(family, model.tons, target, horizon)
    result.update(current_risk=model.risk(current) if current is not None else None, chart=model.chart(target),
                  recommended=target, difference=target - current if current is not None else None)
    # Plain statistics of the demand behind the curve, and the recommendation expressed as
    # "average + n standard deviations", which is easier to explain than a density curve.
    import numpy as np
    mean, sd = float(np.mean(model.tons)), float(np.std(model.tons, ddof=1))
    result["demand_stats"] = dict(
        mean=mean, sd=sd, median=float(np.median(model.tons)), low=float(np.percentile(model.tons, 10)),
        high=float(np.percentile(model.tons, 90)), maximum=float(model.tons.max()), count=len(model.tons),
        zero_share=float(np.mean(model.tons <= 0)), period_weeks=horizon,
        sd_above=(target - mean) / sd if sd > 0 else None)
    # The cumulative curve, thinned to ~400 points, lets the page move the recommendation
    # instantly while the Stockout Risk slider is dragged.
    step = max(1, len(model.x) // 400)
    result["chart"]["cdf"] = [[float(x), float(c)] for x, c in zip(model.x[::step], model.cdf[::step])]
    result["chart"]["cdf"].append([float(model.x[-1]), 1.0])
    result["chart"]["demand"] = [float(t) for t in model.tons]
    rate = monthly["carrying_per_ton_month"]
    top = float(max(model.tons.max(), target, current or 0.))
    levels = [("Current inventory", current, "current"),
              (f"Selected Stockout Risk ({risk:g}%)", target, "recommended")]
    if rate:
        # Where the inventory-dependent cost (holding + delayed cash) equals the expected stockout loss.
        # Freight is the same at every inventory level, so it does not move the crossing.
        even = crossing(0., top, lambda t: loss_month(t) - t * rate)
        levels.append(("Cost to Serve = Stockout Loss", even, "breakeven"))
    if max_loss is not None:
        levels.append((f"Stockout Loss < ${max_loss:,.0f}/month", crossing(0., top, lambda t: loss_month(t) - max_loss),
                       "max_loss"))
    for label, tons, kind in levels:
        row = dict(label=label, kind=kind, tons=None if tons is None else float(tons),
                   recommended=kind == "recommended")
        if tons is None:
            row["reason"] = ("Stockout loss stays above this amount even at the largest observed demand."
                             if kind == "max_loss" else "No inventory level where the two are equal.")
            result["scenarios"].append(row)
            continue
        row.update(stockout=stockout_estimate(family, model.tons, float(tons), horizon),
                   carrying_month=tons * rate if rate else None,
                   risk=risk if kind == "recommended" else model.risk(tons),
                   cost_month=periods.scenario_month(monthly, tons), stockout_month=loss_month(tons),
                   use=use(tons))
        result["scenarios"].append(row)
    # Same order as the team's list: break-even, loss cap, selected risk, current.
    order = ["breakeven", "max_loss", "recommended", "current"]
    result["scenarios"].sort(key=lambda r: order.index(r["kind"]))
    monthly["recommended_month"] = periods.scenario_month(monthly, target)
    monthly["savings_month"] = (None if current is None or rate is None else (current - target) * rate)
    result["recommended_use"] = use(target)
    return result
