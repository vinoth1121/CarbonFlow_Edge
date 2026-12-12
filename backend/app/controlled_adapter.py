"""Explicitly provisioned controlled execution adapters."""

import json
import os
import stat
from threading import RLock
from pathlib import Path

from backend.app.controlled_execution import (
    KubernetesAdapter,
    MEASURED_NAMESPACE,
    NAMESPACE,
    PreviewAdapter,
)

EXPECTED_IDENTITY = (
    "system:serviceaccount:"
    "carbonflow-controlled:carbonflow-executor"
)


def read_private_config(path):

    path = Path(path)

    if not path.is_absolute():
        raise RuntimeError(
            "Executor kubeconfig must be an absolute path"
        )

    fd = os.open(
        path,
        os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK,
    )

    with os.fdopen(fd, "r") as file:

        info = os.fstat(file.fileno())

        if (
            not stat.S_ISREG(info.st_mode)
            or info.st_uid != os.getuid()
            or info.st_mode & 0o077
            or info.st_size > 65536
        ):
            raise RuntimeError(
                "Executor kubeconfig must be a private regular file"
            )

        document = json.load(file)

    if document.get("kind") != "Config":
        raise RuntimeError("Invalid executor kubeconfig")

    for field in ("clusters", "users", "contexts"):

        if len(document.get(field, [])) != 1:
            raise RuntimeError(
                "Exactly one executor configuration is required"
            )

    cluster = document["clusters"][0]["cluster"]
    user = document["users"][0]["user"]

    if (
        set(cluster) != {
            "server",
            "certificate-authority-data",
        }
        or not cluster["server"].startswith("https://")
        or not cluster["certificate-authority-data"]
    ):
        raise RuntimeError(
            "Explicit Kubernetes TLS configuration required"
        )

    if (
        set(user) != {"token"}
        or not isinstance(user["token"], str)
        or not user["token"]
    ):
        raise RuntimeError(
            "Only an explicitly provisioned executor token is allowed"
        )

    return document


class ReloadingExecutor:
    """Adopt atomically renewed credentials after repeating all startup checks."""

    mode = "live"

    def __init__(self, adapter, path, namespace, version):
        self.adapter = adapter
        self.measured_enabled = adapter.measured_enabled
        self.namespace = namespace
        self.path = path
        self.version = version
        self.lock = RLock()

    @staticmethod
    def file_version(path):
        info = os.stat(path, follow_symlinks=False)
        return info.st_dev, info.st_ino, info.st_mtime_ns, info.st_size

    def dispatch(self, method, *args):
        with self.lock:
            version = self.file_version(self.path)
            if version != self.version:
                replacement = scoped_executor(self.path, self.namespace, reload_on_change=False)
                if self.file_version(self.path) != version:
                    replacement.batch_api.api_client.close()
                    raise RuntimeError("Executor credentials changed during validation")
                old = self.adapter
                self.adapter, self.version = replacement, version
                old.batch_api.api_client.close()
            return getattr(self.adapter, method)(*args)

    def submit(self, identifier):
        return self.dispatch("submit", identifier)

    def submit_measured(self, identifier, selection, now):
        return self.dispatch("submit_measured", identifier, selection, now)

    def observe(self, identifier, uid):
        return self.dispatch("observe", identifier, uid)


class SplitExecutor:
    mode = "live"

    def __init__(self, demo, measured):
        self.demo, self.measured = demo, measured
        self.measured_enabled = measured is not None
        self.demo_enabled = demo is not None

    def submit(self, identifier):
        if not self.demo_enabled:
            raise RuntimeError("Demo executor unavailable")
        return self.demo.submit(identifier)

    def submit_measured(self, identifier, selection, now):
        if self.measured is None:
            raise RuntimeError("Measured executor unavailable")
        return self.measured.submit_measured(identifier, selection, now)

    def observe(self, identifier, uid):
        if not self.demo_enabled:
            raise RuntimeError("Demo executor unavailable")
        return self.demo.observe(identifier, uid)

    def observe_measured(self, identifier, uid):
        if self.measured is None:
            raise RuntimeError("Measured executor unavailable")
        return self.measured.observe(identifier, uid)


