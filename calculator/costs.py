# Inventory-position costs using the project's whole-block holding and delayed-cash rules.

from collections import defaultdict
from datetime import date, timedelta
from math import ceil, fsum, isclose, isfinite
import os
import re

# Rates from Cost_to_Serve_All_Customers.ipynb; calculator operators can override them.
HOLD_FIRST_30 = float(os.environ.get("CTS_HOLD_FIRST_30", "25"))
HOLD_PER_30_AFTER = float(os.environ.get("CTS_HOLD_PER_30_AFTER", "17.50"))
ANNUAL_CAP_RATE = float(os.environ.get("CTS_ANNUAL_CAP_RATE", "0.10"))
if not all(isfinite(rate) and rate >= 0 for rate in (HOLD_FIRST_30, HOLD_PER_30_AFTER, ANNUAL_CAP_RATE)):
    raise ValueError("Cost rates must be finite and nonnegative.")


def create_age_table(db):
    db.execute("""CREATE TABLE IF NOT EXISTS finance_age (
        family TEXT, customer TEXT, sku TEXT, day TEXT, bucket TEXT, tons REAL)""")
    db.execute("""CREATE TABLE IF NOT EXISTS finance_lane_age (
        family TEXT, customer TEXT, sku TEXT, day TEXT, bucket TEXT, tons REAL, whse TEXT, shipto TEXT)""")
    db.execute("""CREATE TABLE IF NOT EXISTS finance_ctb_origin (
        customer TEXT, sku TEXT, day TEXT, bucket TEXT, tons REAL, whse TEXT, shipto TEXT, mill TEXT, mill_city TEXT)""")
    db.execute("""CREATE TABLE IF NOT EXISTS finance_pb_route (
        customer TEXT, sku TEXT, day TEXT, tons REAL, mill_city TEXT, warehouse TEXT, shipto TEXT)""")


def norm(value):
    return " ".join(str(value).strip().upper().split()) if value is not None else ""


def number(value):
    try:
        result = float(str(value).replace(",", "").replace("$", "").strip())
        return result if isfinite(result) else None
    except (TypeError, ValueError):
        return None


def bucket_days(bucket):
    # The notebooks use age-bucket midpoints. An open-ended 91+ bucket has no midpoint.
    bounds = re.fullmatch(r"(\d+)\s*-\s*(\d+)(?:\s+DAYS)?", norm(bucket))
    if bounds:
        lo, hi = map(int, bounds.groups())
        return (lo + hi) / 2 if hi >= lo else None
    open_ended = re.fullmatch(r"(\d+)\+(?:\s+DAYS)?", norm(bucket))
    if open_ended:
        # Terminal buckets such as 360+ are valued 15 days past their start (375 days for 360+,
        # as in the Paperboard notebook).
        return int(open_ended.group(1)) + 15
    actual = re.fullmatch(r"(\d+(?:\.\d+)?) DAYS?", norm(bucket))
    if actual:
        return float(actual.group(1))
    start = re.fullmatch(r"\d+(?:\.0)?", norm(bucket))
    if start:
        return float(start.group()) + 15
    return None


def rows(path, sheet=0):
    from openpyxl import load_workbook

    book = load_workbook(path, read_only=True, data_only=True)
    try:
        tab = book.worksheets[sheet] if isinstance(sheet, int) else book[sheet]
        data = tab.values
        fields = next(data)
        for record in data:
            yield dict(zip(fields, record))
    finally:
        book.close()


def only(values):
    return next(iter(values)) if len(values) == 1 else None


