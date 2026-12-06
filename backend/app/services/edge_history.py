"""Private bounded local evidence store, separate from the production database."""
import json, os, sqlite3, stat
from pathlib import Path
from datetime import datetime, timezone
from contextlib import closing

KINDS={'schedule','eviction','sla','telemetry','benchmark','simulation'}
MAX_ROWS=500
MAX_PAYLOAD=2_000_000


def history_path():return Path.home()/'.config/carbonflow-edge/edge-research-history.sqlite3'


def connect(path=None):
    path=Path(path or history_path());path.parent.mkdir(mode=0o700,parents=True,exist_ok=True)
    # Fail closed on unsafe directory or file rather than writing via a symlink.
    parent=path.parent.stat()
    if path.parent.is_symlink() or parent.st_uid!=os.getuid() or stat.S_IMODE(parent.st_mode)&0o077:raise ValueError('private owned history directory required')
    fd=os.open(path,os.O_CREAT|os.O_RDWR|os.O_NOFOLLOW,0o600)
    try:
        st=os.fstat(fd)
        if not stat.S_ISREG(st.st_mode) or st.st_uid!=os.getuid() or st.st_nlink!=1 or stat.S_IMODE(st.st_mode)&0o077:raise ValueError('unsafe history file')
    finally:os.close(fd)
    db=sqlite3.connect(path,timeout=5)
    db.execute('CREATE TABLE IF NOT EXISTS records (id INTEGER PRIMARY KEY AUTOINCREMENT, created TEXT NOT NULL, kind TEXT NOT NULL, provenance TEXT NOT NULL, payload TEXT NOT NULL)')
    return db


def record(kind,provenance,payload,path=None):
    if kind not in KINDS or provenance not in ('caller_supplied_assumptions','caller_supplied_samples','local_host_observation','simulated_scenario','measured_local_benchmark'):raise ValueError('unknown evidence provenance')
    text=json.dumps(payload,allow_nan=False,separators=(',',':'))
    if len(text.encode())>MAX_PAYLOAD:raise ValueError('evidence too large')
    with closing(connect(path)) as db,db:
        now=datetime.now(timezone.utc).isoformat();cur=db.execute('INSERT INTO records(created,kind,provenance,payload) VALUES (?,?,?,?)',(now,kind,provenance,text))
        db.execute('DELETE FROM records WHERE id NOT IN (SELECT id FROM records ORDER BY id DESC LIMIT ?)',(MAX_ROWS,))
        return cur.lastrowid


def recent(limit=30,path=None,kind=None):
    if type(limit)is not int or not 1<=limit<=100 or (kind is not None and kind not in KINDS):raise ValueError('invalid history query')
    with closing(connect(path)) as db:
        query='SELECT id,created,kind,provenance,payload FROM records';args=[]
        if kind is not None:query+=' WHERE kind=?';args.append(kind)
        query+=' ORDER BY id DESC LIMIT ?';args.append(limit)
        return [{'id':i,'created':t,'kind':k,'provenance':p,'payload':json.loads(v)} for i,t,k,p,v in db.execute(query,args)]
