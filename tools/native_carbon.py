"""Manual normalized report import and retrospective validation."""
import argparse
import csv
import json
from pathlib import Path
from backend.app.services.native_carbon import make_record, save, history, backtest, status, MAX_BYTES


def main():
    p = argparse.ArgumentParser(description=__doc__)
    subs=p.add_subparsers(dest='command',required=True)
    subs.add_parser('status')
    imp=subs.add_parser('import-report')
    imp.add_argument('--metadata',required=True,type=Path)
    imp.add_argument('--source-report',required=True,type=Path)
    imp.add_argument('--csv',type=Path)
    imp.add_argument('--dry-run',action='store_true')
    forecast=subs.add_parser('backtest')
    forecast.add_argument('--region',required=True,choices=['IN','IN-SO','IN-TN'])
    a=p.parse_args()
    if a.command=='status':
        out=status()
    elif a.command=='backtest':
        out=backtest(history(a.region))
    else:
        if a.metadata.stat().st_size>MAX_BYTES or (a.csv and a.csv.stat().st_size>MAX_BYTES):
            p.error('Input exceeds size limit')
        meta=json.loads(a.metadata.read_text())
        if a.csv:
            with a.csv.open(newline='',encoding='utf-8-sig') as f:
                meta['generation']=list(csv.DictReader(f))
        r=make_record(meta,a.source_report)
        out={'record':r,'created':None if a.dry_run else save(r),'dry_run':a.dry_run}
    print(json.dumps(out,indent=2))

if __name__=='__main__':
    main()
