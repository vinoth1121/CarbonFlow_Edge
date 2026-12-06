import copy,json,sqlite3
from datetime import datetime,timedelta,timezone
from pathlib import Path
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from tools.electricity_maps_v5 import convert_forecasts,refresh,write_feed,convert_actual
from backend.app.services.carbon_feed import regional_inputs
from backend.app.services.carbon_fallback import CarbonFallbackEngine
from backend.app.services.edge_measurements import integrate_power,read_renewable_meter
from backend.app.services.edge_history import record,recent
from backend.app.services.edge_recovery import RecoveryLedger,proposal,patch_for,LABELS,NAMESPACE
from backend.app.services.edge_admission import admission_review
from tools.edge_webhook_bundle import resources
from tools.edge_simulation import simulate
from tools.edge_node_inventory import cpu_milli,inventory
from tests.test_edge_completion import pod_review

NOW=datetime(2026,12,6,10,30,tzinfo=timezone.utc)

def forecasts():
    return {'zone':'IN-SO','unit':'gCO₂eq/kWh','flowTraced':True,'emissionFactorType':'lifecycle','temporalGranularity':'hourly','data':[{'value':500,'datetime':'2026-12-06T10:00:00Z','updatedAt':'2026-12-06T10:12:00Z'},{'value':400,'datetime':'2026-12-06T11:00:00Z','updatedAt':'2026-12-06T10:12:00Z'},{'value':None,'datetime':'2026-12-06T12:00:00Z','updatedAt':'2026-12-06T10:12:00Z'}]}

def actual():return {'zone':'IN-SO','unit':'gCO₂eq/kWh','flowTraced':True,'emissionFactorType':'lifecycle','temporalGranularity':'hourly','data':{'value':500,'datetime':'2026-12-06T10:00:00Z','isEstimated':False}}

class Response:
    def __init__(self,status,data):self.status_code=status;self.data=data
    def __enter__(self):return self
    def __exit__(self,*args):pass
    def iter_content(self,size):yield json.dumps(self.data).encode()


def test_forecast_issue_and_gap():
    a=convert_forecasts(forecasts(),'IN-SO',NOW);assert len(a)==1;assert a[0].issued_at.minute==12 and a[0].valid_from.hour==11

@pytest.mark.parametrize('key,value',[('zone','IN'),('temporalGranularity','15_minutes'),('flowTraced',False),('emissionFactorType','direct')])
def test_forecast_bad_metadata(key,value):
    d=forecasts();d[key]=value
    with pytest.raises(ValueError):convert_forecasts(d,'IN-SO',NOW)

@pytest.mark.parametrize('issue',['2026-12-06T11:00:00Z','2026-12-05T01:00:00Z'])
def test_forecast_issue_invalid(issue):
    d=forecasts();d['data'][0]['updatedAt']=issue
    with pytest.raises(ValueError):convert_forecasts(d,'IN-SO',NOW)


def test_forecast_duplicate():
    d=forecasts();d['data'].append(d['data'][1])
    with pytest.raises(ValueError):convert_forecasts(d,'IN-SO',NOW)


def test_forecast_refresh_and_outage(tmp_path,monkeypatch):
    def get(url,**kw):
        assert url.endswith('/forecasts/latest') and kw['allow_redirects'] is False and kw['params']['horizonHours']==24
        return Response(200,forecasts())
    p=refresh('IN-SO','dummy',tmp_path,kind='forecast',get=get,clock=lambda:NOW);old=p.read_bytes()
    with pytest.raises(ValueError):refresh('IN-SO','dummy',tmp_path,kind='forecast',get=lambda *a,**kw:Response(403,{}),clock=lambda:NOW)
    assert p.read_bytes()==old
    monkeypatch.setenv('CARBONFLOW_FORECAST_FEED',str(tmp_path));assert len(regional_inputs('IN-SO')[1])==1


def test_four_tier_outage_and_restart(tmp_path,monkeypatch):
    a=convert_actual(actual(),'IN-SO',NOW);engine=CarbonFallbackEngine();assert engine.resolve('IN-SO',NOW,live_signal=a).tier==1
    assert engine.resolve('IN-SO',NOW+timedelta(hours=3)).tier==2
    t=NOW+timedelta(hours=7);f=forecasts();f['data']=[{'value':300,'datetime':'2026-12-06T17:00:00Z','updatedAt':'2026-12-06T16:00:00Z'}];ff=convert_forecasts(f,'IN-SO',t)
    assert engine.resolve('IN-SO',t,forecasts=ff).tier==3
    assert engine.resolve('IN-SO',t,allow_national_proxy=True).tier==4
    assert engine.resolve('IN-SO',t,allow_national_proxy=False).tier is None
    from backend.app.api.routes import carbon_intelligence as api
    write_feed(a,tmp_path);monkeypatch.setenv('CARBONFLOW_ACTUAL_FEED',str(tmp_path));monkeypatch.setattr(api,'engine',CarbonFallbackEngine());monkeypatch.setattr(api,'utc_now',lambda:NOW+timedelta(hours=3))
    api.resolve_current('IN-SO',False);assert api.engine.cache.get('IN-SO',NOW+timedelta(hours=3))==a


