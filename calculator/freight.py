# Freight $/ton per customer from the Best Freight Report, matched lane by lane.
#
# A customer's freight is built from its actual flows: (shipped from, shipped to, tons).
#   Paperboard: Y47 release lines only - the warehouse -> customer leg that freight is charged on.
#               The mill -> warehouse (Y46 replenishment) leg is never priced.
#   Containerboard: Best Freight lists only mill -> customer ship-to lanes, so the producing mill ->
#               ship-to short name of reconciled inventory (CFR Backup) is used.
#
# Matching one flow to the Best Freight Report:
#   1. Destination: Best Freight's "Ship To Short Name / Destination Name" compared after case,
#      spacing and punctuation clean-up ONLY. Labels such as (PEFC), MEXICO or (DOM) are kept,
#      because they are different plants or warehouses.
#   2. Origin: the shipping point resolved to a Best Freight origin city (mill master, a
#      "CITY, ST" in its name, a unique city word, or masters/shipping_point_mapping.csv).
#   3. Facility Type describes the ORIGIN: "CONSUMER WAREHOUSE" rows ship from a warehouse,
#      "CONSUMER MILL" (and CONTAINERBOARD MILL / CONVERTER) rows ship from the mill. A flow uses
#      the rows of its own origin type.
#   4. Best Freight is the cheapest lane: each row's rate is LCM #1 CPT (least-cost mode), and
#      where one destination location still has several rows, the cheapest is used.
#   5. One destination name can be several real locations (Example Customer is Chester, VA
#      and Reidsville, NC). Their cheapest rates are combined in proportion to the tons each
#      location actually received in the last 120 days ("Most Shipped Tons - 120 Days"); only
#      when no location has recent volume do they count equally.
# With a known origin only that origin's rows are used ("exact"). If the origin is unknown or has
# no lane to the destination, every origin's rows to the destination are weighted by volume
# ("destination volume"), which is reported as such. Every flow and its candidates are written to
# Data Review/<family>/freight_lane_review.csv.

import csv
import re
from collections import defaultdict
from pathlib import Path

from .costs import norm, number, rows
from .mills import mappings, resolve
from .sites import site_type

FILE = "Best Freight Report - 2026-08-31.xlsx"
DEST_COLUMN = "Customer Ship To Short Name (CBM) / Destination Name (Consumer)"
POINTS = Path(__file__).with_name("masters") / "shipping_point_mapping.csv"
EXACT = "Best Freight lane from the shipping point (volume-weighted across destination locations)"
BY_DEST = "Best Freight lanes into the destination from all origins (volume-weighted; origin unknown)"
LEGAL = re.compile(r"\b(INC|INCORPORATED|LLC|L L C|CORP|CORPORATION|CO|COMPANY|LTD|LIMITED|LP|L P)\b")


def destination_key(value):
    # Strict comparison for freight destinations: case, punctuation and legal suffixes only.
    text = re.sub(r"[^A-Z0-9 ]", " ", " ".join(str(value or "").upper().replace("&", " AND ").split()))
    return " ".join(LEGAL.sub(" ", " ".join(text.split())).split())


def create_flow_table(db):
    db.execute("""CREATE TABLE IF NOT EXISTS freight_flow (family TEXT, customer TEXT, measure TEXT,
        origin TEXT, shipto TEXT, tons REAL)""")


def lanes(path):
    # Every usable Best Freight row: origin city, destination key, location, facility, rate, volume.
    out = []
    for r in rows(path, "Best Freight"):
        origin = re.sub(r"\s*,\s*", ", ", norm(r.get("Origin City, St")))
        dest = norm(r.get(DEST_COLUMN))
        # Best Freight's least-cost mode; Preferred Mode only when no LCM #1 rate is given.
        rate = number(r.get("LCM #1 CPT"))
        if rate is None or rate <= 5:
            rate = number(r.get("Preferred Mode CPT"))
        if not (origin and dest and rate and rate > 0):
            continue
        out.append(dict(origin=origin, dest=dest, key=destination_key(dest),
                        location=norm(r.get("Destination Location ID")),
                        city=re.sub(r"\s*,\s*", ", ", norm(r.get("Destination City, St"))),
                        facility=norm(r.get("Facility Type")), rate=rate,
                        volume=number(r.get("Most Shipped Tons - 120 Days")) or 0.))
    return out


def point_overrides():
    if not POINTS.is_file():
        return {}
    with POINTS.open(newline="", encoding="utf-8") as f:
        return {norm(r["shipping_point"]): re.sub(r"\s*,\s*", ", ", norm(r["origin_city"]))
                for r in csv.DictReader(f) if r.get("shipping_point") and r.get("origin_city")}


def origin_resolver(origins):
    # Shipping point name -> Best Freight origin "CITY, ST", or None when it cannot be told.
    crosswalk, overrides = mappings(), point_overrides()
    cities = defaultdict(set)
    for o in origins:
        cities[o.split(",")[0].strip()].add(o)

    def resolve_point(point):
        point = norm(point)
        if not point:
            return None, "no shipping point"
        if point in overrides:
            return overrides[point], "shipping_point_mapping.csv"
        if point in origins:
            return point, "origin city"
        mill = resolve(point, crosswalk)
        if mill in origins:
            return mill, "mill master"
        stated = re.search(r"([A-Z][A-Z .'-]+),\s*([A-Z]{2})\b", point)
        if stated:
            city = f"{stated[1].split('-')[-1].strip()}, {stated[2]}"
            if city in origins:
                return city, "city in shipping point name"
        hits = {o for name, found in cities.items() if re.search(rf"\b{re.escape(name)}\b", point) for o in found}
        if len(hits) == 1:
            return hits.pop(), "city word in shipping point name"
        return None, "unknown origin"
    return resolve_point


