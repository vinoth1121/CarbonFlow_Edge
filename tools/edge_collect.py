"""Collect finite local evidence and optionally export Prometheus textfile metrics."""
import argparse,json,os,tempfile
from pathlib import Path
from backend.app.services.edge_measurements import observe
from backend.app.services.edge_history import record


def metrics(data):
    lines=[]
    def add(name,value,labels=''):
        if value is not None:lines.append(f'carbonflow_edge_{name}{labels} {value}')
    samples=data['samples'];last=samples[-1] if samples else {}
    add('battery_soc_percent',last.get('battery',{}).get('soc_percent'))
    add('renewable_watts',(data['renewable_meter'] or {}).get('renewable_w'))
    add('window_seconds',data['duration_seconds'])
    from datetime import datetime
    add('observation_timestamp_seconds',datetime.fromisoformat(data['observed_at']).timestamp())
    for i,(_,v) in enumerate(sorted(data['gpu_device_energy'].items())):
        add('gpu_window_joules',v['joules'],f'{{device="{i}"}}')
        add('gpu_window_coverage_ratio',v['coverage'],f'{{device="{i}"}}')
    for v in data['idle_residency']:
        state=str(v['name']);cpu=v['cpu'];sid=str(v['state_id'])
        if state.isascii() and state.replace('-','').replace('_','').isalnum() and type(cpu)is int and sid.isalnum():
            add('idle_residency_percent',v['residency_percent'],f'{{cpu="{cpu}",state="{state}",state_id="{sid}"}}')
    return '\n'.join(lines)+'\n'


def atomic_text(path,text):
    path=Path(path);path.parent.mkdir(parents=True,exist_ok=True)
    fd,tmp=tempfile.mkstemp(dir=path.parent,prefix='.edge-')
    try:
        with os.fdopen(fd,'w') as f:f.write(text);f.flush();os.fsync(f.fileno())
        os.replace(tmp,path)
    finally:
        if os.path.exists(tmp):os.unlink(tmp)


def main():
    p=argparse.ArgumentParser();p.add_argument('--seconds',type=float,default=5);p.add_argument('--interval',type=float,default=1);p.add_argument('--windows',type=int,default=1);p.add_argument('--meter',type=Path);p.add_argument('--prom-file',type=Path);p.add_argument('--output',type=Path);a=p.parse_args()
    if not 1<=a.windows<=60:p.error('windows must be 1–60')
    for _ in range(a.windows):
        data=observe(a.seconds,a.interval,renewable_meter=a.meter);i=record('telemetry','local_host_observation',data)
        if a.output:atomic_text(a.output,json.dumps(data,indent=2))
        if a.prom_file:atomic_text(a.prom_file,metrics(data))
        print(json.dumps({'history_id':i,'observed_at':data['observed_at'],'battery':data['samples'][-1]['battery']['soc_percent'],'gpu_devices':len(data['gpu_device_energy']),'rapl_domains':len(data['rapl_domains']),'cstate_intervals':len(data['idle_residency'])}),flush=True)
if __name__=='__main__':main()
