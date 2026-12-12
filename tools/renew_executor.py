"""Inspect or renew the scoped executor using a separately provisioned TokenRequest broker."""
import argparse
import base64
from datetime import datetime, timezone
import fcntl
import json
import os
from pathlib import Path
import subprocess
import tempfile
import time

from backend.app.controlled_adapter import read_private_config, scoped_executor
from backend.app.local_auth import private_directory
from backend.app.controlled_execution import MEASURED_NAMESPACE, NAMESPACE

SERVICE_ACCOUNT = "carbonflow-executor"


def expiration(token):
    payload = token.split(".")[1]
    claims = json.loads(base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4)))
    expires = claims["exp"]
    if type(expires) is not int:
        raise ValueError("Invalid executor expiration")
    return expires


def token_in(document):
    return document["users"][0]["user"]["token"]


def renew(path, broker, threshold, namespace):
    private_directory(path.parent)
    lock = os.open(path.with_name(path.name + ".lock"), os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    with os.fdopen(lock, "rb") as handle:
        fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        document = read_private_config(path)
        if expiration(token_in(document)) - time.time() > threshold:
            return False
        # Require explicit TLS and a distinct, privately provisioned broker credential.
        broker_document = read_private_config(broker)
        if broker_document["clusters"][0]["cluster"] != document["clusters"][0]["cluster"]:
            raise ValueError("Broker and executor API TLS configurations differ")
        result = subprocess.run(
            ["kubectl", "--kubeconfig", str(broker), "--request-timeout=8s", "-n", namespace,
             "create", "token", SERVICE_ACCOUNT, "--duration=1h"],
            capture_output=True, text=True, timeout=12, check=True,
        )
        replacement = result.stdout.strip()
        if expiration(replacement) - time.time() <= threshold:
            raise ValueError("Replacement lifetime too short")
        document["users"][0]["user"]["token"] = replacement
        with tempfile.NamedTemporaryFile(mode="w", dir=path.parent, delete=False) as staged:
            try:
                json.dump(document, staged)
                staged.flush()
                os.fsync(staged.fileno())
                adapter = scoped_executor(staged.name, namespace, reload_on_change=False)
                adapter.batch_api.api_client.close()
                os.replace(staged.name, path)
            finally:
                Path(staged.name).unlink(missing_ok=True)
        return True


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("executor", type=Path)
    parser.add_argument("--broker", type=Path)
    parser.add_argument("--namespace", choices=(NAMESPACE, MEASURED_NAMESPACE), default=NAMESPACE)
    parser.add_argument("--threshold", type=int, choices=range(60, 1801), metavar="SECONDS", default=900)
    args = parser.parse_args()
    try:
        changed = renew(args.executor, args.broker, args.threshold, args.namespace) if args.broker else False
        expires = expiration(token_in(read_private_config(args.executor)))
        remaining = expires - time.time()
        print(json.dumps({
            "renewed": changed, "expires_at": datetime.fromtimestamp(expires, timezone.utc).isoformat(),
            "state": "expired" if remaining <= 0 else "expiring" if remaining <= args.threshold else "valid",
        }))
        return int(remaining <= args.threshold)
    except Exception:
        # Tool exceptions may include credential inputs or provider responses.
        print(json.dumps({"state": "credential_check_or_renewal_failed", "renewed": False}))
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
