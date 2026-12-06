# Native Carbon Intelligence Engine (CNCIE)

Normal protected startup now selects `CARBONFLOW_CARBON_MODE=native` and unsets the old token and feed paths. Historical provider implementation, evidence and tests remain intact; the old operator-supplied feed path is retained for compatibility outside the normal startup script. No new paid API or network service is required.

## Import actual data

Retrieve a genuine report from an authorized source, e.g. the Central Electricity Authority or National Power Portal. The release does not include authenticated public report data or emission factors. Review the original report, coverage, publication timestamp, licensing, units and the emission-factor methodology before normalizing it. Manual normalization is not independent source authentication. Do not use test fixtures as production data.

Create a metadata JSON with fields `region` (IN, IN-SO or IN-TN), `period_start`, `period_end`, `published_at` (timezone-aware ISO 8601), `resolution` (hourly/daily/monthly), `source`, `coverage_confirmed` (boolean), `factor_basis` (direct_co2 or lifecycle_co2e), `factor_version`, `reported_total_mwh`, and `generation` (list). Each row must contain `fuel`, `generation_mwh`, `factor_g_per_kwh`, `factor_source`, `factor_basis`. Alternatively omit generation and pass a CSV with those five column names. Supply the actual original report as `--source-report`; its SHA256 is retained. Verify generation totals before confirming coverage. Factors must use the same basis throughout. Fuel categories are coal, lignite, gas, oil, diesel, solar, wind, hydro, nuclear, biomass, other. Zero generation or emissions must be documented, not missing. The CLI intentionally does not invent metadata or data values.

```
.venv/bin/python -m tools.native_carbon import-report --metadata metadata.json --csv generation.csv --source-report original.pdf --dry-run
.venv/bin/python -m tools.native_carbon import-report --metadata metadata.json --csv generation.csv --source-report original.pdf
.venv/bin/python -m tools.native_carbon status
.venv/bin/python -m tools.native_carbon backtest --region IN-SO
```

Private SQLite history defaults to `~/.config/carbonflow-edge/native-carbon/history.sqlite3`. The transactional primary key prevents exact repeat imports; distinct source revisions are retained. The retrospective baseline evaluates only information published by the target start. It does not establish live forecast accuracy or issue future production forecasts.

## Scheduler boundary

Generation-weighted intensity is research-only. The existing fallback consumes only separately reviewed hourly consumption-based lifecycle CO2e signals. If legitimate evidence of that kind exists, import with `accounting_basis=consumption`, `factor_basis=lifecycle_co2e`, `resolution=hourly`, `carbon_intensity`, `consumption_method`, `consumption_method_reviewed=true`, coverage confirmation, source and timestamps. The operator review is not independent authentication. Existing freshness, cache and baseline restrictions remain in force. No forecast is automatically created from a backtest. No CNSI model authority is changed. The existing CNSI adapter remains experimental and isolated.

The Carbon Intelligence Centre displays native research history separately from the established live-intensity API. Full protected runtime needs the existing admin configuration, database and monitoring services.
