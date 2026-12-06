"""One-shot, administrator-approved live demonstration."""

import base64
import json
import os
import re
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
import uuid

from pathlib import Path
from urllib.parse import urlsplit

import requests
import uvicorn

from requests.adapters import HTTPAdapter

from backend.app.controlled_execution import (
    ControlledCore,
    Ledger,
    LEDGER_PATH,
    NAMESPACE,
    job_manifest,
    job_name,
    require,
)

IDENTITY = (
    "system:serviceaccount:"
    "carbonflow-controlled:carbonflow-executor"
)

RECORDS = (
    Path.home()
    / "carbonflow-isolation-kv5lNCii"
)

POLICY = "carbonflow-controlled-jobs.carbonflow.local"

BINDING = "carbonflow-controlled-jobs-binding"

JOBS_PATH = (
    f"/apis/batch/v1/namespaces/{NAMESPACE}/jobs"
)


def ensure(condition, message):

    if not condition:
        raise RuntimeError(message)


class RestrictedAdapter:

    mode = "live"

    def __init__(
        self,
        session,
        server,
        expires,
        clock=time.time,
    ):

        self.session = session
        self.server = server.rstrip("/")
        self.expires = expires
        self.clock = clock
        self.used = False
        self.mutex = threading.Lock()

    def call(
        self,
        method,
        path,
        *,
        body=None,
        params=None,
        expected=200,
    ):

        ensure(
            self.clock() < self.expires,
            "Executor credential expired",
        )

        response = self.session.request(
            method,
            self.server + path,
            json=body,
            params=params,
            timeout=(3, 8),
            allow_redirects=False,
        )

        ensure(
            response.status_code == expected,
            "Unexpected Kubernetes HTTP status: "
            + str(response.status_code),
        )

        data = response.json()

        ensure(
            isinstance(data, dict),
            "Invalid Kubernetes response",
        )

        return data

    def validate_identity(self, data, identifier):

        metadata = data["metadata"]

        ensure(
            metadata["name"] == job_name(identifier),
            "Unexpected Job name",
        )

        ensure(
            metadata["namespace"] == NAMESPACE,
            "Unexpected Job namespace",
        )

        ensure(
            metadata.get("labels", {}).get(
                "carbonflow-request-id"
            ) == identifier,
            "Unexpected request identity",
        )

        uid = metadata.get("uid")

        ensure(
            isinstance(uid, str) and bool(uid),
            "Missing Job UID",
        )

        return uid

    def submit(self, identifier):

        with self.mutex:

            ensure(
                not self.used,
                "One-shot executor already consumed",
            )

            ensure(
                self.expires - self.clock() >= 60,
                "Insufficient remaining credential lifetime",
            )

            manifest = job_manifest(identifier)

            # Consume this launch opportunity before
            # making any network request.
            self.used = True

            data = self.call(
                "POST",
                JOBS_PATH,
                body=manifest,
                expected=201,
            )

            uid = self.validate_identity(
                data, identifier
            )

            return "submitted", uid

    def observe(self, identifier, uid):

        data = self.call(
            "GET",
            JOBS_PATH + "/" + job_name(identifier),
        )

        actual_uid = self.validate_identity(
            data, identifier
        )

        ensure(
            uid is None or uid == actual_uid,
            "Job UID changed",
        )

        status = data.get("status", {})

        conditions = {
            item["type"]
            for item in status.get("conditions", [])
            if item.get("status") == "True"
        }

        ensure(
            not {"Complete", "Failed"}.issubset(
                conditions
            ),
            "Contradictory Job terminal conditions",
        )

        if "Complete" in conditions:

            ensure(
                status.get("succeeded") == 1,
                "Unexpected successful Pod count",
            )

            return "completed", actual_uid

        if "Failed" in conditions:

            return "failed", actual_uid

        return "submitted", actual_uid


class OneShotLedger(Ledger):

    def request(self, actor):

        with self.mutex:

            with self.transaction() as db:

                count = db.execute("""
                    SELECT COUNT(*) FROM requests
                    WHERE mode = 'live'
                """).fetchone()[0]

            require(
                count == 0,
                "This one-shot live demonstration "
                "already has an execution request",
            )

            return super().request(actor)


def kube(*args):

    return subprocess.run(
        ["sudo", "-n", "k3s", "kubectl", *args],
        capture_output=True,
        text=True,
        check=True,
        timeout=30,
    ).stdout.strip()


def kube_json(*args):

    return json.loads(
        kube(*args, "-o", "json")
    )


def read_record(name):

    return json.loads(
        (RECORDS / name).read_text()
    )


def verify_subset(actual, expected):

    if isinstance(expected, dict):

        ensure(
            isinstance(actual, dict),
            "Unexpected configuration type",
        )

        for key, value in expected.items():

            ensure(
                key in actual,
                "Missing configuration field: " + key,
            )

            verify_subset(actual[key], value)

    elif isinstance(expected, list):

        ensure(
            isinstance(actual, list)
            and len(actual) == len(expected),
            "Unexpected configuration list",
        )

        for left, right in zip(actual, expected):

            verify_subset(left, right)

    else:

        ensure(
            actual == expected,
            "Configuration differs from verified baseline",
        )


