"""Operator-run V5 actual and forecast ingestion. No implicit network requests."""
import argparse, json, os, tempfile
from dataclasses import asdict
from datetime import datetime, timezone, timedelta
from pathlib import Path
import requests
from backend.app.services.carbon_intensity import CarbonIntensitySignal,LIVE_MAX_AGE,normalize_timestamp
from backend.app.services.carbon_forecast import CarbonIntensityForecast,FORECAST_MAX_AGE,FORECAST_MAX_HORIZON

URL='https://api.electricitymaps.com/v5/carbon-intensity/actuals/latest'
FORECAST_URL='https://api.electricitymaps.com/v5/carbon-intensity/forecasts/latest'


def validate_metadata(payload,zone):
    if zone not in ('IN','IN-SO') or payload.get('zone')!=zone or payload.get('unit') not in ('gCO₂eq/kWh','gCO2eq/kWh','gCO2e/kWh') or payload.get('flowTraced') is not True or payload.get('emissionFactorType')!='lifecycle':
        raise ValueError('Provider returned unexpected region or accounting metadata')


def convert_actual(payload, zone, fetched_at):
    validate_metadata(payload,zone)
    row=payload['data']; value=row['value']
    if type(value) not in (int,float):raise ValueError('Invalid provider intensity')
    return CarbonIntensitySignal(region=zone,source='electricity-maps-v5',carbon_intensity_gco2e_per_kwh=str(value),data_timestamp=row['datetime'],fetched_at=fetched_at,is_estimated=row['isEstimated'],temporal_granularity=payload['temporalGranularity'])


def convert_forecasts(payload,zone,fetched_at):
    """Use provider's actual issue timestamp (updatedAt), never fetch time.
    Partial first hour and gaps cannot be used as full hourly intervals.
    Existing forecast contract conservatively caps horizon at 24 hours from issue.
    """
    validate_metadata(payload,zone)
    now=normalize_timestamp(fetched_at)
    if payload.get('temporalGranularity')!='hourly':raise ValueError('Hourly forecasts required')
    rows=payload['data']
    if not isinstance(rows,list) or not 1<=len(rows)<=72:raise ValueError('Invalid forecast list')
    out=[]; seen=set(); issue_times=set()
    for row in rows:
        issue=normalize_timestamp(row['updatedAt']); start=normalize_timestamp(row['datetime']); end=start+timedelta(hours=1)
        if start in seen:raise ValueError('Duplicate forecast interval')
        seen.add(start);issue_times.add(issue)
        if issue>now or now-issue>FORECAST_MAX_AGE:raise ValueError('Forecast issue time invalid or stale')
        if row['value'] is None:continue  # a gap is never filled
        if type(row['value']) not in (int,float):raise ValueError('Invalid forecast value')
        if start<issue or end<=now or end-issue>FORECAST_MAX_HORIZON:continue
        out.append(CarbonIntensityForecast(region=zone,source='electricity-maps-v5',carbon_intensity_gco2e_per_kwh=str(row['value']),issued_at=issue,valid_from=start,valid_until=end,forecast_method='provider_forecast'))
    if len(issue_times)!=1 or not out:raise ValueError('No eligible single forecast run')
    return tuple(sorted(out,key=lambda x:x.valid_from))


def write_signals(signals,directory):
    signals=tuple(signals)
    if not signals or len({s.region for s in signals})!=1 or signals[0].region not in ('IN','IN-SO'):raise ValueError('Invalid regional snapshot')
    directory=Path(directory);directory.mkdir(mode=0o700,parents=True,exist_ok=True)
    dest=directory/f'{signals[0].region}.json'; fd,tmp=tempfile.mkstemp(dir=directory,prefix='.carbonfeed-')
    try:
        with os.fdopen(fd,'w') as stream:
            json.dump([asdict(s) for s in signals],stream,default=str);stream.write('\n');stream.flush();os.fsync(stream.fileno())
        os.replace(tmp,dest)
    finally:
        if os.path.exists(tmp):os.unlink(tmp)
    return dest


def write_feed(signal,directory):return write_signals([signal],directory)


def request_payload(url,zone,token,*,get=requests.get):
    if url not in (URL,FORECAST_URL) or zone not in ('IN','IN-SO') or not token:raise ValueError('Invalid provider request')
    params={'zone':zone,'flowTraced':'true','emissionFactorType':'lifecycle'}
    if url==FORECAST_URL:params.update(temporalGranularity='hourly',horizonHours=24,resamplingMethod='NONE')
    with get(url,params=params,headers={'auth-token':token},timeout=(5,15),allow_redirects=False,stream=True) as r:
        if r.status_code!=200:raise ValueError(f'Provider HTTP {r.status_code}')
        body=bytearray()
        for chunk in r.iter_content(8192):
            body.extend(chunk)
            if len(body)>262144:raise ValueError('Provider response too large')
    return json.loads(body)


def refresh(zone,token,directory,*,kind='actual',get=requests.get,clock=lambda:datetime.now(timezone.utc)):
    if kind not in ('actual','forecast'):raise ValueError('Unknown feed kind')
    payload=request_payload(URL if kind=='actual' else FORECAST_URL,zone,token,get=get);now=clock()
    if kind=='actual':
        signal=convert_actual(payload,zone,now)
        if now-signal.data_timestamp>LIVE_MAX_AGE:raise ValueError('Provider actual is stale')
        signals=[signal]
    else:signals=convert_forecasts(payload,zone,now)
    return write_signals(signals,directory)


def main():
    p=argparse.ArgumentParser();p.add_argument('--zone',choices=['IN','IN-SO'],default='IN-SO');p.add_argument('--output',required=True,type=Path);p.add_argument('--kind',choices=['actual','forecast'],default='actual');a=p.parse_args()
    token=os.environ.get('ELECTRICITY_MAPS_TOKEN')
    if not token:p.exit(2,'No ELECTRICITY_MAPS_TOKEN set. Provider access required.\n')
    try:
        dest=refresh(a.zone,token,a.output,kind=a.kind)
        print(f'Validated {a.kind} for {a.zone}; atomic feed: {dest}')
    except (requests.RequestException,ValueError,TypeError,KeyError,OSError):p.exit(2,'Provider request or validation failed; existing feed unchanged. No token printed.\n')
if __name__=='__main__':main()
