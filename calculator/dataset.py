# Read validated, typed CSV tables from Dataset; source workbooks belong to preparation only.

import csv
import hashlib
import json
import math
from pathlib import Path

FAMILIES = ('Containerboard', 'Paperboard')
TABLE_FILES = {
    'products': 'sku_master.csv', 'provenance': 'sources.csv',
    'order_load_summary': 'order_load_summary.csv', 'program_membership': 'program_membership.csv',
    'series': 'order_activity.csv', 'finance_age': 'inventory_age_detail.csv',
    'finance_lane_age': 'inventory_locations.csv', 'finance_ctb_origin': 'mill_inventory_reference.csv',
    'finance_pb_route': 'replenishment_routes.csv', 'finance_ctb_price': 'selling_prices.csv',
    'finance_pb_price': 'selling_prices.csv', 'ppb_unresolved': 'unresolved_activity.csv',
    'ctb_unresolved': 'unresolved_activity.csv', 'finance_freight': 'freight_rates.csv',
}


def fingerprint(path):
    digest = hashlib.sha256()
    with Path(path).open('rb') as source:
        for chunk in iter(lambda: source.read(1 << 20), b''):
            digest.update(chunk)
    return digest.hexdigest()


def validate(directory):
    directory = Path(directory).resolve()
    for family in FAMILIES:
        path = directory / family / 'manifest.json'
        if not path.is_file():
            raise ValueError(f'Missing {path}. Run python -m calculator prepare first.')
        manifest = json.loads(path.read_text())
        if manifest.get('format') != 1 or manifest.get('family') != family:
            raise ValueError(f'Invalid prepared manifest: {path}')
        filenames = [entry['file'] for entry in manifest['tables']]
        required = {'sku_master.csv', 'sources.csv', 'order_activity.csv', 'inventory_history.csv',
                    'inventory_age_detail.csv', 'inventory_locations.csv', 'selling_prices.csv',
                    'freight_rates.csv', 'order_load_summary.csv', 'program_membership.csv',
                    'unresolved_activity.csv', 'mill_inventory_reference.csv' if family == 'Containerboard'
                    else 'replenishment_routes.csv'}
        if set(filenames) != required or len(filenames) != len(required):
            raise ValueError(f'Prepared manifest is missing or repeats tables: {path}')
        for entry in manifest['tables']:
            filename, table = entry['file'], entry['table']
            if table not in TABLE_FILES or (filename != TABLE_FILES[table]
                                            and not (table == 'series' and filename == 'inventory_history.csv')):
                raise ValueError(f'Unexpected prepared table: {filename}')
            file = directory / family / filename
            if not file.is_file() or fingerprint(file) != entry['sha256']:
                raise ValueError(f'Prepared file differs from its manifest: {file}. Run preparation again.')
    return directory


def load(db, directory):
    directory = validate(directory)
    for family in FAMILIES:
        manifest = json.loads((directory / family / 'manifest.json').read_text())
        for entry in manifest['tables']:
            table = entry['table']
            if not db.execute('SELECT 1 FROM sqlite_master WHERE type=\'table\' AND name=?', (table,)).fetchone():
                db.execute(entry['schema'])
            info = db.execute(f'PRAGMA table_info({table})').fetchall()
            columns = [row[1] for row in info]
            if columns != entry['columns']:
                raise ValueError(f'Prepared schema differs: {family}/{entry["file"]}')
            count = 0
            with (directory / family / entry['file']).open(encoding='utf-8', newline='') as source:
                reader = csv.reader(source)
                if next(reader) != columns:
                    raise ValueError(f'Unexpected columns: {entry["file"]}')
                batch = []
                for row in reader:
                    if len(row) != len(info):
                        raise ValueError(f'Incomplete CSV record: {entry["file"]}')
                    record = []
                    for value, col in zip(row, info):
                        if value == '' and col[2] in ('REAL', 'INTEGER'):
                            value = None
                        elif col[2] == 'REAL':
                            value = float(value)
                            if not math.isfinite(value):
                                raise ValueError(f'Nonfinite number: {entry["file"]}')
                        elif col[2] == 'INTEGER':
                            value = int(value)
                        record.append(value)
                    if 'family' in columns and record[columns.index('family')] != family:
                        raise ValueError(f'Incorrect family: {entry["file"]}')
                    batch.append(record)
                    count += 1
                    if len(batch) == 5000:
                        db.executemany(f'INSERT INTO {table} VALUES ({",".join("?" for _ in columns)})', batch)
                        batch.clear()
                db.executemany(f'INSERT INTO {table} VALUES ({",".join("?" for _ in columns)})', batch)
            if count != entry['rows']:
                raise ValueError(f'Prepared row count differs: {entry["file"]}')
        print(f'Loaded {family} prepared tables.', flush=True)
    for table, columns in [('series', 'family,customer,measure,day,sku'),
                           ('finance_age', 'family,customer,sku,day'),
                           ('finance_lane_age', 'family,customer,sku,day'),
                           ('finance_ctb_price', 'customer,grade,width,month,shipto')]:
        db.execute(f'CREATE INDEX {table}_lookup ON {table}({columns})')
    check(db)


def check(db):
    if db.execute('SELECT 1 FROM series WHERE tons<0 OR tons IS NULL LIMIT 1').fetchone():
        raise ValueError('Inventory and order quantities must be nonnegative.')
    mismatch = db.execute('''SELECT s.family,s.customer,s.sku,s.day FROM series s LEFT JOIN
        (SELECT family,customer,sku,day,SUM(tons) tons FROM finance_age GROUP BY 1,2,3,4) a
        USING(family,customer,sku,day) WHERE s.measure='inventory'
        AND (a.tons IS NULL OR ABS(s.tons-a.tons)>0.00001) LIMIT 1''').fetchone()
    if mismatch:
        raise ValueError(f'Inventory does not reconcile to its age detail: {tuple(mismatch)}')
    if db.execute('''SELECT 1 FROM series s LEFT JOIN products p USING(family,customer,sku)
                     WHERE p.sku IS NULL LIMIT 1''').fetchone():
        raise ValueError('An observation has no SKU master record.')
