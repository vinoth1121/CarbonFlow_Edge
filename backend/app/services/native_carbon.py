"""Provider-independent carbon research. Manual import requires reviewed evidence.
Generation estimates never enter the consumption/lifecycle scheduling contract.
"""
import hashlib
import json
import math
import os
import sqlite3
from contextlib import closing
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from pathlib import Path

from .carbon_intensity import CarbonIntensitySignal, normalize_timestamp

REGIONS = frozenset({'IN', 'IN-SO', 'IN-TN'})
FUELS = frozenset({'coal','lignite','gas','oil','diesel','solar','wind','hydro','nuclear','biomass','other'})
BASES = {'direct_co2': 'gCO2/kWh', 'lifecycle_co2e': 'gCO2e/kWh'}
MAX_BYTES = 20 * 1024 * 1024
MAX_SOURCE_BYTES = 128 * 1024 * 1024


def now():
    return datetime.now(timezone.utc)


def text(value):
    if not isinstance(value, str) or not value.strip() or len(value) > 2048:
        raise ValueError('Required bounded provenance text')
    return value.strip()


def number(value):
    if isinstance(value, bool):
        raise ValueError('Boolean is not a number')
    try:
        v = Decimal(str(value))
    except (InvalidOperation, ValueError, TypeError) as exc:
        raise ValueError('Invalid numeric input') from exc
    if not v.is_finite() or v < 0 or v > Decimal('1e15'):
        raise ValueError('Invalid numeric range')
    return v


def db_path():
    return Path(os.environ.get('CARBONFLOW_NATIVE_DB', str(Path.home() / '.config/carbonflow-edge/native-carbon/history.sqlite3')))


def digest(path):
    path = Path(path)
    digest_value = hashlib.sha256()
    total_bytes = 0

    with path.open('rb') as f:
        while True:
            chunk = f.read(1024 * 1024)

            if not chunk:
                break

            total_bytes += len(chunk)

            if total_bytes > MAX_SOURCE_BYTES:
                raise ValueError('Source evidence empty or too large')

            digest_value.update(chunk)

    if total_bytes == 0:
        raise ValueError('Source evidence empty or too large')

    return digest_value.hexdigest()


def source_text(value):
    value = text(value)
    if 'electricitymaps' in ''.join(c for c in value.lower() if c.isalnum()):
        raise ValueError('Excluded source provider')
    return value


def calculate(rows, basis):
    if basis not in BASES or not isinstance(rows, list) or not rows:
        raise ValueError('Generation rows or accounting basis unavailable')
    total = Decimal(0)
    emissions = Decimal(0)
    seen = set()
    for row in rows:
        fuel = row['fuel']
        if fuel not in FUELS or fuel in seen:
            raise ValueError('Unknown or duplicate fuel')
        seen.add(fuel)
        if row['factor_basis'] != basis:
            raise ValueError('Mixed accounting bases')
        text(row['factor_source'])
        e = number(row['generation_mwh'])
        f = number(row['factor_g_per_kwh'])
        if f > 10000:
            raise ValueError('Invalid factor range')
        total += e
        emissions += e * f
    if total <= 0:
        raise ValueError('Generation denominator must be positive')
    return emissions / total, total


def make_record(meta, source_file, *, at=None):
    at = normalize_timestamp(at or now())
    region = meta['region']
    if region not in REGIONS:
        raise ValueError('Unknown region')
    start, end, published = (normalize_timestamp(meta[k]) for k in ('period_start','period_end','published_at'))
    if not start < end <= published <= at:
        raise ValueError('Invalid observation chronology')
    resolution = meta['resolution']
    seconds = (end-start).total_seconds()
    if not ((resolution == 'hourly' and seconds == 3600) or (resolution == 'daily' and seconds == 86400) or (resolution == 'monthly' and 28*86400 <= seconds <= 31*86400)):
        raise ValueError('Invalid observation resolution')
    if meta.get('coverage_confirmed') is not True:
        raise ValueError('Operator must confirm coverage')
    basis = meta['factor_basis']
    if basis not in BASES:
        raise ValueError('Unknown factor basis')
    kind = meta.get('accounting_basis', 'generation')
    if kind == 'generation':
        value, total = calculate(meta['generation'], basis)
        if total != number(meta['reported_total_mwh']):
            raise ValueError('Fuel totals do not match reported total')
        detail = {'generation': meta['generation'], 'reported_total_mwh': str(total)}
    elif kind == 'consumption':
        # A distinct, explicitly reviewed consumption-based signal. Never derive
        # this label by rebranding a generation estimate or national baseline.
        if basis != 'lifecycle_co2e' or resolution != 'hourly' or meta.get('consumption_method_reviewed') is not True:
            raise ValueError('Consumption method/resolution must be reviewed')
        if start.minute or start.second or start.microsecond:
            raise ValueError('UTC hourly alignment required')
        value = number(meta['carbon_intensity'])
        detail = {'consumption_method': text(meta['consumption_method'])}
    elif kind == 'marginal':
        if resolution != 'hourly' or meta.get('marginal_method_reviewed') is not True:
            raise ValueError('Marginal dispatch method and hourly resolution must be reviewed')
        if start.minute or start.second or start.microsecond:
            raise ValueError('UTC hourly alignment required')
        baseline_mwh = number(meta['baseline_mwh'])
        incremental_mwh = number(meta['dispatch_mwh']) - baseline_mwh
        incremental_kg = number(meta['dispatch_emissions_kg']) - number(meta['baseline_emissions_kg'])
        if incremental_mwh <= 0 or incremental_kg < 0:
            raise ValueError('Invalid incremental dispatch or emissions')
        # kg/MWh has the same numeric magnitude as g/kWh.
        value = incremental_kg / incremental_mwh
        detail = {'marginal_method': text(meta['marginal_method']),
                  'incremental_mwh': str(incremental_mwh), 'incremental_emissions_kg': str(incremental_kg)}
    else:
        raise ValueError('Unknown accounting basis')
    if value > 10000:
        raise ValueError('Intensity exceeds contract')
    record = dict(region=region, period_start=start.isoformat(), period_end=end.isoformat(), published_at=published.isoformat(), retrieved_at=at.isoformat(), resolution=resolution, source=source_text(meta['source']), source_sha256=digest(source_file), factor_basis=basis, factor_version=text(meta['factor_version']), accounting_basis=kind, unit=BASES[basis], carbon_intensity=str(value), quality='operator_reviewed_not_independently_authenticated', is_estimated=True, scheduler_eligible=kind=='consumption', **detail)
    availability_basis = meta.get('publication_time_basis')

    if availability_basis is not None:
        if (
            kind != 'generation'
            or availability_basis != 'retrieved_snapshot_upper_bound'
        ):
            raise ValueError('Invalid publication time basis')

        record['publication_time_basis'] = availability_basis

    record['id'] = hashlib.sha256(json.dumps({k:v for k,v in record.items() if k!='retrieved_at'},sort_keys=True,separators=(',',':')).encode()).hexdigest()
    return record