def cheapest_by_location(candidates):
    # One row per destination location: its cheapest rate, with all of that location's volume.
    places = {}
    for c in candidates:
        key = c.get("location") or c.get("city") or id(c)
        place = places.setdefault(key, dict(c, volume=0.))
        place["volume"] += c["volume"]
        if c["rate"] < place["rate"]:
            place.update(rate=c["rate"], facility=c.get("facility"), origin=c.get("origin"))
    return list(places.values())


def blend(candidates):
    # Combine destination locations by the tons each really received; equal if none has volume.
    volume = sum(c["volume"] for c in candidates)
    if volume > 0:
        return sum(c["rate"] * c["volume"] for c in candidates) / volume, "120-day volume"
    return sum(c["rate"] for c in candidates) / len(candidates), "equal (no recent volume)"


ORIGIN_FACILITY = {"warehouse": {"CONSUMER WAREHOUSE"},
                   "production": {"CONSUMER MILL", "CONTAINERBOARD MILL", "CONVERTER"}}


def build(store, dataset, review=None):
    db = store.db
    create_flow_table(db)
    table = lanes(dataset / FILE)
    by_dest = defaultdict(list)
    for lane in table:
        by_dest[lane["key"]].append(lane)
    resolve_point = origin_resolver({lane["origin"] for lane in table})
    db.execute("""CREATE TABLE finance_freight (family TEXT, customer TEXT, rate REAL, exact_share REAL,
        source TEXT, PRIMARY KEY(family, customer)) WITHOUT ROWID""")

    # Containerboard flows: producing mill -> ship-to short name of reconciled inventory.
    crosswalk = mappings()
    for customer, mill, shipto, tons in db.execute(
            "SELECT customer, mill, shipto, SUM(tons) FROM finance_ctb_origin GROUP BY 1,2,3"):
        db.execute("INSERT INTO freight_flow VALUES ('Containerboard',?,?,?,?,?)",
                   (customer, "inventory", resolve(mill, crosswalk) or mill, shipto, tons))

    flows = defaultdict(list)
    for family, customer, measure, origin, shipto, tons in db.execute(
            "SELECT family, customer, measure, origin, shipto, SUM(tons) FROM freight_flow GROUP BY 1,2,3,4,5"):
        flows[(family, customer)].append((measure, origin, shipto, tons or 0.))

    out, notes = [], []
    for (family, customer), legs in sorted(flows.items()):
        # Only the leg that delivers to the customer is priced (never mill -> warehouse).
        priced, exact = [], 0.
        for measure, origin, shipto, tons in (l for l in legs if l[0] in ("release", "inventory")):
            city, how = resolve_point(origin)
            keys = list(dict.fromkeys(filter(None, (destination_key(shipto), destination_key(customer)))))
            candidates, matched_on = [], ""
            for key in keys:
                if by_dest.get(key):
                    candidates, matched_on = by_dest[key], key
                    break
            chosen, method = [], "no Best Freight destination"
            if candidates:
                from_origin = [c for c in candidates if city and c["origin"] == city]
                chosen, method = (from_origin, EXACT) if from_origin else (candidates, BY_DEST)
                # Use the rows of the flow's own origin type (warehouse vs. mill) when they exist.
                kind = "production" if family == "Containerboard" else site_type(origin)
                typed = [c for c in chosen if c["facility"] in ORIGIN_FACILITY.get(kind, set())]
                chosen = cheapest_by_location(typed or chosen)
            rate, weighting = blend(chosen) if chosen else (None, "")
            if rate is not None and tons > 0:
                priced.append((tons, rate))
                exact += tons if method == EXACT else 0.
            notes.append(dict(family=family, customer=customer, measure=measure, shipping_point=origin,
                              origin_city=city or "", origin_rule=how, shipto=shipto, tons=round(tons, 3),
                              destination_matched=matched_on, method=method, weighting=weighting,
                              rate=round(rate, 4) if rate is not None else "",
                              locations=len({c["location"] for c in chosen}),
                              lanes="; ".join(f"{c['origin']} -> {c['city']} [{c['facility']}] "
                                              f"${c['rate']:.2f} @ {c['volume']:,.0f} t"
                                              for c in sorted(chosen, key=lambda c: -c["volume"]))))
        weight = sum(t for t, _ in priced)
        if weight <= 0:
            continue
        rate = sum(t * r for t, r in priced) / weight
        share = exact / weight
        out.append((family, customer, rate, share, EXACT if share >= 0.5 else BY_DEST))
    db.executemany("INSERT INTO finance_freight VALUES (?,?,?,?,?)", out)
    if review is not None:
        write_review(Path(review) / "freight_lane_review.csv", notes)
    families = {f for f, _ in flows}
    print(f"  Best Freight: {len(table):,} lane rows; freight rates for {len(out):,} of "
          f"{len(flows):,} customers ({', '.join(sorted(families))})", flush=True)


def write_review(path, notes):
    path.parent.mkdir(parents=True, exist_ok=True)
    fields = ["family", "customer", "measure", "shipping_point", "origin_city", "origin_rule", "shipto",
              "tons", "destination_matched", "method", "weighting", "rate", "locations", "lanes"]
    with path.open("w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=fields, lineterminator="\n")
        writer.writeheader()
        writer.writerows(sorted(notes, key=lambda n: (n["customer"], -n["tons"])))