def verify_preflight():

    network = read_record(
        "network-policy-verification.json"
    )

    for field in (
        "ingress_verified",
        "egress_verified",
        "positive_connectivity_control",
        "deny_policy_restored",
        "temporary_pods_cleaned",
        "temporary_namespace_cleaned",
    ):

        ensure(
            network[field] is True,
            "Incomplete network verification: " + field,
        )

    ensure(
        LEDGER_PATH.is_file(),
        "Execution ledger missing",
    )

    with sqlite3.connect(
        LEDGER_PATH.as_uri() + "?mode=ro",
        uri=True,
    ) as db:

        locked = db.execute(
            "SELECT locked FROM control WHERE id = 1"
        ).fetchone()[0]

        active = db.execute("""
            SELECT COUNT(*) FROM requests
            WHERE state IN (
                'requested',
                'approved',
                'launching',
                'submitted',
                'unknown'
            )
        """).fetchone()[0]

        live = db.execute("""
            SELECT COUNT(*) FROM requests
            WHERE mode = 'live'
        """).fetchone()[0]

    ensure(locked == 1, "Execution gate is not locked")

    ensure(active == 0, "Active request exists")

    ensure(live == 0, "Live demonstration already attempted")

    ensure(
        kube_json(
            "-n", NAMESPACE,
            "get", "jobs,pods",
        )["items"] == [],
        "Controlled namespace is not empty",
    )

    namespace = kube_json(
        "get", "namespace", NAMESPACE
    )

    ensure(
        namespace["metadata"]["labels"].get(
            "pod-security.kubernetes.io/enforce"
        ) == "restricted",
        "Restricted Pod Security is not enabled",
    )

    policies = kube_json(
        "-n", NAMESPACE,
        "get", "networkpolicies",
    )["items"]

    ensure(
        len(policies) == 1
        and policies[0]["metadata"]["name"]
        == "deny-all-network",
        "Unexpected network policies",
    )

    policy_spec = policies[0]["spec"]

    ensure(
        policy_spec["podSelector"] == {}
        and policy_spec.get("ingress", []) == []
        and policy_spec.get("egress", []) == []
        and set(policy_spec["policyTypes"])
        == {"Ingress", "Egress"},
        "Deny-all network policy changed",
    )

    quota = kube_json(
        "-n", NAMESPACE,
        "get", "resourcequota",
        "carbonflow-controlled-quota",
    )

    expected_quota = {
        "pods": "1",
        "count/jobs.batch": "1",
        "requests.cpu": "100m",
        "limits.cpu": "100m",
        "requests.memory": "64Mi",
        "limits.memory": "64Mi",
    }

    ensure(
        quota["spec"]["hard"] == expected_quota
        and quota["status"]["hard"] == expected_quota,
        "Resource quota changed",
    )

    ensure(
        all(
            quota["status"]["used"][key] == "0"
            for key in expected_quota
        ),
        "Controlled resource quota is occupied",
    )

    actual_policy = kube_json(
        "get", "validatingadmissionpolicy", POLICY
    )

    actual_binding = kube_json(
        "get", "validatingadmissionpolicybinding", BINDING
    )

    verify_subset(
        actual_policy["spec"],
        read_record("job-admission-policy.json")["spec"],
    )

    verify_subset(
        actual_binding["spec"],
        read_record("job-admission-binding.json")["spec"],
    )

    for match in (
        actual_policy["spec"]["matchConstraints"],
        actual_binding["spec"]["matchResources"],
    ):

        ensure(
            not match.get("objectSelector")
            and not match.get("excludeResourceRules"),
            "Unexpected admission policy filtering",
        )

    ensure(
        not actual_binding["spec"]["matchResources"].get(
            "resourceRules"
        ),
        "Unexpected admission binding resource filtering",
    )

    print("Execution ledger: LOCKED AND IDLE")
    print("Controlled namespace: EMPTY")
    print("Restricted Pod Security: VERIFIED")
    print("Resource quota: VERIFIED")
    print("Network policy: VERIFIED")
    print("Job admission policy: VERIFIED")


