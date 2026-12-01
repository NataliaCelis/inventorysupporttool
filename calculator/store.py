# Build the local analytical database from the prepared Dataset tables.

import math
import json
import os
import sqlite3
import tempfile
from datetime import date
from collections import Counter, defaultdict
from pathlib import Path

from .sku import DIMENSIONS, dimension, key, export_master

DEMO_CONTEXT = json.loads((Path(__file__).with_name("masters") / "demo_context.json").read_text())
ROOT = Path(__file__).resolve().parent.parent
DATABASE = ROOT / "_cache" / "calculator.sqlite3"
RAW = ROOT / "Raw Data"
DATASET = ROOT / "Dataset"
FAMILIES = ("Containerboard", "Paperboard")
# Release orders are customer demand; replenishment orders restock the warehouse.
MEASURES = {family: ("release", "replenishment", "inventory") for family in FAMILIES}
SCHEMA = """
CREATE TABLE products (
 family TEXT, customer TEXT, sku TEXT, grade TEXT, width TEXT, caliper TEXT,
 diameter TEXT, package_type TEXT, grade_type TEXT,
 PRIMARY KEY(family,customer,sku)
) WITHOUT ROWID;
CREATE TABLE provenance (family TEXT, customer TEXT, sku TEXT, day TEXT, measure TEXT, source TEXT,
 PRIMARY KEY(family,customer,sku,measure,day,source)) WITHOUT ROWID;
CREATE TABLE order_load_summary (family TEXT, order_type TEXT, outcome TEXT, lines INTEGER, tons REAL,
 PRIMARY KEY(family,order_type,outcome)) WITHOUT ROWID;
CREATE TABLE program_membership (family TEXT, customer TEXT, sku TEXT, program_type TEXT, source TEXT,
 PRIMARY KEY(family,customer,sku,program_type)) WITHOUT ROWID;
CREATE TABLE series (
 family TEXT, customer TEXT, sku TEXT, day TEXT, measure TEXT, tons REAL NOT NULL,
 PRIMARY KEY(family,customer,sku,measure,day)
) WITHOUT ROWID;
"""


class Store:
    def __init__(self, db):
        self.db = db
        self.products = set()
        # Grade -> grade type, filled from the order data before any product is stored.
        self.grade_types = {}
        self.review, self.review_details = [], {}
        self.order_review = Counter()
        self.source_review = []
        self.inventory_review = defaultdict(lambda: [0, 0.])

    def review_source(self, filename, rows):
        records = Counter(tuple(r.values()) for r in rows)
        self.source_review.append((filename, len(rows), len(records),
                                   sum(n - 1 for n in records.values()), 'retained; no reliable transaction key'))

    def review_order(self, family, source, customer, kind, original, target, status, candidates, tons):
        ident = (family, source, customer or '', kind, self.key(original), self.key(target), status,
                 '; '.join(candidates))
        self.order_review[(*ident, 'lines')] += 1
        self.order_review[(*ident, 'tons')] += max(tons or 0., 0.)

    def customer_review(self, matcher):
        # Name merges and suggestions for the family-specific Data Review folder.
        self.review += matcher.review
        self.review_details.update(matcher.review_details())
        merged = sum(1 for r in matcher.review if r["status"] in ("auto-merged", "approved"))
        suggested = len({r["alias"] for r in matcher.review if r["status"] == "suggested"})
        print(f"  {matcher.family}: {len(matcher.customers)} inventory customers ({merged} names merged, "
              f"{suggested} with suggested matches in Data Review)", flush=True)

    def key(self, dimensions):
        return key(dimensions)

    def series(self, family, customer, dimensions, day, measure, tons, source=None):
        sku = self.key(dimensions)
        if (not customer or not sku or measure not in MEASURES[family]
                or not math.isfinite(tons) or tons < 0):
            raise ValueError(f"Invalid observation for {family} / {customer} / {sku} / {day}")
        day = date.fromisoformat(str(day)).isoformat()
        ident = (family, customer, sku)
        if ident not in self.products:
            attrs = tuple(dimension(name, dimensions.get(name)) for name in DIMENSIONS)
            grade_type = self.grade_types.get((family, attrs[DIMENSIONS.index("grade")]), "")
            self.db.execute("INSERT OR IGNORE INTO products VALUES (" + ','.join('?' for _ in range(4 + len(DIMENSIONS))) + ")", ident + attrs + (grade_type,))
            self.products.add(ident)
        if source:
            self.db.execute("INSERT OR IGNORE INTO provenance VALUES (?,?,?,?,?,?)",
                            (*ident, day, measure, source))
        self.db.execute("""INSERT INTO series VALUES (?,?,?,?,?,?)
            ON CONFLICT(family,customer,sku,measure,day) DO UPDATE SET tons=tons+excluded.tons""",
                        (*ident, day, measure, float(tons)))


def finish_catalog(db):
    db.executescript("""
        CREATE TABLE catalog AS
        SELECT p.*, min(s.day) first_day, max(s.day) last_day,
               count(CASE WHEN s.measure='release' THEN 1 END) demand_days,
               max(CASE WHEN s.measure='inventory' THEN s.day END) inventory_day
        FROM products p JOIN series s USING(family,customer,sku)
        GROUP BY p.family,p.customer,p.sku;
        CREATE UNIQUE INDEX catalog_key ON catalog(family,customer,sku);
    """)
    for family in FAMILIES:
        if not db.execute("SELECT 1 FROM catalog WHERE family=? LIMIT 1", (family,)).fetchone():
            raise ValueError(f"No observations for {family}")


def summarize_orders(db, family, filename, summary):
    # summary: {(order type, outcome): [lines, tons]}, also printed for the person building.
    db.executemany("INSERT INTO order_load_summary VALUES (?,?,?,?,?)",
                   [(family, *k, n, t) for k, (n, t) in sorted(summary.items())])
    print(f"  {filename}:", flush=True)
    for (kind, outcome), (n, t) in sorted(summary.items()):
        print(f"    {kind or '(blank)':24} {outcome:40} {n:8,} lines {t:12,.1f} tons", flush=True)


def build_database(database, source=DATASET):
    from .dataset import load
    database.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(dir=database.parent, suffix=".sqlite")
    os.close(fd)
    tmp = Path(tmp_name)
    db = sqlite3.connect(tmp)
    try:
        db.executescript(SCHEMA)
        load(db, source)
        finish_catalog(db)
        export_master(db)
        db.commit()
        db.close()
        os.replace(tmp, database)
    finally:
        db.close()
        tmp.unlink(missing_ok=True)
