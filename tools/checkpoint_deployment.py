"""Render isolated fixed-workload checkpoint admission and scoped RBAC."""
import argparse
import json

from backend.app.services import checkpoint_job as job
from backend.app.services.measured_container import environments
from tools import measured_deployment as measured

NS = job.NAMESPACE
EXECUTOR = "carbonflow-checkpoint-executor"
POLICY = "carbonflow-checkpoint-jobs.carbonflow.local"


def deployment(storage_class):
    # Reuse the audited hardening rules, but commission a separate namespace.
    items = measured.deployment()["items"]
    namespace = next(item for item in items if item["kind"] == "Namespace")
    namespace["metadata"]["name"] = NS
    admission = next(item for item in items if item["kind"] == "ValidatingAdmissionPolicy")
    admission["metadata"]["name"] = POLICY
    spec = admission["spec"]
    spec["matchConstraints"]["namespaceSelector"]["matchLabels"]["kubernetes.io/metadata.name"] = NS
    spec["matchConstraints"]["resourceRules"][0]["operations"] = ["CREATE", "UPDATE"]
    rule_by_name = {rule["message"].removeprefix("Measured Job rejected by "): rule
                    for rule in spec["validations"]}

    def replace(rule, original, replacement):
        expression = rule_by_name[rule]["expression"]
        if original not in expression:
            raise ValueError("Base admission policy changed")
        rule_by_name[rule]["expression"] = expression.replace(original, replacement)

    rule_by_name["executor identity"]["expression"] = (
        f"request.userInfo.username == 'system:serviceaccount:{NS}:{EXECUTOR}'"
    )
    rule_by_name["job identity"]["expression"] = (
        "has(object.metadata.labels) && 'carbonflow.io/checkpoint-run' in object.metadata.labels && "
        "object.metadata.labels['carbonflow.io/checkpoint-run'].matches('^[a-f0-9]{32}$') && "
        "['source','target'].exists(s, object.metadata.name == "
        "'cf-cp-' + object.metadata.labels['carbonflow.io/checkpoint-run'] + '-' + s)"
    )
    replace("job bounds", "object.spec.activeDeadlineSeconds > 0 && object.spec.activeDeadlineSeconds <= 110",
            "object.spec.activeDeadlineSeconds == 300")
    replace("job bounds", "(!has(object.spec.suspend) || !object.spec.suspend)",
            "(request.operation == 'UPDATE' || !object.spec.suspend)")
    replace("pod isolation", "terminationGracePeriodSeconds == 1", "terminationGracePeriodSeconds == 15")
    replace("pod isolation", "(!has(variables.pod.volumes) || size(variables.pod.volumes) == 0)", (
        "size(variables.pod.volumes) == 1 && variables.pod.volumes.all(v, v.name == 'checkpoint' && "
        "has(v.persistentVolumeClaim) && !has(v.hostPath) && "
        f"v.persistentVolumeClaim.claimName == '{job.CLAIM}')"
    ))
    replace("container isolation", "c.name == 'controlled-demo'", "c.name == 'checkpoint'")
    replace("container isolation", "(!has(c.volumeMounts) || size(c.volumeMounts) == 0)", (
        "size(c.volumeMounts) == 1 && c.volumeMounts.all(m, m.name == 'checkpoint' && "
        "m.mountPath == '/checkpoint' && !has(m.subPath) && !has(m.subPathExpr) && "
        "(!has(m.mountPropagation) || m.mountPropagation == 'None'))"
    ))

    def variant(node, device):
        body = job.manifest("0" * 32, "source", node["hostname"], device)
        container = body["spec"]["template"]["spec"]["containers"][0]
        literal = json.dumps
        runtime = ("variables.pod.runtimeClassName == 'nvidia'" if device == "cuda"
                   else "!has(variables.pod.runtimeClassName)")
        requirements = [
            f"c.image == {literal(container['image'])}", f"c.command == {literal(container['command'])}",
            "has(c.env) && size(c.env) == 4",
        ]
        values = {
            "CF_RUN": "object.metadata.labels['carbonflow.io/checkpoint-run']",
            "CF_DEVICE": literal(device),
            "PYTHONDONTWRITEBYTECODE": "'1'",
            "CF_RESTORE": "(object.metadata.name.endsWith('-target') ? '1' : '0')",
        }
        for key, value in values.items():
            requirements.append(f"c.env.exists(e, e.name == '{key}' && e.value == {value} && !has(e.valueFrom))")
        for scope, quantities in container["resources"].items():
            requirements.append(f"has(c.resources.{scope}) && size(c.resources.{scope}) == {len(quantities)}")
            for key, amount in quantities.items():
                requirements.append(
                    f"'{key}' in c.resources.{scope} && "
                    f"quantity(c.resources.{scope}['{key}']).compareTo(quantity('{amount}')) == 0"
                )
        return (f"({runtime} && variables.pod.nodeSelector['kubernetes.io/hostname'] == {literal(node['hostname'])}"
                f" && variables.pod.containers.all(c, {' && '.join(requirements)}))")

    rule_by_name["fixed measured profile"]["expression"] = " || ".join(
        variant(node, device) for node in environments().values() if node["image"] == job.IMAGE
        for device in ("cpu", "cuda")
    )
    spec["validations"].append({
        "message": "A checkpoint controller can only suspend or resume an existing fixed Job",
        "expression": (
            "request.operation != 'UPDATE' || (object.spec.template == oldObject.spec.template && "
            "object.metadata.labels == oldObject.metadata.labels && object.spec.selector == oldObject.spec.selector && "
            "object.metadata.name == oldObject.metadata.name)"
        ),
    })
    binding = next(item for item in items if item["kind"] == "ValidatingAdmissionPolicyBinding")
    binding["metadata"]["name"] = POLICY
    binding["spec"]["policyName"] = POLICY
    binding["spec"]["matchResources"]["namespaceSelector"]["matchLabels"]["kubernetes.io/metadata.name"] = NS

    def scoped(api, kind, name, **data):
        return {"apiVersion": api, "kind": kind, "metadata": {"name": name, "namespace": NS}, **data}

    rbac = "rbac.authorization.k8s.io/v1"
    account = scoped("v1", "ServiceAccount", EXECUTOR, automountServiceAccountToken=False)
    role = scoped(rbac, "Role", EXECUTOR, rules=[
        {"apiGroups": ["batch"], "resources": ["jobs"], "verbs": ["create", "get", "patch"]},
        {"apiGroups": [""], "resources": ["persistentvolumeclaims"], "resourceNames": [job.CLAIM], "verbs": ["get"]},
        {"apiGroups": [""], "resources": ["pods"], "verbs": ["list"]},
    ])
    role_binding = scoped(rbac, "RoleBinding", EXECUTOR,
                          subjects=[{"kind": "ServiceAccount", "name": EXECUTOR, "namespace": NS}],
                          roleRef={"kind": "Role", "name": EXECUTOR, "apiGroup": "rbac.authorization.k8s.io"})
    network = scoped("networking.k8s.io/v1", "NetworkPolicy", "deny-all",
                     spec={"podSelector": {}, "policyTypes": ["Ingress", "Egress"]})
    quota = scoped("v1", "ResourceQuota", "checkpoint", spec={"hard": {
        "count/jobs.batch": "4", "pods": "1", "requests.cpu": "2", "requests.memory": "2Gi",
        "requests.nvidia.com/gpu": "1", "persistentvolumeclaims": "1", "requests.storage": "1Gi",
    }})
    claim = scoped("v1", "PersistentVolumeClaim", job.CLAIM, spec={
        "accessModes": ["ReadWriteOncePod"], "resources": {"requests": {"storage": "1Gi"}},
        "storageClassName": storage_class,
    })
    return {"apiVersion": "v1", "kind": "List",
            "items": [namespace, admission, binding, network, quota, account, role, role_binding, claim]}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--storage-class", required=True)
    print(json.dumps(deployment(parser.parse_args().storage_class), indent=2))
