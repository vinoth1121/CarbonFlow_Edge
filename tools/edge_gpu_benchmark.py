"""Optional real CPU/CUDA numerical inference experiment with identical input/weights.
No pretrained model, no downloads. Device-wide GPU energy is an estimate only.
"""
import argparse,hashlib,json,time,threading
from pathlib import Path
from backend.app.services.edge_measurements import gpu_power_snapshot,integrate_power
from backend.app.services.edge_power import rapl_snapshot,rapl_delta,sla_summary
from tools.edge_collect import atomic_text


def run(samples=20,size=128):
    if not 1<=samples<=100 or not 16<=size<=512:raise ValueError('bounded workload required')
    try:import torch
    except ImportError:return {'status':'torch_unavailable','cpu':None,'gpu':None,'notes':'No framework installed; no measurements fabricated.'}
    old_threads=torch.get_num_threads();torch.set_num_threads(min(2,old_threads));generator=torch.Generator(device='cpu').manual_seed(41)
    x=torch.randn((size,size),generator=generator);w1=torch.randn((size,size),generator=generator);w2=torch.randn((size,16),generator=generator)
    out={'scope':'fixed independently initialized two-layer inference kernel; not trained AI or production latency','torch_version':torch.__version__,'samples':samples,'size':size,'gpu':None,'cpu':None}
    try:
        def measure(device):
            a,b,c=[t.to(device) for t in (x,w1,w2)];sync=lambda:torch.cuda.synchronize() if device=='cuda' else None
            with torch.inference_mode():
                for _ in range(3):y=torch.relu(a@b)@c
                sync();rapl=rapl_snapshot();rows=[];gpu_samples=[];start=time.monotonic();stop=threading.Event()
                def poll():
                    while not stop.is_set():
                        stamp=time.monotonic();gpu_samples.append((stamp,gpu_power_snapshot()));stop.wait(.25)
                sampler=threading.Thread(target=poll,daemon=True) if device=='cuda' else None
                if sampler:sampler.start()
                try:
                    for _ in range(samples):
                        t=time.perf_counter_ns();y=torch.relu(a@b)@c;sync();rows.append((time.perf_counter_ns()-t)/1e6)
                    elapsed=time.monotonic()-start
                finally:
                    stop.set()
                    if sampler:sampler.join(timeout=3)
                gpu={}
                for key in {k for _,snapshot in gpu_samples for k in snapshot}:
                    # Window cannot be extrapolated to unobserved start/end; raw integration is partial measurement only.
                    gpu[key]=integrate_power([(t,snapshot.get(key,{}).get('power_w')) for t,snapshot in gpu_samples],max_gap=3)
                return {'duration_seconds':elapsed,'latency':sla_summary(rows),'rapl_domains':rapl_delta(rapl,rapl_snapshot()),'sampled_gpu_energy':gpu,'workload_gpu_energy_joules':None},y.cpu()
        out['cpu'],cpu=measure('cpu')
        if torch.cuda.is_available():
            try:out['gpu'],gpu=measure('cuda');out['outputs_match']=bool(torch.allclose(cpu,gpu,rtol=1e-3,atol=1e-3));out['gpu_status']='measured_compute'
            except (RuntimeError,OSError):out['gpu_status']='cuda_execution_failed';out['gpu']=None
        else:out['gpu_status']='cuda_unavailable'
        return out
    finally:torch.set_num_threads(old_threads)

if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('--samples',type=int,default=20);p.add_argument('--size',type=int,default=128);p.add_argument('--output',required=True,type=Path);a=p.parse_args();atomic_text(a.output,json.dumps(run(a.samples,a.size),indent=2));print('Inference benchmark saved:',a.output)
