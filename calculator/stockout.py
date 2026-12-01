# Value historical weekly shortages using the supplied lost-sale exercise assumptions.

import json
from math import fsum, isfinite
from pathlib import Path

ASSUMPTIONS = json.loads((Path(__file__).with_name("masters") / "stockout_assumptions.json").read_text())
MARGIN = ASSUMPTIONS["profit_margin"]
PRICES = ASSUMPTIONS["sales_value_per_ton"]
if not isfinite(MARGIN) or not 0 <= MARGIN <= 1:
    raise ValueError("Stockout profit margin must be between 0 and 1.")
if not all(isfinite(price) and price >= 0 for price in PRICES.values()):
    raise ValueError("Stockout sales values must be finite and nonnegative.")


def estimate(family, weekly_demand, inventory, weeks=1):
    # Average positive shortages across all eligible observed periods (weeks, or n-week
    # replenishment periods when `weeks` > 1, so the result is per replenishment period).
    rate = PRICES[family] * MARGIN
    result = dict(expected_shortage_tons=None, expected_loss=None, loss_per_ton=rate,
                  sales_value_per_ton=PRICES[family], profit_margin=MARGIN,
                  observation_count=len(weekly_demand), period="week" if weeks == 1 else f"{weeks} weeks", weeks=weeks, source=ASSUMPTIONS["source"])
    if inventory is None or not len(weekly_demand):
        return result
    if not isfinite(inventory) or inventory < 0:
        raise ValueError("Inventory must be finite and nonnegative.")
    if any(not isfinite(value) or value < 0 for value in weekly_demand):
        raise ValueError("Weekly demand must be finite and nonnegative.")
    shortage = fsum(max(float(value) - inventory, 0) for value in weekly_demand) / len(weekly_demand)
    result.update(expected_shortage_tons=shortage, expected_loss=shortage * rate)
    return result
