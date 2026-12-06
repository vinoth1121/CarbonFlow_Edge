import base64, json, math
from datetime import datetime, timezone, timedelta
from pathlib import Path
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from backend.app.services.green_cores import CoreInventory, score, ideal_point, renewable_active_cores, renewable_energy_wh,power_model
from backend.app.services.edge_power import battery_policy,battery_snapshot,idle_delta,rapl_delta,pinning_preview,sla_summary,cpu_utilization_delta
from backend.app.services.edge_eviction import eviction_preview
from backend.app.services.edge_admission import admission_review,NAMESPACE
from backend.app.api.routes.edge_intelligence import router
from backend.app.local_rbac import permission_allowed
from tools.electricity_maps_v5 import convert_actual,write_feed
from backend.app.services.carbon_feed import regional_inputs

@pytest.mark.parametrize('regular,used,green,gused,expected',[(4,2,4,0,(1,.5)),(4,4,5,4,(.2,0)),(0,0,0,0,(0,0))])
def test_vector(regular,used,green,gused,expected):
    assert CoreInventory(regular,used,green,gused).vector==expected

def test_reference_ideal_points():
    assert score(CoreInventory(4,2,4,0),'critical')==1
    assert score(CoreInventory(4,4,5,4),'flexible')==1
    assert ideal_point('flexible')==(.2,0)

@pytest.mark.parametrize('values',[(2,3,1,0),(-1,0,1,0),(True,0,1,0),(1,0,2,3)])
def test_invalid_cores(values):
    with pytest.raises(ValueError):CoreInventory(*values)

@pytest.mark.parametrize('soc,previous,expected',[(29,'normal','conserve'),(30,'normal','normal'),(30,'conserve','conserve'),(39,'conserve','conserve'),(40,'conserve','normal'),(None,'normal','unknown'),(35,'unknown','conserve')])
def test_battery_hysteresis(soc,previous,expected):assert battery_policy(soc,previous)==expected

@pytest.mark.parametrize('soc',[-1,101,float('nan'),True])
def test_bad_soc(soc):
    with pytest.raises(ValueError):battery_policy(soc)

def test_battery_sysfs(tmp_path):
    p=tmp_path/'BAT0';p.mkdir();(p/'type').write_text('Battery');(p/'capacity').write_text('27');(p/'status').write_text('Discharging');(p/'power_now').write_text('12000000')
    ac=tmp_path/'AC';ac.mkdir();(ac/'type').write_text('Mains');(ac/'online').write_text('0')
    r=battery_snapshot(tmp_path);assert r['soc_percent']==27 and r['ac_online'] is False and r['batteries'][0]['discharge_w']==12
    assert battery_snapshot(tmp_path/'absent')['soc_percent'] is None

def test_renewable_power():
    assert renewable_active_cores(8,21,5)==4
    assert renewable_energy_wh(20,30,1800)==10
    assert power_model(base_w=4,active_cores=2,idle_cores=1,deep_idle_cores=2,active_core_w=3,idle_core_w=1,deep_idle_core_w=.1)==11.2
    with pytest.raises(ValueError):renewable_active_cores(8,20,0)

WORKLOADS=[dict(uid='critical',criticality='critical',cores=4,interruptible=True,recoverable=True),dict(uid='batch',criticality='flexible',cores=2,interruptible=True,recoverable=True),dict(uid='unsafe',criticality='flexible',cores=4,interruptible=True,recoverable=False)]
def test_eviction_and_recovery():
    p=eviction_preview(29,'normal',WORKLOADS,capacity_deficit_cores=3)
    assert p['proposed_eviction_uids']==['batch'] and p['unresolved_deficit']==1 and p['execution_authorized'] is False
    assert p['proposal_id']==eviction_preview(29,'normal',list(reversed(WORKLOADS)),capacity_deficit_cores=3)['proposal_id']
    assert eviction_preview(30,'conserve',WORKLOADS,capacity_deficit_cores=3)['proposed_eviction_uids']==[]
    assert eviction_preview(None,'normal',WORKLOADS,capacity_deficit_cores=3)['proposed_eviction_uids']==[]
    assert eviction_preview(41,'conserve',WORKLOADS,capacity_deficit_cores=3)['recovery']=='eligible_for_review'

def test_duplicate_eviction():
    with pytest.raises(ValueError):eviction_preview(10,'normal',[WORKLOADS[0]]*2,capacity_deficit_cores=1)

