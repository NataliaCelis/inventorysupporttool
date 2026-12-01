# Shared product identity rules and a customer-independent SKU master.

import csv
import io
import json
import math
from collections import defaultdict
from decimal import Decimal, InvalidOperation
from pathlib import Path

MASTER_DIR = Path(__file__).with_name("masters")
RULES = json.loads((MASTER_DIR / "sku_rules.json").read_text())
DIMENSIONS = tuple(RULES["key_order"])


def dimension(name, value):
    if value is None:
        return ""
    value = str(value).strip()
    if value.lower() in RULES["missing_values"]:
        return ""
    try:
        numeric = Decimal(value)
        if not numeric.is_finite() or numeric == 0:
            return ""
        if name not in RULES["text_dimensions"]:
            return format(numeric.normalize(), "f")
    except InvalidOperation:
        pass
    return value.upper()


def measurement(value, factor=1):
    # Excel exports identical measurements as e.g. 60 and 60.00000000000001.
    try:
        number = float(str(value).replace(",", "").replace('"', "").strip()) * factor
    except (TypeError, ValueError):
        return ""
    return format(number, ".12g") if math.isfinite(number) and number > 0 else ""


def key(dimensions):
    return " | ".join(f"{name}={value}" for name in DIMENSIONS
                      if (value := dimension(name, dimensions.get(name))))


def complete(family, values):
    # Every SKU field the family's definition requires is present.
    return all(values[field] for field in RULES["forms"][family]["Roll"])


def form(family, values):
    return "Roll" if complete(family, values) else "Unknown"


class OrderSkuMatcher:
    # Match source identities exactly; absent dimensions are not wildcards.
    def __init__(self, family, inventory):
        self.family = family
        self.manual = {}
        path = MASTER_DIR / 'sku_aliases.csv'
        if path.is_file():
            with path.open(encoding='utf-8', newline='') as source:
                for row in csv.DictReader(source):
                    if row['family'] == family:
                        if row['status'] not in ('approved', 'rejected'):
                            raise ValueError('SKU aliases must have status approved or rejected.')
                        self.manual[(row['customer'], row['source_sku'])] = row
        self.exact = defaultdict(dict)
        for customer, attrs in inventory:
            if not customer or not complete(family, attrs):
                continue
            self.exact[customer][key(attrs)] = attrs

    def resolve(self, customer, attrs):
        if not complete(self.family, attrs):
            return attrs, 'incomplete', []
        manual = self.manual.get((customer, key(attrs)))
        if manual:
            if manual['status'] == 'rejected':
                return attrs, 'alias rejected in SKU master', []
            target = self.exact[customer].get(manual['target_sku'])
            if target is None:
                raise ValueError(f"Approved SKU alias has no inventory target: {manual}")
            if key(target) != key(attrs):
                raise ValueError('SKU aliases cannot combine different product attributes.')
            return target, 'approved SKU alias', [key(target)]
        if key(attrs) in self.exact[customer]:
            return attrs, 'exact', [key(attrs)]
        return attrs, 'no inventory SKU match', []


def export_master(db):
    target = MASTER_DIR / "sku_master.csv"
    rows = db.execute("SELECT DISTINCT family,sku,grade_type," + ",".join(DIMENSIONS) +
                      " FROM products ORDER BY family,sku")
    buffer = io.StringIO()
    writer = csv.writer(buffer, lineterminator="\n")
    writer.writerow(["family", "sku", "grade_type", *DIMENSIONS])
    writer.writerows(rows)
    content = buffer.getvalue().encode("utf-8")
    # Leave an unchanged master untouched so a rebuild does not mark it modified.
    if target.is_file() and target.read_bytes() == content:
        return
    temporary = target.with_suffix(".tmp")
    temporary.write_bytes(content)
    temporary.replace(target)
