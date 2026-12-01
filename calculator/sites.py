# What kind of site a shipping point or ship-to is: a production site (mill, converter,
# extruder) or a warehouse. The order flows depend on it:
#   customer demand  = warehouse  -> customer
#   replenishment    = production -> warehouse
#   freight          = the warehouse -> customer leg only
# Names decide most cases. masters/shipping_point_mapping.csv overrides any shipping point
# (site_type "warehouse" or "production") and gives numeric shipping-point codes a name.

import csv
import re
from pathlib import Path

from .costs import norm
from .mills import mappings, resolve

POINTS = Path(__file__).with_name("masters") / "shipping_point_mapping.csv"
PRODUCTION = re.compile(r"\b(MILL|CONVERTER|EXTRUDER|PAPER MACHINE)\b")
# Ship-tos that are warehouses. Checked against SW's "Manufacturing Order to Warehouse" flag in
# PPB Warehouse Replenishment.csv (2026): with mill/converter origins it agrees on 99.96% of tons.
# Words like LOGISTICS or DISTRIBUTION are left out: SW does not treat those ship-tos as warehouses.
WAREHOUSE = re.compile(r"WAREHOUSE|\bWHSE\b|\bWHS\b|\bRDC\b")
_cache = {}


def overrides():
    if "rows" not in _cache:
        rows = {}
        if POINTS.is_file():
            with POINTS.open(newline="", encoding="utf-8") as f:
                for r in csv.DictReader(f):
                    point = norm(r.get("shipping_point"))
                    if point:
                        rows[point] = {k: (r.get(k) or "").strip() for k in ("origin_city", "site_type", "note")}
        _cache["rows"] = rows
    return _cache["rows"]


def site_type(point):
    # "production", "warehouse", or "unknown" (no name at all) for a shipping point.
    point = norm(point)
    if not point:
        return "unknown"
    told = overrides().get(point, {}).get("site_type", "").lower()
    if told in ("production", "warehouse"):
        return told
    if PRODUCTION.search(point) or resolve(point, mappings()):
        return "production"
    return "warehouse"


def is_warehouse(name):
    # A ship-to that is a warehouse (the destination of a replenishment move).
    return bool(WAREHOUSE.search(norm(name)))
