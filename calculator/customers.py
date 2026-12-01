# Customer name mapping: one name per real customer across inventory, order, price and freight files.
#
# The same customer is often spelled differently between exports ("EXAMPLE CUSTOMER" in inventory,
# "EXAMPLE CUSTOMER CORP" in orders; "EXAMPLE", "EXAMPLE INC", "EXAMPLE - BASESTOCK"). Every build:
#   1. applies approved/rejected rows from masters/customer_mapping.csv (people decide first);
#   2. merges names that are the same after normalising (case, punctuation, legal suffixes,
#      spacing between letters and digits, program tags such as "- BASESTOCK");
#   3. lists likely-but-unsafe matches as SUGGESTIONS (never applied automatically);
#   4. exposes the review for Data Review/<family>/customer_matching_review.csv.
# New customers in a future upload go through the same rules with no code change. To merge a
# suggestion, copy it into customer_mapping.csv with status "approved"; to stop an automatic
# merge, add the alias there with status "rejected".

import csv
import difflib
import re
from collections import defaultdict
from pathlib import Path

MASTERS = Path(__file__).with_name("masters")
MANUAL = MASTERS / "customer_mapping.csv"
FIELDS = ("family", "alias", "customer", "status", "note")

LEGAL = re.compile(r"\b(INC|INCORPORATED|LLC|L L C|CORP|CORPORATION|CO|COMPANY|LTD|LIMITED|LP|L P|"
                   r"S A|SA|S A DE C V|SA DE CV|DE C V|DE CV|PLC|GMBH|THE)\b")
# Program and stocking tags that describe how stock is held, not who the customer is.
# (PEFC) is a forest certification on the product line, not a different buyer. Other labels in
# parentheses - (DOM), (EXCH), (CANADA), (EXPORT) - are separate business segments and are kept.
TAGS = re.compile(r"\b(BASESTOCK|BASE STOCK|CPU ONLY|CONSIGNMENT|CONSIGNED|VMI|CMI|PEFC|FSC|SFI)\b")


def name_key(value):
    # Comparable form of a name: upper case, & -> AND, no punctuation, legal suffixes and
    # stocking tags removed, and "EXAMPLE" written like "EXAMPLE".
    text = " ".join(str(value or "").upper().replace("&", " AND ").split())
    text = re.sub(r"[^A-Z0-9 ]", " ", text)
    text = TAGS.sub(" ", LEGAL.sub(" ", " ".join(text.split())))
    text = " ".join(text.split())
    text = re.sub(r"\b(\d+) (?=[A-Z])", r"\1", text)       # EXAMPLE -> EXAMPLE
    return text


def read_manual():
    if not MANUAL.is_file():
        return []
    with MANUAL.open(newline="", encoding="utf-8") as f:
        rows = [{k: (r.get(k) or "").strip() for k in FIELDS} for r in csv.DictReader(f)]
    for r in rows:
        r["alias"], r["customer"] = r["alias"].upper(), r["customer"].upper()
        r["status"] = r["status"].lower()
        if r["status"] not in {"approved", "rejected"} or not r["alias"]:
            raise ValueError(f"customer_mapping.csv: each row needs an alias and status approved/rejected: {r}")
        if r["status"] == "approved" and not r["customer"]:
            raise ValueError(f"customer_mapping.csv: approved row for {r['alias']} needs a customer name")
    return rows


