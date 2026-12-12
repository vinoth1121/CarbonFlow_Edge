"""Numerical execution for explicitly approved, digest-bound linear classifiers."""

import hashlib
import json
import math
import re
from pathlib import Path
import time

DIGEST = r"^[a-f0-9]{64}$"


def load_artifact(path, sha256, limit=2 * 1024**2):
    with Path(path).open("rb") as source:
        payload = source.read(limit + 1)
    if len(payload) > limit or hashlib.sha256(payload).hexdigest() != sha256:
        raise ValueError("Precision artifact size or digest mismatch")
    return json.loads(payload)


def matrix(rows, *, columns=None, limit=256):
    if not isinstance(rows, list) or not 0 < len(rows) <= limit:
        raise ValueError("Invalid precision batch dimension")
    if columns is None:
        if not isinstance(rows[0], list):
            raise ValueError("Matrix rows are required")
        columns = len(rows[0])
    if not 0 < columns <= 256 or any(
        not isinstance(row, list) or len(row) != columns
        or any(type(value) not in (int, float) or not math.isfinite(value) or abs(value) > 10_000 for value in row)
        for row in rows
    ):
        raise ValueError("Invalid matrix values or dimensions")
    return rows


def supports(torch, device, precision):
    if device == "cuda":
        if not torch.cuda.is_available():
            return False
        if precision == "fp16" and torch.cuda.get_device_capability() < (5, 3):
            return False
    elif device != "cpu":
        return False
    # A real operation below also verifies runtime kernel availability.
    return precision in {"fp32", "fp16", "int8", "int4"}


def integer_logits(torch, x, weights, bits):
    """Symmetric row-wise quantization and exact bounded INT32 accumulation."""
    limit = 127 if bits == 8 else 7

    def quantize(values):
        peak = values.abs().amax(dim=1, keepdim=True)
        scales = torch.where(peak > 0, peak / limit, torch.ones_like(peak))
        return (values / scales).round().clamp(-limit, limit).to(torch.int8), scales

    xq, xs = quantize(x)
    wq, ws = quantize(weights)
    if bits == 4:
        # Store signed nibbles in packed bytes. Unpack only a bounded batch
        # for INT32 arithmetic. This path makes no native INT4 kernel claim.
        if wq.shape[1] % 2:
            wq = torch.cat((wq, torch.zeros_like(wq[:, :1])), dim=1)
        unsigned = wq.to(torch.int32) & 15
        packed = (unsigned[:, ::2] | (unsigned[:, 1::2] << 4)).to(torch.uint8)
        low, high = packed.to(torch.int32) & 15, packed.to(torch.int32) >> 4
        wq = torch.stack((low, high), dim=-1).flatten(1)[:, :x.shape[1]]
        wq = (wq ^ 8) - 8
    accumulations = []
    for chunk in xq.split(8):
        products = chunk[:, None, :].to(torch.int32) * wq[None, :, :].to(torch.int32)
        accumulations.append(products.sum(dim=-1, dtype=torch.int32))
    sums = torch.cat(accumulations)
    return sums.float() * xs * ws.T


def qualified_execute(torch, policy):
    """Return predictions only after candidate validation; try only approved fallbacks."""
    for name in ("model", "validation", "inputs"):
        if not re.fullmatch(DIGEST, policy[f"{name}_sha256"]):
            raise ValueError("Approved artifact digest required")
    model, validation, inference = (
        load_artifact(policy[f"{name}_path"], policy[f"{name}_sha256"])
        for name in ("model", "validation", "inputs")
    )
    if policy["validation_sha256"] == policy["inputs_sha256"]:
        raise ValueError("Validation and inference artifacts must be separate")
    weights = matrix(model["weights"], limit=64)
    dimensions = len(weights[0])
    examples = matrix(validation["features"], columns=dimensions)
    incoming = matrix(inference["features"], columns=dimensions)
    labels = validation["labels"]
    if len(labels) != len(examples) or any(type(label) is not int or not 0 <= label < len(weights) for label in labels):
        raise ValueError("Approved reference labels must match the validation records")
    floor = policy["accuracy_floor"]
    if type(floor) not in (int, float) or not 0 < floor <= 1:
        raise ValueError("Approved accuracy floor must be in (0, 1]")
    choices = policy["precisions"]
    if (
        not isinstance(choices, list) or not choices or len(choices) > 4 or len(set(choices)) != len(choices)
        or set(choices) - {"fp32", "fp16", "int8", "int4"}
    ):
        raise ValueError("Invalid approved precision order")
    deadline_ms = policy["deadline_ms"]
    if type(deadline_ms) not in (float, int) or not 0 < deadline_ms <= 60_000:
        raise ValueError("Invalid batch latency bound")
    device = policy["device"]
    attempts = []
    for precision in choices:
        if not supports(torch, device, precision):
            attempts.append({"precision": precision, "result": "hardware_unavailable"})
            continue
        try:
            with torch.inference_mode():
                w = torch.tensor(weights, dtype=torch.float32, device=device)

                def predict(values):
                    start = time.monotonic_ns()
                    data = torch.tensor(values, dtype=torch.float32, device=device)
                    if precision in {"int8", "int4"}:
                        logits = integer_logits(torch, data, w, int(precision[3:]))
                    elif precision == "fp16":
                        logits = data.half() @ w.half().T
                    else:
                        logits = data @ w.T
                    if not torch.isfinite(logits).all().item():
                        raise ValueError("Nonfinite inference")
                    outputs = logits.argmax(dim=1).tolist()
                    return outputs, (time.monotonic_ns() - start) / 1_000_000

                observed, validation_ms = predict(examples)
                accuracy = sum(actual == expected for actual, expected in zip(observed, labels)) / len(labels)
                if accuracy < floor or validation_ms > deadline_ms:
                    attempts.append({"precision": precision, "result": "validation_rejected",
                                     "accuracy": accuracy, "validation_ms": validation_ms})
                    continue
                predictions, latency_ms = predict(incoming)
        except (RuntimeError, NotImplementedError, ValueError):
            attempts.append({"precision": precision, "result": "execution_rejected"})
            continue
        if latency_ms > deadline_ms:
            attempts.append({"precision": precision, "result": "inference_deadline_missed"})
            continue
        return {"precision": precision, "device": device, "accuracy": accuracy, "samples": len(labels),
                "validation_ms": validation_ms, "inference_ms": latency_ms,
                "predictions": predictions, "attempts": attempts}
    return {"precision": None, "device": device, "attempts": attempts}


def execute_policy(path):
    import torch
    from backend.app.services.dag_execution import private_json

    policy = private_json(path)
    torch.set_num_threads(2)
    torch.backends.cuda.matmul.allow_tf32 = False
    return qualified_execute(torch, policy)
