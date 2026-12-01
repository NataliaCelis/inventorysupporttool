# Containerboard inventory history, warehouse order demand, CSR prices and producing mills.

import csv
from collections import defaultdict
from contextlib import closing
from datetime import date, datetime, timedelta
from math import isclose
from pathlib import Path

from openpyxl import load_workbook
from pyxlsb import open_workbook

from .costs import create_age_table, norm, number
from .customers import InventoryCustomers
from .mills import mappings, resolve
from .sku import OrderSkuMatcher, complete, measurement
from .store import dimension, summarize_orders

FAMILY = "Containerboard"
INVENTORY = "CTB Inventory Data.csv"
ORDERS = "CTB Order Data.csv"
PRICES = "Order Status Reporting - November 14, 2026.xlsx"
# The older seven-column order export, used only for its Unit Price (never for demand).
PRICE_FALLBACK = "CTB Order Data - Unit Prices.csv"
# Only the CFR Backup sheet is used from this workbook: it ties inventory to its producing mill.
MILLS = "External Inventory - 11.05.26.xlsb"
# Order Type -> (measure, column naming the customer the tons belong to).
ORDER_TYPES = {"DIRECT SHIPMENT": ("release", "Customer Name"),
               "WAREHOUSE REPLENISHMENT": ("replenishment", "Reserved For Customer")}


def dimensions(grade, width):
    return {"grade": dimension("grade", grade), "width": dimension("width", measurement(width))}


def csv_rows(path):
    with path.open(encoding="cp1252", newline="") as file:
        yield from csv.DictReader(file)


def age_label(column):
    # "Age 0-60 days" -> "0-60 days"; the open-ended top bucket becomes "731+ days".
    label = column.removeprefix("Age ").strip()
    return "731+ days" if label.upper() == "OVER 2 YEARS" else label


def load_inventory(store, path, rows, match):
    ages = [(column, age_label(column)) for column in rows[0] if column.startswith("Age ")]
    skipped = defaultdict(int)
    for row in rows:
        customer = match(row["Customer"])
        attrs = dimensions(row["Grade"], row["Roll Width"])
        if not customer or not complete(FAMILY, attrs):
            skipped["no customer" if not customer else "incomplete SKU"] += 1
            continue
        day = date.fromisoformat(row["Reporting Date"]).isoformat()
        buckets = [(label, number(row[column]) or 0.) for column, label in ages]
        total = number(row["Grand Total"]) or 0.
        if not isclose(sum(v for _, v in buckets), total, abs_tol=1e-6):
            raise ValueError(f"{path.name}: age buckets differ from Grand Total for {customer} on {day}")
        if total <= 0:
            continue
        store.series(FAMILY, customer, attrs, day, "inventory", total, path.name)
        sku = store.key(attrs)
        lots = [(FAMILY, customer, sku, day, label, tons) for label, tons in buckets if tons > 0]
        store.db.executemany("INSERT INTO finance_age VALUES (?,?,?,?,?,?)", lots)
        store.db.executemany("INSERT INTO finance_lane_age VALUES (?,?,?,?,?,?,?,?)",
                             [(*lot, norm(row["Warehouse"]), norm(row["Ship To Short Name"])) for lot in lots])
    for reason, n in skipped.items():
        print(f"  {path.name}: skipped {n:,} rows ({reason})", flush=True)


def grade_types(rows):
    found = defaultdict(set)
    for row in rows:
        grade, kind = dimension("grade", row["Grade"]), norm(row["Grade Type"])
        if grade and kind:
            found[grade].add(kind)
    return {(FAMILY, grade): kinds.pop() for grade, kinds in found.items() if len(kinds) == 1}


def load_orders(store, path, rows, match, sku_match):
    # Demand is Tonnage Shipped by Confirmation Date, for customers in the inventory data only.
    summary = defaultdict(lambda: [0, 0.])
    store.db.execute('CREATE TABLE ctb_unresolved (customer TEXT, day TEXT, grade TEXT, tons REAL, source TEXT)')
    for row in rows:
        kind = norm(row["Order Type"])
        tons = number(row["Tonnage Shipped"])
        measure, column = ORDER_TYPES.get(kind, (None, None))
        customer = match(row[column]) if measure else None
        attrs = dimensions(row["Grade"], row["Width"])
        try:
            day = datetime.strptime(row["Confirmation Date"].strip(), "%m/%d/%Y").date()
        except ValueError:
            day = None
        outcome = ("excluded: order type" if not measure
                   else "excluded: vendor is not a warehouse" if measure == "release"
                   and not norm(row["Vendor"]).startswith("WAREHOUSE")
                   # Replenishment is mill -> warehouse only.
                   else "excluded: not mill to warehouse" if measure == "replenishment"
                   and not (norm(row["Vendor"]).startswith("MILL") and norm(row["Customer Name"]).startswith("WAREHOUSE"))
                   else "excluded: customer not in inventory" if not customer
                   else "dropped: no confirmation date" if day is None
                   else "dropped: no tons" if tons is None or tons < 0
                   else "dropped: incomplete SKU" if not complete(FAMILY, attrs)
                   else "loaded")
        summary[(kind, outcome)][0] += 1
        summary[(kind, outcome)][1] += tons if tons and tons > 0 else 0.
        if outcome == "loaded":
            original = attrs
            attrs, status, candidates = sku_match.resolve(customer, attrs)
            store.review_order(FAMILY, path.name, customer, kind, original, attrs, status, candidates, tons)
            store.series(FAMILY, customer, attrs, day, measure, tons,
                         f"{path.name} - {kind.title()} Tonnage Shipped by Confirmation Date - {status}")
        else:
            store.review_order(FAMILY, path.name, customer or row.get(column, '') if column else '',
                               kind, attrs, attrs, outcome, [], tons)
    summarize_orders(store.db, FAMILY, path.name, summary)


