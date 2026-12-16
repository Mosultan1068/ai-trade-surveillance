"""
Stage 5, step 4: package the two Lambda functions, and make test trade files.

    python build_lambdas.py

Creates (in the build folder):
    rules.zip       lambda_rules.py + rules.py + event_log.py + the two CSVs the rules need
    dispatch.zip    lambda_dispatch.py + event_log.py
    trades_1000_1030.csv   30 minutes of trades: 1 alert  (T001's big Vodafone buy)
    trades_1030_1100.csv   the next 30 minutes:  4 alerts (T004 before Lloyds news)

A Lambda "deployment package" is just a zip of the code. boto3 is already
installed in AWS's Python runtime, so neither zip needs any packages.
"""

import csv
import zipfile
from pathlib import Path

HERE = Path(__file__).parent
BUILD = HERE / "build"
BUILD.mkdir(exist_ok=True)

with zipfile.ZipFile(BUILD / "rules.zip", "w", zipfile.ZIP_DEFLATED) as z:
    z.write(HERE / "lambda_rules.py", "lambda_rules.py")
    z.write(HERE / "event_log.py", "event_log.py")
    z.write(HERE / "rules.py", "rules.py")
    z.write(HERE / "data" / "baselines.csv", "data/baselines.csv")
    z.write(HERE / "data" / "announcements.csv", "data/announcements.csv")

with zipfile.ZipFile(BUILD / "dispatch.zip", "w", zipfile.ZIP_DEFLATED) as z:
    z.write(HERE / "lambda_dispatch.py", "lambda_dispatch.py")
    z.write(HERE / "event_log.py", "event_log.py")

# Test files: slices of the same trade data, as an order system might drop them.
with open(HERE / "data" / "trades.csv", newline="") as f:
    reader = csv.DictReader(f)
    fields, rows = reader.fieldnames, list(reader)

for name, start, end in [("trades_1000_1030.csv", "2026-09-14T10:00", "2026-09-14T10:30"),
                         ("trades_1030_1100.csv", "2026-09-14T10:30", "2026-09-14T11:00")]:
    chosen = [r for r in rows if start <= r["time"] < end]
    with open(BUILD / name, "w", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=fields)
        writer.writeheader()
        writer.writerows(chosen)
    print(f"{name}: {len(chosen)} trades")

print("rules.zip and dispatch.zip are in the build folder.")
