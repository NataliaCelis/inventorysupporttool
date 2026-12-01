# Resolve both product families' mill aliases through the shared master.

import csv
from pathlib import Path

MASTER = Path(__file__).with_name("masters") / "mill_mapping.csv"


def mappings():
    result = {}
    with MASTER.open(newline="") as source:
        for row in csv.DictReader(source):
            alias = row["alias"].strip().upper()
            city = row["city"].strip().upper()
            state = row["state"].strip().upper()
            if not alias or not city or len(state) != 2:
                raise ValueError("Mill master requires an alias, city and two-letter state.")
            destination = f"{city}, {state}"
            if alias in result and result[alias] != destination:
                raise ValueError(f"Conflicting mill mapping for {alias}")
            result[alias] = destination
    return result


def resolve(value, crosswalk=None):
    clean = " ".join(str(value or "").strip().upper().split()).removeprefix("MILL-")
    code, _, description = clean.partition(" - ")
    crosswalk = mappings() if crosswalk is None else crosswalk
    # Paperboard shipping points name a mill as e.g. "MAHRT MILL".
    return (crosswalk.get(code) or crosswalk.get(description)
            or crosswalk.get(code.removesuffix(" MILL")))
