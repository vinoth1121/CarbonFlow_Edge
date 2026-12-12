"""Explicit local operator workflow; no remote shell, no implicit mutation."""
import argparse,json,subprocess,shutil,re,time
from backend.app.services.edge_recovery import RecoveryLedger,NAMESPACE,proposal
from tools.edge_battery_monitor import collect, decision


def kubectl(args):
    if not shutil.which('kubectl'):raise RuntimeError('kubectl unavailable')
    r=subprocess.run(['kubectl','--request-timeout=10s',*args],capture_output=True,text=True,timeout=15,check=True)
    return json.loads(r.stdout)


def get_job(name):
    if not re.fullmatch(r'cf-edge-restartable-[a-z0-9][a-z0-9-]{0,34}',name):raise ValueError('research Job name required')
    return kubectl(['-n',NAMESPACE,'get','job',name,'-o','json'])


def qualified_soc(action):
    samples = collect()
    if decision(samples, time.monotonic()) != action:
        raise ValueError("Current battery samples do not meet recovery hysteresis")
    return samples[-1][1]["soc_percent"]


def get_pods(name):
    return kubectl(["-n", NAMESPACE, "get", "pods", "-l", f"batch.kubernetes.io/job-name={name}", "-o", "json"])["items"]


def main():
    p=argparse.ArgumentParser(description=__doc__);sp=p.add_subparsers(dest='command',required=True)
    plan=sp.add_parser('plan');plan.add_argument('action',choices=['suspend','resume']);plan.add_argument('name');plan.add_argument('--local-node',required=True,help='Verified hostname label of this physical battery-powered node')
    for name in ('approve','apply','status','verify'):
        sub=sp.add_parser(name);sub.add_argument('id')
        if name in ('approve', 'apply'):sub.add_argument('--confirm',required=True,help='Type the exact proposal ID after reviewing it')
    a=p.parse_args();ledger=RecoveryLedger()
    if a.command=='plan':
        # Validate local hostname mapping before using local battery for remote decisions.
        import socket
        if a.local_node!=socket.gethostname():p.error('local node must match this host name; custom node names require separate review')
        obj=get_job(a.name);d=proposal(obj,a.local_node,qualified_soc(a.action),a.action);i=ledger.create(d);print(json.dumps({'id':i,**ledger.get(i)},indent=2));return
    if a.command in ('approve', 'apply') and a.confirm!=a.id:p.error('confirmation must match proposal ID')
    if a.command=='approve':ledger.approve(a.id)
    elif a.command=='apply':
        import socket
        d=ledger.get(a.id)['payload']
        if socket.gethostname()!=d['node']:p.error('proposal is for a different host')
        def patch(name,operations):return kubectl(['-n',NAMESPACE,'patch','job',name,'--type=json','-p',json.dumps(operations),'-o','json'])
        soc = qualified_soc(d['action'])
        ledger.apply(a.id, get_job(d['name']), soc, patch, pods=get_pods(d['name']))
    elif a.command == 'verify':
        name = ledger.get(a.id)['payload']['name']
        print(json.dumps({'verified': ledger.verify(a.id, get_job(name), get_pods(name))}))
        return
    print(json.dumps(ledger.get(a.id),indent=2))
if __name__=='__main__':main()