def build_mapping(family, names, order_weeks, inventory_tons):
    # names: every customer name seen for the family. Returns ({alias: canonical}, review rows).
    manual = [r for r in read_manual() if r["family"] in ("", family)]
    approved = {r["alias"]: r["customer"] for r in manual if r["status"] == "approved"}
    rejected = {r["alias"] for r in manual if r["status"] == "rejected"}
    names = set(names)

    # Group names that normalise to the same key, unless a person rejected that merge.
    groups = defaultdict(set)
    for name in names:
        groups[name if name in rejected else name_key(name) or name].add(name)

    def preferred(members):
        # The spelling used in the order data, then the one with most stock, then the shortest.
        return max(members, key=lambda n: (order_weeks.get(n, 0), inventory_tons.get(n, 0), -len(n), n))

    mapping, review = {}, []
    for key, members in groups.items():
        target = preferred(members)
        for name in members:
            mapping[name] = target
            if name != target:
                review.append(dict(family=family, alias=name, customer=target, status="auto-merged",
                                   note="same name after removing punctuation, legal suffixes and stock tags"))
    for alias, target in approved.items():
        if alias in names:
            mapping[alias] = target
            review.append(dict(family=family, alias=alias, customer=target, status="approved",
                               note="customer_mapping.csv"))
    for alias in rejected & names:
        review.append(dict(family=family, alias=alias, customer=alias, status="rejected",
                           note="kept separate by customer_mapping.csv"))

    # Suggestions: a name with stock but no orders that closely resembles a name with orders.
    canon = {mapping[n] for n in names}
    ordered = sorted(n for n in canon if order_weeks_total(n, mapping, order_weeks))
    keys = {n: name_key(n) for n in ordered}
    for name in sorted(canon):
        if order_weeks_total(name, mapping, order_weeks) or name in rejected or name in approved.values():
            continue
        if not inventory_total(name, mapping, inventory_tons):
            continue
        key = name_key(name)
        # "EXAMPLE CO - LOCATION" -> compare "EXAMPLE CO" too (a location after the dash).
        base = name_key(name.split(" - ")[0]) if " - " in name else key
        scored = []
        for other in ordered:
            ok = keys[other]
            ratio = difflib.SequenceMatcher(None, key, ok).ratio()
            words, other_words = key.split(), ok.split()
            shared = len(words) >= 1 and words[:2] == other_words[:2] and len(words[:2]) == 2
            if ratio >= 0.82 or shared or (len(base) >= 4 and (ok.startswith(base + " ") or base.startswith(ok + " "))):
                scored.append((ratio + (0.2 if shared else 0), other))
        for score, other in sorted(scored, reverse=True)[:3]:
            review.append(dict(family=family, alias=name, customer=other, status="suggested",
                               note=f"similar name (score {score:.2f}); has inventory but no orders - "
                                    "approve in customer_mapping.csv if it is the same customer"))
    return mapping, review


def order_weeks_total(name, mapping, order_weeks):
    return sum(w for n, w in order_weeks.items() if mapping.get(n) == name)


def inventory_total(name, mapping, inventory_tons):
    return sum(t for n, t in inventory_tons.items() if mapping.get(n) == name)



# Report rows that are not customers.
NOT_CUSTOMERS = {"", "-", "0", "NAN", "(BLANK)", "GRAND TOTAL", "GRAND TOTAL IN TONS"}


def clean(value):
    return " ".join(str(value or "").upper().split())


class InventoryCustomers:
    # Map source names to accepted inventory customers; keep uncertain names in the review.

    def __init__(self, family, inventory, orders):
        from datetime import date
        weeks, stock = defaultdict(set), defaultdict(lambda: defaultdict(float))
        for name, day, tons in orders:
            if clean(name) not in NOT_CUSTOMERS and tons and tons > 0:
                weeks[clean(name)].add(date.fromisoformat(day).isocalendar()[:2])
        for name, day, tons in inventory:
            if clean(name) not in NOT_CUSTOMERS:
                stock[clean(name)][day] += tons or 0.
        self.order_weeks = {n: len(w) for n, w in weeks.items()}
        # Each name's own latest snapshot: report dates differ between customers.
        self.inventory_tons = {n: days[max(days)] for n, days in stock.items()}
        names = set(self.order_weeks) | set(self.inventory_tons)
        self.mapping, self.review = build_mapping(family, names, self.order_weeks, self.inventory_tons)
        # An approved alias may name any spelling of its customer; follow it to that customer's name.
        for alias, target in self.mapping.items():
            seen = {alias}
            while self.mapping.get(target, target) != target and target not in seen:
                seen.add(target)
                target = self.mapping[target]
            self.mapping[alias] = target
        self.family = family
        self.customers = {self.mapping[n] for n in stock}
        self.by_key = {}
        for alias, target in self.mapping.items():
            self.by_key.setdefault(name_key(alias), target)
        for row in read_manual():
            if row["family"] in ("", family) and row["status"] == "approved":
                self.by_key[name_key(row["alias"])] = self.mapping.get(row["customer"], row["customer"])
        self.cache = {}

    def __call__(self, name):
        if name not in self.cache:
            text = clean(name)
            target = None if text in NOT_CUSTOMERS else (self.mapping.get(text) or self.by_key.get(name_key(text)))
            self.cache[name] = target if target in self.customers else None
        return self.cache[name]

    def review_details(self):
        names = set(self.order_weeks) | set(self.inventory_tons)
        return {(self.family, n): {"weeks": self.order_weeks.get(n, 0), "tons": self.inventory_tons.get(n, 0.)}
                for n in names}
