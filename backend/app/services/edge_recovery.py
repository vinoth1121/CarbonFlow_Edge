"""Durable, explicitly approved suspension of restartable research Jobs.

This is NOT a generic Pod eviction controller. Kubernetes Job suspension terminates
its active Pods; recovery creates fresh attempts from the Job template. No checkpoint
restore is implied. The CLI uses the operator's existing kubeconfig and never grants
permissions. No auto-controller or web route can perform these mutations.
"""
import hashlib,json,os,re,sqlite3,stat,time
from pathlib import Path
from contextlib import closing
from .edge_history import history_path
from .edge_power import battery_snapshot

NAMESPACE='carbonflow-edge-research'
LABELS={'carbonflow.io/edge-restartable':'true','carbonflow.io/criticality':'flexible','carbonflow.io/interruptible':'true'}
PREFIX='cf-edge-restartable-'


def validate_job(job,node):
    m=job['metadata'];s=job['spec'];t=s['template'];status=job.get('status') or {}
    if m.get('namespace')!=NAMESPACE or not re.fullmatch(PREFIX+r'[a-z0-9][a-z0-9-]{0,34}',m.get('name','')):raise ValueError('not an enrolled research Job')
    if not m.get('uid') or not m.get('resourceVersion') or m.get('deletionTimestamp') or m.get('ownerReferences'):raise ValueError('job identity or ownership invalid')
    if any(m.get('labels',{}).get(k)!=v or t.get('metadata',{}).get('labels',{}).get(k)!=v for k,v in LABELS.items()):raise ValueError('explicit restart/interrupt consent required on Job and template')
    if t['spec'].get('nodeSelector',{}).get('kubernetes.io/hostname')!=node:raise ValueError('job must be bound to the explicitly selected local node label')
    if s.get('parallelism',1)!=1 or s.get('completions',1)!=1 or type(s.get('suspend')) is not bool:raise ValueError('only explicitly suspended/resumable single-attempt jobs supported')
    if status.get('succeeded',0)>0 or any(c.get('type') in ('Complete','Failed') and c.get('status')=='True' for c in status.get('conditions',[])):raise ValueError('finished job cannot be changed')
    if t['spec'].get('hostNetwork') or t['spec'].get('hostPID') or t['spec'].get('hostIPC'):raise ValueError('unsafe research job')
    if t['spec'].get('nodeName') or t['spec'].get('affinity') or t['spec'].get('volumes') or t['spec'].get('initContainers') or t['spec'].get('ephemeralContainers'):raise ValueError('only restartable stateless research template supported')
    return m,s


def proposal(job,node,soc,action):
    m,s=validate_job(job,node)
    if type(soc) not in (int,float) or not 0<=soc<=100:raise ValueError('fresh local battery measurement required')
    if action=='suspend':
        if soc>=30 or s['suspend']:raise ValueError('suspension requires SoC < 30 and running job')
        if not job.get('status',{}).get('active'):raise ValueError('no active research job to suspend')
    elif action=='resume':
        if soc<40 or not s['suspend']:raise ValueError('recovery requires SoC >= 40 and suspended job')
    else:raise ValueError('unknown action')
    return {'namespace':NAMESPACE,'name':m['name'],'uid':m['uid'],'resource_version':m['resourceVersion'],'node':node,'action':action,'observed_soc':soc,'before_suspend':s['suspend'],'requesting_os_uid':os.getuid()}


def patch_for(p):
    # Optimistic concurrency + identity precondition prevents stale approval or replacement.
    return [{'op':'test','path':'/metadata/uid','value':p['uid']},
            {'op':'test','path':'/metadata/resourceVersion','value':p['resource_version']},
            {'op':'test','path':'/spec/suspend','value':p['before_suspend']},
            {'op':'replace','path':'/spec/suspend','value':p['action']=='suspend'}]


