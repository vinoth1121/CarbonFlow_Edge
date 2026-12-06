# Stage 2 validation release

Start with [Stage 2 local validation and deployment guide](docs/STAGE2_LOCAL_VALIDATION.md) and [Stage 2 report](docs/STAGE2_REPORT.md). Previous documentation describes the earlier release.

# CarbonFlow-Edge — integrated research release

**Start here:** [Quick start and run/test commands](docs/QUICK_START.md). Read the [Completion report](docs/COMPLETION_REPORT.md) for actual tests, preserved evidence and remaining hardware/API/deployment blockers.

New: Green Cores & Power research dashboard; battery and renewable-aware scenario scheduling, criticality protection, admission dry-run, eviction preview, topology/idle-state monitoring, SLA analysis, actual carbon feed producer, and bundled hash-verified CNSI-R0.7 advisory inference. Existing deterministic operational decisions and approval controls remain authoritative. Offline simulation is available on localhost:8005; the full protected application remains on localhost:8004.

The release passed 1,402 tests in the compatible offline test environment. This is not a claim that all physical experiments or production deployment requirements have been completed.

---
# CarbonFlow-Edge

The FastAPI service exposes workload registration, run history, observed CPU-package energy, carbon estimates and scheduling decisions under /api/v1. The API entry point is backend.app.main:app. The Kubernetes controller and database migrations are separate deployment components.

## Reproduce F01 offline

With Python 3.14 and the dependencies in requirements.txt installed, run `python -m tools.replay_f01` from this folder. It checks the packaged JSON files against the archived SHA256SUMS and recomputes energy from the original in-window counter samples. The manifest also lists other files retained at the original evidence location.

F01 completed execution. Its 23 samples span 110 seconds of a 120-second window. The 17.01652 J observation covers 91.67% of the run, below the predefined 95% threshold. F01 was rejected for scientific use and excluded from ML training. The package contains a byte-for-byte selection of historical evidence. The original files remain at the experiment host.

## Regression tests

Install requirements-test.txt in a fresh virtual environment. From the project root run the following in Bash on Ubuntu. The test fixtures use temporary databases and simulated cluster responses. The settings below give the database module a disposable credential and a loopback endpoint during test imports.

```bash
(
  set -eu
  test_password=$(mktemp)
  trap 'rm -f "$test_password"' EXIT
  printf 'offline-test' > "$test_password"
  export CARBONFLOW_RUNTIME_MODE=kubernetes
  export CARBONFLOW_DB_HOST=127.0.0.1 CARBONFLOW_DB_PORT=1
  export CARBONFLOW_DB_PASSWORD_FILE="$test_password"
  export CARBONFLOW_DB_CA_FILE=/etc/ssl/certs/ca-certificates.crt
  unset CARBONFLOW_ENABLE_EXPERIMENTAL_BENCHMARKS
  python -m pytest -q
)
```

## Deployment status

The experimental benchmark API defaults to disabled. Keep the enable flag unset. New CPU250 and CPU1000 measurements require 95% coverage before persistence. The baseline collection policy and existing measurement retrieval remain compatible. The checked-in Kepler Helm values specify a 15-second scrape interval. Historical F01 diagnostics recorded 5 seconds. The two-second node telemetry trial passed on 28 November 2026. In 120 seconds, all 60 scrapes succeeded, the node package counter advanced on all 59 transitions, and p95 scrape duration was 0.751 seconds. The original 5s interval and 4s timeout were restored and verified. The raw windows and checks are in evidence/Kepler-telemetry-trial.json. F02, Pod boundary validation and predictive model qualification remain open. This archive does not apply manifests or migrations automatically.

## Local dashboard and operator tools

For normal local operation use `bash scripts/start-local.sh` and open http://localhost:8004/auth/login. Use the protected entrypoint, not the unprotected main application. Workloads and scheduling decisions are queried when the page opens and when Refresh is selected. The F01 panel describes archived evidence. The API documentation is at /docs. Existing local MySQL configuration supplies the API's database connection.

Decision preflight is available at GET /api/v1/decisions/{decision_id}/preflight. It reads a single stored decision, checks its evidence against the current UTC time and returns the enforcement blockers.

Set CARBONFLOW_ACTUAL_FEED and CARBONFLOW_FORECAST_FEED to local directories to use operator-supplied carbon provider exports. Each regional file (for example IN-SO.json) is a JSON array of CarbonIntensitySignal or CarbonIntensityForecast records, respectively. Include source, region, intensity, timestamps and the explicit unit, granularity, accounting basis, intensity type and emission factor type from the respective dataclass in backend/app/services. Producers should atomically rename a completed file into place. Unavailable or malformed feeds fall through to the existing cache, forecast and baseline policy. Status reports which feeds are configured and which tier supplied the result.

Run `python -m tools.experiment_status ~/carbonflow-experiments` to locate interrupted attempts and archived outcomes before any manual recovery. This read-only command makes no submissions. Run `python -m tools.energy_prediction DATASET_DIRECTORY` to inspect training authorization. On an authorized dataset the tool checks the two CSV hashes, joins records by run identity, and evaluates a same-configuration median predictor with each run held out in turn. It predicts observed CPU-package joules only. The current five-pilot dataset disables training, and the scheduling guard requires a separately qualified model.

## Validation on the project PC

On 28 November 2026 the Kubernetes API returned one node, Kepler reported one ready container, the active ServiceMonitor specified 5s/4s interval and timeout, and Prometheus returned 1 for the Kepler up metric. These were read-only checks. No F02 attempt was found in the local experiment archive.

For interrupted energy collection, run `python -m tools.recover_observation ATTEMPT_DIRECTORY RAW_ENERGY_JSON`. It joins the saved run, controller Job UID, Pod UID, energy series and execution window before recomputing observed energy. It never submits a workload or persists a measurement. Preserve the original feasibility runner and its hashes as historical evidence.

POST /api/v1/decisions/migration/preview compares caller-supplied remaining emissions on two nodes, subtracts transfer emissions, and checks a minimum net saving and cooldown. It returns an advisory calculation and never migrates a workload.

## F02 preflight

From the project directory run `.venv/bin/python -m tools.feasibility_runner F02 --preflight` with the experimental API gate disabled. This version checks the original F01 file hashes and recovery manifest, replays the counter data, verifies the recorded rejection and reconciles it against the live database and runtime. Existing F02 attempt or recovery directories block a new attempt. Kubernetes admission uses a server-side dry run. A passing check applies only to the observed five-second configuration and current runtime. The historical experiment runner remains available at its original location.

## Native carbon release update

The normal local startup now selects CNCIE native mode rather than legacy provider feeds. See [native import and scientific boundaries](docs/NATIVE_CARBON_INTELLIGENCE.md) and [local qualification](docs/COMMISSIONING_GUIDE.md). Earlier provider instructions above and archived reports describe historical functionality; they are not requirements for native startup. Physical commissioning is not established by offline tests.