def prepare_qlik(db, dataset, filename="Qlik Data (Inventory Program) - September 23, 2026.xlsx"):
    import csv

    # Match only unambiguous product names shared by the ERP and Qlik. Some
    # two-character ERP grades describe several distinct products.
    grade_names, name_grades = defaultdict(set), defaultdict(set)

    def remember(grade, name):
        grade, name = norm(grade), norm(name)
        if grade and name and "-" not in (grade, name):
            grade_names[grade].add(name)
            name_grades[name].add(grade)

    with (dataset / "PPB Warehouse Replenishment.csv").open(
            encoding="cp1252", newline="") as f:
        for r in csv.DictReader(f):
            remember(r["Grade"], r["Grade Name"])
    for r in rows(dataset / "Demo Sales.xlsx", "Demo Sales"):
        remember(r["Grade"], r["Grade Name"])

    qlik = []
    by_name = defaultdict(set)
    for r in rows(dataset / filename):
        # Only the Paperboard substrates present in the Inventory Program export.
        if (norm(r.get("PH Lvl 1 ID (Substrate)")) not in {"SBSC", "SBSU"}
                and norm(r.get("PH Lvl 1 Desc (Substrate)")) not in {"COATED SOLID BLEACHED SULFATE", "UNCOATED SOLID BLEACHED SULFATE"}):
            continue
        grade = norm(r["Grade"])
        name = norm(r["PH Lvl 3 Desc (Prod Name)"])
        if not grade or grade == "-" or not r["Month"] or not r["Year"]:
            continue
        by_name[name].add(grade)
        qlik.append((r, grade, name))
    prices = defaultdict(lambda: [0., 0.])
    incomplete = set()
    for r, grade, name in qlik:
        erp_grade = only(name_grades[name]) if len(by_name[name]) == 1 else None
        grades = {grade}
        if erp_grade and len(grade_names[erp_grade]) == 1:
            grades.add(erp_grade)
        year, month = int(r["Year"]), int(r["Month"])
        tons, sales = number(r["Actual Tons"]), number(r["Gross Sales"])
        if tons is None or tons <= 0:
            continue
        for customer in {norm(r["Commercial Parent Desc"]), norm(r["Commercial Grandparent Desc"])} - {"", "-"}:
            for code in grades:
                key = (customer, code, f"{year:04d}-{month:02d}")
                if sales is None:
                    incomplete.add(key)
                else:
                    prices[key][0] += sales
                    prices[key][1] += tons
    db.execute("""CREATE TABLE finance_pb_price (
        customer TEXT, grade TEXT, month TEXT, gross_sales REAL, tons REAL,
        PRIMARY KEY(customer,grade,month)) WITHOUT ROWID""")
    db.executemany("INSERT INTO finance_pb_price VALUES (?,?,?,?,?)",
                   ((*key, *values) for key, values in prices.items()
                    if key not in incomplete and values[0] > 0))


MSP = "MS&P - Oct YTD 2026 Detail.xlsx"


def prepare_sources(store, dataset):
    db = store.db
    create_age_table(db)
    prepare_qlik(db, dataset)
    # MS&P replaces matching customer/grade/month Qlik prices; overlapping exports are not summed.
    import sqlite3
    extra = sqlite3.connect(":memory:")
    try:
        prepare_qlik(extra, dataset, MSP)
        db.executemany("INSERT OR REPLACE INTO finance_pb_price VALUES (?,?,?,?,?)",
                       extra.execute("SELECT * FROM finance_pb_price"))
    finally:
        extra.close()
    db.execute("""CREATE INDEX finance_age_key ON finance_age(family,customer,sku,day)""")
    db.execute("""CREATE INDEX finance_lane_key ON finance_lane_age(family,customer,sku,day)""")


def price_lookup(db, family, customer, grade, width, snapshot, shipto, age):
    # Use the project's production-month and then exact product lookup tiers.
    # Older snapshots only use prices observed through the snapshot month.
    month = (date.fromisoformat(snapshot) - timedelta(days=age)).strftime("%Y-%m")
    if family == "Paperboard":
        parent = {"Dunder Mifflin": "Dunder Mifflin", "Example Customer": "Example Parent"}.get(
            norm(customer), norm(customer))
        query = """SELECT SUM(gross_sales)/SUM(tons) FROM finance_pb_price
                   WHERE customer=? AND grade=? AND month<=?"""
        arguments = (parent, grade, snapshot[:7])
        rate = db.execute(query + " AND month=?", (*arguments, month)).fetchone()[0]
        return (rate if rate is not None else db.execute(query, arguments).fetchone()[0])

    query = """SELECT SUM(price_tons)/SUM(tons) FROM finance_ctb_price
               WHERE customer=? AND grade=? AND width=? AND month<=?"""
    arguments = (customer, grade, width, snapshot[:7])
    tiers = []
    if shipto:
        tiers += [(" AND shipto=? AND month=?", (shipto, month)), (" AND shipto=?", (shipto,))]
    tiers += [(" AND month=?", (month,)), ("", ())]
    for clause, terms in tiers:
        rate = db.execute(query + clause, (*arguments, *terms)).fetchone()[0]
        if rate is not None and rate > 0:
            return rate
    return None


