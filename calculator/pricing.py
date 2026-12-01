# Selling prices per ton for valuing inventory, with clearly labelled estimates.
#
# Each lookup returns (price, kind). Kinds, best first:
#   "actual"   - this customer's price for this product, in the production month or earlier
#   "product"  - ESTIMATE: this customer's price for this product from another month
#   "customer" - ESTIMATE: this customer's average price across its products
#   "family"   - ESTIMATE: average price across all customers in the product family
# Paperboard prices are keyed by commercial parent and a 4-letter price grade whose last two
# letters are the inventory grade (e.g. RGDW -> DW). Inventory names are matched to parents by
# whole leading words after dropping punctuation and legal suffixes (Example Customer - Location -> Example Customer).

import bisect
import re
from collections import defaultdict
from datetime import date, timedelta

ESTIMATE_KINDS = ("product", "customer", "family")
PB_ALIASES = {}
SUFFIX = re.compile(r"\b(INC|LLC|L L C|CORP|CORPORATION|CO|COMPANY|LTD|LP|L P|S A|SA|USA|US|THE)\b")
_CACHE = {}


def name_key(value):
    # Shared with the customer mapping, so names are compared the same way everywhere.
    from .customers import name_key as shared
    return shared(value)


class Series:
    # Monthly value/tons for one product, answering "this month" and "up to this month" quickly.
    def __init__(self):
        self.by_month = defaultdict(lambda: [0., 0.])

    def add(self, month, value, tons):
        entry = self.by_month[month]
        entry[0] += value
        entry[1] += tons

    def freeze(self):
        self.months = sorted(m for m, (_, t) in self.by_month.items() if t > 0)
        self.prefix, value, tons = [], 0., 0.
        for m in self.months:
            value += self.by_month[m][0]
            tons += self.by_month[m][1]
            self.prefix.append((value, tons))
        self.total = (value / tons) if tons else None
        return self

    def at(self, month):
        v, t = self.by_month.get(month, (0., 0.))
        return v / t if t > 0 else None

    def through(self, month):
        i = bisect.bisect_right(self.months, month)
        if not i:
            return None
        v, t = self.prefix[i - 1]
        return v / t if t else None


class Prices:
    def __init__(self, db, family):
        self.family = family
        self.products, self.customers = defaultdict(Series), defaultdict(Series)
        everything = Series()
        if family == "Paperboard":
            rows = db.execute("SELECT customer, grade, '', month, gross_sales, tons FROM finance_pb_price")
        else:
            rows = db.execute("SELECT customer, grade, width, month, price_tons, tons FROM finance_ctb_price")
        for customer, grade, width, month, value, tons in rows:
            if not tons or tons <= 0 or value is None or value <= 0:
                continue
            self.products[(customer, grade, width or "")].add(month, value, tons)
            self.customers[customer].add(month, value, tons)
            everything.add(month, value, tons)
        for series in (*self.products.values(), *self.customers.values()):
            series.freeze()
        self.family_price = everything.freeze().total
        self.parent_keys = {name_key(c): c for c in self.customers}
        self.grades = defaultdict(set)
        for customer, grade, _ in self.products:
            self.grades[customer].add(grade)
        self._parents = {}

    @classmethod
    def get(cls, db, family):
        path = db.execute("PRAGMA database_list").fetchone()[2]
        import os
        key = (path, os.path.getmtime(path) if path else 0, family)
        if key not in _CACHE:
            if len(_CACHE) > 4:
                _CACHE.clear()
            _CACHE[key] = cls(db, family)
        return _CACHE[key]

    def parent(self, customer):
        # The price-file customer for an inventory customer, or None.
        if customer in self._parents:
            return self._parents[customer]
        found = None
        if customer in self.customers:
            found = customer
        elif self.family == "Paperboard":
            alias = PB_ALIASES.get(customer)
            key = name_key(customer)
            if alias in self.customers:
                found = alias
            elif key in self.parent_keys:
                found = self.parent_keys[key]
            else:
                # Longest parent name that is a whole-word prefix of the customer name.
                hits = [k for k in self.parent_keys if key.startswith(k + " ")]
                if hits:
                    found = self.parent_keys[max(hits, key=len)]
        self._parents[customer] = found
        return found

    def product_series(self, parent, grade, width):
        if self.family == "Containerboard":
            series = self.products.get((parent, grade, width or ""))
            return [series] if series else []
        exact = self.products.get((parent, grade, ""))
        if exact:
            return [exact]
        code = (grade or "")[:2]
        return [self.products[(parent, g, "")] for g in self.grades.get(parent, ())
                if len(g) == 4 and g[-2:] == code]

    def lookup(self, customer, grade, width, snapshot, age_days):
        month = (date.fromisoformat(snapshot) - timedelta(days=age_days or 0)).strftime("%Y-%m")
        parent = self.parent(customer)
        series = self.product_series(parent, grade, width) if parent else []
        if series:
            for pick in (lambda s: s.at(month), lambda s: s.through(snapshot[:7])):
                values = [(pick(s), s) for s in series]
                values = [(v, s) for v, s in values if v]
                if values:
                    return sum(v for v, _ in values) / len(values), "actual"
            totals = [s.total for s in series if s.total]
            if totals:
                return sum(totals) / len(totals), "product"
        if parent and self.customers[parent].total:
            return self.customers[parent].total, "customer"
        if self.family_price:
            return self.family_price, "family"
        return None, None
