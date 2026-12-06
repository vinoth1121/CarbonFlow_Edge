"""Battery-driven preview with deterministic IDs. No Kubernetes writes."""
import hashlib, json
from .green_cores import count
from .edge_power import battery_policy


def eviction_preview(soc, previous, workloads, *, capacity_deficit_cores):
    count(capacity_deficit_cores,'capacity_deficit_cores')
    state=battery_policy(soc,previous)
    eligible=[]; protected=[]; seen=set()
    for w in workloads:
        uid=w['uid']; criticality=w['criticality']; cores=count(w['cores'],'cores',1)
        if not isinstance(uid,str) or not uid or uid in seen: raise ValueError('invalid or duplicate workload UID')
        seen.add(uid)
        if criticality not in ('critical','flexible'): raise ValueError('invalid criticality')
        if type(w['interruptible']) is not bool or type(w['recoverable']) is not bool: raise ValueError('explicit interruption and recovery flags required')
        if criticality=='flexible' and w['interruptible'] and w['recoverable']:
            eligible.append((uid,cores))
        else: protected.append(uid)
    selected=[]; released=0
    # Largest first minimizes the count of interrupted workloads; not optimal lost work.
    if state=='conserve' and soc is not None and soc<30:
        for uid,cores in sorted(eligible,key=lambda p:(-p[1],p[0])):
            if released>=capacity_deficit_cores: break
            selected.append(uid); released+=cores
    result={'policy_state':state,'soc_percent':soc,'previous_policy_state':previous,'capacity_deficit_cores':capacity_deficit_cores,
        'proposed_eviction_uids':selected,'protected_uids':sorted(protected),'released_cores_if_approved':released,
        'unresolved_deficit':max(0,capacity_deficit_cores-released),'execution_authorized':False,
        'mode':'preview_only','recovery':'eligible_for_review' if state=='normal' else 'hold',
        'requires_fresh_eligibility_and_independent_approval':True}
    result['proposal_id']=hashlib.sha256(json.dumps(result,sort_keys=True).encode()).hexdigest()
    return result
