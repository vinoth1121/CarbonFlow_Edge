#!/usr/bin/env python3
"""Read-only Kubernetes placement and workload advisory. Never submits or binds pods."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import time
import unittest
from decimal import Decimal
from datetime import datetime, timezone

VERSION = 'CF-Placement-Advisory-0.2'
# Opt-in annotations are a research input contract, not a change to Kubernetes.
DURATION = 'carbonflow-edge/research-duration-minutes'
DEADLINE = 'carbonflow-edge/research-deadline-utc'
OPT_IN = 'carbonflow-edge/research-advisory'
WHEN_HASH = '0bfb9f558a640df5b354f9ac9e4cdb7122fc0ba011e7847531e53d4f409c0e10'


def quantity(value):
    m = re.fullmatch(r'([+]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?)([a-zA-Z]*)', str(value))
    if not m:
        raise ValueError('Unsupported resource quantity')
    n = Decimal(m[1]); suffix = m[2]
    factors = {'': 1, 'n': Decimal('1e-9'), 'u': Decimal('1e-6'), 'm': Decimal('1e-3'),
               'k': 1000, 'M': 10**6, 'G': 10**9, 'T': 10**12, 'P': 10**15, 'E': 10**18,
               **{p+'i': 1024**i for i,p in enumerate('KMGTPE',1)}}
    if suffix not in factors or not n.is_finite() or n < 0:
        raise ValueError('Unsupported resource quantity')
    return n * factors[suffix]


def req(spec, strict=False):
    # Sum regular and init requests: conservative upper bound, not kube-scheduler equivalence.
    result = dict(cpu=Decimal(0), memory=Decimal(0))
    if spec.get('resources'):
        raise ValueError('Pod-level resources unsupported')
    for c in spec.get('containers', []) + spec.get('initContainers', []):
        r = c.get('resources', {}).get('requests', {})
        if strict and (set(r) - {'cpu','memory'} or not {'cpu','memory'} <= set(r)):
            raise ValueError('Explicit CPU and memory only required')
        for k in result:
            result[k] += quantity(r.get(k, '0'))
    overhead = spec.get('overhead', {})
    if strict and set(overhead) - set(result):
        raise ValueError('Unsupported overhead')
    for k in result:
        result[k] += quantity(overhead.get(k, '0'))
    return result


def active(p):
    return p.get('status', {}).get('phase') not in ('Succeeded','Failed')


def inventory(nodes, pods):
    result = []
    for n in nodes:
        name = n['metadata']['name']; spec = n.get('spec', {}); status = n.get('status', {})
        entry = {'node':name, 'eligible_basic':False, 'reasons':[], 'labels':n['metadata'].get('labels',{})}
        result.append(entry)
        if not any(c.get('type')=='Ready' and c.get('status')=='True' for c in status.get('conditions',[])):
            entry['reasons'].append('NOT_READY')
        if spec.get('unschedulable') or n['metadata'].get('deletionTimestamp'):
            entry['reasons'].append('UNSCHEDULABLE_OR_DELETING')
        if any(t.get('effect') in ('NoSchedule','NoExecute') for t in spec.get('taints',[])):
            entry['reasons'].append('HARD_TAINT_PRESENT')
        try:
            a = status['allocatable']
            free = {k:quantity(a[k]) for k in ('cpu','memory','pods')}
            for p in pods:
                if active(p) and p.get('spec',{}).get('nodeName')==name:
                    for k,v in req(p['spec']).items(): free[k] -= v
                    free['pods'] -= 1
            entry['free'] = free
            if min(free.values()) < 0: entry['reasons'].append('REQUESTS_EXCEED_ALLOCATABLE')
        except (KeyError, ValueError, ArithmeticError):
            entry['reasons'].append('RESOURCE_ACCOUNTING_UNSUPPORTED')
        entry['eligible_basic'] = not entry['reasons']
    return result


def simple_pod(spec):
    # Narrow scope: skip rather than misrepresent unsupported scheduling constraints.
    for k in ('affinity','topologySpreadConstraints','resourceClaims','schedulingGates','runtimeClassName','hostNetwork','hostPID','hostIPC','initContainers','overhead'):
        if spec.get(k): return False
    if spec.get('schedulerName','default-scheduler') != 'default-scheduler': return False
    if any(not set(v) <= {'name','projected'} for v in spec.get('volumes',[])): return False
    if any(p.get('hostPort') for c in spec.get('containers',[]) for p in c.get('ports',[])): return False
    return bool(spec.get('containers'))


def fits(node, spec, requests):
    return (node['eligible_basic'] and all(node['labels'].get(k)==v for k,v in spec.get('nodeSelector',{}).items())
            and node['free']['pods'] >= 1 and all(node['free'][k]>=v for k,v in requests.items()))


def evaluate(nodes, pods, when, now):
    candidates=[]; pending=[]
    for p in pods:
        s=p.get('spec',{}); m=p['metadata']; a=m.get('annotations',{})
        if p.get('status',{}).get('phase')!='Pending' or s.get('nodeName') or m.get('deletionTimestamp'): continue
        e={'namespace':m.get('namespace','default'),'pod':m['name'],'status':'NOT_OPTED_IN'}; pending.append(e)
        if a.get(OPT_IN) != 'true': continue
        if not simple_pod(s): e['status']='UNSUPPORTED_SCHEDULING_CONSTRAINTS'; continue
        try:
            r=req(s, True); duration=int(a[DURATION]); deadline=datetime.fromisoformat(a[DEADLINE].replace('Z','+00:00'))
            if not (1<=duration<=60 and deadline.utcoffset() is not None and deadline.timestamp()>now): raise ValueError()
        except (KeyError, ValueError, TypeError, ArithmeticError): e['status']='INVALID_OR_MISSING_RESEARCH_INPUT'; continue
        possible=[n['node'] for n in nodes if fits(n,s,r)]
        if not possible: e['status']='NO_BASIC_RESOURCE_FIT'; continue
        windows=when(duration, deadline.timestamp())
        if not windows: e['status']='NO_VALID_CARBON_WINDOW'; continue
        e['status']='RESEARCH_CANDIDATE'; candidates.append({**e,'basic_fit_nodes':possible,'deadline_utc':deadline.astimezone(timezone.utc).isoformat(),'window':windows})
    candidates.sort(key=lambda c:(c['deadline_utc'], c['window']['predicted_gCO2_per_kWh'], c['namespace'],c['pod']))
    return pending,candidates


def get_json(resource, all_namespaces=False):
    cmd=['kubectl','--request-timeout=15s','get',resource]
    if all_namespaces: cmd.append('--all-namespaces')
    cmd+=['-o','json']
    r=subprocess.run(cmd, capture_output=True, text=True, timeout=25, check=True)
    return json.loads(r.stdout)['items']


def load_when():
    import importlib.util
    p=Path.home()/'.local/state/carbonflow-scheduler-advisory/advisory.py'
    if hashlib.sha256(p.read_bytes()).hexdigest()!=WHEN_HASH: raise ValueError('Installed WHEN advisory differs from known V0.1 script')
    spec=importlib.util.spec_from_file_location('cf_when',p); module=importlib.util.module_from_spec(spec); spec.loader.exec_module(module)
    return module


def report():
    flags={'version':VERSION,'research_only':True,'scheduler_eligible':False,'execution_authorized':False,'submission_performed':False,
           'scope':'CPU/memory/pod-count snapshot; not full Kubernetes feasibility, future capacity, node carbon ranking or execution'}
    try:
        m=load_when(); raw_nodes=get_json('nodes'); pods=get_json('pods',True); nodes=inventory(raw_nodes,pods)
        rows=m.read_latest(Path.home()/'.local/state/carbonflow-cncie-hourly'); now=time.time()
        def when(duration, deadline): return m.plan(rows,now,duration*60,deadline)['recommendation']
        pending,candidates=evaluate(nodes,pods,when,now)
        summary=[]
        for n in nodes:
            e={k:v for k,v in n.items() if k not in ('labels','free')}
            if 'free' in n: e['request_headroom']={'cpu_cores':str(n['free']['cpu']),'memory_bytes':str(n['free']['memory']),'pod_slots':str(n['free']['pods'])}
            summary.append(e)
        return {**flags,'status':'READ_ONLY_ADVISORY_AVAILABLE' if candidates else 'NO_OPTED_IN_FEASIBLE_WORKLOAD_ADVICE',
                'nodes':summary,'pending_pods':pending,'ranked_workloads':candidates,'recommendation':candidates[0] if candidates else None,
                'node_selection_policy':'All basic-fit nodes retained; no per-node carbon or runtime evidence','ranking_policy':'Earliest explicit deadline, then lowest predicted window intensity; not a global optimization',
                'annotation_contract':{OPT_IN:'true',DURATION:'integer 1–60',DEADLINE:'timezone-aware ISO 8601 future deadline'}}
    except (OSError, ValueError, KeyError, ArithmeticError, subprocess.SubprocessError) as e:
        return {**flags,'status':'BLOCKED','reason':str(e),'recommendation':None}


class Tests(unittest.TestCase):
    def node(self): return {'metadata':{'name':'n','labels':{'zone':'x'}},'status':{'conditions':[{'type':'Ready','status':'True'}],'allocatable':{'cpu':'2','memory':'2Gi','pods':'10'}}}
    def pod(self): return {'metadata':{'name':'p','annotations':{OPT_IN:'true',DURATION:'30',DEADLINE:'2030-01-01T00:00:00Z'}},'spec':{'containers':[{'resources':{'requests':{'cpu':'500m','memory':'256Mi'}}}]},'status':{'phase':'Pending'}}
    def test_quantity(self): self.assertEqual(quantity('500m'), Decimal('.5')); self.assertEqual(quantity('1Gi'),1024**3)
    def test_fit(self): self.assertTrue(fits(inventory([self.node()],[])[0],self.pod()['spec'],req(self.pod()['spec'],True)))
    def test_taint(self): n=self.node(); n['spec']={'taints':[{'effect':'NoSchedule'}]}; self.assertFalse(inventory([n],[])[0]['eligible_basic'])
    def test_notready(self): n=self.node(); n['status']['conditions']=[]; self.assertFalse(inventory([n],[])[0]['eligible_basic'])
    def test_used(self): p=self.pod(); p['spec']['nodeName']='n'; self.assertEqual(inventory([self.node()],[p])[0]['free']['cpu'],Decimal('1.5'))
    def test_selector(self): p=self.pod(); p['spec']['nodeSelector']={'zone':'y'}; self.assertFalse(fits(inventory([self.node()],[])[0],p['spec'],req(p['spec'])))
    def test_complex(self): p=self.pod(); p['spec']['affinity']={'nodeAffinity':{}}; self.assertFalse(simple_pod(p['spec']))
    def test_missing_requests(self): p=self.pod(); p['spec']['containers']=[{}]; self.assertRaises(ValueError,req,p['spec'],True)
    def test_optin(self): p=self.pod(); p['metadata']['annotations']={}; self.assertEqual(evaluate(inventory([self.node()],[]),[p],lambda *a: {},0)[0][0]['status'],'NOT_OPTED_IN')
    def test_no_window(self): self.assertEqual(evaluate(inventory([self.node()],[]),[self.pod()],lambda *a: None,0)[0][0]['status'],'NO_VALID_CARBON_WINDOW')
    def test_candidate(self): self.assertEqual(evaluate(inventory([self.node()],[]),[self.pod()],lambda *a: {'predicted_gCO2_per_kWh':300},0)[1][0]['basic_fit_nodes'],['n'])
    def test_no_pods(self): self.assertEqual(evaluate(inventory([self.node()],[]),[],lambda *a: None,0),([],[]))


def main():
    p=argparse.ArgumentParser(description=__doc__); p.add_argument('--install',action='store_true'); p.add_argument('--self-test',action='store_true'); a=p.parse_args()
    os.umask(0o077)
    if a.install or a.self_test:
        if not unittest.TextTestRunner().run(unittest.defaultTestLoader.loadTestsFromTestCase(Tests)).wasSuccessful(): return 1
        if a.self_test and not a.install: return 0
    if a.install:
        d=Path.home()/'.local/state/carbonflow-scheduler-advisory'; d.mkdir(parents=True,exist_ok=True); target=d/'placement-advisory.py'; data=Path(__file__).read_bytes()
        if target.exists() and target.read_bytes()!=data: raise SystemExit('Different existing placement module preserved')
        if not target.exists():
            with target.open('xb') as f: f.write(data)
            target.chmod(0o700)
        print('Installed:',target,file=sys.stderr)
    r=report(); print(json.dumps(r,indent=2)); return 2 if r['status']=='BLOCKED' else 0

if __name__=='__main__': sys.exit(main())
