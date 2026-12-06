"""Opt-in Kubernetes AdmissionReview policy preview. Does not bind pods or execute.

The separate endpoint returns JSONPatch only on explicit dry-run Pod CREATE in
carbonflow-edge-research. Production CREATE is rejected, not silently admitted.
This is a sandbox policy, not a deployed cluster webhook.
"""
import base64, json, re
NAMESPACE='carbonflow-edge-research'
LABEL='carbonflow.io/criticality'
OPT_IN='carbonflow.io/edge-preview'
MAX_CORES=64


def admission_review(document, *, live_annotation=False):
    request=document.get('request',{}) if isinstance(document,dict) else {}
    uid=request.get('uid') if isinstance(request,dict) else None
    if not isinstance(uid,str) or not uid or len(uid)>128:
        raise ValueError('AdmissionReview request UID required')
    def response(allowed, message, patch=None):
        r={'uid':uid,'allowed':allowed,'status':{'message':message}}
        if patch is not None:
            r.update(patchType='JSONPatch',patch=base64.b64encode(json.dumps(patch,separators=(',',':')).encode()).decode())
        return {'apiVersion':'admission.k8s.io/v1','kind':'AdmissionReview','response':r}
    if document.get('apiVersion')!='admission.k8s.io/v1' or document.get('kind')!='AdmissionReview':
        return response(False,'Unsupported review version')
    if request.get('namespace')!=NAMESPACE:
        return response(True,'Outside research namespace: no mutation')
    if request.get('operation')!='CREATE' or request.get('resource')!={'group':'','version':'v1','resource':'pods'} or request.get('subResource',''):
        return response(False,'Only Pod CREATE supported')
    if request.get('dryRun') is not True and not live_annotation:
        return response(False,'Research policy is dry-run only')
    obj=request.get('object')
    if not isinstance(obj,dict) or obj.get('kind')!='Pod' or obj.get('apiVersion')!='v1':
        return response(False,'Expected v1 Pod')
    metadata=obj.get('metadata',{}); spec=obj.get('spec',{})
    if not isinstance(metadata,dict) or not isinstance(spec,dict): return response(False,'Invalid Pod')
    if metadata.get('namespace',NAMESPACE)!=NAMESPACE: return response(False,'Namespace mismatch')
    labels=metadata.get('labels',{})
    if not isinstance(labels,dict) or labels.get(OPT_IN)!='true': return response(True,'Not opted in; unchanged')
    criticality=labels.get(LABEL)
    if criticality not in ('critical','flexible'): return response(False,'Explicit supported criticality required')
    if spec.get('nodeName') or spec.get('hostNetwork') or spec.get('hostPID') or spec.get('hostIPC'):
        return response(False,'Direct binding or host namespace prohibited')
    if spec.get('initContainers') or spec.get('ephemeralContainers'):
        return response(False,'Multi-stage containers outside preview policy')
    containers=spec.get('containers',[])
    if not isinstance(containers,list) or not containers: return response(False,'Container required')
    total=0
    if criticality=='critical':
        for c in containers:
            if not isinstance(c,dict): return response(False,'Invalid container')
            r=c.get('resources',{}); req=r.get('requests',{}); lim=r.get('limits',{})
            cpu=req.get('cpu'); mem=req.get('memory')
            # Conservative supported subset: whole CPU and equal explicit memory quantities.
            if type(cpu) not in (int,str) or not re.fullmatch(r'[1-9][0-9]*',str(cpu)) or str(lim.get('cpu'))!=str(cpu):
                return response(False,'Critical containers require equal integer CPU requests and limits')
            if not isinstance(mem,str) or not re.fullmatch(r'[1-9][0-9]*(Mi|Gi)',mem) or lim.get('memory')!=mem:
                return response(False,'Critical containers require equal explicit Mi/Gi memory')
            total+=int(cpu)
        if total>MAX_CORES: return response(False,'Critical CPU request outside research bound')
    # Only add one preview annotation, never rewrite scheduling identity or grant privileges.
    annotations=metadata.get('annotations')
    if annotations is not None and not isinstance(annotations,dict): return response(False,'Invalid annotations')
    patch=[]
    if annotations is None: patch.append({'op':'add','path':'/metadata/annotations','value':{}})
    patch.append({'op':'add','path':'/metadata/annotations/carbonflow.io~1policy-preview','value':f'{criticality};execution-not-authorized'})
    return response(True,'Research annotation only; CPU Manager and scheduler configuration not verified',patch)
