"""Fixed checkpoint-capable workload manifests for the separate migration lane."""
import re
from pathlib import Path

NAMESPACE = "carbonflow-checkpoint"
CLAIM = "carbonflow-checkpoint-state"
IMAGE = "docker.io/pytorch/pytorch@sha256:c16f4c749e2d9e96878875cdf6cc45cddda1d1a36fddd371dd6f2360f1b6e2a2"


def name_for(run, side):
    if not re.fullmatch("[a-f0-9]{32}", run) or side not in {"source", "target"}:
        raise ValueError("Invalid checkpoint run or side")
    return f"cf-cp-{run}-{side}"


def manifest(run, side, hostname, device):
    name = name_for(run, side)
    if device not in {"cpu", "cuda"}:
        raise ValueError("Invalid checkpoint device")
    resources = {"cpu": "2", "memory": "2Gi"}
    if device == "cuda":
        resources["nvidia.com/gpu"] = "1"
    return {
        "apiVersion": "batch/v1", "kind": "Job",
        "metadata": {"name": name, "namespace": NAMESPACE, "labels": {"carbonflow.io/checkpoint-run": run}},
        "spec": {
            "parallelism": 1, "completions": 1, "backoffLimit": 0, "activeDeadlineSeconds": 300,
            "suspend": False, "ttlSecondsAfterFinished": 600,
            "template": {"spec": {
                "restartPolicy": "Never", "automountServiceAccountToken": False,
                "serviceAccountName": "default", "enableServiceLinks": False,
                "nodeSelector": {"kubernetes.io/hostname": hostname},
                **({"runtimeClassName": "nvidia"} if device == "cuda" else {}),
                "terminationGracePeriodSeconds": 15,
                "securityContext": {
                    "runAsNonRoot": True, "runAsUser": 65534, "runAsGroup": 65534, "fsGroup": 65534,
                    "seccompProfile": {"type": "RuntimeDefault"},
                },
                "volumes": [{"name": "checkpoint", "persistentVolumeClaim": {"claimName": CLAIM}}],
                "containers": [{
                    "name": "checkpoint", "image": IMAGE, "imagePullPolicy": "Never",
                    "command": ["python", "-c", Path(__file__).with_name("checkpoint_workload.py.txt").read_text()],
                    "env": [{"name": "CF_RUN", "value": run}, {"name": "CF_DEVICE", "value": device},
                            {"name": "PYTHONDONTWRITEBYTECODE", "value": "1"},
                            {"name": "CF_RESTORE", "value": "1" if side == "target" else "0"}],
                    "resources": {"requests": resources, "limits": dict(resources)},
                    "volumeMounts": [{"name": "checkpoint", "mountPath": "/checkpoint"}],
                    "securityContext": {"privileged": False, "allowPrivilegeEscalation": False,
                                        "readOnlyRootFilesystem": True, "capabilities": {"drop": ["ALL"]}},
                }],
            }},
        },
    }