HOLDING, CASH = "Holding cost", "Delayed cash cost"


def equal_mass(left, right):
    return isclose(left, right, rel_tol=1e-9, abs_tol=1e-7)


def evaluate(db, family, customer, sku, day, current_tons, target_tons=None):
    # Value all tons of one observed position or a homogeneous subset of its tons.
    components = {HOLDING: None, CASH: None}
    source = "Cost_to_Serve_All_Customers.ipynb (whole 30-day blocks, holding and capital rates)."
    result = {"total": None, "components": components, "source": source, "reason": ""}
    if current_tons is None or not day:
        result["reason"] = "A dated inventory position is required."
        return result
    if target_tons is None:
        target_tons = current_tons
    if not all(isfinite(t) and t >= 0 for t in (current_tons, target_tons)):
        result["reason"] = "Inventory tonnage is unavailable."
        return result
    if target_tons == 0:
        components.update(dict.fromkeys(components, 0.))
        result.update(total=0., reason="Zero tons of held inventory.")
        return result
    if target_tons > current_tons and not equal_mass(target_tons, current_tons):
        result["reason"] = "Additional tons require a specified inventory age and price."
        return result

    row = db.execute("""SELECT grade,width FROM products WHERE family=? AND customer=? AND sku=?""",
                     (family, customer, sku)).fetchone()
    if row is None:
        result["reason"] = "No inventory product matches this selection."
        return result
    grade, width = row
    key = (family, customer, sku, day)
    lots = db.execute("""SELECT bucket,SUM(tons),whse,shipto FROM finance_lane_age
        WHERE family=? AND customer=? AND sku=? AND day=? GROUP BY bucket,whse,shipto""", key).fetchall()
    detailed = bool(lots) and equal_mass(fsum(l[1] for l in lots), current_tons)
    if not detailed:
        lots = db.execute("""SELECT bucket,SUM(tons),NULL,NULL FROM finance_age
            WHERE family=? AND customer=? AND sku=? AND day=? GROUP BY bucket""", key).fetchall()
    if not lots or not equal_mass(fsum(l[1] for l in lots), current_tons):
        result["reason"] = "Age detail does not reconcile to the selected inventory position."
        return result

    unit_values = {HOLDING: [], CASH: []}
    for bucket, tons, whse, shipto in lots:
        if tons <= 0:
            continue
        days = bucket_days(bucket)
        if days is not None:
            blocks = ceil(days / 30)
            holding_rate = HOLD_FIRST_30 + HOLD_PER_30_AFTER * (blocks - 1) if blocks else 0.
            unit_values[HOLDING].append((tons, holding_rate))
            price = price_lookup(db, family, customer, grade, width, day, shipto, days)
            if price is not None or blocks == 0:
                unit_values[CASH].append((tons, (price or 0.) * ANNUAL_CAP_RATE / 12 * blocks))

    price_source = ("Qlik Inventory Program, September 23, 2026 (gross sales / actual tons)"
                    if family == "Paperboard" else "Order Status Reporting, November 14, 2026 (ton-weighted unit prices)")
    result["source"] += " Price: " + price_source + "."
    inventory_sources = db.execute("""SELECT DISTINCT source FROM provenance WHERE family=? AND customer=?
        AND sku=? AND day=? AND measure='inventory'""", key).fetchall()
    if inventory_sources:
        result["source"] += " Inventory: " + ", ".join(s[0] for s in inventory_sources) + "."
    reasons = []
    missing = {HOLDING: "A bounded age bucket or an exact age is needed for every ton.",
               CASH: "Price and age must cover every ton."}
    for label, entries in unit_values.items():
        if not entries or not equal_mass(fsum(t for t, _ in entries), current_tons):
            reasons.append(missing[label])
        elif equal_mass(target_tons, current_tons):
            components[label] = fsum(t*r for t, r in entries)
        elif all(isclose(r, entries[0][1], rel_tol=1e-12, abs_tol=1e-12) for _, r in entries):
            components[label] = entries[0][1] * target_tons
        else:
            reasons.append(f"{label} depends on which tons are retained.")
    if all(v is not None for v in components.values()):
        result["total"] = fsum(components.values())
    result["reason"] = " ".join(reasons)
    if target_tons < current_tons and any(v is not None for v in components.values()):
        result["source"] += " Reduced inventory is valued only for components with one observed rate per ton."
    return result


