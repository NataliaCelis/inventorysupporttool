# Prepare auditable model inputs from repository-local raw exports.

import csv
import json
import sqlite3
import tempfile
from collections import defaultdict
from datetime import date, datetime, timezone
from pathlib import Path

from . import containerboard, costs, freight, paperboard
from .dataset import TABLE_FILES, check, fingerprint
from .store import DATASET, RAW, ROOT, SCHEMA, Store

REVIEW = ROOT / 'Data Review'


def write_csv(path, columns, rows):
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open('w', encoding='utf-8', newline='') as output:
        writer = csv.writer(output, lineterminator='\n')
        writer.writerow(columns)
        count = 0
        for row in rows:
            writer.writerow(row)
            count += 1
    return count


def review_orders(store, family, review):
    if store.inventory_review:
        write_csv(review / 'inventory_load_summary.csv',
                  ['day', 'customer', 'source', 'program_type', 'outcome', 'program_basis', 'rows', 'tons'],
                  ((*key, *values) for key, values in sorted(store.inventory_review.items())))
    write_csv(review / 'source_quality.csv',
              ['source', 'rows', 'distinct_rows', 'identical_looking_extra_rows', 'duplicate_policy'], store.source_review)
    columns = ['family', 'source', 'customer', 'order_type', 'source_sku', 'model_sku',
               'status', 'candidates', 'lines', 'tons']
    identities = {k[:-1] for k in store.order_review}
    write_csv(review / 'sku_matching_review.csv', columns,
              ((*k, store.order_review[(*k, 'lines')], store.order_review[(*k, 'tons')])
               for k in sorted(identities)))
    # Family reviews remain separate so either notebook can be run independently.
    write_csv(review / 'customer_matching_review.csv',
              ['family', 'alias', 'customer', 'status', 'note'],
              ([r.get(k, '') for k in ['family', 'alias', 'customer', 'status', 'note']]
               for r in store.review))


def review_customers(db, family, review):
    db.row_factory = sqlite3.Row
    all_rows = db.execute('SELECT customer,sku,day,measure,tons FROM series WHERE family=?', (family,)).fetchall()
    inventory, activity = defaultdict(lambda: defaultdict(float)), defaultdict(list)
    latest = {}
    for row in all_rows:
        c, sku, day, measure, tons = row
        if measure == 'inventory':
            inventory[(c, day)][sku] += tons
            latest[c] = max(day, latest.get(c, day))
        elif tons > 0:
            activity[(c, sku, measure)].append((day, tons))
    records = []
    today = date.today().isoformat()
    for c, day in sorted(latest.items()):
        positions = inventory[(c, day)]
        total = sum(positions.values())
        matched = recent = 0.
        for sku, tons in positions.items():
            releases = [(d, t) for d, t in activity[(c, sku, 'release')] if d <= today]
            if releases:
                matched += tons
                if (date.today() - date.fromisoformat(max(d for d, _ in releases))).days <= 90:
                    recent += tons
        release_tons = sum(t for (customer, _, m), rows in activity.items() if customer == c and m == 'release'
                           for d, t in rows if d <= today)
        replenishment = sum(t for (customer, _, m), rows in activity.items() if customer == c and m == 'replenishment'
                            for d, t in rows if d <= today)
        records.append((c, day, total, matched, recent, matched / total if total else 0,
                        release_tons, replenishment))
    write_csv(review / 'customer_coverage.csv',
              ['customer', 'inventory_day', 'current_tons', 'tons_with_release_history',
               'tons_with_release_in_last_90_days', 'release_match_share', 'release_tons', 'replenishment_tons'], records)
    # Duplicate-looking rows without transaction identifiers are retained, not assumed duplicate.
    return records


