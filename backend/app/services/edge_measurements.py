"""Bounded, provenance-aware local measurements. No fabricated or overlapping totals."""
import csv, math, shutil, subprocess, time
from datetime import datetime, timezone
from pathlib import Path
from .edge_power import battery_snapshot, rapl_snapshot, rapl_delta, idle_snapshot, idle_delta, temperatures
from .green_cores import number


def integrate_power(samples, *, max_gap=5.0):
    """Integrate W over monotonic seconds, rejecting missing/gapped observations.
    This is an estimate of device energy, not a workload attribution.
    """
    if len(samples)<2:return {'joules':None,'status':'insufficient_samples','coverage':0.0}
    times=[number(t,'timestamp') for t,_ in samples]
    if any(b<=a for a,b in zip(times,times[1:])):raise ValueError('timestamps must increase')
    max_gap=number(max_gap,'max_gap')
    if max_gap==0:raise ValueError('positive gap required')
    total=0.; covered=0.; duration=times[-1]-times[0]
    for (a,p),(b,q) in zip(samples,samples[1:]):
        gap=b-a
        if p is None or q is None or gap>max_gap:continue
        p=number(p,'power_w');q=number(q,'power_w');total+=(p+q)*gap/2;covered+=gap
    # Never extrapolate missing observations; a partial estimate is not a total.
    return {'joules':total if abs(covered-duration)<1e-8 else None,'observed_joules':total if covered else None,
            'status':'complete_trapezoidal_estimate' if abs(covered-duration)<1e-8 else 'incomplete',
            'coverage':covered/duration,'duration_seconds':duration}


def gpu_power_snapshot():
    if not shutil.which('nvidia-smi'):return {}
    try:
        r=subprocess.run(['nvidia-smi','--query-gpu=uuid,power.draw,power.limit,temperature.gpu,utilization.gpu','--format=csv,noheader,nounits'],capture_output=True,text=True,timeout=2,check=True)
        result={}
        def numeric(x):
            try:return number(float(x),'sensor')
            except ValueError:return None
        for row in csv.reader(r.stdout.splitlines(),skipinitialspace=True):
            if len(row) == 5 and row[0].startswith("GPU-"):
                watts, limit = numeric(row[1]), numeric(row[2])
                valid = watts is not None and limit is not None and limit > 0 and watts <= 1.25 * limit
                result[row[0]] = {
                    "power_w": watts if valid else None,
                    "reported_power_w": watts, "reported_limit_w": limit,
                    "power_qualified": valid,
                    "temperature_c": numeric(row[3]), "utilization_percent": numeric(row[4]),
                }
        return result
    except (OSError,subprocess.SubprocessError):return {}


def read_renewable_meter(path):
    """Optional explicitly configured local meter file, validated, never assumed solar."""
    if path is None:return None
    import json
    from .carbon_intensity import normalize_timestamp
    with Path(path).open('rb') as f:raw=f.read(8193)
    if len(raw)>8192:raise ValueError('meter file too large')
    d=json.loads(raw)
    if d.get('source')!='physical_meter' or not isinstance(d.get('meter_id'),str) or not d['meter_id']:
        raise ValueError('physical meter provenance required')
    observed=normalize_timestamp(d['observed_at']);age=(datetime.now(timezone.utc)-observed).total_seconds()
    if not 0<=age<=30:raise ValueError('meter timestamp missing or stale')
    return {'source':'operator_configured_meter','meter_id':d['meter_id'],'observed_at':observed.isoformat(),'renewable_w':number(d['renewable_w'],'renewable_w')}


def observe(seconds=5, interval=1, *, renewable_meter=None):
    seconds=number(seconds,'seconds',1,60);interval=number(interval,'interval',.2,5)
    if seconds<interval:raise ValueError('duration must exceed sample interval')
    start=time.monotonic(); before_idle=idle_snapshot();before_rapl=rapl_snapshot();rows=[]
    # Strictly bounded sample count. Sampling itself can perturb host energy.
    for i in range(min(301,math.ceil(seconds/interval)+1)):
        target=start+min(i*interval,seconds);time.sleep(max(0,target-time.monotonic()))
        stamp=time.monotonic(); gpus=gpu_power_snapshot();battery=battery_snapshot()
        rows.append({'t':stamp-start,'gpu':gpus,'battery':battery})
        if stamp-start>=seconds:break
    elapsed=time.monotonic()-start
    ids=sorted({k for row in rows for k in row['gpu']}); gpu={}
    for identifier in ids:
        gpu[identifier]=integrate_power([(r['t'],r['gpu'].get(identifier,{}).get('power_w')) for r in rows],max_gap=interval+2.5)
    rapl=rapl_delta(before_rapl,rapl_snapshot());dram=[r for r in rapl if 'dram' in r['name'].lower()]
    # Battery discharge reflects energy leaving battery, NOT AC input or wall power.
    batteries=sorted({b['name'] for row in rows for b in row['battery']['batteries']})
    battery_energy={name:integrate_power([(r['t'],next((b['discharge_w'] for b in r['battery']['batteries'] if b['name']==name),None)) for r in rows],max_gap=interval+2.5) for name in batteries}
    return {'provenance':'local_host_observation','observed_at':datetime.now(timezone.utc).isoformat(),
      'duration_seconds':elapsed,'samples':rows,'gpu_device_energy':gpu,'rapl_domains':rapl,'dram_domains':dram,
      'battery_discharge_energy':battery_energy,'wall_energy_joules':None,'workload_gpu_energy_joules':None,
      'idle_residency':idle_delta(before_idle,idle_snapshot(),elapsed),'temperatures':temperatures(),
      'renewable_meter':read_renewable_meter(renewable_meter),'notes':['GPU energy estimated from device power; not per-process energy.', 'RAPL domains are not additive without verified topology.', 'Battery discharge is not wall energy; unavailable readings remain null.']}
