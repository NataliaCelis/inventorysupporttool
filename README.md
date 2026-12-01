# Cost-to-Serve Demo

The demo contains one Containerboard customer, **Dunder Mifflin**, with the retained source customer's quantities, prices, inventory ages and freight rates. Customer names and identifying customer codes are replaced. Other customers and raw source files are excluded from the demo files.

## Run the Calculator

Open a terminal in this folder:

```sh
python -m pip install -r calculator/requirements.txt
python -m calculator build
python -m calculator serve
```

Open **http://127.0.0.1:8765**. Refresh the page if a calculator was already open. Stop the server with **Control + C**.

The dashboard shows Containerboard and Dunder Mifflin only. SKU selections, dates, demand distributions, inventory scenarios, costs and Excel exports use the retained prepared records.

## Demo Data

`Dataset/Containerboard/` contains the prepared customer records. `Dataset/Paperboard/` contains empty schema-compatible tables. The database build validates file fingerprints, schemas and inventory/age reconciliation. It creates `_cache/calculator.sqlite3`.

Inventory and order quantities, SKU dimensions, prices, age buckets, freight rates and dates are preserved. Renaming does not change the calculation methods. `calculator/masters/demo_context.json` preserves anonymous extract coverage dates and the aggregate fallback price used by the full calculation, so removing other customer records does not change those assumptions. Source preparation is outside this demo; use the full project for raw-data work.

## Create a Client ZIP

```sh
python scripts/package_client.py --platform mac
python scripts/package_client.py --platform windows
```

Output files are `dist/Cost-to-Serve-Demo-Mac.zip` and `dist/Cost-to-Serve-Demo-Windows.zip`.

### Mac

1. Extract **Cost-to-Serve-Demo-Mac.zip**.
2. Open **Cost-to-Serve-Demo-Mac**.
3. Double-click **Start.command**.
4. Keep Terminal open while using the calculator. Press **Control + C** there to stop.

The Mac build targets the build computer's architecture. Build on Apple Silicon for Apple Silicon clients.

### Windows

1. Right-click **Cost-to-Serve-Demo-Windows.zip** and choose **Extract All → Extract**.
2. Open **Cost-to-Serve-Demo-Windows**.
3. Double-click **Start.cmd**.
4. Keep the command window open. Press **Ctrl + C** there to stop.

The Windows package targets 64-bit Intel/AMD Windows 10 or 11. Verify its launcher on Windows before distribution.

Packages contain only the demo application, runtime and prepared database. Use a fresh extracted folder for each release. Share the demo ZIP rather than Git history: this branch inherits the full project's earlier commits. The demo retains real numerical records and the calculator's existing model limitations, including the lack of a future replenishment schedule.
