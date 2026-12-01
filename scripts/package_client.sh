#!/bin/sh
# Create a client ZIP from the current code and prepared Dataset.
set -eu
cd -- "$(dirname -- "$0")/.."
exec "${PYTHON:-python3}" scripts/package_client.py "$@"
