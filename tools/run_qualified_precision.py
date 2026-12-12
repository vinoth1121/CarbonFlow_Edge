"""Run the approved digest-bound precision workload and report validated output."""
import argparse
import json
from pathlib import Path

from backend.app.services.precision_execution import execute_policy


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("policy", type=Path)
    result = execute_policy(parser.parse_args().policy)
    print(json.dumps(result))
    return int(result["precision"] is None)


if __name__ == "__main__":
    raise SystemExit(main())
