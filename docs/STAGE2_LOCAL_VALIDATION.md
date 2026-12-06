# CarbonFlow-Edge — Stage 2 local validation and deployment guide

This package continues the previously updated source. It does not install or reconfigure your laptop, modify your original project, acquire external credentials, or perform live cluster actions. Keep the previous project intact. `docs/COMPLETION_REPORT.md` is the historical first-release report; `docs/STAGE2_REPORT.md` supersedes it for new work.

## 1. Extract and run

```bash
cd "$HOME"
unzip -n "$HOME/Downloads/CarbonFlow-Edge-Validation-Release.zip"
cd "$HOME/CarbonFlow-Edge-Validation-Release"
sha256sum --quiet -c SHA256SUMS
bash scripts/use-existing-venv.sh
bash scripts/test-offline.sh -q
bash scripts/start-edge-demo.sh
```

Open `http://localhost:8005/` in your browser. Stop with Ctrl+C. No database, cluster or provider is needed for this demonstration. All scenario inputs are illustrative. The offline demo intentionally has no access to private telemetry history.

Full secure dashboard (existing admin configuration, DB, Kubernetes and Prometheus must be healthy):

```bash
bash scripts/start-local.sh
```

Open `http://localhost:8004/auth/login`; use existing administrator credentials and choose Green Cores & Power. If a previous server is running, stop it normally; do not kill unknown processes. The existing protected execution gate remains locked. The new history stores scenario decisions, SLA inputs and eviction previews separately from actual observations; no database migration is needed for that SQLite store.

## 2. Run one bounded local validation campaign

```bash
cd "$HOME/CarbonFlow-Edge-Validation-Release"
bash scripts/validate-edge-local.sh
```

This runs all offline tests, a read-only preflight, 200 synthetic multi-node scenarios, a local telemetry window, a bounded equal-work CPU kernel with/without process affinity and interference, a host C-state observation campaign if counters exist, an optional PyTorch CPU/CUDA inference experiment if the framework exists, and a verified backup of the new local research-history database. It creates a new private `~/carbonflow-validation-YYYYMMDD-HHMMSS/` folder. Review reports before sharing. The script does not install packages, change K3s, drain the battery, call external APIs or upload data. Run on AC power, with adequate ventilation and no important concurrent tasks. Ctrl+C stops execution. Missing sensors remain null. This is not a production SLA or physical multi-node test.

For multiple hardware graph windows, in a second terminal:

```bash
./.venv/bin/python -m tools.edge_collect --seconds 5 --interval 1 --windows 12
```

Refresh research history in the protected dashboard. An optional meter file must be provided by an actual local renewable sensor adapter, with fields `source: physical_meter`, `meter_id`, `observed_at` (timezone-aware), `renewable_w`. The reader rejects stale data. No solar hardware readings are generated. GPU energy integrates device-wide power only; DRAM RAPL readings, where present, are separate domains. Battery discharge is not wall-input energy. None of these imply workload-level GPU attribution. The Grafana import template is `infrastructure/edge-research/grafana-hardware-windows.json`; configure an existing node exporter textfile collector with a writable, reviewed directory, then use `--prom-file /your/configured/textfile/directory/carbonflow_edge.prom`. The template does not install or expose a public exporter. Stale graph values are filtered.

## 3. Authenticated Electricity Maps V5 actuals and forecasts

Public zone coverage lists IN-SO. Access and forecast entitlement for your account still need verification. Obtain an authorized API token at the provider; do not paste it into chat, source, shell arguments, Git or screenshots. Enter it only in your local terminal:

```bash
read -rs -p 'Electricity Maps API token: ' ELECTRICITY_MAPS_TOKEN; echo
export ELECTRICITY_MAPS_TOKEN
export CARBONFLOW_ACTUAL_FEED="$HOME/.config/carbonflow-edge/carbon-actual"
export CARBONFLOW_FORECAST_FEED="$HOME/.config/carbonflow-edge/carbon-forecast"
./.venv/bin/python -m tools.electricity_maps_v5 --zone IN-SO --kind actual --output "$CARBONFLOW_ACTUAL_FEED"
./.venv/bin/python -m tools.electricity_maps_v5 --zone IN-SO --kind forecast --output "$CARBONFLOW_FORECAST_FEED"
unset ELECTRICITY_MAPS_TOKEN
bash scripts/start-local.sh
```

The separate atomic feed snapshots preserve previously validated values on HTTP errors or invalid payloads. A forecast uses `updatedAt` for issue time, never retrieval time. Partial first hours and missing intervals are not invented. The original 24-hour horizon, 6-hour forecast age and actual/cache limits are preserved. Live actual data is accepted at most 2 hours old; cache at most 6 hours; forecast selection requires valid complete intervals; national baseline is only used if explicitly allowed. The provider may supply estimates rather than measurements. A failed call is not an authorization to use a paid plan or fake live data. See `https://app.electricitymaps.com/docs/reference/sustainability/carbon-intensity/forecasts/latest` and `https://app.electricitymaps.com/coverage`.