def test_power_integration():
    d=integrate_power([(0,10),(2,20),(4,30)]);assert d['joules']==80 and d['coverage']==1

@pytest.mark.parametrize('samples',[[(0,10),(1,None),(2,10)],[(0,10),(10,10)],[(0,None),(1,None)]])
def test_power_gaps(samples):assert integrate_power(samples)['joules'] is None


def test_power_bad_time():
    with pytest.raises(ValueError):integrate_power([(2,10),(1,10)])


def test_history_roundtrip(tmp_path):
    path=tmp_path/'history.sqlite3';i=record('schedule','caller_supplied_assumptions',{'execution_authorized':False},path);r=recent(path=path);assert r[0]['id']==i and not r[0]['payload']['execution_authorized']
    with pytest.raises(ValueError):record('schedule','fake_live_data',{},path)


def test_history_reject_public(tmp_path):
    path=tmp_path/'history.sqlite3';tmp_path.chmod(0o755)
    with pytest.raises(ValueError):record('sla','caller_supplied_samples',{},path)


def job(suspended=False,rv='1'):
    return {'metadata':{'name':'cf-edge-restartable-batch','namespace':NAMESPACE,'uid':'uid-1','resourceVersion':rv,'labels':dict(LABELS)},'spec':{'suspend':suspended,'template':{'metadata':{'labels':dict(LABELS)},'spec':{'nodeSelector':{'kubernetes.io/hostname':'node'}}}},'status':{'active':0 if suspended else 1}}


def test_recovery_lifecycle(tmp_path):
    ledger=RecoveryLedger(tmp_path/'recovery.db');j=job();p=proposal(j,'node',29,'suspend');i=ledger.create(p,now=100);ledger.approve(i,now=101)
    calls=[]
    def apply(name,patch):calls.append((name,patch));return job(True,'2')
    assert ledger.apply(i,j,28,apply,now=102)['state']=='applied';assert calls[0][1][0]['path']=='/metadata/uid'
    with pytest.raises(ValueError):ledger.apply(i,j,28,apply,now=103)
    resume=proposal(job(True,'2'),'node',40,'resume');ri=ledger.create(resume,now=104);ledger.approve(ri,now=105)
    assert ledger.apply(ri,job(True,'2'),41,lambda *a:job(False,'3'),now=106)['state']=='applied'

@pytest.mark.parametrize('soc,action,suspended',[(30,'suspend',False),(39,'resume',True),(None,'suspend',False)])
def test_recovery_threshold(soc,action,suspended):
    with pytest.raises(ValueError):proposal(job(suspended),'node',soc,action)


def test_recovery_stale_and_no_approval(tmp_path):
    ledger=RecoveryLedger(tmp_path/'recovery.db');j=job();i=ledger.create(proposal(j,'node',29,'suspend'),now=100)
    def no(*a):pytest.fail('must not write')
    with pytest.raises(ValueError):ledger.apply(i,j,29,no,now=101)
    ledger.approve(i,now=101)
    with pytest.raises(ValueError):ledger.apply(i,job(False,'2'),29,no,now=102)
    with pytest.raises(ValueError):ledger.apply(i,j,29,no,now=222)


def test_recovery_critical_and_wrong_node():
    j=job();j['metadata']['labels']['carbonflow.io/criticality']='critical'
    with pytest.raises(ValueError):proposal(j,'node',29,'suspend')
    with pytest.raises(ValueError):proposal(job(),'other',29,'suspend')


def test_recovery_unknown_no_replay(tmp_path):
    l=RecoveryLedger(tmp_path/'recovery.db');j=job();i=l.create(proposal(j,'node',29,'suspend'),now=100);l.approve(i,now=101)
    def failed(*a):raise TimeoutError
    assert l.apply(i,j,29,failed,now=102)['state']=='unknown'
    with pytest.raises(ValueError):l.create(proposal(j,'node',28,'suspend'),now=103)


def test_recovery_resume_not_enrolled(tmp_path):
    l=RecoveryLedger(tmp_path/'recovery.db')
    with pytest.raises(ValueError):l.create(proposal(job(True),'node',40,'resume'))


