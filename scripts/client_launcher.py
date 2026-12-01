# Start the packaged calculator with its included database.

import os
from pathlib import Path
import sys


def main():
    root = Path(sys.executable).resolve().parent.parent if getattr(sys, 'frozen', False) else Path(__file__).resolve().parent
    os.chdir(root)
    database = root / 'data' / 'calculator.sqlite3'
    if not database.is_file():
        raise SystemExit('Extract the entire ZIP before opening Start. The included database is missing.')
    if '--check' in sys.argv:
        import sqlite3
        from calculator.analysis import catalog
        from calculator.store import FAMILIES
        from calculator.export import ranking_workbook
        with sqlite3.connect(database.resolve().as_uri() + '?mode=ro', uri=True) as db:
            db.row_factory = sqlite3.Row
            for family in FAMILIES:
                catalog(db, family, [])
        ranking_workbook('Containerboard', [], 'Customer', 'month', '', {})
        print('Calculator runtime check passed.', flush=True)
        return
    from calculator.__main__ import serve
    print('Keep this window open. Press Control + C here to stop the calculator.', flush=True)
    try:
        serve(database, 0, open_browser=True)
    except KeyboardInterrupt:
        print('\nCalculator stopped.')


if __name__ == '__main__':
    try:
        main()
    except Exception as exc:
        print(f'Could not start the calculator: {exc}', file=sys.stderr)
        if '--check' not in sys.argv:
            input('Press Enter to close this window.')
        raise SystemExit(1)
