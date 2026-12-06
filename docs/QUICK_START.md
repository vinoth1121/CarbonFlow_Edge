# Run and test CarbonFlow-Edge on Ubuntu

Extract `CarbonFlow-Edge-Updated.zip` into your home directory. It creates `CarbonFlow-Edge-Updated/`. Your original project remains untouched. Do not overwrite the original project or delete its `.venv` directory.

```bash
cd "$HOME"
unzip -n "$HOME/Downloads/CarbonFlow-Edge-Updated.zip"
cd "$HOME/CarbonFlow-Edge-Updated"
sha256sum --quiet -c SHA256SUMS
bash scripts/use-existing-venv.sh
```

If the ZIP is saved in a different folder, change its path in the unzip command. The environment-link helper first checks for an existing local `.venv`, then checks `~/carbon-aware-orchestrator (2)/.venv` and `~/carbon-aware-orchestrator/.venv`. You can explicitly supply another existing project directory. It does not reinstall packages. If neither environment exists, the original `scripts/setup-python.sh --install` can create it with the pinned Python 3.14.4 environment; this fresh installation was not verified here.

## Fastest demonstration — no MySQL, K3s or provider required

```bash
cd "$HOME/CarbonFlow-Edge-Updated"
bash scripts/start-edge-demo.sh
```

Open http://localhost:8005/. The simulation dashboard includes joint placement with Green Cores, battery-aware eviction preview, SLA statistics and the bundled CNSI-R0.7 advisor. Real host telemetry is not exposed by this demo; click `Evaluate scenario`, `Preview only`, `Calculate statistics` and `Run experimental CNSI`. All candidate and SLA inputs shown are illustrative, not experimental results.

Stop with Ctrl+C in the server terminal.

## Full protected application — existing local services required

Close the previous application process on port 8004 or 8002 if running. Do not kill unfamiliar processes. Retain the original configuration in `~/.config/carbonflow-edge/`, the existing MySQL database, K3s and Prometheus readiness on port 9091.

```bash
cd "$HOME/CarbonFlow-Edge-Updated"
bash scripts/setup-python.sh --check
bash scripts/start-local.sh
```

Open http://localhost:8004/auth/login with your existing administrator credentials. Select **Green Cores & Power** in the control-centre sidebar or open http://localhost:8004/api/v1/research/edge directly after login. Existing workload, carbon, research, scheduling and audit dashboards remain in place. Do not use the old unprotected `backend.app.main:app` entrypoint for normal operation.

In a second terminal:

```bash
cd "$HOME/CarbonFlow-Edge-Updated"
bash scripts/health-check.sh
```

If port 8004 is occupied, or the startup check reports that Prometheus/admin credentials are missing, use the existing project's normal service configuration or run the independent demo on port 8005. No database migrations or Kubernetes manifest applications are necessary just to run the new preview.

## Regression suite

```bash
cd "$HOME/CarbonFlow-Edge-Updated"
bash scripts/test-offline.sh -q
```

The script creates a disposable HOME and dummy loopback DB configuration; it does not use your real database credentials. The prior container run reported 1,402 passed, but your exact environment must be tested locally. Run only the new module tests with `bash scripts/test-offline.sh tests/test_edge_completion.py -q`.

## Read-only local hardware measurements

```bash
cd "$HOME/CarbonFlow-Edge-Updated"
./.venv/bin/python -m tools.edge_hardware_probe --seconds 5 --samples 100 > "$HOME/carbonflow-hardware-observation.json"
./.venv/bin/python -m tools.edge_admission_preview
```

The hardware output is a local observation. Unavailable counters are not fabricated. The timer test is not an application SLA. Optional `--pin-preview-core` changes only the probe process affinity and restores it; it does not configure Kubernetes CPU Manager. No elevated privileges are required by these commands.

## Optional actual regional carbon feed

Only if you already have a valid Electricity Maps API token for the regional service:

```bash
read -rs -p 'Electricity Maps token: ' ELECTRICITY_MAPS_TOKEN; echo
export ELECTRICITY_MAPS_TOKEN
./.venv/bin/python -m tools.electricity_maps_v5 --zone IN-SO --output "$HOME/.config/carbonflow-edge/carbon-actual"
unset ELECTRICITY_MAPS_TOKEN
export CARBONFLOW_ACTUAL_FEED="$HOME/.config/carbonflow-edge/carbon-actual"
bash scripts/start-local.sh
```

This makes an explicitly requested provider call and stores an actual data snapshot only on successful validation. Without access, retain existing cached/forecast/baseline policies; the simulation demo does not require any API token.