def test_webhook_scope_and_live_annotation():
    base,web=resources('local/test@sha256:'+'a'*64,'CA',live_annotation=True);w=web['webhooks'][0]
    assert w['namespaceSelector']['matchLabels']['kubernetes.io/metadata.name']==NAMESPACE
    assert w['objectSelector']['matchLabels']['carbonflow.io/edge-preview']=='true'
    assert w['failurePolicy']=='Fail' and w['rules'][0]['resources']==['pods']
    p=pod_review(dryRun=False);assert not admission_review(p)['response']['allowed'];assert admission_review(p,live_annotation=True)['response']['allowed']


def test_webhook_mutable_image():
    with pytest.raises(ValueError):resources('local:test','CA')


def test_simulation_is_reproducible():
    a=simulate(20);assert a==simulate(20);assert all(r['strategies']['green_cores'] is None or r['strategies']['green_cores']['eligible'] for r in a['rows']);assert all('critical' not in t['proposed_eviction_uids'] for t in a['battery_threshold_trace'])

@pytest.mark.parametrize('quantity,expected',[('1',1000),('500m',500),('1u',1),('1.25',1250)])
def test_cpu_quantity(quantity,expected):assert cpu_milli(quantity)==expected


def test_history_demo_disabled():
    from backend.app.edge_demo import app
    c=TestClient(app,base_url='http://localhost:8005');assert c.get('/api/v1/research/edge/history').json()['source']=='history_disabled'


def test_backup_and_restore_copy(tmp_path):
    from tools.edge_history_backup import backup
    path=tmp_path/'history.sqlite3';record('sla','caller_supplied_samples',{'samples':3},path)
    dst=tmp_path/'copy.sqlite3';assert backup(dst,path)==1
    assert recent(path=dst)[0]['payload']=={'samples':3}
    with pytest.raises(FileExistsError):backup(dst,path)


def test_missing_hardware_not_fabricated(monkeypatch):
    from tools import edge_cstate_experiment as exp
    monkeypatch.setattr(exp,'idle_snapshot',lambda:[]);monkeypatch.setattr(exp,'rapl_snapshot',lambda:[])
    assert exp.run()['status']=='unavailable'


def test_history_protected_route(tmp_path,monkeypatch):
    from backend.app.api.routes import edge_intelligence as edge
    from backend.app.local_auth import create_credentials,ORIGIN
    from backend.app.local_rbac import create_gateway
    from backend.app.local_security import create_gateway as harden
    from backend.app import local_rbac as rbac
    tmp_path.chmod(0o700);p=tmp_path/'history.db';monkeypatch.setattr(edge,'record',lambda k,provenance,payload:record(k,provenance,payload,p));monkeypatch.setattr(edge,'recent',lambda limit=30,kind=None:recent(limit,p,kind))
    core=FastAPI();core.state.edge_history_enabled=True;core.include_router(edge.router,prefix='/api/v1');creds=create_credentials('4826');creds['username']='edge-admin';gateway=create_gateway(core,creds,tmp_path/'users.json');gateway.registry.add('viewer',rbac.create_secondary_credentials('viewer-test','viewer-test-password'))
    app=harden(gateway,tmp_path/'audit.jsonl');path='/api/v1/research/edge/history';c=TestClient(app,base_url=ORIGIN,follow_redirects=False)
    assert c.get(path).status_code==401
    assert c.post('/auth/login',headers={'origin':ORIGIN},data={'username':'edge-admin','password':'4826'}).status_code==303
    r=c.post('/api/v1/research/edge/sla',json={'samples_ms':[2,3]},headers={'origin':ORIGIN});assert r.status_code==200 and r.json()['history_id']==1
    r=c.get(path);assert r.status_code==200 and r.json()['records'][0]['provenance']=='caller_supplied_samples'
    c=TestClient(app,base_url=ORIGIN,follow_redirects=False);assert c.post('/auth/login',headers={'origin':ORIGIN},data={'username':'viewer-test','password':'viewer-test-password'}).status_code==303
    assert c.get(path).status_code==200 and c.post('/api/v1/research/edge/sla',json={'samples_ms':[2,3]},headers={'origin':ORIGIN}).status_code==403


def test_gpu_textfile_missing_values():
    from tools.edge_collect import metrics
    d={'samples':[{'battery':{'soc_percent':None}}],'renewable_meter':None,'duration_seconds':5,'observed_at':NOW.isoformat(),'gpu_device_energy':{'gpu':{'joules':None,'coverage':.3}},'idle_residency':[]}
    m=metrics(d);assert 'gpu_window_joules' not in m and 'battery_soc_percent' not in m and 'coverage_ratio' in m
