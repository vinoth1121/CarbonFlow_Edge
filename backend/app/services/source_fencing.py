"""Verify independent hard-fence attestations for unreachable Kubernetes nodes."""

import base64
import hashlib
import json
from datetime import datetime, timedelta
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory
from typing import Literal

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field

from backend.app.services.dag_execution import private_json


class FenceClaim(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    fence_id: str = Field(pattern=r"^[a-f0-9]{32}$")
    node_uid: str = Field(min_length=1, max_length=128)
    job_uid: str = Field(min_length=1, max_length=128)
    run: str = Field(pattern=r"^[a-f0-9]{32}$")
    held: bool
    release_policy: Literal["operator_after_destination_fence"]
    observed_at: AwareDatetime
    valid_until: AwareDatetime


def verify_attestation(document, public_key, key_sha256, now: datetime, *, node_uid, job_uid, run):
    """Trust only the enrolled independent verifier and a fresh held fence."""
    claim = FenceClaim.model_validate(document["claim"])
    if (
        not claim.held or (claim.node_uid, claim.job_uid, claim.run) != (node_uid, job_uid, run)
        or not claim.observed_at <= now < claim.valid_until
        or claim.valid_until - claim.observed_at > timedelta(minutes=10)
    ):
        raise ValueError("Fence is stale, released, or bound to another source")
    signature = base64.b64decode(document["signature"], validate=True)
    if len(signature) != 64:
        raise ValueError("Expected an Ed25519 fence signature")
    # Canonicalize the actual signed object and preserve timezone spelling.
    payload = json.dumps(document["claim"], sort_keys=True, separators=(",", ":")).encode()
    with Path(public_key).open("rb") as key:
        pem = key.read(4097)
    if len(pem) > 4096 or hashlib.sha256(pem).hexdigest() != key_sha256:
        raise ValueError("Fence verifier public key differs from the approved policy")
    with TemporaryDirectory(prefix="carbonflow-fence-") as directory:
        tmp = Path(directory)
        (tmp / "key").write_bytes(pem)
        (tmp / "claim").write_bytes(payload)
        (tmp / "signature").write_bytes(signature)
        result = subprocess.run([
            "openssl", "pkeyutl", "-verify", "-pubin", "-inkey", str(tmp / "key"),
            "-rawin", "-in", str(tmp / "claim"), "-sigfile", str(tmp / "signature"),
        ], capture_output=True, timeout=5)
        if result.returncode:
            raise ValueError("Fence attestation signature invalid")
    return claim


def read_attestation(path, *args, **kwargs):
    return verify_attestation(private_json(path), *args, **kwargs)
