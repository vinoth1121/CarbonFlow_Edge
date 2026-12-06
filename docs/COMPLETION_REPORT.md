# CarbonFlow-Edge — integrated research release

**Status:** offline-verified development release; not a production-certified or fully hardware-validated deployment.

## Source audit and reproducibility

Parent: `carbon-aware-orchestrator (2).zip`, SHA-256 `363cd993d63025dfde727aa60f4076a67b9a5a473b95a1e8f7afe4ba6c8a08dd`.
The parent archive is unchanged. The updated source retains the protected FastAPI application, existing WHERE/WHEN/WHICH services, carbon fallback, workload and energy persistence, controlled execution, original database migrations, infrastructure manifests and tests. All 570 original files under `evidence/` are byte-identical. The archive excludes the laptop's copied Python virtual environment, Python bytecode/cache folders and old source backups; those remain in the original ZIP. The separately bundled CNSI-R0.7 archive is unchanged and hash-pinned. It is private research material, not a public model release.

### Executed verification

| Check | Result |
|---|---|
| Parent regression suite | 1,348 passed; 2 failed due to a laptop-only telemetry preview file |
| Fixture portability | Reused the existing C01 archived pre-registration telemetry after validating its structure; did not fabricate a fixture or modify evidence |
| Updated suite | 1,402 passed, including 52 added tests; 15.48 s in the recorded run |
| CNSI R0.7 inference | Hash and 182 internal checksums verified; sample energy selection returned alpha; no claim of broader semantic reliability |
| Offline server | Actual loopback HTTP startup and SLA POST passed |
| Security | In-process authentication, viewer restriction, origin check, prohibited execution and preview routing passed |
| Script checks | Bash syntax checked |
| Historical evidence preservation | 570/570 byte-identical |

The test environment used Python 3.13.5, FastAPI 0.128.2, Starlette 0.50.0, SQLAlchemy 2.0.50, pytest 9.0.2 and selected compatible pure-Python dependencies from the user's uploaded environment. The original 3.14.4 dependency lock remains unchanged. This is not a fresh-machine installation test or a retest of the exact pinned runtime. Tests use a disposable HOME and dummy DB configuration; no live Kubernetes or database changes were performed. The full secure application needs the user's existing administrator credentials, MySQL and monitoring configuration. No password or API token was created or recovered for this release. The simulation demo does not require those services.

## Scope traceability and remaining work

