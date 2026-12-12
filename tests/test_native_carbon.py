from datetime import datetime, timezone, timedelta
from decimal import Decimal
import pytest
from backend.app.services.native_carbon import make_record, save, history, calculate, backtest, scheduler_inputs

AT=datetime(2026,12,6,12,tzinfo=timezone.utc)

def meta():
    return dict(region='IN-SO',period_start='2026-12-05T00:00:00+00:00',period_end='2026-12-06T00:00:00+00:00',published_at='2026-12-06T01:00:00+00:00',resolution='daily',coverage_confirmed=True,factor_basis='direct_co2',factor_version='synthetic-v1',source='Synthetic test fixture',reported_total_mwh='200',generation=[dict(fuel='coal',generation_mwh='100',factor_g_per_kwh='800',factor_source='fixture',factor_basis='direct_co2'),dict(fuel='solar',generation_mwh='100',factor_g_per_kwh='0',factor_source='fixture',factor_basis='direct_co2')])

@pytest.fixture
def source(tmp_path):
    p=tmp_path/'fixture.txt';p.write_text('Synthetic test data only');return p

def test_estimate(source,tmp_path):
    r=make_record(meta(),source,at=AT);p=tmp_path/'history.sqlite3'
    assert Decimal(r['carbon_intensity'])==400
    assert r['scheduler_eligible'] is False
    assert save(r,p) and not save(r,p)
    assert history('IN-SO',p)==[r]
    assert scheduler_inputs('IN-SO',at=AT,path=p)==(None,())

@pytest.mark.parametrize('change',[{'coverage_confirmed':False},{'reported_total_mwh':'100'},{'region':'IN-XX'},{'source':'Electricity Maps'},{'published_at':'2027-01-01T00:00:00Z'},{'resolution':'hourly'}])
def test_rejection(source,change):
    m=meta();m.update(change)
    with pytest.raises(ValueError):make_record(m,source,at=AT)

@pytest.mark.parametrize('value',['NaN','Infinity','-2',True])
def test_bad_value(value):
    m=meta();m['generation'][0]['generation_mwh']=value
    with pytest.raises(ValueError):calculate(m['generation'],'direct_co2')

def test_native_consumption_adapter(source,tmp_path):
    m=meta();m.update(accounting_basis='consumption',factor_basis='lifecycle_co2e',resolution='hourly',period_start='2026-12-06T10:00:00Z',period_end='2026-12-06T11:00:00Z',published_at='2026-12-06T11:15:00Z',consumption_method_reviewed=True,consumption_method='synthetic consumption accounting test',carbon_intensity='350')
    r=make_record(m,source,at=AT);p=tmp_path/'history.sqlite3';save(r,p)
    signal,forecasts=scheduler_inputs('IN-SO',at=AT,path=p)
    assert signal.carbon_intensity_gco2e_per_kwh==350 and not forecasts
    m['consumption_method_reviewed']=False
    with pytest.raises(ValueError):make_record(m,source,at=AT)

def test_backtest(source):
    rows=[]
    for i in range(5):
        m=meta();end=AT-timedelta(days=5-i);m.update(period_start=(end-timedelta(days=1)).isoformat(),period_end=end.isoformat(),published_at=end.isoformat());rows.append(make_record(m,source,at=AT))
    assert backtest(rows)['mae']==0
    assert backtest(rows[:2])['status']=='unavailable'

def test_native_mode_ignores_legacy_feed(monkeypatch,tmp_path):
    from backend.app.services.carbon_feed import regional_inputs
    monkeypatch.setenv('CARBONFLOW_CARBON_MODE','native')
    monkeypatch.setenv('CARBONFLOW_NATIVE_DB',str(tmp_path/'absent.sqlite3'))
    monkeypatch.setenv('CARBONFLOW_ACTUAL_FEED',str(tmp_path/'legacy'))
    assert regional_inputs('IN-SO')==(None,())

def test_dashboard_native_panel(monkeypatch,tmp_path):
    from backend.app.api.routes.carbon_centre import carbon_centre
    monkeypatch.setenv('CARBONFLOW_NATIVE_DB',str(tmp_path/'absent.sqlite3'))
    response=carbon_centre()
    assert response.status_code==200
    assert response.headers['cache-control']=='no-store'
    assert b'CNCIE' in response.body
    assert b'Carbon Intelligence Command Centre' in response.body


def test_marginal_dispatch_remains_distinct_from_average(source, tmp_path):
    m = meta()
    m.update(accounting_basis="marginal", resolution="hourly", period_start="2026-12-06T10:00:00Z",
             period_end="2026-12-06T11:00:00Z", published_at="2026-12-06T11:15:00Z",
             marginal_method_reviewed=True, marginal_method="independent test dispatch",
             baseline_mwh="100", dispatch_mwh="110", baseline_emissions_kg="1000",
             dispatch_emissions_kg="3000")
    result = make_record(m, source, at=AT)
    assert Decimal(result["carbon_intensity"]) == 200
    assert result["accounting_basis"] == "marginal" and not result["scheduler_eligible"]
    save(result, tmp_path / "history.sqlite")
    assert scheduler_inputs("IN-SO", at=AT, path=tmp_path / "history.sqlite") == (None, ())
