"""Bounded local read-only hardware observation. Optional CPU affinity affects only this child."""
import argparse, json, os, time, shutil, subprocess, math
from backend.app.services.edge_power import (host_snapshot,idle_snapshot,idle_delta,rapl_snapshot,rapl_delta,
    cpu_utilization_snapshot,cpu_utilization_delta,sla_summary,cpu_topology,pinning_preview)


def gpu_snapshot():
    if not shutil.which('nvidia-smi'): return {'status':'unavailable','gpus':[]}
    try:
        r=subprocess.run(['nvidia-smi','--query-gpu=index,name,power.draw,temperature.gpu,utilization.gpu','--format=csv,noheader,nounits'],capture_output=True,text=True,timeout=5,check=True)
        import csv
        rows=[]
        for row in csv.reader(r.stdout.splitlines(),skipinitialspace=True):
            if len(row)!=5: continue
            def val(x):
                try:
                    v=float(x);return v if math.isfinite(v) and v>=0 else None
                except ValueError:return None
            rows.append({'index':row[0],'name':row[1],'power_w':val(row[2]),'temperature_c':val(row[3]),'utilization_percent':val(row[4])})
        return {'status':'instantaneous_power_not_energy','gpus':rows}
    except (OSError,subprocess.SubprocessError):return {'status':'unavailable','gpus':[]}


def main():
    p=argparse.ArgumentParser();p.add_argument('--seconds',type=float,default=2);p.add_argument('--pin-preview-core',action='store_true',help='Apply affinity to this process only; never alters K3s');p.add_argument('--samples',type=int,default=100)
    a=p.parse_args()
    if not math.isfinite(a.seconds) or not 0.1<=a.seconds<=30 or not 1<=a.samples<=2000:p.error('seconds must be 0.1–30, samples 1–2000')
    result={'scope':'this host; read-only telemetry; timer wake-up latency is not workload SLA'}
    result['host']=host_snapshot(); result['gpu']=gpu_snapshot()
    previous=os.sched_getaffinity(0) if hasattr(os,'sched_getaffinity') else None
    if a.pin_preview_core:
        plan=pinning_preview(cpu_topology(),1);result['affinity_preview']=plan
        if previous is None or not plan['feasible']: p.error('no complete eligible core group')
        os.sched_setaffinity(0,plan['logical_cpus'])
    try:
        idle=idle_snapshot();rapl=rapl_snapshot();util=cpu_utilization_snapshot();start=time.monotonic();time.sleep(a.seconds);elapsed=time.monotonic()-start
        result['window_seconds']=elapsed;result['idle_residency']=idle_delta(idle,idle_snapshot(),elapsed);result['rapl_deltas']=rapl_delta(rapl,rapl_snapshot());result['cpu_utilization_percent']=cpu_utilization_delta(util,cpu_utilization_snapshot())
        latency=[]
        for _ in range(a.samples):
            start=time.perf_counter_ns();time.sleep(.005);latency.append(max(0,(time.perf_counter_ns()-start)/1e6-5))
        result['timer_wakeup_latency']=sla_summary(latency)
    finally:
        if a.pin_preview_core and previous is not None:os.sched_setaffinity(0,previous)
    print(json.dumps(result,indent=2))

if __name__=='__main__':main()