def save(record, path=None):
    path = Path(path or db_path())
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    fd = os.open(path, os.O_CREAT | os.O_RDWR, 0o600)
    os.close(fd)
    with closing(sqlite3.connect(path)) as db, db:
        db.execute('CREATE TABLE IF NOT EXISTS observations (id TEXT PRIMARY KEY, region TEXT NOT NULL, period_end TEXT NOT NULL, payload TEXT NOT NULL)')
        cur = db.execute('INSERT OR IGNORE INTO observations VALUES (?,?,?,?)', (record['id'],record['region'],record['period_end'],json.dumps(record,sort_keys=True)))
        return cur.rowcount == 1


def history(region=None, path=None):
    path = Path(path or db_path())
    if not path.is_file():
        return []
    with closing(sqlite3.connect(path.resolve().as_uri()+'?mode=ro',uri=True)) as db:
        if region is None:
            rows = db.execute('SELECT payload FROM observations ORDER BY period_end,id')
        else:
            rows = db.execute('SELECT payload FROM observations WHERE region=? ORDER BY period_end,id',(region,))
        return [json.loads(row[0]) for row in rows]


def comparable(rows):
    if len(rows) < 2:
        return False
    signatures = {(r['resolution'],r['factor_basis'],r['factor_version'],r['accounting_basis'],r['source']) for r in rows}
    return len(signatures)==1 and len({r['period_end'] for r in rows})==len(rows)


def backtest(rows):
    """Rolling persistence baseline, issuing at each target start."""
    if not comparable(rows):
        return {'status':'unavailable','reason':'Comparable nonconflicting history required'}
    errors = []
    for index, target in enumerate(rows):
        eligible = [r for r in rows[:index] if r['period_end']<=target['period_start'] and r['published_at']<=target['period_start']]
        if not eligible:
            continue
        prediction = number(eligible[-1]['carbon_intensity'])
        errors.append(float(prediction-number(target['carbon_intensity'])))
    if len(errors)<3:
        return {'status':'unavailable','reason':'At least three chronological predictions required'}
    return {'status':'retrospective_baseline','method':'persistence','predictions':len(errors),'mae':sum(map(abs,errors))/len(errors),'rmse':math.sqrt(sum(e*e for e in errors)/len(errors)),'unit':rows[0]['unit'],'live_forecast_validated':False}


def scheduler_inputs(region, *, at=None, path=None):
    """Only independently typed hourly consumption input is admissible.
    Existing fallback applies freshness; research-only estimates are excluded.
    """
    at = normalize_timestamp(at or now())
    rows = [r for r in history(region,path) if r.get('scheduler_eligible') and r.get('accounting_basis')=='consumption' and r.get('factor_basis')=='lifecycle_co2e' and r.get('resolution')=='hourly' and r.get('published_at')<=at.isoformat() and r.get('retrieved_at')<=at.isoformat()]
    if not rows:
        return None, ()
    latest = rows[-1]
    if sum(r['period_end']==latest['period_end'] for r in rows)!=1:
        return None, ()
    signal = CarbonIntensitySignal(region=region, source='native_reviewed:'+source_text(latest['source']), carbon_intensity_gco2e_per_kwh=latest['carbon_intensity'], data_timestamp=latest['period_end'], fetched_at=latest['retrieved_at'], is_estimated=True)
    # No live forecast automatically authorized by a retrospective backtest.
    return signal, ()


def status(path=None):
    rows = history(path=path)
    regions = {}
    for r in rows:
        regions[r['region']] = r
    return {'engine':'CNCIE','mode':'reviewed_manual_import','observations':len(rows),'latest':regions,'live_commissioned':False,'forecast_live_validated':False,'execution_authorized':False}
