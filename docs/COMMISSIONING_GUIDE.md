# CarbonFlow-Edge release qualification

This release is a staged software update, **not a fully commissioned physical system**. Use the existing Ubuntu installation; keep the original project and archives. Do not overwrite the original working folder or start duplicate workloads.

## Start on your laptop

Extract the ZIP into a new directory. Then:

```
cd ~/CarbonFlow-Edge-Native-Release
sha256sum --quiet -c SHA256SUMS
bash scripts/use-existing-venv.sh "$HOME/CarbonFlow-Edge-Validation-Release"
bash scripts/test-offline.sh -q
bash scripts/start-local.sh
```

Stop the existing protected app normally before starting the new copy. Ensure the existing admin configuration and Prometheus are ready. The app listens on http://localhost:8004/auth/login. The Carbon Intelligence Centre is /api/v1/research/carbon-centre. Alternatively run `bash scripts/start-edge-demo.sh` for the explicitly synthetic offline preview at port 8005; it does not validate real hardware or carbon data.

In a separate terminal from the new release directory, run `bash scripts/validate-completion.sh`. On AC power with adequate ventilation, if you approve bounded CPU/GPU experiments, run `bash scripts/validate-completion.sh --benchmarks` instead. This creates a private evidence directory and status table, without launching cluster workloads. Do not run duplicate campaigns. Review output before sharing.

## Remaining physical requirements

1. Native carbon: reviewed public source data, verified factors, recurring retrieval, valid high-resolution consumption-based data and qualified live forecasts.
2. Hardware: renewable-core inventory, physical sensors, genuine battery state and separate approved recovery; GPU runtime and equal-work measurement on real device.
3. Distributed: additional physical nodes, network measurements and approved scoped placement/failure experiments.
4. Research: matched equal-work baselines, repeat trials, real SLA and causal energy comparisons. The local bounded experiments are not proof of scheduler savings.
5. Production: TLS lifecycle, MySQL and cluster backup/restore, security audit, long-duration stability, CI/CD and disaster recovery qualification. Existing admission and execution locks stay unchanged.
6. Academic: updated results and limitations, prescribed college document format, presentation, screenshots and viva. Do not present unmeasured results as achieved.
7. CNSI: independent semantic generalization research; keep R0.7 archive unchanged and advisory-only.

No destructive operations or live cluster modifications are included. Roll back by stopping the new application normally and returning to the original source directory, using its existing configuration. The new native SQLite file is separate; preserve it for research evidence rather than deleting it.
