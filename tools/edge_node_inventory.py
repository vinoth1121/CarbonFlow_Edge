"""Read current Kubernetes node capacity and Pod requests; inventory is not a reservation."""
import argparse,json,subprocess
from decimal import Decimal
from backend.app.services.edge_power import battery_snapshot

def cpu_milli(v):
    if not isinstance(v,str):raise ValueError('CPU quantity required')
    factors={'n':Decimal('.000001'),'u':Decimal('.001'),'m':Decimal(1)}
    suffix=v[-1:];value=Decimal(v[:-1])*factors[suffix] if suffix in factors else Decimal(v)*1000
    if not value.is_finite() or value<0:raise ValueError('invalid CPU quantity')
    return int(value.to_integral_value(rounding='ROUND_CEILING'))

def inventory(nodes,pods,local_node):
    # Sum requests conservatively; init containers/pod-level resources/overhead may require additional accounting.
    records=[]
    for node in nodes:
        name=node['metadata']['name'];alloc=cpu_milli(node['status']['allocatable']['cpu']);used=0;uncertain=False
        for pod in pods:
            spec=pod['spec'];status=pod.get('status',{})
            if spec.get('nodeName')!=name or status.get('phase') in ('Succeeded','Failed'):continue
            if spec.get('initContainers') or spec.get('resources') or spec.get('overhead'):uncertain=True
            for c in spec.get('containers',[]):used+=cpu_milli(c.get('resources',{}).get('requests',{}).get('cpu','0'))
        records.append({'node':name,'ready':any(c.get('type')=='Ready' and c.get('status')=='True' for c in node['status'].get('conditions',[])),'allocatable_cpu_millicores':alloc,'requested_cpu_millicores':used,'request_accounting_incomplete':uncertain,'battery':battery_snapshot() if name==local_node else None,'green_inventory':None,'note':'No verified CPU pool allocation or renewable supply inferred from generic node metrics.'})
    return {'provenance':'kubernetes_read_only_snapshot','nodes':records,'execution_authorized':False}

def get(resource,all_namespaces=False):
    args=['kubectl','--request-timeout=10s','get',resource,'-o','json']+(['-A'] if all_namespaces else [])
    return json.loads(subprocess.run(args,capture_output=True,text=True,check=True,timeout=15).stdout)['items']
if __name__=='__main__':
    import socket
    p=argparse.ArgumentParser();p.add_argument('--local-node',default=socket.gethostname());a=p.parse_args()
    if a.local_node!=socket.gethostname():p.error('local node must match host name for battery association')
    print(json.dumps(inventory(get('nodes'),get('pods',True),a.local_node),indent=2))