def replenishment_comparison(raw, review):
    from .customers import name_key
    totals = defaultdict(lambda: [0, 0.])
    for filename, width in [(paperboard.ORDERS, 'Roll Width "'), (paperboard.REPLENISHMENT, 'Roll Width')]:
        for r in paperboard.csv_rows(raw / filename):
            if costs.norm(r['Req. Type']) != 'Y46':
                continue
            month = datetime.strptime(r['Sales Order Creation Date'].strip(), '%m/%d/%Y').strftime('%Y-%m')
            key = (filename, name_key(r['Sold-To Name']), costs.norm(r['Grade']),
                   r['Caliper'], r[width], month)
            totals[key][0] += 1
            totals[key][1] += costs.number(r['Loaded Net Wt - Tons']) or 0.
    write_csv(review / 'replenishment_source_comparison.csv',
              ['source', 'customer_key', 'source_grade', 'caliper', 'width', 'month', 'lines', 'tons'],
              ((*key, *v) for key, v in sorted(totals.items())))


def prepare(family, raw=RAW, dataset=DATASET, review=REVIEW):
    if family not in ('Containerboard', 'Paperboard'):
        raise ValueError('Choose Containerboard or Paperboard.')
    raw, dataset, review = Path(raw), Path(dataset), Path(review) / family
    review.mkdir(parents=True, exist_ok=True)
    target = dataset / family
    target.mkdir(parents=True, exist_ok=True)
    adapter = containerboard if family == 'Containerboard' else paperboard
    print(f'Preparing {family} from {raw}', flush=True)
    with tempfile.TemporaryDirectory() as temporary:
        db = sqlite3.connect(Path(temporary) / 'preparation.sqlite3')
        try:
            db.executescript(SCHEMA)
            store = Store(db)
            adapter.prepare_sources(store, raw)
            if family == 'Paperboard':
                costs.prepare_sources(store, raw)
            freight.build(store, raw, review)
            # Collapse additive cohorts to their real grain, never discard order quantities.
            for table in ('finance_age', 'finance_lane_age', 'finance_ctb_origin', 'finance_pb_route'):
                columns = [r[1] for r in db.execute(f'PRAGMA table_info({table})')]
                groups = [c for c in columns if c != 'tons']
                db.execute(f'CREATE TEMP TABLE combined AS SELECT {",".join(groups)},SUM(tons) tons FROM {table} GROUP BY {",".join(groups)}')
                db.execute(f'DELETE FROM {table}')
                db.execute(f'INSERT INTO {table} ({",".join(groups)},tons) SELECT * FROM combined')
                db.execute('DROP TABLE combined')
            check(db)
            review_orders(store, family, review)
            review_customers(db, family, review)
            if family == 'Paperboard':
                replenishment_comparison(raw, review)
            # Table schemas describe types and nulls, allowing identical CSVs to reproduce the database.
            schemas = dict(db.execute("SELECT name,sql FROM sqlite_master WHERE type='table'"))
            manifest = dict(format=1, family=family, prepared_at=datetime.now(timezone.utc).isoformat(),
                            tables=[], inputs={}, limitations=[
                                'Matched shipment/release history measures fulfilled demand, not lost demand.',
                                'Containerboard roll widths match exactly; different widths remain separate SKUs.',
                                'Source grades, calipers, widths, known diameters and package types remain distinct.',
                                'Missing dimensions remain unknown and do not match known dimensions.',
                                'Carried Paperboard program memberships are estimates.',
                                'A risk percentile is a service target, not a minimum-cost inventory policy.',
                                'Compiled Paperboard inventory has no diameter or package type; order-level dimensions are not assigned to it.',
                                'Rolling replenishment periods overlap and are not independent validation observations.'])
            for table, filename in TABLE_FILES.items():
                if table not in schemas:
                    continue
                columns = [r[1] for r in db.execute(f'PRAGMA table_info({table})')]
                where, params = (' WHERE family=?', (family,)) if 'family' in columns else ('', ())
                if table in ('finance_pb_route', 'finance_pb_price', 'ppb_unresolved') and family != 'Paperboard':
                    continue
                if table in ('finance_ctb_origin', 'finance_ctb_price', 'ctb_unresolved') and family != 'Containerboard':
                    continue
                for output, condition in ([(filename, " AND measure!='inventory'"), ('inventory_history.csv', " AND measure='inventory'")]
                                          if table == 'series' else [(filename, '')]):
                    rows = db.execute(f'SELECT * FROM {table}{where}{condition} ORDER BY ' + ','.join(columns), params)
                    path = target / output
                    count = write_csv(path, columns, rows)
                    manifest['tables'].append(dict(table=table, file=output, columns=columns,
                        schema=schemas[table], rows=count, sha256=fingerprint(path)))
            inputs = ([adapter.INVENTORY, adapter.ORDERS, containerboard.PRICES, containerboard.PRICE_FALLBACK,
                       containerboard.MILLS, freight.FILE] if family == 'Containerboard' else
                      [adapter.INVENTORY, adapter.ORDERS, paperboard.REPLENISHMENT, freight.FILE,
                       'Demo Sales.xlsx', 'Qlik Data (Inventory Program) - September 23, 2026.xlsx',
                       costs.MSP, paperboard.PROGRAM_REFERENCE])
            for filename in inputs:
                manifest['inputs'][filename] = fingerprint(raw / filename)
            manifest['masters'] = {p.name: fingerprint(p) for p in (ROOT / 'calculator' / 'masters').iterdir()
                                   if p.name in ('customer_mapping.csv', 'mill_mapping.csv', 'sku_rules.json', 'sku_aliases.csv')}
            (target / 'manifest.json').write_text(json.dumps(manifest, indent=2) + '\n')
            write_csv(review / 'order_load_summary.csv', ['family', 'order_type', 'outcome', 'lines', 'tons'],
                      db.execute('SELECT * FROM order_load_summary ORDER BY 1,2,3'))
            print(f'Prepared {sum(t["rows"] for t in manifest["tables"]):,} rows in {target}', flush=True)
            return manifest
        finally:
            db.close()


