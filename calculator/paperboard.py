# Paperboard inventory history and warehouse order demand for inventory-program customers.

import csv
from collections import defaultdict
from datetime import date, datetime
from math import isclose
from pathlib import Path

from .costs import create_age_table, norm, number
from .customers import InventoryCustomers, name_key
from .mills import mappings, resolve
from .sites import is_warehouse, site_type
from .sku import OrderSkuMatcher, complete, dimension, measurement
from .store import summarize_orders

FAMILY = "Paperboard"
INVENTORY = "PPB Inventory Data.csv"
ORDERS = "PPB Order Data.csv"
# Used only for its Internal / External flag on each sold-to customer.
REPLENISHMENT = "PPB Warehouse Replenishment.csv"
# Internal Program, No Program and blank program rows are left out.
PROGRAMS = {"CMI", "VMI", "VMI BASESTOCK", "VMI/CMI", "CONSIGNMENT"}
# Req. Type -> measure. Y47 = release order, Y46 = manufacturing (replenishment) order.
ORDER_TYPES = {"Y47": "release", "Y46": "replenishment"}
ROLLS = {"ROLLS", "PLYRL"}  # plain and poly-coated rolls; cartons and sheets are excluded
PROGRAM_REFERENCE = 'Reference/Inventory Programs Summary 11.09.26.xlsb'


def restore_programs(rows, raw):
    # Recent compiled pivots omit Program Type; the dated Program Summary supplies it.
    from pyxlsb import open_workbook
    programs = defaultdict(set)
    path = raw / PROGRAM_REFERENCE
    with open_workbook(str(path)) as book, book.get_sheet('Program Summary') as sheet:
        found = False
        for cells in sheet.rows(sparse=True):
            values = [c.v for c in cells]
            if values and values[0] == 'Program Name':
                found = True
                continue
            if found and len(values) >= 3 and norm(values[2]) in PROGRAMS:
                programs[name_key(values[0])].add(norm(values[2]))
    for r in rows:
        r['_program_basis'] = 'source field'
        if not norm(r['Program Type']) and r['Reporting Date']:
            # Membership near the reference date is carried, never an invented inventory balance.
            distance = abs((date.fromisoformat(r['Reporting Date']) - date(2026, 11, 9)).days)
            kinds = programs.get(name_key(r['Customer Name']), set())
            if distance <= 90 and len(kinds) == 1 and 'NON' not in norm(r['Source Sheet']):
                r['Program Type'] = next(iter(kinds))
                r['_program_basis'] = 'membership carried from 2026-11-09 Program Summary (within 90 days)'
        yield r


def dimensions(grade, caliper, width, caliper_factor=1, diameter=None, package_type=None):
    return {"grade": dimension("grade", grade),
            "caliper": dimension("caliper", measurement(caliper, caliper_factor)),
            "width": dimension("width", measurement(width)),
            "diameter": dimension("diameter", measurement(diameter)),
            "package_type": dimension('package_type', package_type)}


def csv_rows(path):
    with path.open(encoding="cp1252", newline="") as file:
        yield from csv.DictReader(file)


def internal_customers(path):
    # Sold-to names the order system flags only as Internal.
    flags = defaultdict(set)
    for row in csv_rows(path):
        flags[row["Sold-To Name"]].add(norm(row["Internal / External"]))
    return {name for name, kinds in flags.items() if kinds == {"INTERNAL"}}


def report_per_day(rows, match):
    # Several versions of one report can share a date; keeping all would double-count tons.
    # The broadest version is kept: most customers, then most rows, then the file name.
    coverage = defaultdict(lambda: defaultdict(lambda: [set(), 0]))
    customers = defaultdict(lambda: defaultdict(int))
    for row in rows:
        entry = coverage[row["Reporting Date"]][row["Source File"]]
        entry[0].add(row["Customer Name"])
        entry[1] += 1
        customers[(row['Reporting Date'], match(row['Customer Name']) or name_key(row['Customer Name']))][row['Source File']] += 1
    chosen = {}
    for day, files in coverage.items():
        names = set(files)
        chosen[day] = min(files, key=lambda f: (-len(files[f][0]), -files[f][1], f))
        if len(names) > 1:
            print(f"  {day}: preferred {chosen[day]}; alternatives {', '.join(sorted(names - {chosen[day]}))}",
                  flush=True)
    return {key: (chosen[key[0]] if chosen[key[0]] in files else min(files, key=lambda f: (-files[f], f)))
            for key, files in customers.items()}


