"""Read-only Linux telemetry and fail-closed battery policy. Never changes sysfs."""
from pathlib import Path
from datetime import datetime, timezone
import os, time, math, statistics
from .green_cores import number


def read_text(path):
    try:
        return path.read_text().strip()
    except (OSError, UnicodeError):
        return None


def read_int(path, minimum=0):
    try:
        v=int(read_text(path))
        return v if v>=minimum else None
    except (ValueError, TypeError):
        return None


def battery_snapshot(root=Path('/sys/class/power_supply')):
    batteries=[]; mains=[]
    for p in sorted(Path(root).glob('*')):
        kind=read_text(p/'type')
        if kind=='Battery':
            if read_int(p/'present')==0:
                continue
            soc=read_int(p/'capacity'); power=read_int(p/'power_now')
            if power is None:
                current=read_int(p/'current_now'); voltage=read_int(p/'voltage_now')
                if current is not None and voltage is not None:power=current*voltage/1e6
            status=read_text(p/'status')
            batteries.append({'name':p.name,'soc_percent':soc if soc is not None and soc<=100 else None,
               'status':status,'power_w':power/1e6 if power is not None else None,
               'discharge_w':power/1e6 if power is not None and status=='Discharging' else None})
        elif kind in ('Mains','USB','USB_C','USB_PD'):
            online=read_int(p/'online'); mains.append(online==1 if online in (0,1) else None)
    valid=[b['soc_percent'] for b in batteries]
    return {'source':'linux_sysfs','batteries':batteries,
        'soc_percent':min(valid) if valid and all(v is not None for v in valid) else None,
        'ac_online':True if True in mains else False if mains and all(v is False for v in mains) else None}


def battery_policy(soc, previous='unknown', *, low=30, recover=40):
    """Policy with explicit hysteresis. Missing data cannot trigger eviction."""
    if previous not in ('unknown','normal','conserve'):
        raise ValueError('invalid prior battery state')
    low=number(low,'low',0,100); recover=number(recover,'recover',0,100)
    if recover<=low: raise ValueError('recovery threshold must exceed low threshold')
    if soc is None: return 'unknown'
    soc=number(soc,'soc',0,100)
    if soc<low or (previous in ('conserve','unknown') and soc<recover): return 'conserve'
    return 'normal'


def cpu_topology(root=Path('/sys/devices/system/cpu')):
    allowed=set(os.sched_getaffinity(0)) if hasattr(os,'sched_getaffinity') else None
    rows=[]
    for p in sorted(Path(root).glob('cpu[0-9]*'),key=lambda p:int(p.name[3:])):
        cpu=int(p.name[3:]); online=read_int(p/'online')
        rows.append({'cpu':cpu,'online':online!=0,'allowed':allowed is None or cpu in allowed,
          'package':read_int(p/'topology/physical_package_id'), 'core':read_int(p/'topology/core_id'),
          'siblings':read_text(p/'topology/thread_siblings_list')})
    return rows


def pinning_preview(topology, physical_cores, reserved=()):
    """Allocate entire SMT sibling groups, not arbitrary logical CPUs."""
    from .green_cores import count
    count(physical_cores,'physical_cores',1)
    groups={}
    for r in topology:
        if r['package'] is None or r['core'] is None: continue
        groups.setdefault((r['package'],r['core']),[]).append(r)
    def cpulist(value):
        if not value: return None
        result=set()
        try:
            for piece in value.split(','):
                parts=piece.split('-')
                if len(parts)==1: result.add(int(parts[0]))
                elif len(parts)==2:
                    first,last=map(int,parts)
                    if first<0 or last<first or last-first>65536: return None
                    result.update(range(first,last+1))
                else: return None
        except ValueError: return None
        return result if all(x>=0 for x in result) else None
    available=[]
    for _, group in sorted(groups.items()):
        ids={r['cpu'] for r in group}
        # Linux reports the entire sibling group; do not allocate a partial group
        # when a sibling is unavailable or the topology is inconsistent.
        if any('siblings' in r and cpulist(r['siblings'])!=ids for r in group): continue
        if all(r['allowed'] and r['online'] and r['cpu'] not in reserved for r in group):
            available.append(sorted(ids))
    selected=available[:physical_cores] if len(available)>=physical_cores else []
    return {'feasible':bool(selected),'physical_core_groups':selected,'logical_cpus':sorted(c for g in selected for c in g), 'execution_authorized':False}


