"""Render the isolated measured-execution namespace and exact Job admission rules."""
import json

from backend.app.controlled_execution import MEASURED_NAMESPACE, job_manifest
from backend.app.services.measured_container import CPU, CUDA, environments

NS = MEASURED_NAMESPACE
POLICY = "carbonflow-measured-jobs.carbonflow.local"
EXECUTOR = "carbonflow-executor"
BROKER = "carbonflow-executor-token-broker"


def resource(api, kind, name, **fields):
    metadata = {"name": name}
    if kind in {"ServiceAccount", "Role", "RoleBinding", "NetworkPolicy", "ResourceQuota"}:
        metadata["namespace"] = NS
    return {"apiVersion": api, "kind": kind, "metadata": metadata, **fields}


def literal(value):
    return json.dumps(value, separators=(",", ":"))


def variant_expression(environment, profile, green):
    manifest = job_manifest("0" * 32, {
        "profile": profile, "green_cores": green, "node": environment["node_name"],
        "deadline": 110, "estimated_end_to_end_seconds": 1,
    }, 0)
    pod = manifest["spec"]["template"]["spec"]
    container = pod["containers"][0]
    requirements = [
        f"c.image == {literal(container['image'])}",
        f"c.command == {literal(container['command'])}",
        f"has(c.env) && size(c.env) == {len(container['env'])}",
    ]
    for entry in container["env"]:
        requirements.append(
            f"c.env.exists(e, e.name == {literal(entry['name'])} && "
            f"has(e.value) && e.value == {literal(entry['value'])} && !has(e.valueFrom))"
        )
    for scope, quantities in container["resources"].items():
        requirements.append(f"has(c.resources.{scope}) && size(c.resources.{scope}) == {len(quantities)}")
        for name, quantity in quantities.items():
            key = literal(name)
            entry = f"c.resources.{scope}[{key}]"
            requirements.append(
                f"{key} in c.resources.{scope} && quantity({entry}).compareTo(quantity({literal(quantity)})) == 0"
            )
    runtime = (
        "has(variables.pod.runtimeClassName) && variables.pod.runtimeClassName == 'nvidia'"
        if profile == CUDA else "!has(variables.pod.runtimeClassName)"
    )
    hostname = literal(environment["hostname"])
    return (f"({runtime} && variables.pod.nodeSelector['kubernetes.io/hostname'] == {hostname}"
            f" && variables.pod.containers.all(c, {' && '.join(requirements)}))")