def validate_history(family, dataset=DATASET, review=REVIEW, weeks=6, risk=1):
    # Chronological holdout uses disjoint test periods and never fits on test demand.
    from datetime import timedelta
    from .distribution import DemandDistribution, holding_periods, monday
    folder = Path(dataset) / family
    activity = defaultdict(lambda: defaultdict(float))
    stock = defaultdict(lambda: defaultdict(float))
    latest = {}
    today = date.today().isoformat()
    with (folder / 'inventory_history.csv').open(newline='') as source:
        for r in csv.DictReader(source):
            if r['day'] <= today:
                key = (r['customer'], r['day'])
                stock[key][r['sku']] += float(r['tons'])
                latest[r['customer']] = max(latest.get(r['customer'], r['day']), r['day'])
    with (folder / 'order_activity.csv').open(newline='') as source:
        for r in csv.DictReader(source):
            if r['measure'] == 'release' and r['day'] <= today:
                activity[(r['customer'], r['sku'])][monday(date.fromisoformat(r['day']))] += float(r['tons'])
    unknown = defaultdict(lambda: defaultdict(float))
    with (folder / 'unresolved_activity.csv').open(newline='') as source:
        for r in csv.DictReader(source):
            if r['day'] <= today:
                unknown[r['customer']][monday(date.fromisoformat(r['day']))] += float(r['tons'])
    all_days = [d for values in activity.values() for d in values]
    records = []
    for customer, snapshot in sorted(latest.items()):
        positions = stock[(customer, snapshot)]
        for scope in ('All SKUs', 'Current Inventory SKUs'):
            weekly = defaultdict(float)
            for (owner, sku), values in activity.items():
                if owner == customer and (scope == 'All SKUs' or sku in positions):
                    for d, tons in values.items():
                        weekly[d] += tons
            if scope == 'All SKUs':
                for d, tons in unknown[customer].items():
                    weekly[d] += tons
            days = sorted(weekly)
            if not days:
                records.append([customer, scope, snapshot, sum(positions.values()), 0, '', '', '', '', '', '', '',
                                'No matched release history; no validated recommendation'])
                continue
            first = max(min(all_days), days[0]) + timedelta(weeks=1)
            last = min(max(all_days), monday(date.today()) - timedelta(weeks=1))
            calendar = []
            d = first
            while d <= last:
                calendar.append((d, weekly.get(d, 0.)))
                d += timedelta(weeks=1)
            split = int(len(calendar) * 0.75)
            training = calendar[:split]
            testing = calendar[split:]
            train_periods = holding_periods(training, weeks, training[0][0], training[-1][0]) if training else []
            test_periods = [sum(v for _, v in testing[i:i+weeks]) for i in range(0, len(testing)-weeks+1, weeks)]
            note = 'Conditional on source coverage and SKU matching; observed shipments understate unfilled demand'
            # Ambiguous CTB widths cannot validate a subset of physical SKUs.
            ambiguous = scope != 'All SKUs' and bool(unknown[customer])
            try:
                if ambiguous:
                    raise ValueError('Unresolved release widths prevent validation of this SKU subset')
                if len(train_periods) < weeks + 10 or len(test_periods) < 4:
                    raise ValueError('Insufficient independent holdout periods')
                model = DemandDistribution(family, train_periods, weeks)
                rec = model.inventory(risk)
                observed = sum(v > rec for v in test_periods) / len(test_periods)
                shortage = sum(max(v - rec, 0.) for v in test_periods) / len(test_periods)
            except ValueError as exc:
                rec = observed = shortage = ''
                note = str(exc)
            records.append([customer, scope, snapshot, sum(positions.values()), len(calendar),
                            len(train_periods), len(test_periods), rec, observed, shortage,
                            sum(v for _, v in calendar)/len(calendar) if calendar else '',
                            risk/100, note])
    columns = ['customer', 'scope', 'inventory_day', 'current_inventory_tons', 'calendar_weeks',
               'training_rolling_periods', 'test_nonoverlapping_periods', 'training_inventory_target_tons',
               'holdout_exceedance_share', 'holdout_mean_shortage_tons', 'mean_weekly_release_tons',
               'target_risk', 'validation_note']
    write_csv(Path(review) / family / 'recommendation_validation.csv', columns, records)
    return records


