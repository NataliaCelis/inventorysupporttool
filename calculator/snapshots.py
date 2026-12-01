# Check the development data-lake schema without using sampled volumes in metrics.

from contextlib import closing
from openpyxl import load_workbook

SNAPSHOTS = {
    "inventory_snapshot.xlsx": {"inventoryid", "snapshot_date", "grade", "weight", "weight_uom",
                               "program_name", "current_sales_order", "roll_width", "sheet_width",
                               "sheet_length", "roll_diameter", "pd_caliper", "product_id"},
    "som_sales_order_header_snapshot.xlsx": {"soh_order_header_id", "grade_code", "shipto_id",
                                              "soh_order_dt", "soh_deliver_on_dt"},
}


def verify(directory):
    for filename, required in SNAPSHOTS.items():
        with closing(load_workbook(directory / filename, read_only=True, data_only=True)) as book:
            data = iter(book.active.values)
            fields = next(data)
            missing = required.difference(fields)
            if missing:
                raise ValueError(f"{filename} is missing {', '.join(sorted(missing))}")
            count = sum(any(value is not None for value in row) for row in data)
            if not count:
                raise ValueError(f"No records in {filename}")
            print(f"{filename}: {count} records, {len(fields)} columns, required fields verified.")
