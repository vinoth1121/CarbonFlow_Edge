"""Paired bounded host idle vs controlled CPU activity; no sysfs writes or workload eviction."""
import argparse,json,subprocess,sys,time
from pathlib import Path
from backend.app.services.edge_power import idle_snapshot,idle_delta,rapl_snapshot,rapl_delta
from tools.edge_collect import atomic_text


def trial(seconds,active):
    proc=None
    try:
        if active:
            code=f'import time\nend=time.monotonic()+{seconds+1}\nwhile time.monotonic()<end: sum(range(10000))'
            proc=subprocess.Popen([sys.executable,'-c',code],stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL);time.sleep(.1)
        idle=idle_snapshot();rapl=rapl_snapshot();start=time.monotonic();time.sleep(seconds);duration=time.monotonic()-start
        return {'condition':'background_cpu_activity' if active else 'no_added_activity','seconds':duration,'rapl_domains':rapl_delta(rapl,rapl_snapshot()),'idle_residency':idle_delta(idle,idle_snapshot(),duration)}
    finally:
        if proc:
            if proc.poll() is None:proc.terminate()
            try:proc.wait(timeout=2)
            except subprocess.TimeoutExpired:proc.kill();proc.wait()


def run(seconds=5,repeats=3):
    if not 1<=seconds<=15 or not 1<=repeats<=5:raise ValueError('bounded observation required')
    # Missing C-states/RAPL are not a reason to generate synthetic observations.
    if not idle_snapshot() and not rapl_snapshot():return {'status':'unavailable','trials':[],'reason':'No readable C-state or RAPL counters'}
    rows=[]
    for i in range(repeats):
        for active in ([True,False] if i%2==0 else [False,True]):rows.append({'trial':i,**trial(seconds,active)})
    return {'status':'measured_host_windows','trials':rows,'scope':'host-level fixed-duration observations; not equal useful work, no claim of causality or guaranteed C6 savings'}
if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('--seconds',type=int,default=5);p.add_argument('--repeats',type=int,default=3);p.add_argument('--output',required=True,type=Path);a=p.parse_args();atomic_text(a.output,json.dumps(run(a.seconds,a.repeats),indent=2));print('C-state report saved:',a.output)