def xlsb_rows(sheet):
    return ([cell.v for cell in row] for row in sheet.rows(sparse=True))


def load_producing_mills(store, path, match):
    # Only rows that reconcile to a full inventory bucket can establish its mill mix.
    crosswalk = mappings()
    with open_workbook(str(path)) as workbook, workbook.get_sheet("CFR Backup") as sheet:
        previous = []
        rows = xlsb_rows(sheet)
        day = None
        for header in rows:
            if header[0] == "Date":
                day = (date(1899, 12, 30) + timedelta(days=header[1])).isoformat()
            if header[0] == "Customer":
                break
            previous = header
        if day is None:
            raise ValueError(f"CFR Backup in {path.name} is missing its report date")
        bins = [(i, previous[i]) for i, label in enumerate(header) if label == "Total Warehouse Tons"]
        for row in rows:
            customer = match(row[0])
            attrs = dimensions(row[5], row[6])
            if not customer or not complete(FAMILY, attrs) or not row[8]:
                continue
            sku = store.key(attrs)
            allocation = [(customer, sku, day, bucket, tons, norm(row[2]), norm(row[1]), norm(row[8]),
                           resolve(row[8], crosswalk))
                          for i, bucket in bins if (tons := number(row[i])) is not None and tons > 0]
            store.db.executemany("INSERT INTO finance_ctb_origin VALUES (?,?,?,?,?,?,?,?,?)", allocation)


def load_prices(db, path, match):
    db.execute("""CREATE TABLE finance_ctb_price (
        customer TEXT, shipto TEXT, grade TEXT, width TEXT, month TEXT,
        price_tons REAL, tons REAL, PRIMARY KEY (customer,shipto,grade,width,month)
    ) WITHOUT ROWID""")
    sql = """INSERT INTO finance_ctb_price VALUES (?,?,?,?,?,?,?)
             ON CONFLICT(customer,shipto,grade,width,month) DO UPDATE SET
             price_tons=price_tons+excluded.price_tons, tons=tons+excluded.tons"""
    with closing(load_workbook(path, read_only=True, data_only=True)) as workbook:
        rows = iter(workbook["Sheet1"].values)
        header = next(rows)
        batch = []
        for values in rows:
            row = dict(zip(header, values))
            price, tons = number(row["Unit Price"]), number(row["Order Tons"])
            customer = match(row["Customer Name"])
            attrs = dimensions(row["Grade"], row["Order Width"])
            if (price is None or tons is None or price <= 0 or tons <= 0 or not customer
                    or not complete(FAMILY, attrs)):
                continue
            batch.append((customer, norm(row["Ship To Short Name"]), attrs["grade"], attrs["width"],
                          row["Order Allocation Month"].strftime("%Y-%m"), price * tons, tons))
            if len(batch) == 5000:
                db.executemany(sql, batch)
                batch.clear()
        db.executemany(sql, batch)


def load_fallback_prices(db, path, match):
    # Shipped-ton weighted entry-month prices, only where Order Status Reporting has no price
    # for that customer, product and month.
    totals = defaultdict(lambda: [0., 0.])
    for row in csv_rows(path):
        price, tons = number(row["Unit Price"]), number(row["Tons Shipped"])
        customer = match(row["Customer Name"])
        attrs = dimensions(row["Grade"], row["Order Width"])
        if price is None or tons is None or price <= 0 or tons <= 0 or not customer or not complete(FAMILY, attrs):
            continue
        month = datetime.strptime(row["Order Entry Date"].strip(), "%m/%d/%Y").strftime("%Y-%m")
        entry = totals[(customer, attrs["grade"], attrs["width"], month)]
        entry[0] += price * tons
        entry[1] += tons
    occupied = set(db.execute("SELECT DISTINCT customer,grade,width,month FROM finance_ctb_price"))
    db.executemany("INSERT INTO finance_ctb_price VALUES (?,'',?,?,?,?,?)",
                   ((*key, value, tons) for key, (value, tons) in totals.items() if key not in occupied))


def order_name(row):
    # The customer a demand line belongs to, for name matching: direct shipments from a warehouse.
    if norm(row["Order Type"]) == "DIRECT SHIPMENT" and norm(row["Vendor"]).startswith("WAREHOUSE"):
        try:
            day = datetime.strptime(row["Confirmation Date"].strip(), "%m/%d/%Y").date().isoformat()
        except ValueError:
            return None
        return row["Customer Name"], day, number(row["Tonnage Shipped"])
    return None


def prepare_sources(store, dataset: Path):
    create_age_table(store.db)
    inventory = list(csv_rows(dataset / INVENTORY))
    orders = list(csv_rows(dataset / ORDERS))
    store.review_source(INVENTORY, inventory)
    store.review_source(ORDERS, orders)
    # Every name is mapped onto the inventory's customer list; orders outside it are excluded.
    match = InventoryCustomers(FAMILY, ((r["Customer"], r["Reporting Date"], number(r["Grand Total"]))
                                        for r in inventory), filter(None, map(order_name, orders)))
    store.grade_types.update(grade_types(orders))
    sku_match = OrderSkuMatcher(FAMILY, ((match(r['Customer']), dimensions(r['Grade'], r['Roll Width']))
                                       for r in inventory if (number(r['Grand Total']) or 0) > 0))
    load_inventory(store, dataset / INVENTORY, inventory, match)
    load_orders(store, dataset / ORDERS, orders, match, sku_match)
    load_producing_mills(store, dataset / MILLS, match)
    load_prices(store.db, dataset / PRICES, match)
    load_fallback_prices(store.db, dataset / PRICE_FALLBACK, match)
    store.customer_review(match)
