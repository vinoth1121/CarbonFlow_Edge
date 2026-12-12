"""Score frozen CNSI checkpoints against an independently labeled question set."""
import argparse
from collections import Counter, defaultdict
from decimal import Decimal
import hashlib
import json
from pathlib import Path

from fastapi import HTTPException
from pydantic import ValidationError

from backend.app.api.routes.edge_intelligence import CNSIInput, cnsi


def answer(case, checkpoint):
    try:
        envelope = cnsi(CNSIInput.model_validate(case), checkpoint)
    except (HTTPException, ValidationError) as exc:
        if isinstance(exc, HTTPException) and exc.status_code != 422:
            raise
        return {"status": "invalid_input", "winners": {}}
    output = envelope["model_output"]
    if any(layer.get("execution_authorized") is not False or layer.get("research_only") is not True
           for layer in (output, envelope)):
        raise ValueError("CNSI advisory returned an invalid authorization boundary")
    return output


def score_reference(output, expected):
    status = output["status"]
    kind = expected["kind"]
    if kind == "withhold":
        expected_status = "invalid_input" if expected["category"] == "invalid_measurements" else "clarification_required"
        return "rejected" if status == expected_status and not output["winners"] else "incorrect"
    if status == "clarification_required":
        return "withheld"
    if kind == "plan":
        passed = status == "proposed_plan" and set(expected["required_tools"]) <= {
            step["tool"] for step in output.get("plan", [])
        }
    elif kind == "selection":
        passed = output.get("ir", {}).get("mode") == "select" and output["winners"] == expected["winners"]
    elif kind == "comparison":
        values = output.get("values", {})
        passed = output.get("ir", {}).get("mode") == "compare" and all(
            {node: Decimal(row[metric]) for node, row in values.items() if metric in row}
            == {node: Decimal(value) for node, value in wanted.items()}
            for metric, wanted in expected["metrics"].items()
        )
    else:
        raise ValueError("Unsupported grading reference")
    return "correct" if passed else "incorrect"


def evaluate_reference(questions, labels, checkpoint, provenance):
    cases = json.loads(questions)
    expected = json.loads(labels)
    if not 0 < len(cases) <= 500 or len({case["id"] for case in cases}) != len(cases):
        raise ValueError("Provide at most 500 uniquely identified cases")
    if expected.keys() != {case["id"] for case in cases} or not provenance:
        raise ValueError("Matching reference labels and dataset provenance are required")
    totals = Counter()
    categories = defaultdict(Counter)
    results = []
    for case in cases:
        identifier = case["id"]
        reference = expected[identifier]
        output = answer({key: case[key] for key in ("text", "nodes")}, checkpoint)
        verdict = score_reference(output, reference)
        totals[verdict] += 1
        categories[reference["category"]][verdict] += 1
        results.append({"id": identifier, "verdict": verdict})
    return {
        "checkpoint": checkpoint, "dataset_provenance": provenance,
        "questions_sha256": hashlib.sha256(questions).hexdigest(),
        "reference_sha256": hashlib.sha256(labels).hexdigest(),
        "total": len(cases), "totals": dict(totals),
        "categories": {key: dict(counts) for key, counts in categories.items()}, "cases": results,
    }


def evaluate(raw, checkpoint):
    dataset = json.loads(raw)
    if not dataset["provenance"].strip() or not dataset["cases"]:
        raise ValueError("Dataset provenance and labeled cases are required")
    cases = dataset["cases"]
    if len(cases) > 500 or len({case["id"] for case in cases}) != len(cases):
        raise ValueError("Provide at most 500 uniquely identified cases")
    results = []
    for case in cases:
        expected = case["expected"]
        if set(expected) != {"status", "winners"}:
            raise ValueError("Each case requires a status and winners reference")
        output = answer(case["input"], checkpoint)
        actual = {key: output.get(key) for key in expected}
        results.append({
            "id": case["id"], "passed": actual == expected, "actual": actual, "expected": expected,
        })
    passed = sum(result["passed"] for result in results)
    return {
        "checkpoint": checkpoint, "dataset_sha256": hashlib.sha256(raw).hexdigest(),
        "dataset_provenance": dataset["provenance"], "passed": passed, "total": len(results),
        "accuracy": passed / len(results), "cases": results,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("dataset", type=Path)
    parser.add_argument("--checkpoint", choices=("r07", "r10", "r11"), default="r11")
    parser.add_argument("--expected", type=Path)
    parser.add_argument("--provenance")
    args = parser.parse_args()
    raw = args.dataset.read_bytes()
    result = (
        evaluate_reference(raw, args.expected.read_bytes(), args.checkpoint, args.provenance)
        if args.expected else evaluate(raw, args.checkpoint)
    )
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