def build_controlled_adapter(environ=None):

    if environ is None:
        environ = os.environ

    mode = environ.get(
        "CARBONFLOW_CONTROLLED_MODE",
        "preview",
    )

    if mode == "preview":
        return PreviewAdapter()

    if mode != "live":
        raise RuntimeError(
            "Unsupported controlled execution mode"
        )

    if environ.get(
        "CARBONFLOW_ENABLE_EXPERIMENTAL_BENCHMARKS"
    ) != "0":
        raise RuntimeError(
            "Experimental execution must remain disabled"
        )

    path = environ.get(
        "CARBONFLOW_EXECUTOR_KUBECONFIG"
    )

    measured_path = environ.get("CARBONFLOW_MEASURED_EXECUTOR_KUBECONFIG")
    if not path and (environ.get("CARBONFLOW_MEASURED_ONLY") != "1" or not measured_path):
        raise RuntimeError("Live execution requires separate provisioning")

    demo = scoped_executor(path, NAMESPACE) if path else None
    try:
        measured = scoped_executor(measured_path, MEASURED_NAMESPACE) if measured_path else None
    except Exception:
        if demo is not None:
            demo.adapter.batch_api.api_client.close()
        raise
    return SplitExecutor(demo, measured)


def scoped_executor(path, namespace, *, reload_on_change=True):
    file_version = ReloadingExecutor.file_version(path)
    document = read_private_config(path)

    from kubernetes import client, config

    configuration = client.Configuration()

    config.load_kube_config_from_dict(
        document,
        client_configuration=configuration,
        persist_config=False,
    )

    if not configuration.verify_ssl:
        raise RuntimeError(
            "Executor TLS verification is required"
        )

    configuration.debug = False

    # Avoid transport-level automatic submission retries.
    configuration.retries = 0

    api_client = client.ApiClient(configuration)

    try:

        authentication = client.AuthenticationV1Api(
            api_client
        )

        identity = authentication.create_self_subject_review(
            body={
                "apiVersion": "authentication.k8s.io/v1",
                "kind": "SelfSubjectReview",
            },
            _request_timeout=(3, 8),
        )

        username = identity.status.user_info.username

        if username != f"system:serviceaccount:{namespace}:carbonflow-executor":
            raise RuntimeError(
                "Unexpected Kubernetes executor identity"
            )

        authorization = client.AuthorizationV1Api(
            api_client
        )

        def check(verb, resource, group="", namespace=None):

            attributes = {
                "verb": verb,
                "resource": resource,
                "group": group,
            }

            if namespace:
                attributes["namespace"] = namespace

            result = authorization.create_self_subject_access_review(
                body={
                    "apiVersion": "authorization.k8s.io/v1",
                    "kind": "SelfSubjectAccessReview",
                    "spec": {
                        "resourceAttributes": attributes
                    },
                },
                _request_timeout=(3, 8),
            )

            if result.status.evaluation_error:
                raise RuntimeError(
                    "Executor permission evaluation failed"
                )

            return bool(result.status.allowed)

        for verb in ("create", "get"):

            if not check(
                verb, "jobs", "batch",
                namespace,
            ):
                raise RuntimeError(
                    "Required executor permission unavailable"
                )

        forbidden = (
            ("delete", "jobs", "batch", namespace),
            ("patch", "jobs", "batch", namespace),
            ("create", "pods", "", namespace),
            ("get", "secrets", "", namespace),
            ("create", "jobs", "batch", MEASURED_NAMESPACE if namespace == NAMESPACE else NAMESPACE),
            ("get", "secrets", "", "kube-system"),
            ("create", "jobs", "batch", "carbonflow-jobs"),
            ("delete", "nodes", "", None),
            (
                "create",
                "clusterrolebindings",
                "rbac.authorization.k8s.io",
                None,
            ),
        )

        for verb, resource, group, forbidden_namespace in forbidden:

            if check(verb, resource, group, forbidden_namespace):

                raise RuntimeError(
                    "Executor has prohibited permissions"
                )

        adapter = KubernetesAdapter(
            client.BatchV1Api(api_client),
            measured_enabled=namespace == MEASURED_NAMESPACE,
            namespace=namespace,
        )
        if reload_on_change:
            if ReloadingExecutor.file_version(path) != file_version:
                raise RuntimeError("Executor credentials changed during validation")
            return ReloadingExecutor(adapter, path, namespace, file_version)
        return adapter

    except Exception:

        api_client.close()

        raise
