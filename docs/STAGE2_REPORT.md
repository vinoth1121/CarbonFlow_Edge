# Stage 2 development and validation report — 6 December 2026

**Release status: offline-verified software update, not a fully commissioned physical system.** This release continues the uploaded `CarbonFlow-Edge-Updated.zip`, and does not replace the original repository or user environment. All 570 original research evidence files are byte-identical to the original source archive. The earlier package accidentally omitted 29 nested `SHA256SUMS` files; these were restored from the original archive, not regenerated. CNSI-R0.7 remains unchanged and experimental.

## Actual work and boundaries

| Requested phase | Implemented or verified here | Remaining work |
|---|---|---|
| 2 — Carbon intelligence | V5 actuals and forecast producers, forecast issue timestamps, gap/stale/region validation, atomic snapshots, fallback/cache recovery tests | Provider token/entitlement; actual authenticated calls; real service outage test |
| 3 — Energy | GPU device power integration, missing-data handling, battery-discharge integration, nested RAPL domain discovery, optional CPU/CUDA fixed-weight inference test | CUDA/GPU unavailable here; DRAM and wall power measurement and workload-specific GPU attribution/calibration not established |
| 4 — Battery/renewables | Battery voltage-current fallback, actual sampling tool, explicit fresh meter input, simulated threshold/recovery comparisons | Laptop battery charging/discharging trials, physical solar sensor, power model calibration |
| 5 — Green Cores | Persistent scenario decision history, read-only node inventory, deterministic 200-case policy comparison | Live trusted core pools, live approved scheduling integration and physical performance measurements |
| 6 — Admission | Local TLS generation and verified HTTPS dry-run response, Service/Deployment/registration generator and egress policy, optional scoped annotation mode | Real image build, cluster ingress controls, deploy/register, real Pod admission tests |
| 7 — CPU pinning | Equal-work process affinity/coexistence benchmark executed in container, CPU Manager review notes | Kubernetes static CPU Manager, actual exclusive cpuset and mixed-criticality SLA validation |
| 8 — Eviction | Explicit research Job suspension/restart adapter and durable approval ledger with UID/resourceVersion checks and no replay after uncertain write; mocked lifecycle tests | Live cluster tests, approved RBAC, real termination/restart/reconciliation; generic Pod eviction/checkpoint recovery not implemented |
| 9 — C-state | Bounded paired idle/activity experiment runner, unavailable-counter handling | No readable C-state/RAPL in current environment; real laptop measurements pending |
| 10 — Dashboard | Private history, battery/renewable/GPU/C6 graphs, textfile export and Grafana import template | Live Grafana/node-exporter setup, live eviction history and actual SLA plots |
| 11 — Security | Existing protected application retained; history authorization tests, new private SQLite backup/reopen, scoped webhook and approval tests | MySQL backup/restore, real cluster restart, network isolation and deployment security verification |
| 12 — Experiments | Actual local synthetic CPU and two-layer inference execution; deterministic multi-node and threshold simulations; portable validation runner | Physical multi-node, actual energy/SLA, real battery and solar and GPU experiments |

## Executed checks

- All 570 original evidence files match the original uploaded source. The 29 nested manifests have been restored. The original R0.7 model archive is unchanged.
- 37 new Stage 2 tests cover forecast schema/issue-time handling, provider HTTP failure with no feed overwrite, all four fallback tiers, cache restoration, power integration and gaps, history security and backup, Job suspension/resume approvals and replay blocking, scoped admission, simulation and CPU units. The previous 1,402 tests were retained.
- Local TLS: generated a private test CA and 14-day Service DNS certificate, verified hostname and chain with OpenSSL, then performed an actual HTTPS request to a loopback Uvicorn server. HTTP 200 returned the expected JSONPatch. Test private keys are not included. No cluster or Docker image was built or deployed.
- Read-only preflight found no Kubernetes client, Docker, NVIDIA SMI, battery, readable RAPL or C-state data in this build environment. Python 3.13.5 and CPU-only PyTorch 2.10.0 were available. Original pinned 3.14.4 runtime still needs local verification.
- The local CPU equal-work benchmark executed four conditions (eight samples each), with identical work digests. The short two-layer CPU inference experiment executed five samples; CUDA was unavailable. These are build-host measurements, not ASUS laptop results. C-state experiment reported unavailable, as intended.
- Private SQLite history backup was created and integrity-checked, and test restoration read the original evidence back.
- Provider public coverage lists Southern India IN-SO with forecasts. No provider credentials were available here, so the live HTTP integration is unverified. Tests use synthetic response fixtures, not live data. See the provider references in the local guide.

## Simulated comparative experiment

Seed 42, 200 generated scenarios, 189 cases with eligible candidates for both strategies. Green Cores versus performance reference produced lower estimated emissions in 28 cases, equal in 134, and higher in 27. Carbon minimization versus performance reference was lower in 55, equal in 134, higher in 0. This is not a measured carbon saving; the results illustrate that the Green Cores vector objective is not identical to carbon minimization. No real-world result is inferred from these cases. All scenario candidates and input telemetry are synthetic; see `stage2-observations/simulation.json`.

## Limits and decisions

The web app remains preview-only. New Job suspension uses a separate local approval ledger, not unrestricted Pod deletion and not the original web-controlled execution authority. Job suspension may terminate active Pods and restart from the original template; no checkpoint continuation is promised. CPU manager is not changed automatically. No provider registration, purchases, installations on the user's computer, privileged maintenance, live workload mutations, real credential access or production database writes occurred here. A hardware sensor that cannot be read is not zero. The local validation runner performs bounded host experiments; no automatic live provisioning or unsafe configuration changes.