def load_inventory(store, path, rows, match):
    # "Age (blank)" has no age; it is stored as Unknown, which Cost to Serve estimates and flags.
    ages = [(column, "Unknown" if column == "Age (blank)" else column.removeprefix("Age ").strip())
            for column in rows[0] if column.startswith("Age ")]
    chosen = report_per_day((r for r in rows if r["Reporting Date"]), match)
    skipped = defaultdict(int)
    for row in rows:
        customer = match(row["Customer Name"])
        # Inventory caliper is in inches; orders and the SKU use points.
        attrs = dimensions(row["Grade"], row["Caliper"], row["Roll Width"], 1000,
                           diameter=row.get('Roll Diameter'))
        reason = ("no reporting date" if not row["Reporting Date"]
                  else "duplicate report version" if row["Source File"] != chosen[(row["Reporting Date"], customer or name_key(row['Customer Name']))]
                  else "not an inventory program" if norm(row["Program Type"]) not in PROGRAMS
                  else "customer excluded" if not customer
                  else "incomplete SKU" if not complete(FAMILY, attrs) else None)
        entry = store.inventory_review[(row['Reporting Date'], row['Customer Name'], row['Source File'],
                                        row['Program Type'], reason or 'loaded', row['_program_basis'])]
        entry[0] += 1
        entry[1] += number(row['Grand Total']) or 0.
        if reason:
            skipped[reason] += 1
            continue
        day = date.fromisoformat(row["Reporting Date"]).isoformat()
        buckets = [(label, number(row[column]) or 0.) for column, label in ages]
        total = number(row["Grand Total"]) or 0.
        if not isclose(sum(v for _, v in buckets), total, abs_tol=1e-6):
            raise ValueError(f"{path.name}: age buckets differ from Grand Total for {customer} on {day}")
        if total <= 0:
            continue
        store.series(FAMILY, customer, attrs, day, "inventory", total,
                     f"{path.name} - {row['Source File']} - {row['_program_basis']}")
        sku = store.key(attrs)
        store.db.executemany("INSERT INTO finance_age VALUES (?,?,?,?,?,?)",
                             [(FAMILY, customer, sku, day, label, tons) for label, tons in buckets if tons > 0])
        store.db.execute("INSERT OR IGNORE INTO program_membership VALUES (?,?,?,?,?)",
                         (FAMILY, customer, sku, norm(row["Program Type"]), path.name))
    for reason, n in sorted(skipped.items()):
        print(f"  {path.name}: skipped {n:,} rows ({reason})", flush=True)