def review_calculator(family, database=None, review=REVIEW):
    # Audit the displayed scenarios at fixed settings, including negative savings.
    import math
    from .analysis import analyze, catalog
    from .store import DATABASE
    records = []
    with sqlite3.connect(database or DATABASE) as db:
        db.row_factory = sqlite3.Row
        for customer in catalog(db, family, [])['customers']:
            day = db.execute("SELECT max(day) FROM series WHERE family=? AND customer=? AND measure='inventory' AND day<=?",
                             (family, customer, date.today().isoformat())).fetchone()[0]
            current_skus = [r[0] for r in db.execute("SELECT sku FROM series WHERE family=? AND customer=? AND measure='inventory' AND day=? AND tons>0",
                                                   (family, customer, day))]
            for scope, skus in [('All SKUs', []), ('Current Inventory SKUs', current_skus)]:
                if scope == 'Current Inventory SKUs' and not current_skus:
                    continue
                try:
                    result = analyze(db, family, [customer], skus, '2024-01-01', date.today().isoformat(), 1, 6)
                    summary = result['cts']['summary']
                    current = summary.get('current_month')
                    target = summary.get('recommended_month')
                    savings = summary.get('savings_month')
                    if all(v is not None for v in (current, target, savings)):
                        if not math.isclose(current-target, savings, abs_tol=0.00001):
                            raise AssertionError(f'Cost comparison does not reconcile: {customer}')
                        if result['recommended'] > result['inventory'] and target < current-0.00001:
                            raise AssertionError(f'Higher inventory reduced carrying cost: {customer}')
                    records.append([customer, scope, result['inventory_day'], result['inventory'], result['recommended'],
                        current, target, savings, result['excluded_weeks'], result['data_quality']['confidence'],
                        summary.get('estimated_share'), ' '.join(result['data_quality']['warnings']), result['reason']])
                except ValueError as exc:
                    records.append([customer, scope, day, '', '', '', '', '', '', '', '', '', str(exc)])
    write_csv(Path(review) / family / 'cost_and_inventory_review.csv',
              ['customer', 'scope', 'inventory_day', 'current_tons', 'target_tons', 'current_cost_month',
               'target_cost_month', 'savings_month', 'excluded_weeks', 'data_confidence',
               'estimated_cost_share', 'warnings', 'reason'], records)
    return records