def tons_text(value):
    return f"{value:,.1f}"


def evaluate_many(db, family, customer, positions, day, target_tons=None):
    # Value one customer's dated positions across several SKUs. A target total is split
    # across SKUs in proportion to their current tons, then each SKU is valued as above.
    # SKUs that cannot be valued are left out of the total and reported as coverage.
    current = fsum(positions.values())
    components = {HOLDING: None, CASH: None}
    source = "Cost_to_Serve_All_Customers.ipynb (whole 30-day blocks, holding and capital rates)."
    result = {"total": None, "components": components, "source": source, "reason": "",
              "coverage": None, "by_sku": {}}
    if not positions or not day:
        result["reason"] = "A dated inventory position is required."
        return result
    if target_tons is None:
        target_tons = current
    if not isfinite(target_tons) or target_tons < 0:
        result["reason"] = "Inventory tonnage is unavailable."
        return result
    if target_tons > current and not equal_mass(target_tons, current):
        result["reason"] = "Additional tons require a specified inventory age and price."
        return result
    share = 1. if equal_mass(target_tons, current) else (target_tons / current if current else 0.)

    valued, reasons, reduced_note = [], [], False
    for sku, tons in sorted(positions.items()):
        estimate = evaluate(db, family, customer, sku, day, tons, tons * share)
        if estimate["total"] is None:
            if estimate["reason"] and estimate["reason"] not in reasons:
                reasons.append(estimate["reason"])
            continue
        valued.append((sku, tons, estimate))
        result["by_sku"][sku] = estimate["total"]
        reduced_note |= "Reduced inventory" in estimate["source"]

    price_source = ("Qlik Inventory Program, September 23, 2026 (gross sales / actual tons)"
                    if family == "Paperboard" else "Order Status Reporting, November 14, 2026 (ton-weighted unit prices)")
    result["source"] += " Price: " + price_source + "."
    inventory_sources = sorted({s for sku, s in db.execute(
        """SELECT DISTINCT sku,source FROM provenance WHERE family=? AND customer=? AND day=?
           AND measure='inventory'""", (family, customer, day)) if sku in positions})
    if inventory_sources:
        result["source"] += " Inventory: " + ", ".join(inventory_sources) + "."
    if reduced_note:
        result["source"] += " Reduced inventory is valued only for components with one observed rate per ton."

    valued_tons = fsum(tons for _, tons, _ in valued)
    result["coverage"] = {"valued_skus": len(valued), "total_skus": len(positions),
                          "valued_tons": valued_tons, "total_tons": current}
    if valued:
        for label in components:
            components[label] = fsum(e["components"][label] for _, _, e in valued)
        result["total"] = fsum(components.values())
    if len(valued) < len(positions):
        lead = (f"Covers {tons_text(valued_tons)} of {tons_text(current)} current tons "
                f"({len(valued)} of {len(positions)} SKUs).")
        if not valued:
            lead = "No SKU in this selection could be valued."
        result["reason"] = " ".join([lead, *reasons])
    return result
