"""Immutable R0.7 research checkpoint adapter. Outputs are experimental and untrusted.

No model output is consumed by any scheduling/execution/approval function. The
checkpoint is verified before extraction and invoked in a bounded child process.
"""
import hashlib,json,os,stat,subprocess,sys,tempfile,zipfile
from pathlib import Path,PurePosixPath

ARCHIVE=Path(__file__).resolve().parents[3]/'research/CNSI-R0.7-Research.zip'
EXPECTED_SHA256='5ad58626d289320e4a4a5cd1871372a3bf122321246842fc7388a3aa55668e13'

def verified_extract(archive,directory):
    archive=Path(archive)
    if archive.stat().st_size!=1767059 or hashlib.sha256(archive.read_bytes()).hexdigest()!=EXPECTED_SHA256:
        raise ValueError('CNSI research archive hash mismatch')
    with zipfile.ZipFile(archive) as z:
        members=z.infolist()
        if len(members)!=183 or sum(i.file_size for i in members)>32*1024*1024:raise ValueError('Unexpected archive size')
        seen=set()
        for info in members:
            p=PurePosixPath(info.filename)
            if p.is_absolute() or '..' in p.parts or p.parts[0]!='CNSI-R0.7' or stat.S_ISLNK(info.external_attr>>16) or info.filename in seen:raise ValueError('Unsafe archive member')
            seen.add(info.filename)
        z.extractall(directory)
    root=Path(directory)/'CNSI-R0.7'; manifest=root/'SHA256SUMS'; verified=set()
    for line in manifest.read_text().splitlines():
        expected,name=line.split('  ',1); p=PurePosixPath(name)
        if p.is_absolute() or '..' in p.parts or name in verified:raise ValueError('Unsafe checksum path')
        if hashlib.sha256((root/name).read_bytes()).hexdigest()!=expected:raise ValueError('CNSI file hash mismatch')
        verified.add(name)
    actual={p.relative_to(root).as_posix() for p in root.rglob('*') if p.is_file() and p!=manifest}
    if verified!=actual or len(verified)!=182:raise ValueError('Incomplete CNSI checksum manifest')
    return root


def advise(payload,archive=ARCHIVE):
    # Caller passes validated, synthetic input. Only fixed, hash-pinned code runs.
    raw=json.dumps(payload,allow_nan=False)
    if len(raw.encode())>16384:raise ValueError('CNSI request too large')
    with tempfile.TemporaryDirectory(prefix='carbonflow-cnsi-') as d:
        root=verified_extract(archive,d)
        request=Path(d)/'request.json';request.write_text(raw)
        env={'PATH':os.defpath,'HOME':d,'TMPDIR':d,'PYTHONDONTWRITEBYTECODE':'1','OPENBLAS_NUM_THREADS':'1','OMP_NUM_THREADS':'1','MKL_NUM_THREADS':'1','PYTHONNOUSERSITE':'1'}
        result=subprocess.run([sys.executable,str(root/'experiment.py'),str(request)],cwd=root,env=env,stdin=subprocess.DEVNULL,stdout=subprocess.PIPE,stderr=subprocess.PIPE,text=True,timeout=12,check=True)
        if len(result.stdout.encode())>65536:raise ValueError('CNSI output too large')
        response=json.loads(result.stdout)
        if not isinstance(response,dict):raise ValueError('Invalid CNSI response')
        return {'checkpoint':'CNSI-R0.7','research_only':True,'execution_authorized':False,
                'verified_archive_sha256':EXPECTED_SHA256,'semantic_correctness_verified':False,
                'warning':'Experimental output; broader benchmark had 23 incorrect of 217 issued responses. Do not use as execution advice.',
                'model_output':response}