def deployment():
    namespace = resource("v1", "Namespace", NS)
    namespace["metadata"]["labels"] = {"pod-security.kubernetes.io/enforce": "restricted"}
    roles = [resource(
        "rbac.authorization.k8s.io/v1", "Role", EXECUTOR,
        rules=[{"apiGroups": ["batch"], "resources": ["jobs"], "verbs": ["create", "get"]}],
    )]
    account = resource("v1", "ServiceAccount", EXECUTOR, automountServiceAccountToken=False)
    binding = resource(
        "rbac.authorization.k8s.io/v1", "RoleBinding", EXECUTOR,
        roleRef={"apiGroup": "rbac.authorization.k8s.io", "kind": "Role", "name": EXECUTOR},
        subjects=[{"kind": "ServiceAccount", "name": EXECUTOR, "namespace": NS}],
    )
    broker = resource("v1", "ServiceAccount", BROKER, automountServiceAccountToken=False)
    token_role = resource(
        "rbac.authorization.k8s.io/v1", "Role", BROKER,
        rules=[{"apiGroups": [""], "resources": ["serviceaccounts/token"],
                "resourceNames": [EXECUTOR], "verbs": ["create"]}],
    )
    token_binding = resource(
        "rbac.authorization.k8s.io/v1", "RoleBinding", BROKER,
        roleRef={"apiGroup": "rbac.authorization.k8s.io", "kind": "Role", "name": BROKER},
        subjects=[{"kind": "ServiceAccount", "name": BROKER, "namespace": NS}],
    )
    network = resource(
        "networking.k8s.io/v1", "NetworkPolicy", "deny-all",
        spec={"podSelector": {}, "policyTypes": ["Ingress", "Egress"]},
    )
    quota = resource("v1", "ResourceQuota", "measured-execution", spec={"hard": {
        "count/jobs.batch": "6", "pods": "1", "requests.cpu": "2", "limits.cpu": "2",
        "requests.memory": "2Gi", "limits.memory": "2Gi", "requests.nvidia.com/gpu": "1",
    }})
    qualified = environments().values()
    validations = {
        "executor identity": f"request.userInfo.username == 'system:serviceaccount:{NS}:{EXECUTOR}'",
        "job identity": (
            "object.metadata.name.matches('^cf-demo-[0-9a-f]{32}$') && "
            "has(object.metadata.labels) && 'carbonflow-request-id' in object.metadata.labels && "
            "object.metadata.name == 'cf-demo-' + object.metadata.labels['carbonflow-request-id']"
        ),
        "metadata": (
            "(!has(object.metadata.ownerReferences) || size(object.metadata.ownerReferences) == 0) && "
            "(!has(object.metadata.finalizers) || size(object.metadata.finalizers) == 0) && "
            "(!has(object.metadata.annotations) || size(object.metadata.annotations) == 0) && "
            "(!has(object.spec.template.metadata.annotations) || size(object.spec.template.metadata.annotations) == 0)"
        ),
        "job bounds": (
            "object.spec.parallelism == 1 && object.spec.completions == 1 && object.spec.backoffLimit == 0 && "
            "object.spec.activeDeadlineSeconds > 0 && object.spec.activeDeadlineSeconds <= 110 && "
            "object.spec.ttlSecondsAfterFinished == 600 && (!has(object.spec.suspend) || !object.spec.suspend) && "
            "(!has(object.spec.manualSelector) || !object.spec.manualSelector) && !has(object.spec.managedBy)"
        ),
        "placement": (
            "has(variables.pod.nodeSelector) && size(variables.pod.nodeSelector) == 1 && "
            "(!has(variables.pod.nodeName) || variables.pod.nodeName == '') && "
            "!has(variables.pod.affinity) && (!has(variables.pod.tolerations) || size(variables.pod.tolerations) == 0) && "
            "(!has(variables.pod.schedulerName) || variables.pod.schedulerName == 'default-scheduler') && "
            "(!has(variables.pod.topologySpreadConstraints) || size(variables.pod.topologySpreadConstraints) == 0) && "
            "(!has(variables.pod.schedulingGates) || size(variables.pod.schedulingGates) == 0) && "
            "!has(variables.pod.priorityClassName)"
        ),
        "pod isolation": (
            "variables.pod.serviceAccountName == 'default' && variables.pod.automountServiceAccountToken == false && "
            "variables.pod.enableServiceLinks == false && variables.pod.restartPolicy == 'Never' && "
            "variables.pod.terminationGracePeriodSeconds == 1 && "
            "(!has(variables.pod.hostNetwork) || !variables.pod.hostNetwork) && "
            "(!has(variables.pod.hostPID) || !variables.pod.hostPID) && "
            "(!has(variables.pod.hostIPC) || !variables.pod.hostIPC) && "
            "(!has(variables.pod.shareProcessNamespace) || !variables.pod.shareProcessNamespace) && "
            "(!has(variables.pod.imagePullSecrets) || size(variables.pod.imagePullSecrets) == 0) && "
            "(!has(variables.pod.volumes) || size(variables.pod.volumes) == 0) && "
            "(!has(variables.pod.resourceClaims) || size(variables.pod.resourceClaims) == 0) && "
            "(!has(variables.pod.initContainers) || size(variables.pod.initContainers) == 0) && "
            "(!has(variables.pod.ephemeralContainers) || size(variables.pod.ephemeralContainers) == 0) && "
            "variables.pod.securityContext.runAsNonRoot == true && variables.pod.securityContext.runAsUser == 65534 && "
            "variables.pod.securityContext.runAsGroup == 65534 && variables.pod.securityContext.seccompProfile.type == 'RuntimeDefault'"
        ),
        "container isolation": (
            "size(variables.pod.containers) == 1 && variables.pod.containers.all(c, "
            "c.name == 'controlled-demo' && c.imagePullPolicy == 'Never' && "
            "c.securityContext.readOnlyRootFilesystem == true && c.securityContext.allowPrivilegeEscalation == false && "
            "(!has(c.securityContext.privileged) || !c.securityContext.privileged) && "
            "(!has(c.securityContext.runAsUser) || c.securityContext.runAsUser == 65534) && "
            "(!has(c.securityContext.runAsGroup) || c.securityContext.runAsGroup == 65534) && "
            "(!has(c.securityContext.runAsNonRoot) || c.securityContext.runAsNonRoot == true) && "
            "c.securityContext.capabilities.drop == ['ALL'] && "
            "(!has(c.securityContext.capabilities.add) || size(c.securityContext.capabilities.add) == 0) && "
            "(!has(c.args) || size(c.args) == 0) && (!has(c.envFrom) || size(c.envFrom) == 0) && "
            "(!has(c.ports) || size(c.ports) == 0) && (!has(c.volumeMounts) || size(c.volumeMounts) == 0) && "
            "(!has(c.volumeDevices) || size(c.volumeDevices) == 0) && "
            "!has(c.lifecycle) && !has(c.livenessProbe) && !has(c.readinessProbe) && !has(c.startupProbe))"
        ),
        "fixed measured profile": " || ".join(
            variant_expression(node, profile, green) for node in qualified
            for profile, green in ((CPU, False), (CPU, True), (CUDA, False))
            if not green or node.get("efficiency_cores")
        ),
    }
    match = {"namespaceSelector": {"matchLabels": {"kubernetes.io/metadata.name": NS}}}
    admission = resource("admissionregistration.k8s.io/v1", "ValidatingAdmissionPolicy", POLICY, spec={
        "failurePolicy": "Fail",
        "matchConstraints": {**match, "resourceRules": [{
            "apiGroups": ["batch"], "apiVersions": ["v1"], "operations": ["CREATE"],
            "resources": ["jobs"], "scope": "Namespaced",
        }]},
        "variables": [{"name": "pod", "expression": "object.spec.template.spec"}],
        "validations": [{"expression": expression, "message": f"Measured Job rejected by {label}"}
                        for label, expression in validations.items()],
    })
    deny = resource("admissionregistration.k8s.io/v1", "ValidatingAdmissionPolicyBinding", POLICY, spec={
        "policyName": POLICY, "matchResources": match, "validationActions": ["Deny", "Audit"],
    })
    return {"apiVersion": "v1", "kind": "List", "items": [
        namespace, admission, deny, network, quota, account, *roles, binding,
        broker, token_role, token_binding,
    ]}


if __name__ == "__main__":
    print(json.dumps(deployment(), indent=2))
