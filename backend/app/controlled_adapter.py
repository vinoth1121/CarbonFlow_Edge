"""Explicitly provisioned controlled execution adapters."""

import json
import os
import stat
from pathlib import Path

from backend.app.controlled_execution import (
    KubernetesAdapter,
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

    if not path:
        raise RuntimeError(
            "Live execution requires separate provisioning"
        )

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

        if username != EXPECTED_IDENTITY:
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
                "carbonflow-controlled",
            ):
                raise RuntimeError(
                    "Required executor permission unavailable"
                )

        forbidden = (
            ("delete", "jobs", "batch", "carbonflow-controlled"),
            ("create", "pods", "", "carbonflow-controlled"),
            ("get", "secrets", "", "carbonflow-controlled"),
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

        for verb, resource, group, namespace in forbidden:

            if check(verb, resource, group, namespace):

                raise RuntimeError(
                    "Executor has prohibited permissions"
                )

        return KubernetesAdapter(
            client.BatchV1Api(api_client)
        )

    except Exception:

        api_client.close()

        raise
