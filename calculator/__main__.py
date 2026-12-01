# Command line for building the database and running the local web application.

import argparse
import os
import json
import sqlite3
from contextlib import closing
from datetime import date
from functools import lru_cache
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs

from .store import DATABASE, DATASET, build_database

STATIC = Path(__file__).with_name("static")
FILES = {"/": ("index.html", "text/html"), "/app.js": ("app.js", "text/javascript"),
         "/style.css": ("style.css", "text/css"), "/charts.js": ("charts.js", "text/javascript")}
MAX_BODY = 8 << 20


def serve(database, port, open_browser=False, host="127.0.0.1"):
    from .analysis import analyze, catalog, default_pair
    if not database.is_file():
        raise SystemExit("Prepare the database first with python -m calculator build.")

    def connect():
        db = sqlite3.connect(database.resolve().as_uri() + "?mode=ro", uri=True)
        db.row_factory = sqlite3.Row
        return db

    @lru_cache(maxsize=16)
    def ranking(family, start, end, risk, horizon):
        # Ranking every customer takes several seconds, so each filter combination is kept.
        from .opportunities import customers
        with closing(connect()) as db:
            return customers(db, family, start, end, risk, horizon)

    @lru_cache(maxsize=2)
    def initial(family):
        with closing(connect()) as db:
            return default_pair(db, family)

    class Handler(BaseHTTPRequestHandler):
        def send(self, status, content_type, content):
            self.send_response(status)
            self.send_header("Content-Type", content_type + "; charset=utf-8")
            self.send_header("Content-Length", str(len(content)))
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Cache-Control", "no-cache")
            self.end_headers()
            self.wfile.write(content)

        def do_GET(self):
            path, _, query = self.path.partition("?")
            if path in FILES:
                name, content_type = FILES[path]
                return self.send(200, content_type, (STATIC / name).read_bytes())
            params = parse_qs(query)
            get = lambda key: params.get(key, [None])[0]
            self.respond(path, {"family": get("family"), "customer": params.get("customer", []),
                                "sku": params.get("sku", []), "start": get("start"),
                                "end": get("end"), "risk": get("risk"),
                                "horizon": get("horizon"), "bandwidth": get("bandwidth"),
                                "bin_size": get("bin_size"), "max_loss": get("max_loss")})

        def do_POST(self):
            # A customer's full SKU selection can be too long for a query string.
            path = self.path.partition("?")[0]
            try:
                length = int(self.headers.get("Content-Length") or 0)
                if not 0 < length <= MAX_BODY:
                    raise ValueError("The request body is missing or too large.")
                body = json.loads(self.rfile.read(length))
                if not isinstance(body, dict):
                    raise ValueError("The request body must be a JSON object.")
            except (ValueError, UnicodeDecodeError) as exc:
                return self.send(400, "application/json", json.dumps({"error": str(exc)}).encode())
            if path == "/api/export":
                return self.export(body)
            self.respond(path, body)

        def export(self, body):
            # The page sends what is on screen; the server only formats it as a styled workbook.
            from .export import analysis_workbook, ranking_workbook
            try:
                period = "quarter" if body.get("period") == "quarter" else "month"
                if body.get("kind") == "opportunities":
                    content = ranking_workbook(str(body.get("family", "")), body.get("rows") or [],
                                               str(body.get("level") or "Customer"), period,
                                               str(body.get("note") or ""), body.get("flags") or {})
                else:
                    result = body.get("result")
                    if not isinstance(result, dict):
                        raise ValueError("Nothing to export yet.")
                    content = analysis_workbook(result, period, body.get("summary") or {})
            except (ValueError, KeyError, TypeError) as exc:
                return self.send(400, "application/json", json.dumps({"error": str(exc)}).encode())
            self.send_response(200)
            self.send_header("Content-Type", "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
            self.send_header("Content-Length", str(len(content)))
            self.send_header("Cache-Control", "no-cache")
            self.end_headers()
            self.wfile.write(content)

        def respond(self, path, params):
            family = params.get("family")
            try:
                with closing(connect()) as db:
                    if path == "/api/catalog":
                        customers = params.get("customer") or []
                        customers = [customers] if isinstance(customers, str) else customers
                        if len(customers) > 1:
                            raise ValueError("Choose one customer at a time.")
                        data = catalog(db, family, customers, params.get("start") or None,
                                       params.get("end") or None)
                        if not customers:
                            # SKUs are offered only once a customer is chosen.
                            data["products"] = []
                    elif path == "/api/opportunities":
                        from .analysis import family_value, holding_weeks
                        family_value(family)
                        args = (params.get("start"), params.get("end"), float(params.get("risk") or 1),
                                holding_weeks(params.get("horizon")))
                        customer = params.get("customer")
                        if customer:
                            from .opportunities import skus
                            data = skus(db, family, customer, *args)
                        else:
                            data = {"rows": ranking(family, *args)}
                    elif path == "/api/default":
                        data = initial(family)
                    elif path == "/api/analysis":
                        # The page shows exactly one customer at a time.
                        customers = params.get("customer") or []
                        customers = [customers] if isinstance(customers, str) else customers
                        if len(customers) != 1 or not customers[0]:
                            raise ValueError("Choose one customer.")
                        end = params.get("end")
                        if isinstance(end, str):
                            # Results never extend past the current date.
                            end = min(end, date.today().isoformat())
                        data = analyze(db, family, customers, params.get("sku") or [],
                                       params.get("start"), end, params.get("risk"),
                                       params.get("horizon"), params.get("bandwidth"),
                                       params.get("bin_size"), params.get("max_loss"))
                    else:
                        return self.send(404, "application/json", b'{"error":"Unknown route."}')
                self.send(200, "application/json", json.dumps(data, allow_nan=False, default=str).encode())
            except ValueError as exc:
                self.send(400, "application/json", json.dumps({"error": str(exc)}).encode())
            except (BrokenPipeError, ConnectionResetError):
                return
            except Exception:
                import traceback
                traceback.print_exc()
                self.send(500, "application/json", b'{"error":"The analytical database could not be read. See the server log."}')

    with ThreadingHTTPServer((host, port), Handler) as server:
        print(f"Inventory Decision Support Tool: http://{host}:{server.server_port}", flush=True)
        if open_browser:
            import webbrowser
            webbrowser.open(f"http://127.0.0.1:{server.server_port}")
        server.serve_forever()


def main():
    parser = argparse.ArgumentParser(description="Build the calculator database or start the local web application.")
    commands = parser.add_subparsers(dest="command", required=True)
    build = commands.add_parser("build")
    build.add_argument("--source", type=Path, default=DATASET,
                       help="Prepared input folder (default: the repository Dataset folder).")
    run = commands.add_parser("serve")
    # Hosting services (Render, Railway, ...) set PORT and need HOST=0.0.0.0 to accept outside visitors.
    run.add_argument("--port", type=int, default=int(os.environ.get("PORT", 8765)))
    run.add_argument("--host", default=os.environ.get("HOST", "127.0.0.1"))
    for cmd in (run, build):
        cmd.add_argument("--db", type=Path, default=DATABASE)
    args = parser.parse_args()
    if args.command == "build":
        build_database(args.db, args.source)
    else:
        serve(args.db, args.port, host=args.host)


if __name__ == "__main__":
    main()
