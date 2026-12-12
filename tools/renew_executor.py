"""Inspect or renew the scoped executor using a separately provisioned TokenRequest broker."""
import argparse
import base64
from contextlib import contextmanager
from datetime import datetime, timezone
import fcntl
import json
import os
from pathlib import Path
import subprocess
import stat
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


@contextmanager
def broker_config(executor, broker, projected_token, directory):
    if projected_token is None:
        if read_private_config(broker)["clusters"][0]["cluster"] != executor["clusters"][0]["cluster"]:
            raise ValueError("Broker and executor API TLS configurations differ")
        yield broker
        return

    # Kubelet rotates a projected token using symlink replacement. Read a
    # single inode, and never put the token on a subprocess command line.
    with projected_token.open("rb") as source:
        mode = os.fstat(source.fileno()).st_mode
        if not stat.S_ISREG(mode) or mode & 0o007:
            raise PermissionError("Projected broker token must be a private regular file")
        raw = source.read(16385)
    if len(raw) > 16384:
        raise ValueError("Projected broker token exceeds the expected size")
    token = raw.decode("ascii").strip()
    if expiration(token) <= time.time():
        raise ValueError("Projected broker token is expired")
    with tempfile.NamedTemporaryFile(mode="w", dir=directory) as config:
        users = [{**executor["users"][0], "user": {"token": token}}]
        json.dump({**executor, "users": users}, config)
        config.flush()
        yield config.name


def renew(path, broker, threshold, namespace, *, projected_token=None):
    private_directory(path.parent)
    lock = os.open(path.with_name(path.name + ".lock"), os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    with os.fdopen(lock, "rb") as handle:
        fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        document = read_private_config(path)
        if expiration(token_in(document)) - time.time() > threshold:
            return False
        with broker_config(document, broker, projected_token, path.parent) as credential:
            result = subprocess.run(
                ["kubectl", "--kubeconfig", str(credential), "--request-timeout=8s", "-n", namespace,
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
    broker = parser.add_mutually_exclusive_group()
    broker.add_argument("--broker", type=Path)
    broker.add_argument("--projected-broker-token", type=Path)
    parser.add_argument("--namespace", choices=(NAMESPACE, MEASURED_NAMESPACE), default=NAMESPACE)
    parser.add_argument("--threshold", type=int, choices=range(60, 1801), metavar="SECONDS", default=900)
    args = parser.parse_args()
    try:
        changed = renew(
            args.executor, args.broker, args.threshold, args.namespace, projected_token=args.projected_broker_token,
        ) if args.broker or args.projected_broker_token else False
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
