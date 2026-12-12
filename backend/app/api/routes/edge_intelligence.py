"""Authenticated advisory-only edge research extension; no database/cluster writes."""
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Literal
from pydantic import BaseModel, ConfigDict, Field
from fastapi import APIRouter, HTTPException, Request
import subprocess
import sqlite3
from backend.app.services.edge_history import record, recent
from threading import BoundedSemaphore
from backend.app.services.cnsi_advisory import advise
from fastapi.responses import FileResponse
from backend.app.services.green_cores import CoreInventory, rank_candidates
from backend.app.services.edge_power import host_snapshot, battery_policy, pinning_preview, sla_summary
from backend.app.services.edge_eviction import eviction_preview
from backend.app.services.scheduling_constraints import WorkloadConstraints, ExecutionCandidate, SchedulingNode

router=APIRouter(prefix='/research/edge',tags=['Edge research preview'])

class StrictModel(BaseModel):
    model_config=ConfigDict(extra='forbid',strict=True,allow_inf_nan=False)

class Candidate(StrictModel):
    candidate_id:str=Field(min_length=1,max_length=80)
    node:str=Field(min_length=1,max_length=80)
    profile:str=Field(min_length=1,max_length=80)
    ready:bool=True
    cpu_millicores:int=Field(ge=0,le=1000000)
    memory_mib:int=Field(ge=0,le=10000000)
    regular_active:int=Field(ge=0,le=1024)
    regular_used:int=Field(ge=0,le=1024)
    green_active:int=Field(ge=0,le=1024)
    green_used:int=Field(ge=0,le=1024)
    soc_percent:float|None=Field(default=None,ge=0,le=100)
    prior_battery:Literal['normal','conserve','unknown']='unknown'
    runtime_seconds:int=Field(ge=1,le=604800)
    delay_seconds:int=Field(default=0,ge=0,le=604800)
    energy_joules:float=Field(ge=0,le=1e12)
    intensity:float=Field(ge=0,le=10000)

class Scenario(StrictModel):
    criticality:Literal['critical','flexible']='flexible'
    cpu_millicores:int=Field(default=1000,ge=1,le=1000000)
    memory_mib:int=Field(default=128,ge=1,le=10000000)
    deadline_seconds:int=Field(default=120,ge=1,le=604800)
    allow_delay:bool=True
    allowed_profiles:list[str]=Field(min_length=1,max_length=32)
    strategy:Literal['green_cores','carbon','performance']='green_cores'
    candidates:list[Candidate]=Field(min_length=1,max_length=32)

class InterruptibleWorkload(StrictModel):
    uid:str=Field(min_length=1,max_length=80)
    criticality:Literal['critical','flexible']
    cores:int=Field(ge=1,le=1024)
    interruptible:bool
    recoverable:bool

class EvictionScenario(StrictModel):
    soc_percent:float|None=Field(ge=0,le=100)
    previous:Literal['normal','conserve','unknown']='unknown'
    capacity_deficit_cores:int=Field(ge=0,le=1024)
    workloads:list[InterruptibleWorkload]=Field(max_length=100)

class SLAInput(StrictModel):
    samples_ms:list[float]=Field(min_length=1,max_length=5000)
    target_ms:float=Field(default=20,gt=0,le=100000)

@router.get('')
def dashboard():
    return FileResponse(Path(__file__).with_name('edge_intelligence.html'))

@router.get('/host')
def host():
    snapshot=host_snapshot()
    snapshot['pinning_preview']=pinning_preview(snapshot['cpu_topology'],1)
    return snapshot

def persist(request,kind,provenance,payload):
    # Explicit setting only in secure local application. Demo never opens private history.
    if getattr(request.app.state,'edge_history_enabled',False):
        try:payload['history_id']=record(kind,provenance,payload)
        except (OSError,ValueError,sqlite3.Error):
            payload['history_status']='unavailable'
    return payload

@router.get('/history')
def history(request:Request):
    if not getattr(request.app.state,'edge_history_enabled',False):
        return {'records':[],'source':'history_disabled'}
    try:
        # Small summaries keep the dashboard from sending megabytes of raw samples.
        rows=recent(50)
        telemetry=recent(30,kind='telemetry')
        summary=[]
        for r in telemetry:
            data=r['payload'];samples=data.get('samples',[]);last=samples[-1] if samples else {}
            summary.append({'observed_at':data.get('observed_at'),'soc_percent':last.get('battery',{}).get('soc_percent'),
               'renewable_w':(data.get('renewable_meter') or {}).get('renewable_w'),
               'gpu_joules':{k:v.get('joules') for k,v in data.get('gpu_device_energy',{}).items()},
               'idle_residency':data.get('idle_residency',[])})
        entries=[]
        for r in rows:
            p=r.pop('payload');r['summary']={k:p[k] for k in ('strategy','recommended','proposal_id','proposed_eviction_uids','p95_ms','p99_ms','deadline_misses','execution_authorized') if k in p};entries.append(r)
        return {'source':'private_local_history','records':entries,'telemetry':summary}
    except (OSError,ValueError,sqlite3.Error):raise HTTPException(503,'Private history unavailable')