| Phase | What exists in this release | Outstanding validation / limitation |
|---|---|---|
| 1 Audit | Source inspected, baseline run, test portability fixed, development state and checksum manifest | User laptop service health still needs local run |
| 2 Energy telemetry | Existing Kepler/Prometheus, energy measurement quality checks, new read-only Linux CPU, RAPL, thermal and utilization probes; optional GPU instantaneous power read | GPU energy integration, DRAM attribution, whole-device power and hardware calibration not verified |
| 3 Carbon intelligence | Existing carbon contract/cache/forecast/fallback tests retained; authenticated V5 actuals connector added, atomic validated feed writing | Real Electricity Maps access and IN-SO availability not verified; live forecast retrieval not implemented, existing operator-supplied forecast feed remains supported |
| 4 Battery and renewables | Sysfs battery charge, status, AC availability and discharge power; conservative policy and 30/40% hysteresis; renewable core capacity and energy model | Physical solar sensor/microgrid and measured renewable supply not available; power model parameters not calibrated |
| 5 Green Cores | 2D inventory, normalized Euclidean score, ideal points, ranking, invalid/zero capacity checks and illustrative power model | Hardware/large-scale validation and paper-equivalent power controller not implemented |
| 6 Unified scheduling | Original verified carbon scheduler preserved; new joint scenario preview reuses existing constraint and exact emissions functions for node, time and profile choices, adds core inventory/criticality/battery gates | New scoring is supplementary research advice; not wired into authoritative live decisions or persisted execution authority |
| 7 Mixed criticality | Critical candidates cannot be delayed and must have sufficient stable cores; flexible jobs respect battery policy; preview protects critical workloads | Actual Kubernetes resource reservation and interference protection need deployment verification |
| 8 Admission | Dry-run AdmissionReview policy and HTTP adapter, namespace scoping, opt-in labels, QoS checks, preview patch, fixture and local CLI | TLS, Service, webhook registration, network policies and live cluster acceptance remain unprovisioned; no actual Pod admission mutation |
| 9 Pinning/SLA | CPU topology and full sibling-group selection; opt-in affinity applies only to probe process and is restored; latency statistics (mean, max, P95/P99, jitter, misses) | Kubernetes static CPU Manager, real cpuset isolation, mixed-workload latency and sub-20 ms SLA not established |
| 10 Eviction | Explicit interruptibility and recoverability, critical protection, deterministic proposal ID, deficit/recovery preview | No real Pod eviction, durable approval or requeue controller for this new policy; existing independent approval gate remains unchanged |
| 11 C-states | CPU idle counters and interval residency; RAPL interval deltas; unavailable sensors remain missing | Actual C6 increase and energy/latency effect need controlled physical experiment; no C-state forcing |
| 12 CNSI | Bundled immutable R0.7 and working bounded local inference adapter, protected experimental interface | Neural correctness remains experimental; R0.8+, memory, learned planning and model scaling remain separate research; no live execution authority |
| 13 Dashboard | Existing dashboards preserved; new Green Cores & Power page includes host observations, scenario ranking, eviction preview, SLA calculator and CNSI | No automatic Grafana installation or new live sensor dashboards; values are explicitly labeled |
| 14 Security/offline | Existing RBAC and audit retained; new routes require operator/admin for POST, trusted origin and bounded bodies; standalone loopback simulation | Full deployment hardening, outage recovery, DB backup/restore, real K3s restart and public-release audit remain |
| 15 Evaluation | Regression, simulated placement/battery/constraints, actual HTTP demo and sample CNSI inference | Physical multi-node, equal-work C6 and GPU measurements, SLA and renewable-energy trials must be run on suitable hardware |
| 16 Documentation | Quick start, report, development state and manifest | Final academic report/PPT/video must be updated after actual local hardware validation; no fabricated claims |

## Green Cores convention and assumptions

Source: Hewage et al., *A Framework for Carbon-Aware Real-Time Workload Management in Clouds Using Renewables-Driven Cores*, IEEE Transactions on Computers 74(8), 2025, Algorithm 1, Fig. 6 and Section VII. https://shashikantilager.com/assets/pdf/publications/carbon_aware_toc_25.pdf

Coordinate convention is (renewable free fraction, regular free fraction). Each fraction is unused active cores divided by active cores in its respective pool. The critical ideal point is (1, 0.5); best-effort ideal point is (0.2, 0). Score = 1 − EuclideanDistance / sqrt(2). Zero active capacity is treated as zero opportunity to avoid division by zero. Unlike the original OpenStack VM model this release is a Kubernetes-oriented, advisory-only adaptation; stable-core and battery constraints are explicit, and critical tasks prefer timely execution rather than speculative carbon savings. Synthetic candidate values do not establish measured benefits. The 40% recovery threshold is a new design choice to avoid oscillation; original academic proposal specifies below 30% eviction threshold. The preview only proposes eviction when SoC is strictly below 30% and an explicit active-core deficit exists. It never selects critical or non-recoverable workloads.

## Carbon connector references

- Actuals endpoint: https://app.electricitymaps.com/docs/reference/sustainability/carbon-intensity/actuals/latest
- Forecast reference: https://app.electricitymaps.com/docs/reference/sustainability/carbon-intensity/forecasts/latest

The producer validates zone, units, flow tracing, lifecycle emission factor, timestamp, estimation flag and freshness before replacing the local actual feed. It does not obtain a token or fabricate a forecast; failed authentication or malformed data leaves the prior feed unchanged. Existing fallback policy still applies.

## Release boundaries

Do not deploy the unauthenticated simulation server beyond loopback. Do not connect the dry-run webhook to system namespaces. No live API calls, production database edits, destructive operations or new cluster workloads are required to demonstrate the offline features. CNSI is untrusted advisory output; its R0.7 broader benchmark had 23 incorrect of 217 issued responses. All live scheduling, approval and safety decisions remain with existing deterministic controls.
