# Admission and CPU Manager research — not installed

`python -m tools.edge_admission_preview` evaluates a local synthetic AdmissionReview.
The standalone adapter is `backend.app.edge_webhook:app`. The handler supports only
explicit dry-run Pod CREATE in `carbonflow-edge-research`; requests outside that
namespace are unchanged. It never binds a Pod or executes commands.

No Kubernetes webhook registration, TLS credentials, Deployment, network policy or
CPU Manager configuration is installed by this release. Live setup needs the actual
K3s version, a private research namespace, a dedicated certificate and trusted CA,
scoped network rules, a Service address, a reviewed namespace selector and rollback.
A live mutating webhook should be authenticated by the API server, use admissionReviewVersions
`v1`, sideEffects `None`, a short timeout and a carefully reviewed failure policy.
Do not register the preview adapter against system workloads.

Guaranteed CPU QoS (equal explicit CPU and memory requests/limits on all containers)
is a prerequisite for exclusive whole CPU assignment with Kubernetes CPU Manager static
policy. It is not proof of pinning. Check CPU topology, available reserved CPUs, SMT
siblings, kubelet configuration, existing workload impacts and real cpuset assignments.
Changing kubelet CPU Manager policy may need draining or stopping workloads and privileged
maintenance; the release does not perform those actions. `tools.edge_hardware_probe`
can optionally apply affinity only to its own short-lived process, and restores it.
