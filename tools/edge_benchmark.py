"""Bounded, equal-work host experiment. No K3s mutations or real-time guarantees."""
import argparse, hashlib, json, os, subprocess, sys, time
from pathlib import Path
from backend.app.services.edge_power import cpu_topology,pinning_preview,idle_snapshot,idle_delta,rapl_snapshot,rapl_delta,sla_summary
from backend.app.services.edge_history import record
from tools.edge_collect import atomic_text


def kernel(n=20000):
    x=7
    for i in range(n):x=(x*1664525+1013904223+i)&0xffffffff
    return x


def measure(samples, affinity=None, load_cpu=None):
    old=os.sched_getaffinity(0);proc=None
    if not 1<=samples<=500:raise ValueError('bounded samples required')
    try:
        if affinity is not None:os.sched_setaffinity(0,affinity)
        if load_cpu is not None:
            code='import os,time; os.sched_setaffinity(0,{'+str(load_cpu)+'}); end=time.monotonic()+8\nwhile time.monotonic()<end: sum(range(10000))'
            proc=subprocess.Popen([sys.executable,'-c',code],stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
            time.sleep(.15)
        idle=idle_snapshot();rapl=rapl_snapshot();start=time.monotonic();values=[];digest=hashlib.sha256()
        for _ in range(samples):
            t=time.perf_counter_ns();result=kernel();values.append((time.perf_counter_ns()-t)/1e6);digest.update(result.to_bytes(4,'big'))
        elapsed=time.monotonic()-start
        return {'duration_seconds':elapsed,'affinity':sorted(os.sched_getaffinity(0)),'background_load_requested_cpu':load_cpu,
            'work_digest':digest.hexdigest(),'iterations_per_sample':20000,'latency':sla_summary(values),'samples_ms':values,
            'rapl_domains':rapl_delta(rapl,rapl_snapshot()),'idle_residency':idle_delta(idle,idle_snapshot(),elapsed)}
    finally:
        if proc is not None:
            if proc.poll() is None:proc.terminate()
            try:proc.wait(timeout=2)
            except subprocess.TimeoutExpired:proc.kill();proc.wait()
        os.sched_setaffinity(0,old)


def run(samples=100,repeats=3):
    if not 1<=repeats<=5:raise ValueError('bounded repetitions required')
    if not hasattr(os,'sched_getaffinity'):raise RuntimeError('Linux affinity required')
    pin=pinning_preview(cpu_topology(),1); allowed=sorted(os.sched_getaffinity(0)); rows=[]
    conditions=[('shared',None,None),('shared_with_background',None,allowed[0])]
    if pin['feasible']:
        cpus=pin['logical_cpus'];others=[c for c in allowed if c not in cpus]
        conditions.append(('pinned',cpus,None))
        if others:conditions.append(('pinned_with_background_on_other_core',cpus,others[0]))
    for r in range(repeats):
        order=conditions if r%2==0 else list(reversed(conditions))
        for name,affinity,load in order:rows.append({'trial':r,'condition':name,**measure(samples,affinity,load)})
    return {'provenance':'measured_local_benchmark','scope':'synthetic equal-work CPU kernel latency; not Kubernetes workload SLA','pinning_available':pin['feasible'],'same_work_digest':len({r['work_digest'] for r in rows})==1,'trials':rows,'gpu_comparison':None,'notes':['No exclusive cores: affinity does not prevent unrelated processes.','RAPL and C-state intervals may be unavailable or too short.','No real AI inference or GPU comparison is claimed.']}


def main():
    p=argparse.ArgumentParser();p.add_argument('--samples',type=int,default=100);p.add_argument('--repeats',type=int,default=3);p.add_argument('--output',type=Path,required=True);a=p.parse_args();d=run(a.samples,a.repeats);atomic_text(a.output,json.dumps(d,indent=2));record('benchmark','measured_local_benchmark',d);print('Completed local CPU experiment:',a.output)
if __name__=='__main__':main()