def idle_snapshot(root=Path('/sys/devices/system/cpu')):
    rows=[]
    for state in sorted(Path(root).glob('cpu[0-9]*/cpuidle/state*')):
        name=read_text(state/'name'); duration=read_int(state/'time'); usage=read_int(state/'usage')
        if name is not None and duration is not None:
            rows.append({'cpu':int(state.parent.parent.name[3:]),'state_id':state.name,'name':name,'time_us':duration,'entries':usage})
    return rows


def idle_delta(before, after, elapsed_seconds):
    elapsed=number(elapsed_seconds,'elapsed_seconds')
    if elapsed<=0: raise ValueError('positive observation window required')
    old={(r['cpu'],r['state_id'],r['name']):r['time_us'] for r in before}
    out=[]
    for r in after:
        key=(r['cpu'],r['state_id'],r['name']); previous=old.get(key)
        if previous is None or r['time_us']<previous: continue
        delta=r['time_us']-previous
        if delta>elapsed*1e6: continue
        out.append({**r,'delta_us':delta,'residency_percent':100*delta/(elapsed*1e6)})
    return out


def rapl_snapshot(root=Path('/sys/class/powercap')):
    rows=[]
    for p in sorted({*Path(root).glob('intel-rapl:*'), *Path(root).glob('intel-rapl:*/intel-rapl:*')}, key=lambda p: str(p)):
        name=read_text(p/'name'); energy=read_int(p/'energy_uj'); maximum=read_int(p/'max_energy_range_uj')
        if name and energy is not None and maximum and energy<maximum:
            if not any(row['domain']==p.name for row in rows):
                rows.append({'domain':p.name,'name':name,'energy_uj':energy,'max_energy_range_uj':maximum})
    return rows


def rapl_delta(before, after):
    """No double counting; report per-domain deltas; rollover/reset ambiguous."""
    old={r['domain']:r for r in before}; out=[]
    for r in after:
        p=old.get(r['domain'])
        if p is None or p['name']!=r['name'] or p['max_energy_range_uj']!=r['max_energy_range_uj']: continue
        delta=r['energy_uj']-p['energy_uj']
        out.append({'domain':r['domain'],'name':r['name'],'joules':delta/1e6 if delta>=0 else None,
                    'status':'counter_delta' if delta>=0 else 'rollover_or_reset_unresolved'})
    return out


def temperatures(root=Path('/sys/class/thermal')):
    out=[]
    for p in sorted(Path(root).glob('thermal_zone*')):
        raw=read_int(p/'temp',minimum=-100000)
        if raw is not None and raw<=200000: out.append({'zone':p.name,'type':read_text(p/'type'),'celsius':raw/1000})
    return out


def cpu_utilization_snapshot(path=Path('/proc/stat')):
    out={}
    try:
        for line in Path(path).read_text().splitlines():
            parts=line.split()
            if not parts or not parts[0].startswith('cpu') or not parts[0][3:].isdigit(): continue
            ticks=list(map(int,parts[1:9]))
            if len(ticks)==8: out[parts[0]]=(sum(ticks),ticks[3]+ticks[4])
    except (OSError,ValueError): return {}
    return out


def cpu_utilization_delta(before,after):
    out={}
    for cpu,(total,idle) in after.items():
        if cpu in before:
            dt=total-before[cpu][0]; di=idle-before[cpu][1]
            if dt>0 and 0<=di<=dt: out[cpu]=100*(dt-di)/dt
    return out


def sla_summary(samples_ms, target_ms=20):
    vals=sorted(number(v,'latency_ms') for v in samples_ms)
    target=number(target_ms,'target_ms')
    if not vals or target<=0: raise ValueError('nonempty latency samples and positive SLA target required')
    def quantile(q): return vals[max(0,math.ceil(q*len(vals))-1)]
    return {'samples':len(vals),'mean_ms':statistics.mean(vals),'max_ms':max(vals),'p95_ms':quantile(.95),
        'p99_ms':quantile(.99),'jitter_stddev_ms':statistics.pstdev(vals),'deadline_misses':sum(v>=target for v in vals),
        'all_samples_below_target':all(v<target for v in vals),'target_ms':target}


def host_snapshot():
    return {'source':'local_host_read_only','observed_at':datetime.now(timezone.utc).isoformat(),
        'battery':battery_snapshot(),'cpu_topology':cpu_topology(),'idle_states':idle_snapshot(),
        'rapl':rapl_snapshot(),'temperatures':temperatures(),
        'gpu_energy':None,'whole_device_energy':None,'memory_energy':None,
        'note':'Unavailable instruments are not zero consumption. This is the host running the server.'}
