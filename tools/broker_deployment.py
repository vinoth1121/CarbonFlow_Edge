"""Project the measured TokenRequest identity to a private node-local exchange."""
import argparse
import json
from pathlib import Path
import re

from backend.app.controlled_execution import IMAGE, MEASURED_NAMESPACE
from tools.measured_deployment import BROKER

NAME = "carbonflow-measured-broker"
NAMESPACE = "carbonflow-broker"


def deployment(node, directory, uid=1000):
    path = Path(directory)
    if (not re.fullmatch(r"[a-z0-9][a-z0-9.-]{0,252}", node) or not path.is_absolute()
            or ".." in path.parts or path.name != "broker-exchange" or not 1 <= uid <= 65535):
        raise ValueError("Explicit node, dedicated broker-exchange directory and non-root UID required")
    ns = NAMESPACE
    volume = {
        "apiVersion": "v1", "kind": "PersistentVolume", "metadata": {"name": NAME},
        "spec": {"capacity": {"storage": "1Mi"}, "accessModes": ["ReadWriteOnce"], "storageClassName": "",
                 "persistentVolumeReclaimPolicy": "Retain", "volumeMode": "Filesystem",
                 "local": {"path": str(path)}, "claimRef": {"namespace": ns, "name": NAME},
                 "nodeAffinity": {"required": {"nodeSelectorTerms": [{"matchExpressions": [
                     {"key": "kubernetes.io/hostname", "operator": "In", "values": [node]},
                 ]}]}}},
    }
    claim = {
        "apiVersion": "v1", "kind": "PersistentVolumeClaim", "metadata": {"name": NAME, "namespace": ns},
        "spec": {"accessModes": ["ReadWriteOnce"], "resources": {"requests": {"storage": "1Mi"}},
                 "storageClassName": "", "volumeName": NAME},
    }
    command = '''
umask 077
while :; do
  if ! cmp -s /identity/token /exchange/token; then
    temporary="$(mktemp /exchange/.token.XXXXXX)"
    cat /identity/token > "$temporary"
    mv -f "$temporary" /exchange/token
  fi
  sleep 10
done
'''.strip()
    # This Pod makes no network requests. Kubelet refreshes its projected TokenRequest credential.
    pod = {
        "apiVersion": "apps/v1", "kind": "Deployment", "metadata": {"name": NAME, "namespace": ns},
        "spec": {
            "replicas": 1, "strategy": {"type": "Recreate"},
            "selector": {"matchLabels": {"app": NAME}},
            "template": {"metadata": {"labels": {"app": NAME}}, "spec": {
                "serviceAccountName": BROKER, "automountServiceAccountToken": False, "enableServiceLinks": False,
                "nodeSelector": {"kubernetes.io/hostname": node},
                "securityContext": {"runAsNonRoot": True, "runAsUser": uid, "runAsGroup": uid, "fsGroup": uid,
                                    "seccompProfile": {"type": "RuntimeDefault"}},
                "volumes": [
                    {"name": "identity", "projected": {"defaultMode": 0o440, "sources": [
                        {"serviceAccountToken": {"path": "token", "expirationSeconds": 3600}},
                    ]}},
                    {"name": "exchange", "persistentVolumeClaim": {"claimName": NAME}},
                ],
                "containers": [{
                    "name": "projector", "image": IMAGE, "imagePullPolicy": "Never",
                    "command": ["/bin/sh", "-ec", command],
                    "securityContext": {"readOnlyRootFilesystem": True, "allowPrivilegeEscalation": False,
                                        "capabilities": {"drop": ["ALL"]}},
                    "resources": {"requests": {"cpu": "10m", "memory": "8Mi"},
                                  "limits": {"cpu": "10m", "memory": "8Mi"}},
                    "volumeMounts": [{"name": "identity", "mountPath": "/identity", "readOnly": True},
                                     {"name": "exchange", "mountPath": "/exchange"}],
                }],
            }},
        },
    }
    namespace = {"apiVersion": "v1", "kind": "Namespace", "metadata": {
        "name": ns, "labels": {"pod-security.kubernetes.io/enforce": "restricted"},
    }}
    account = {"apiVersion": "v1", "kind": "ServiceAccount",
               "metadata": {"name": BROKER, "namespace": ns}, "automountServiceAccountToken": False}
    role = {"apiVersion": "rbac.authorization.k8s.io/v1", "kind": "RoleBinding",
            "metadata": {"name": NAME, "namespace": MEASURED_NAMESPACE},
            "roleRef": {"apiGroup": "rbac.authorization.k8s.io", "kind": "Role", "name": BROKER},
            "subjects": [{"kind": "ServiceAccount", "name": BROKER, "namespace": ns}]}
    network = {"apiVersion": "networking.k8s.io/v1", "kind": "NetworkPolicy",
               "metadata": {"name": "deny-all", "namespace": ns},
               "spec": {"podSelector": {}, "policyTypes": ["Ingress", "Egress"]}}
    return {"apiVersion": "v1", "kind": "List",
            "items": [namespace, account, network, role, volume, claim, pod]}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--node", required=True)
    parser.add_argument("--directory", required=True)
    parser.add_argument("--uid", type=int, default=1000)
    args = parser.parse_args()
    print(json.dumps(deployment(args.node, args.directory, args.uid), indent=2))