def load_orders(store, path, rows, match, sku_match):
    db = store.db
    db.execute("""CREATE TABLE ppb_unresolved (customer TEXT, day TEXT, grade TEXT, tons REAL, source TEXT)""")
    crosswalk = mappings()
    summary = defaultdict(lambda: [0, 0.])
    routes = defaultdict(float)
    flows = defaultdict(float)
    for row in rows:
        kind = norm(row["Req. Type"])
        measure = ORDER_TYPES.get(kind)
        customer = match(row["Sold-To Name"])
        tons = number(row["Loaded Net Wt - Tons"])
        attrs = dimensions(row["Grade"], row["Caliper"], row['Roll Width "'],
                           diameter=row.get('Roll Dia "'), package_type=row['Package Type'])
        origin, shipto = row["Shipping Pt. Name"], row["Ship-To Name"]
        # Demand is warehouse -> customer only; replenishment is mill/converter -> warehouse only.
        outcome = ("excluded: request type" if not measure
                   else "excluded: release not shipped from a warehouse"
                   if measure == "release" and site_type(origin) != "warehouse"
                   else "excluded: not mill to warehouse"
                   if measure == "replenishment" and not (site_type(origin) == "production" and is_warehouse(shipto))
                   else "excluded: not a roll" if norm(row["Package Type"]) not in ROLLS
                   else "excluded: customer not in program inventory" if not customer
                   else "dropped: no tons" if tons is None or tons < 0
                   else "dropped: incomplete SKU" if not complete(FAMILY, attrs)
                   else "loaded")
        summary[(kind, outcome)][0] += 1
        summary[(kind, outcome)][1] += tons if tons and tons > 0 else 0.
        original = attrs
        attrs, status, candidates = sku_match.resolve(customer, attrs) if customer else (attrs, outcome, [])
        store.review_order(FAMILY, path.name, customer or row['Sold-To Name'], kind, original, attrs,
                           status if outcome == 'loaded' else outcome, candidates, tons)
        if outcome not in ("loaded", "dropped: incomplete SKU"):
            continue
        day = datetime.strptime(row["Sales Order Creation Date"].strip(), "%m/%d/%Y").date().isoformat()
        if outcome == "dropped: incomplete SKU":
            if measure == "release":
                # Keep the unknown demand so analysis can mask weeks it might belong to.
                db.execute("INSERT INTO ppb_unresolved VALUES (?,?,?,?,?)",
                           (customer, day, attrs["grade"], tons, path.name))
            continue
        store.series(FAMILY, customer, attrs, day, measure, tons,
                     f"{path.name} - {kind} Loaded Net Wt by Sales Order Creation Date - {status}")
        # Every loaded line is a freight flow: its shipping point -> its ship-to.
        flows[(customer, measure, norm(row["Shipping Pt. Name"]), norm(row["Ship-To Name"]))] += tons
        if measure == "replenishment":
            # A manufacturing order ships from its producing mill: the freight lane's origin.
            origin = norm(row["Shipping Pt. Name"])
            routes[(customer, store.key(attrs), resolve(origin, crosswalk), origin,
                    norm(row["Ship-To Name"]))] += tons
    db.execute("CREATE INDEX ppb_release_gap ON ppb_unresolved(customer,day,grade)")
    from .freight import create_flow_table
    create_flow_table(db)
    db.executemany("INSERT INTO freight_flow VALUES ('Paperboard',?,?,?,?,?)",
                   [(*key, tons) for key, tons in flows.items()])
    db.executemany("INSERT INTO finance_pb_route VALUES (?,?,NULL,?,?,?,?)",
                   [(customer, sku, tons, mill, origin, shipto)
                    for (customer, sku, mill, origin, shipto), tons in routes.items()])
    summarize_orders(db, FAMILY, path.name, summary)


def prepare_sources(store, dataset: Path):
    create_age_table(store.db)
    inventory = list(csv_rows(dataset / INVENTORY))
    orders = list(csv_rows(dataset / ORDERS))
    store.review_source(INVENTORY, inventory)
    store.review_source(ORDERS, orders)
    inventory = list(restore_programs(inventory, dataset))
    internal = {norm(name) for name in internal_customers(dataset / REPLENISHMENT)}
    programs = ((r["Customer Name"], r["Reporting Date"], number(r["Grand Total"])) for r in inventory
                if norm(r["Program Type"]) in PROGRAMS and r["Reporting Date"])
    releases = ((r["Sold-To Name"], datetime.strptime(r["Sales Order Creation Date"].strip(), "%m/%d/%Y")
                 .date().isoformat(), number(r["Loaded Net Wt - Tons"])) for r in orders
                if norm(r["Req. Type"]) == "Y47" and norm(r["Package Type"]) in ROLLS)
    # Every name is mapped onto the program customers; internal accounts and other orders are excluded.
    matcher = InventoryCustomers(FAMILY, programs, releases)
    excluded = {matcher(name) for name in internal} - {None}
    if excluded:
        print(f"  Internal customers excluded: {', '.join(sorted(excluded))}", flush=True)
    match = lambda name: None if (found := matcher(name)) in excluded else found
    sku_match = OrderSkuMatcher(FAMILY, ((match(r['Customer Name']),
        dimensions(r['Grade'], r['Caliper'], r['Roll Width'], 1000, diameter=r.get('Roll Diameter'))) for r in inventory
        if norm(r['Program Type']) in PROGRAMS and (number(r['Grand Total']) or 0) > 0))
    load_inventory(store, dataset / INVENTORY, inventory, match)
    load_orders(store, dataset / ORDERS, orders, match, sku_match)
    store.customer_review(matcher)
