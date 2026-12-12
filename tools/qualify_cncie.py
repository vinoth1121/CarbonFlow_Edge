"""Audit prospective CNCIE forecasts from the existing point and hourly ledgers."""
import argparse
from collections import defaultdict
from contextlib import closing
from datetime import datetime
from functools import lru_cache
import hashlib
import json
import math
from pathlib import Path
import re
import sqlite3
from statistics import mean
import time

SHA256 = re.compile(r"[0-9a-f]{64}")


def valid_point(row, now):
    return (
        all(row.get(key) is not None for key in
            ("origin", "issued", "target", "actual", "observed_at", "scored_at"))
        and row["origin"] <= row["issued"] < row["target"] <= row["scored_at"] <= now
        and 0 <= row["target"] - row["observed_at"] <= 1200
        and all(SHA256.fullmatch(row.get(key) or "") for key in ("source_hash", "observation_hash"))
    )


def metrics(observations):
    result = {"scored": len(observations)}
    for label, index in (("model", 0), ("persistence", 1)):
        errors = [row[index] - row[2] for row in observations]
        result[label] = {
            "mae": mean(map(abs, errors)) if errors else None,
            "rmse": math.sqrt(mean(error**2 for error in errors)) if errors else None,
        }
    return result


def snapshot_checker(directories):
    @lru_cache(maxsize=128)
    def read(digest):
        for directory in directories:
            path = directory / (digest + ".json")
            if not path.is_file() or path.stat().st_size > 10_485_760:
                continue
            raw = path.read_bytes()
            if hashlib.sha256(raw).hexdigest() != digest:
                continue
            document = json.loads(raw)
            if document.get("zone") != "IN-TN" or document.get("metric") != "carbon_intensity":
                continue
            return {
                datetime.fromisoformat(point["ts"]).timestamp(): float(point["value"])
                for point in document["points"] if point["unit"] == "gCO2/kWh"
            }
        return None

    def check(row):
        source = read(row["source_hash"])
        observed = read(row["observation_hash"])
        if not source or not observed:
            return False
        eligible = [stamp for stamp in observed if stamp <= row["target"]]
        return (
            bool(eligible) and max(observed) >= row["target"]
            and max(eligible) == row["observed_at"]
            and observed[row["observed_at"]] == row["actual"]
        )

    return check


def audit(path, hourly=False, now=None, snapshots=()):
    now = time.time() if now is None else now
    with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)) as db:
        db.row_factory = sqlite3.Row
        rows = [dict(row) for row in db.execute("SELECT * FROM forecasts ORDER BY rowid")]
        engine = dict(db.execute("SELECT key, value FROM metadata")) if hourly else {}
    groups = defaultdict(list)
    accepted = []
    verified_snapshots = 0
    check = snapshot_checker(snapshots) if snapshots else None
    for row in rows:
        if row["actual"] is None:
            continue
        if hourly:
            source = json.loads(row["source_evidence"])
            obs = json.loads(row["observation_evidence"] or "[]")
            valid = (
                row["issued_at"] + 300 <= row["valid_from"]
                and row["valid_until"] == row["valid_from"] + 3600
                and row["valid_until"] <= (row["scored_at"] or 0) <= now
                and len(obs) == 4
                and [item["target"] for item in obs] == [row["valid_from"] + offset for offset in (0, 900, 1800, 2700)]
                and len({item["observed_at"] for item in obs}) == 4
                and all(valid_point(item, now) for item in obs)
                and all(source[key]["issued"] <= row["issued_at"] and
                        SHA256.fullmatch(source[key]["source_hash"]) for key in ("latest", "previous"))
                and math.isclose(row["actual"], mean(item["actual"] for item in obs))
            )
            baseline = row["baseline"]
            group = str(row["horizon"])
        else:
            valid = valid_point(row, now)
            baseline = row["persistence"]
            group = str(row["target"] - row["origin"])
        values = (row["predicted"], baseline, row["actual"])
        if valid and all(type(value) in (int, float) and 0 <= value <= 10000 for value in values):
            groups[group].append(values)
            accepted.append(row)
            verified_snapshots += int(bool(check) and all(check(item) for item in (obs if hourly else [row])))
    return {
        "scope": "four-point hourly proxy" if hourly else "provider point estimate",
        "unit": "gCO2/kWh",
        "engine_metadata": engine,
        "ledger_rows": len(rows),
        "pending": sum(row["actual"] is None for row in rows),
        "rejected_scored": sum(row["actual"] is not None for row in rows) - len(accepted),
        "by_horizon": {key: metrics(group) for key, group in sorted(groups.items())},
        "scored_rows_with_verified_source_snapshots": verified_snapshots if snapshots else None,
        "accepted_rows_sha256": hashlib.sha256(json.dumps(accepted, sort_keys=True).encode()).hexdigest(),
        "provenance": "recorded source hashes; external source authenticity requires independent verification",
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("ledger", type=Path)
    parser.add_argument("--hourly", action="store_true")
    parser.add_argument("--snapshots", type=Path, action="append", default=[])
    args = parser.parse_args()
    print(json.dumps(audit(args.ledger, args.hourly, snapshots=args.snapshots), indent=2, allow_nan=False))


if __name__ == "__main__":
    main()