def test_cpu_affinity_groups():
    top=[dict(cpu=i,package=0,core=i//2,allowed=True,online=True) for i in range(4)]
    assert pinning_preview(top,1,reserved=[0])['logical_cpus']==[2,3]
    assert not pinning_preview(top,2,reserved=[0])['feasible']

def test_cstate_delta():
    before=[dict(cpu=0,state_id='state2',name='C6',time_us=100000)]
    after=[dict(cpu=0,state_id='state2',name='C6',time_us=600000)]
    assert idle_delta(before,after,1)[0]['residency_percent']==50
    assert idle_delta(after,before,1)==[]

def test_rapl_delta():
    a=[dict(domain='intel-rapl:0',name='package-0',energy_uj=100,max_energy_range_uj=10000000)]
    b=[dict(a[0],energy_uj=1000100)]
    assert rapl_delta(a,b)[0]['joules']==1
    assert rapl_delta(b,a)[0]['joules'] is None

def test_utilization(): assert cpu_utilization_delta({'cpu0':(10,5)},{'cpu0':(30,10)})=={'cpu0':75}

def test_sla():
    r=sla_summary([10,15,20,25]);assert r['deadline_misses']==2 and r['p99_ms']==25 and not r['all_samples_below_target']
    with pytest.raises(ValueError):sla_summary([])

@pytest.fixture
def client():
    app=FastAPI();app.include_router(router,prefix='/api/v1');return TestClient(app)

@pytest.fixture
def scenario():
    def c(cid,**kwargs):return dict(candidate_id=cid,node=cid,profile='cpu',cpu_millicores=2000,memory_mib=4096,regular_active=4,regular_used=2,green_active=5,green_used=0,soc_percent=80,runtime_seconds=60,energy_joules=100,intensity=675,**kwargs)
    a=c('a');b=c('b',delay_seconds=20);b.update(regular_used=4,green_used=4,intensity=350)
    return dict(allowed_profiles=['cpu'],candidates=[a,b])

def test_schedule_and_order(client,scenario):
    path='/api/v1/research/edge/schedule';r=client.post(path,json=scenario);assert r.status_code==200,r.text
    d=r.json();assert d['recommended']['candidate_id']=='b' and not d['execution_authorized'];assert d['provenance']=='caller_supplied_assumptions'
    scenario['candidates'].reverse();assert client.post(path,json=scenario).json()['recommended']['candidate_id']=='b'

def test_schedule_critical(client,scenario):
    scenario['criticality']='critical';d=client.post('/api/v1/research/edge/schedule',json=scenario).json()
    assert d['recommended']['candidate_id']=='a';assert 'critical_workload_cannot_be_delayed' in d['candidates'][1]['reasons']

def test_schedule_no_feasible(client,scenario):
    scenario['deadline_seconds']=30;assert client.post('/api/v1/research/edge/schedule',json=scenario).json()['recommended'] is None

def test_schedule_battery(client,scenario):
    scenario['candidates'][1]['soc_percent']=25
    assert client.post('/api/v1/research/edge/schedule',json=scenario).json()['recommended']['candidate_id']=='a'

def test_schedule_bad_fields(client,scenario):
    scenario['candidates'][0]['regular_used']=5;assert client.post('/api/v1/research/edge/schedule',json=scenario).status_code==422

def test_schedule_bad_model(client,scenario):
    scenario['unknown']=1;assert client.post('/api/v1/research/edge/schedule',json=scenario).status_code==422

def test_eviction_api(client):
    r=client.post('/api/v1/research/edge/eviction',json={'soc_percent':25,'previous':'normal','capacity_deficit_cores':2,'workloads':WORKLOADS});assert r.status_code==200 and r.json()['proposed_eviction_uids']==['batch']

def test_roles():
    for role in ('administrator','operator','viewer'):assert permission_allowed(role,'GET','/api/v1/research/edge')
    assert not permission_allowed('viewer','POST','/api/v1/research/edge/eviction')
    assert permission_allowed('operator','POST','/api/v1/research/edge/eviction')
    assert not permission_allowed('administrator','POST','/api/v1/research/edge/execute')

def pod_review(**changes):
    r={'uid':'request1','namespace':NAMESPACE,'operation':'CREATE','resource':{'group':'','version':'v1','resource':'pods'},'dryRun':True,'object':{'kind':'Pod','apiVersion':'v1','metadata':{'labels':{'carbonflow.io/edge-preview':'true','carbonflow.io/criticality':'critical'}},'spec':{'containers':[{'name':'test','resources':{'requests':{'cpu':'1','memory':'128Mi'},'limits':{'cpu':'1','memory':'128Mi'}}}]}}}
    r.update(changes);return {'kind':'AdmissionReview','apiVersion':'admission.k8s.io/v1','request':r}

def test_admission():
    d=admission_review(pod_review())['response'];assert d['allowed'] and d['uid']=='request1';patch=json.loads(base64.b64decode(d['patch']));assert patch[-1]['path']=='/metadata/annotations/carbonflow.io~1policy-preview'

def test_admission_nondryrun():assert not admission_review(pod_review(dryRun=False))['response']['allowed']

def test_admission_namespace():
    r=admission_review(pod_review(namespace='kube-system'))['response'];assert r['allowed'] and 'patch' not in r

def test_admission_critical_cpu():
    p=pod_review();p['request']['object']['spec']['containers'][0]['resources']['requests']['cpu']='500m';assert not admission_review(p)['response']['allowed']

def test_admission_direct_binding():
    p=pod_review();p['request']['object']['spec']['nodeName']='b';assert not admission_review(p)['response']['allowed']

@pytest.fixture
def actual():return {'zone':'IN-SO','unit':'gCO₂eq/kWh','flowTraced':True,'emissionFactorType':'lifecycle','temporalGranularity':'hourly','data':{'value':500.2,'datetime':'2026-01-01T00:00:00Z','isEstimated':False}}

def test_provider_feed(actual,tmp_path,monkeypatch):
    signal=convert_actual(actual,'IN-SO',datetime(2026,1,1,0,15,tzinfo=timezone.utc));write_feed(signal,tmp_path)
    monkeypatch.setenv('CARBONFLOW_ACTUAL_FEED',str(tmp_path));monkeypatch.delenv('CARBONFLOW_FORECAST_FEED',raising=False)
    observed,forecasts=regional_inputs('IN-SO');assert observed==signal and not forecasts

@pytest.mark.parametrize('key,val',[('zone','IN'),('flowTraced',False),('emissionFactorType','direct'),('unit','kW')])
def test_provider_rejects_metadata(actual,key,val):
    actual[key]=val
    with pytest.raises(ValueError):convert_actual(actual,'IN-SO',datetime(2026,1,1,0,15,tzinfo=timezone.utc))

def test_offline_demo():
    from backend.app.edge_demo import app
    c=TestClient(app,base_url='http://localhost:8005');assert c.get('/').status_code==200
    assert c.get('/api/v1/research/edge/host').json()['source']=='offline_simulation'
    assert c.post('/api/v1/research/edge/sla',json={'samples_ms':[1]}).status_code==403
    assert c.post('/api/v1/research/edge/sla',json={'samples_ms':[1]},headers={'origin':'http://localhost:8005'}).status_code==200

def test_cnsi_research_checkpoint(client):
    nodes=[{'id':'alpha','ready':True,'wh':37,'intensity':58,'seconds':38},{'id':'beta','ready':True,'wh':43,'intensity':730,'seconds':47}]
    r=client.post('/api/v1/research/edge/cnsi',json={'text':'Choose a node by energy demand','nodes':nodes});assert r.status_code==200,r.text
    d=r.json();assert d['checkpoint']=='CNSI-R0.7' and d['execution_authorized'] is False and d['semantic_correctness_verified'] is False
    assert d['model_output']['winners']=={'energy':['alpha']}

def test_cnsi_bad_archive(tmp_path):
    from backend.app.services.cnsi_advisory import verified_extract
    f=tmp_path/'invalid.zip';f.write_bytes(b'not a checkpoint')
    with pytest.raises(ValueError):verified_extract(f,tmp_path)

def test_authenticated_preview_boundary(tmp_path,scenario):
    from backend.app.local_auth import create_credentials,ORIGIN
    from backend.app.local_rbac import create_gateway
    from backend.app.local_security import create_gateway as harden
    from backend.app import local_rbac as rbac
    tmp_path.chmod(0o700)
    core=FastAPI();core.include_router(router,prefix='/api/v1')
    creds=create_credentials('4826');creds['username']='custom-admin'
    gateway=create_gateway(core,creds,tmp_path/'users.json')
    gateway.registry.add('viewer',rbac.create_secondary_credentials('viewer-test','viewer-test-password'))
    c=TestClient(harden(gateway,tmp_path/'audit.jsonl'),base_url=ORIGIN,follow_redirects=False)
    path='/api/v1/research/edge/schedule'
    assert c.get('/api/v1/research/edge').status_code==401
    assert c.post('/auth/login',headers={'origin':ORIGIN},data={'username':'viewer-test','password':'viewer-test-password'}).status_code==303
    assert c.get('/api/v1/research/edge').status_code==200
    assert c.post(path,json=scenario,headers={'origin':ORIGIN}).status_code==403
    c=TestClient(harden(gateway,tmp_path/'audit.jsonl'),base_url=ORIGIN,follow_redirects=False)
    assert c.post('/auth/login',headers={'origin':ORIGIN},data={'username':'custom-admin','password':'4826'}).status_code==303
    assert c.post(path,json=scenario).status_code==403
    assert c.post(path,json=scenario,headers={'origin':ORIGIN}).status_code==200
    assert c.post('/api/v1/research/edge/execute',json={},headers={'origin':ORIGIN}).status_code==403

def test_pinning_incomplete_sibling_group():
    top=[dict(cpu=0,package=0,core=0,allowed=True,online=True,siblings='0,8')]
    assert not pinning_preview(top,1)['feasible']

def test_offline_import_without_database_credentials(tmp_path):
    import os,subprocess,sys
    env=dict(os.environ,HOME=str(tmp_path));env.pop('CARBONFLOW_DB_PASSWORD_FILE',None);env.pop('CARBONFLOW_RUNTIME_MODE',None)
    r=subprocess.run([sys.executable,'-c','from backend.app.edge_demo import app; print(app.title)'],env=env,check=True,capture_output=True,text=True,timeout=15)
    assert 'offline preview' in r.stdout
