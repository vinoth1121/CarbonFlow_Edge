"""Reproducible synthetic multi-node comparisons and battery-policy test scenarios."""
import json,random,argparse
from datetime import datetime,timedelta,timezone
from pathlib import Path
from backend.app.services.green_cores import CoreInventory,rank_candidates,renewable_active_cores
from backend.app.services.edge_power import battery_policy
from backend.app.services.edge_eviction import eviction_preview
from backend.app.services.scheduling_constraints import WorkloadConstraints,SchedulingNode,ExecutionCandidate
from tools.edge_collect import atomic_text


def simulate(n=200,seed=42):
    if not 1<=n<=1000:raise ValueError('bounded scenarios required')
    rng=random.Random(seed);now=datetime(2026,12,6,0,tzinfo=timezone.utc);rows=[]
    for i in range(n):
        crit='critical' if i%3==0 else 'flexible';w=WorkloadConstraints(f'sim-{i}',crit,1000,128,crit!='critical',frozenset({'cpu'}),now+timedelta(seconds=120));opts=[]
        for j in range(3):
            node=SchedulingNode(f'node-{j}','simulated',True,4000,4096,frozenset({'cpu'}));c=ExecutionCandidate(f'node-{j}',node,'cpu',now,rng.randint(30,145));regular=4;green=renewable_active_cores(4,rng.randint(0,12),3);cores=CoreInventory(regular,rng.randint(0,regular),green,rng.randint(0,green));state=battery_policy(rng.randint(20,100),'normal');opts.append((c,cores,state,str(rng.randint(50,300)),str(rng.randint(200,800))))
        results={s:rank_candidates(w,opts,now,strategy=s)['recommended'] for s in ('green_cores','carbon','performance')}
        rows.append({'case':i,'criticality':crit,'strategies':{s:None if r is None else {k:r[k] for k in ('node','estimated_carbon_gco2e','energy_joules','runtime_seconds','green_score','eligible')} for s,r in results.items()}})
    # Pairwise comparison only where both strategies select eligible candidates.
    comparisons=[]
    for a,b in [('green_cores','performance'),('carbon','performance')]:
        paired=[(r['strategies'][a],r['strategies'][b]) for r in rows if r['strategies'][a] and r['strategies'][b]]
        comparisons.append({'strategy':a,'reference':b,'paired_cases':len(paired),'lower_estimated_emissions':sum(float(x['estimated_carbon_gco2e'])<float(y['estimated_carbon_gco2e']) for x,y in paired),'same_estimated_emissions':sum(float(x['estimated_carbon_gco2e'])==float(y['estimated_carbon_gco2e']) for x,y in paired),'higher_estimated_emissions':sum(float(x['estimated_carbon_gco2e'])>float(y['estimated_carbon_gco2e']) for x,y in paired)})
    workloads=[{'uid':'critical','criticality':'critical','cores':2,'interruptible':False,'recoverable':False},{'uid':'batch','criticality':'flexible','cores':2,'interruptible':True,'recoverable':True}]
    trace=[];previous='normal'
    for soc in (80,30,29,35,39,40,35,None,45):
        p=eviction_preview(soc,previous,workloads,capacity_deficit_cores=2);trace.append(p);previous=p['policy_state']
    return {'provenance':'simulated_scenario','seed':seed,'cases':n,'comparisons':comparisons,'battery_threshold_trace':trace,'rows':rows,'limitations':'Assumed capacity, renewable supply, intensity, energy and runtime; not physical measurements or proof of savings.'}

if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('--cases',type=int,default=200);p.add_argument('--output',type=Path,required=True);a=p.parse_args();atomic_text(a.output,json.dumps(simulate(a.cases),indent=2));print('Synthetic comparison saved',a.output)