class RecoveryLedger:
    def __init__(self,path=None):
        self.path=Path(path or history_path().with_name('edge-recovery.sqlite3'));self.path.parent.mkdir(mode=0o700,parents=True,exist_ok=True)
        if self.path.parent.is_symlink() or self.path.parent.stat().st_uid!=os.getuid() or stat.S_IMODE(self.path.parent.stat().st_mode)&0o077:raise ValueError('private ledger directory required')
        fd=os.open(self.path,os.O_CREAT|os.O_RDWR|os.O_NOFOLLOW,0o600)
        try:
            s=os.fstat(fd)
            if not stat.S_ISREG(s.st_mode) or s.st_uid!=os.getuid() or s.st_nlink!=1 or stat.S_IMODE(s.st_mode)&0o077:raise ValueError('unsafe ledger file')
        finally:os.close(fd)
        with closing(self.db()) as db,db:
            db.execute('CREATE TABLE IF NOT EXISTS proposals (id TEXT PRIMARY KEY, created REAL, state TEXT, payload TEXT, outcome TEXT)')
            db.execute('CREATE TABLE IF NOT EXISTS recovery_attempts (id TEXT PRIMARY KEY, pod_uids TEXT NOT NULL, verified REAL)')
    def db(self):return sqlite3.connect(self.path,timeout=5,isolation_level='IMMEDIATE')
    def create(self,p,now=None):
        now=time.time() if now is None else now; text=json.dumps(p,sort_keys=True,separators=(',',':')); identifier=hashlib.sha256((text+'|'+str(now)).encode()).hexdigest()
        with closing(self.db()) as db,db:
            # Same UID/version/action proposal cannot be replayed. New version must be planned.
            db.execute('BEGIN IMMEDIATE')
            existing=db.execute('SELECT state,payload FROM proposals').fetchall()
            for state,raw in existing:
                previous=json.loads(raw)
                if previous['uid']==p['uid'] and previous['resource_version']==p['resource_version'] and previous['action']==p['action'] and state in ('applying','unknown','applied'):
                    raise ValueError('prior mutation already applied or unresolved; inspect Job')
            if p['action']=='resume' and not any(state=='applied' and json.loads(raw)['uid']==p['uid'] and json.loads(raw)['action']=='suspend' for state,raw in existing):
                raise ValueError('resume requires recorded successful suspension of this Job UID')
            db.execute('INSERT OR IGNORE INTO proposals VALUES (?,?,\'requested\',?,NULL)',(identifier,now,text))
        return identifier
    def get(self,identifier):
        with closing(self.db()) as db:
            row=db.execute('SELECT created,state,payload,outcome FROM proposals WHERE id=?',(identifier,)).fetchone()
        if not row:raise ValueError('unknown proposal')
        return {'created':row[0],'state':row[1],'payload':json.loads(row[2]),'outcome':row[3]}
    def approve(self,identifier,*,now=None):
        now=time.time() if now is None else now
        with closing(self.db()) as db,db:
            cur=db.execute("UPDATE proposals SET state='approved' WHERE id=? AND state='requested' AND created<=? AND created>=?",(identifier,now,now-120))
            if cur.rowcount!=1:raise ValueError('proposal expired or not requestable')
    def apply(self,identifier,job,soc,patch,*,now=None,pods=None):
        now=time.time() if now is None else now; row=self.get(identifier);p=row['payload']
        fresh=proposal(job,p['node'],soc,p['action'])
        if {k:v for k,v in fresh.items() if k!='observed_soc'}!={k:v for k,v in p.items() if k!='observed_soc'}:raise ValueError('job identity/version changed; replan required')
        before = None if pods is None else sorted(pod["metadata"]["uid"] for pod in owned_pods(job, pods))
        # Claim atomically BEFORE I/O, never retry an ambiguous mutation automatically.
        with closing(self.db()) as db,db:
            cur=db.execute("UPDATE proposals SET state='applying' WHERE id=? AND state='approved' AND created<=? AND created>=?",(identifier,now,now-120))
            if cur.rowcount!=1:raise ValueError('approved unexpired unused proposal required')
            if before is not None:
                if p["action"] == "resume":
                    previous = db.execute("""
                        SELECT proposals.payload, recovery_attempts.pod_uids, recovery_attempts.verified
                        FROM recovery_attempts JOIN proposals USING (id)
                        WHERE proposals.state = 'applied'
                        ORDER BY proposals.created DESC
                    """).fetchall()
                    for raw, pod_uids, verified_at in previous:
                        suspended = json.loads(raw)
                        if suspended["uid"] == p["uid"] and suspended["action"] == "suspend":
                            if verified_at is None:
                                raise ValueError("Verify termination of the latest suspended attempt before resuming")
                            before = sorted(set(before) | set(json.loads(pod_uids)))
                            break
                    else:
                        raise ValueError("Verify termination of the suspended attempt before resuming")
                elif not before:
                    raise ValueError("No owned attempt found to verify suspension")
                db.execute("INSERT INTO recovery_attempts (id, pod_uids) VALUES (?, ?)", (identifier, json.dumps(before)))
        try:
            result=patch(p['name'],patch_for(p));m=result.get('metadata',{})
            if m.get('uid')!=p['uid'] or m.get('namespace')!=NAMESPACE or m.get('name')!=p['name'] or result.get('spec',{}).get('suspend')!=(p['action']=='suspend'):raise ValueError('unexpected server response')
            state='applied';outcome='API accepted requested suspension state; Pod termination/restart not yet verified'
        except Exception:
            state='unknown';outcome='Mutation outcome uncertain; inspect actual Job and do not replay'
        with closing(self.db()) as db,db:db.execute('UPDATE proposals SET state=?,outcome=? WHERE id=? AND state=\'applying\'',(state,outcome,identifier))
        return self.get(identifier)


    def verify(self, identifier, job, pods):
        record = self.get(identifier)
        if record["state"] != "applied":
            raise ValueError("Recovery mutation must be recorded as applied")
        with closing(self.db()) as db, db:
            row = db.execute("SELECT pod_uids, verified FROM recovery_attempts WHERE id = ?", (identifier,)).fetchone()
            if row is None:
                raise ValueError("Pre-mutation attempt identities are unavailable")
            if row[1] is not None:
                return True
            verified = verify_recovery(job, pods, record["payload"], set(json.loads(row[0])))
            if verified:
                db.execute("UPDATE recovery_attempts SET verified = ? WHERE id = ?", (time.time(), identifier))
            return verified