@router.post('/schedule')
def schedule(scenario:Scenario, request:Request):
    try:
        now=datetime.now(timezone.utc)
        w=WorkloadConstraints('scenario-only',scenario.criticality,scenario.cpu_millicores,
            scenario.memory_mib,scenario.allow_delay,frozenset(scenario.allowed_profiles),now+timedelta(seconds=scenario.deadline_seconds))
        options=[]
        for c in scenario.candidates:
            n=SchedulingNode(c.node,'scenario',c.ready,c.cpu_millicores,c.memory_mib,frozenset([c.profile]))
            candidate=ExecutionCandidate(c.candidate_id,n,c.profile,now+timedelta(seconds=c.delay_seconds),c.runtime_seconds)
            cores=CoreInventory(c.regular_active,c.regular_used,c.green_active,c.green_used)
            options.append((candidate,cores,battery_policy(c.soc_percent,c.prior_battery),str(c.energy_joules),str(c.intensity)))
        return persist(request,'schedule','caller_supplied_assumptions',rank_candidates(w,options,now,strategy=scenario.strategy))
    except ValueError as exc:
        raise HTTPException(status_code=422,detail=str(exc)) from exc

@router.post('/eviction')
def eviction(scenario:EvictionScenario, request:Request):
    try:
        return persist(request,'eviction','caller_supplied_assumptions',eviction_preview(scenario.soc_percent,scenario.previous,[w.model_dump() for w in scenario.workloads],capacity_deficit_cores=scenario.capacity_deficit_cores))
    except ValueError as exc:
        raise HTTPException(status_code=422,detail=str(exc)) from exc

@router.post('/sla')
def sla(data:SLAInput, request:Request):
    try:
        return persist(request,'sla','caller_supplied_samples',{'provenance':'caller_supplied_samples',**sla_summary(data.samples_ms,data.target_ms)})
    except ValueError as exc:
        raise HTTPException(status_code=422,detail=str(exc)) from exc


class CNSINode(StrictModel):
    id:str=Field(min_length=1,max_length=64)
    ready:bool
    wh:float=Field(ge=0,le=1e9)
    intensity:float=Field(ge=0,le=10000)
    seconds:int=Field(ge=1,le=604800)

class CNSIInput(StrictModel):
    text:str=Field(min_length=1,max_length=1500)
    nodes:list[CNSINode]=Field(max_length=16)

_cnsi_slots=BoundedSemaphore(1)

from typing import Literal as _CNSILiteral
from backend.app.services.cnsi_r10_advisory import advise_r10 as _advise_r10

from hashlib import sha256 as _cnsi_sha256
from pathlib import Path as _CNSIPath

from backend.app.services import (
    cnsi_r11_advisory as _cnsi_r11
)

_CNSI_R11_SHA256 = "c5f0e1074a2b561277c2efecc0b90e4419c668a04b93ef90116296764caf27d3"


@router.post('/cnsi')
def cnsi(data:CNSIInput, checkpoint:_CNSILiteral['r07','r10','r11']='r07'):
    if len({n.id for n in data.nodes})!=len(data.nodes):
        raise HTTPException(422,'Duplicate node identity')
    if not _cnsi_slots.acquire(blocking=False):
        raise HTTPException(429,'Experimental advisor busy')
    try:
        if checkpoint == 'r11':
            actual = _cnsi_sha256(
                _CNSIPath(
                    _cnsi_r11.__file__
                ).read_bytes()
            ).hexdigest()

            if actual != _CNSI_R11_SHA256:
                raise HTTPException(
                    503,
                    'CNSI R1.1 integrity verification failed'
                )

            result = _cnsi_r11.advise_r11(data)
            result["semantic_engine_sha256"] = actual
            return result

        return (
            _advise_r10(data)
            if checkpoint == 'r10'
            else advise(data.model_dump())
        )
    except (ValueError,OSError,subprocess.SubprocessError) as exc:
        raise HTTPException(503,'Experimental checkpoint unavailable or failed verification') from exc
    finally:
        _cnsi_slots.release()



@router.get("/scheduler-advisory")
def scheduler_advisory():
    from backend.app.services.scheduler_research import advise

    return advise()


# CarbonFlow measured CPU/GPU research advisory.

@router.get("/which-measured")
def measured_which_advisory(
    deadline_seconds: int = 30,
    gpu_available: bool = False,
    environment: Literal["host", "kubernetes"] = "host",
):
    if environment == "kubernetes":
        from backend.app.services.measured_container import recommend

        if not 1 <= deadline_seconds <= 86400:
            raise HTTPException(422, "Invalid deadline")
        try:
            selection = recommend(deadline_seconds)
        except (OSError, ValueError, KeyError, TypeError, ArithmeticError) as exc:
            raise HTTPException(503, "Measured placement evidence unavailable") from exc
        return {
            "environment": environment, "recommendation": selection,
            "recommended_profile": selection["profile"] if selection else None,
            "runtime_scope": "observed_end_to_end", "execution_authorized": False,
            "automatic_execution": False, "carbon_optimized": False,
        }

    from backend.app.services.which_final import advise

    try:
        return advise(
            deadline_seconds=deadline_seconds,
            gpu_available=gpu_available,
            environment="host",
        )
    except ValueError as exc:
        raise HTTPException(
            status_code=422, detail=str(exc)
        ) from exc