def main():

    ensure(
        sys.argv[1:] == ["--run-one-live-demo"],
        "Explicit --run-one-live-demo flag required",
    )

    ensure(
        os.environ.get(
            "CARBONFLOW_ENABLE_EXPERIMENTAL_BENCHMARKS"
        ) == "0",
        "Experimental benchmark execution must remain disabled",
    )

    ensure(
        os.environ.get(
            "CARBONFLOW_CONTROLLED_MODE"
        ) == "preview",
        "Normal application mode must remain preview-only",
    )

    verify_preflight()

    server = kube(
        "config", "view",
        "--minify", "--flatten", "--raw",
        "-o",
        "jsonpath={.clusters[0].cluster.server}",
    )

    ca_data = kube(
        "config", "view",
        "--minify", "--flatten", "--raw",
        "-o",
        "jsonpath={.clusters[0].cluster.certificate-authority-data}",
    )

    endpoint = urlsplit(server)

    ensure(
        endpoint.scheme == "https"
        and endpoint.hostname in {
            "127.0.0.1", "localhost", "::1"
        }
        and endpoint.port == 6443
        and not endpoint.username
        and not endpoint.password
        and endpoint.path in {"", "/"}
        and not endpoint.query
        and not endpoint.fragment,
        "Unexpected Kubernetes HTTPS endpoint",
    )

    token = kube(
        "-n", NAMESPACE,
        "create", "token", "carbonflow-executor",
        "--duration=10m",
    )

    ensure(
        len(token.split(".")) == 3,
        "Invalid executor credential format",
    )

    payload = token.split(".")[1]

    payload += "=" * (-len(payload) % 4)

    claims = json.loads(
        base64.urlsafe_b64decode(payload)
    )

    ensure(
        claims["sub"] == IDENTITY,
        "Unexpected executor credential identity",
    )

    expires = float(claims["exp"])

    remaining = expires - time.time()

    ensure(
        120 < remaining <= 660,
        "Unexpected executor credential lifetime",
    )

    with tempfile.TemporaryDirectory(
        prefix="carbonflow-live-ca-"
    ) as directory:

        ca_path = Path(directory) / "ca.crt"

        ca_path.write_bytes(
            base64.b64decode(ca_data, validate=True)
        )

        ca_path.chmod(0o600)

        with requests.Session() as session:

            session.trust_env = False

            session.verify = str(ca_path)

            session.mount(
                "https://",
                HTTPAdapter(max_retries=0),
            )

            session.headers.update({
                "Authorization": "Bearer " + token,
                "Accept": "application/json",
            })

            del token
            del claims
            del payload

            adapter = RestrictedAdapter(
                session, server, expires
            )

            review = adapter.call(
                "POST",
                "/apis/authentication.k8s.io/v1/selfsubjectreviews",
                body={
                    "apiVersion":
                        "authentication.k8s.io/v1",
                    "kind": "SelfSubjectReview",
                },
                expected=201,
            )

            ensure(
                review["status"]["userInfo"]["username"]
                == IDENTITY,
                "Executor authentication mismatch",
            )

            identifier = uuid.uuid4().hex

            accepted = adapter.call(
                "POST",
                JOBS_PATH,
                body=job_manifest(identifier),
                params={"dryRun": "All"},
                expected=201,
            )

            ensure(
                accepted["metadata"]["name"]
                == job_name(identifier),
                "Positive admission dry run failed",
            )

            prohibited = job_manifest(
                uuid.uuid4().hex
            )

            prohibited["spec"]["template"]["spec"][
                "containers"
            ][0]["image"] = (
                "docker.io/library/busybox:latest"
            )

            denied = adapter.call(
                "POST",
                JOBS_PATH,
                body=prohibited,
                params={"dryRun": "All"},
                expected=403,
            )

            message = denied.get("message", "")

            ensure(
                "CF-IMAGE" in message
                and POLICY in message,
                "Admission policy rejection not verified",
            )

            print("TLS and executor identity: VERIFIED")
            print("Positive admission dry run: PASSED")
            print("Negative admission dry run: PASSED")
            print("Executor token: IN MEMORY ONLY")

            from backend.app.local_auth import (
                load_credentials,
            )

            from backend.app.local_rbac import (
                create_gateway as create_rbac_gateway,
            )

            from backend.app.local_security import (
                create_gateway as create_security_gateway,
            )

            from backend.app.main import (
                app as core_application,
            )

            ledger = OneShotLedger(
                LEDGER_PATH,
                adapter,
            )

            controlled = ControlledCore(
                core_application,
                ledger,
            )

            protected = create_security_gateway(
                create_rbac_gateway(
                    controlled,
                    load_credentials(),
                )
            )

            print()
            print("LIVE DEMONSTRATION READY")
            print("Maximum live requests: 1")
            print("Initial execution gate: LOCKED")
            print(
                "Credential lifetime remaining:",
                int(expires - time.time()),
                "seconds",
            )
            print(
                "Dashboard:",
                "http://localhost:8004/api/v1/controlled-execution",
            )
            print()

            try:

                uvicorn.run(
                    protected,
                    host="127.0.0.1",
                    port=8004,
                    workers=1,
                    proxy_headers=False,
                    server_header=False,
                    limit_concurrency=32,
                    timeout_keep_alive=5,
                )

            finally:

                ledger.set_lock("system", True)

                session.headers.pop(
                    "Authorization", None
                )

                print("Live server stopped")
                print("Execution gate: LOCKED")


if __name__ == "__main__":

    main()