def owned_pods(job, pods):
    uid = job["metadata"]["uid"]
    return [
        pod for pod in pods if any(
            owner.get("uid") == uid and owner.get("kind") == "Job"
            and owner.get("controller") is True
            for owner in pod["metadata"].get("ownerReferences", ())
        )
    ]


def verify_recovery(job, pods, payload, before):
    """Confirm old attempts stopped, or a distinct attempt completed successfully."""
    metadata = job["metadata"]
    if (metadata.get("uid"), metadata.get("namespace"), metadata.get("name")) != (
        payload["uid"], payload["namespace"], payload["name"],
    ):
        raise ValueError("Recovery Job identity changed")
    current = owned_pods(job, pods)
    running = [
        pod for pod in current
        if pod.get("status", {}).get("phase") not in ("Failed", "Succeeded")
    ]
    if payload["action"] == "suspend":
        return (
            bool(before) and job["spec"]["suspend"] is True and not running
            and not job.get("status", {}).get("active", 0)
        )

    complete = any(
        status.get("type") == "Complete" and status.get("status") == "True"
        for status in job.get("status", {}).get("conditions", ())
    )
    if not before or job["spec"]["suspend"] is not False or not complete:
        return False
    return any(
        pod["metadata"]["uid"] not in before
        and pod.get("status", {}).get("phase") == "Succeeded"
        and bool(pod["status"].get("containerStatuses"))
        and all(
            container.get("state", {}).get("terminated", {}).get("exitCode") == 0
            for container in pod["status"]["containerStatuses"]
        )
        for pod in current
    )
