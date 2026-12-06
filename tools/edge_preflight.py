"""Read-only local readiness check. No credentials printed; no cluster or DB writes."""
import json,subprocess,shutil,sys,socket
from pathlib import Path
from backend.app.services.edge_power import host_snapshot,pinning_preview


def run_command(argv):
    if not shutil.which(argv[0]):return {'status':'not_installed'}
    try:
        r=subprocess.run(argv,capture_output=True,text=True,timeout=10)
        return {'status':'ok' if r.returncode==0 else 'failed','exit_code':r.returncode}
    except (OSError,subprocess.SubprocessError):return {'status':'unavailable'}


def report():
    host=host_snapshot();top=host['cpu_topology'];cfg=Path.home()/'.config/carbonflow-edge'
    return {'scope':'current host; checks do not demonstrate live execution','python':sys.version.split()[0],
      'hostname':socket.gethostname(),'battery_present':bool(host['battery']['batteries']),'soc_percent':host['battery']['soc_percent'],
      'rapl_domains':[r['name'] for r in host['rapl']],'idle_states':sorted({r['name'] for r in host['idle_states']}),
      'pinning_preview':pinning_preview(top,1),'administrator_config_present':(cfg/'admin.json').is_file(),
      'kubernetes':run_command(['kubectl','--request-timeout=5s','get','nodes','-o','name']),
      'webhook_permission':run_command(['kubectl','--request-timeout=5s','auth','can-i','create','mutatingwebhookconfigurations.admissionregistration.k8s.io']),
      'nvidia':run_command(['nvidia-smi','-L']),'openssl':run_command(['openssl','version']),
      'docker':run_command(['docker','info','--format','{{.ServerVersion}}'])}
if __name__=='__main__':print(json.dumps(report(),indent=2))