## 4. Live cluster preparation — separate approval required

`./.venv/bin/python -m tools.edge_preflight` and `./.venv/bin/python -m tools.edge_node_inventory` are read-only. The latter needs existing permission to list nodes and Pods; it deliberately does not infer stable/renewable core pools from generic Kubernetes CPU capacity. The existing Green Cores and unified scheduler remain recommendations until trusted per-node power inventories and evidence are provisioned. No automatic live binding is enabled.

The webhook handler now supports an explicitly selected **scoped-annotation** mode. It only adds an informational annotation and validates the supported critical CPU/memory request subset; it does not grant permissions, reserve CPUs, or assign nodes. Default remains dry-run only. A local TLS bundle generator creates a short-lived private CA and Service DNS certificate, namespace, Deployment, Service, default-deny egress policy and opt-in MutatingWebhookConfiguration in separate files. It requires an existing inspected, digest-pinned container image. `infrastructure/edge-research/Dockerfile.webhook` is a build recipe, not an already-built image. The generated private keys stay on the operator's machine. The image build and registration have not been executed. Example generator (replace image reference with the actual image digest; do not use an example digest for deployment):

```bash
./.venv/bin/python -m tools.edge_webhook_bundle --output "$HOME/carbonflow-webhook-private" --image 'YOUR_VERIFIED_REGISTRY/IMAGE@sha256:YOUR_REAL_DIGEST'
```

A cluster administrator must review image availability, API-server reachability, ingress allowlist for the actual K3s control plane, namespace and existing policies, then separately apply the namespace and components, verify readiness/TLS and only then register the webhook. Do not register against production or system namespaces. Dry-run only registration can deny opted-in live Pod creates; use it solely for explicit server dry runs. Rollback registration first if anything fails. Live annotation mode is not equivalent to a live scheduler. `critical-pod.example.yaml` is a template; a reviewed immutable image is required before server dry run. `cpu-manager-review.txt` explains the version/topology/maintenance prerequisites; no automatic privileged changes or node drains are supplied.

## 5. Restartable Job suspension and recovery

This release provides a separate CLI with a private SQLite approval ledger and optimistic concurrency checks. It is **not generic Pod eviction or checkpoint restore**. It is only for an explicitly enrolled, single-completion, stateless, restartable research Job with required labels on both Job and template, in `carbonflow-edge-research`, with name prefix `cf-edge-restartable-`, an explicit `spec.suspend` value and verified local hostname node selector. Existing critical workloads and other namespaces are rejected. Suspending a Job can terminate its active Pods and lose unfinished work; resume restarts from the template. No sample Job is automatically created. A real low battery reading (<30%) is required to plan suspension; a real recovery reading (>=40%) and a recorded applied suspension of that exact Job UID are required to plan resume. No synthetic sensor input is accepted by the live CLI.

The administrator must verify that the Job is deliberately enrolled and safe to restart. Then run `tools.edge_recovery plan suspend NAME --local-node HOSTNAME` (with the project's Python `-m` syntax). Review its ID, scope and evidence. `approve ID --confirm ID` and `apply ID --confirm ID` are distinct steps and expire after 120 seconds. The CLI never retries an ambiguous write automatically; inspect the cluster and ledger if status becomes `unknown` or `applying`. Recovery uses the same explicit sequence with `plan resume`. The new ledger does not grant cluster privileges, and is distinct from the existing web approval ledger; only a trusted local OS user with existing scoped Kubernetes permissions should invoke it. No mutations were executed in the build environment. The project still needs a real cluster test, dedicated RBAC and an operational requeue/termination evidence check.

## 6. Remaining physical and infrastructure gates

- Authenticated V5 response and forecast entitlement; a real provider outage test.
- Actual laptop sensor access, calibrated solar meter, wall power, GPU per-workload attribution, DRAM verification.
- Trusted per-node stable/renewable core pools, real Green Cores decision-to-approved-execution integration.
- Webhook image build, Kubernetes deployment, API-server ingress restrictions, live admission and CPU Manager verification.
- Real restartable Job suspension/resume, Pod state reconciliation, real critical-workload deadline and C6/energy experiments.
- MySQL recovery, K3s restart, live Grafana import and production security qualification.
- Physical multi-node and solar hardware experiments. Do not equate simulations with measurements.

Return actual local validation outputs for evidence-driven final academic reporting. Keep CNSI-R0.7 experimental and preserve its archived limitations.
