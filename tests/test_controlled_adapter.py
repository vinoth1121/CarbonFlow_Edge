import json

import pytest

from backend.app.controlled_adapter import (
    build_controlled_adapter,
    read_private_config,
)


def test_preview_is_default():

    assert build_controlled_adapter({}).mode == "preview"


def test_preview_ignores_executor_config():

    assert build_controlled_adapter({
        "CARBONFLOW_CONTROLLED_MODE": "preview",
        "CARBONFLOW_EXECUTOR_KUBECONFIG": "/missing",
    }).mode == "preview"


def test_unknown_mode_rejected():

    with pytest.raises(RuntimeError):

        build_controlled_adapter({
            "CARBONFLOW_CONTROLLED_MODE": "automatic",
        })


def test_live_requires_provisioning():

    with pytest.raises(RuntimeError):

        build_controlled_adapter({
            "CARBONFLOW_CONTROLLED_MODE": "live",
            "CARBONFLOW_ENABLE_EXPERIMENTAL_BENCHMARKS": "0",
        })


def test_live_rejects_experimental_execution():

    with pytest.raises(RuntimeError):

        build_controlled_adapter({
            "CARBONFLOW_CONTROLLED_MODE": "live",
            "CARBONFLOW_ENABLE_EXPERIMENTAL_BENCHMARKS": "1",
        })


def test_relative_path_rejected():

    with pytest.raises(RuntimeError):

        read_private_config("executor.json")


def test_public_config_rejected(tmp_path):

    path = tmp_path / "executor.json"

    path.write_text("{}")

    path.chmod(0o644)

    with pytest.raises(RuntimeError):

        read_private_config(path)


def test_symlink_rejected(tmp_path):

    original = tmp_path / "original.json"

    original.write_text("{}")
    original.chmod(0o600)

    link = tmp_path / "executor.json"

    link.symlink_to(original)

    with pytest.raises(OSError):

        read_private_config(link)


def test_insecure_cluster_rejected(tmp_path):

    path = tmp_path / "executor.json"

    path.write_text(json.dumps({
        "kind": "Config",
        "clusters": [{
            "cluster": {
                "server": "http://localhost:6443",
                "certificate-authority-data": "example",
            },
        }],
        "users": [{
            "user": {"token": "test"},
        }],
        "contexts": [{}],
    }))

    path.chmod(0o600)

    with pytest.raises(RuntimeError):

        read_private_config(path)


def test_external_auth_plugin_rejected(tmp_path):

    path = tmp_path / "executor.json"

    path.write_text(json.dumps({
        "kind": "Config",
        "clusters": [{
            "cluster": {
                "server": "https://localhost:6443",
                "certificate-authority-data": "example",
            },
        }],
        "users": [{
            "user": {
                "exec": {
                    "command": "not-allowed",
                },
            },
        }],
        "contexts": [{}],
    }))

    path.chmod(0o600)

    with pytest.raises(RuntimeError):

        read_private_config(path)
