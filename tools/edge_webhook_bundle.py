"""Prepare a private, scoped TLS manifest bundle; never installs into a cluster."""
import argparse,base64,json,os,re,subprocess
from pathlib import Path
NS='carbonflow-edge-research';SERVICE='carbonflow-edge-admission'


def resources(image,ca,*,live_annotation=False):
    if not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9._:/-]*@sha256:[0-9a-f]{64}',image):raise ValueError('immutable image digest required')
    label={'app':'carbonflow-edge-admission'}
    selector={'matchLabels':label}
    ns={'apiVersion':'v1','kind':'Namespace','metadata':{'name':NS,'labels':{'carbonflow.io/edge-webhook':'enabled','pod-security.kubernetes.io/enforce':'restricted'}}}
    deployment={'apiVersion':'apps/v1','kind':'Deployment','metadata':{'name':SERVICE,'namespace':NS},'spec':{'replicas':1,'selector':selector,'template':{'metadata':{'labels':label},'spec':{'automountServiceAccountToken':False,'securityContext':{'runAsNonRoot':True,'runAsUser':10001,'runAsGroup':10001,'fsGroup':10001,'seccompProfile':{'type':'RuntimeDefault'}},'containers':[{'name':'admission','image':image,'imagePullPolicy':'IfNotPresent','env':[{'name':'CARBONFLOW_EDGE_WEBHOOK_MODE','value':'scoped-annotation' if live_annotation else 'dry-run'}],'ports':[{'containerPort':8443}], 'resources':{'requests':{'cpu':'50m','memory':'64Mi'},'limits':{'cpu':'500m','memory':'256Mi'}},'securityContext':{'allowPrivilegeEscalation':False,'readOnlyRootFilesystem':True,'capabilities':{'drop':['ALL']}},'volumeMounts':[{'name':'tls','mountPath':'/tls','readOnly':True}],'readinessProbe':{'tcpSocket':{'port':8443}}}], 'volumes':[{'name':'tls','secret':{'secretName':SERVICE+'-tls','defaultMode':0o440}}]}}}}
    svc={'apiVersion':'v1','kind':'Service','metadata':{'name':SERVICE,'namespace':NS},'spec':{'selector':label,'ports':[{'port':443,'targetPort':8443}]}}
    # Default deny egress. API-server ingress IP is cluster-specific; do not invent it.
    net={'apiVersion':'networking.k8s.io/v1','kind':'NetworkPolicy','metadata':{'name':SERVICE+'-egress','namespace':NS},'spec':{'podSelector':selector,'policyTypes':['Egress'],'egress':[]}}
    webhook={'apiVersion':'admissionregistration.k8s.io/v1','kind':'MutatingWebhookConfiguration','metadata':{'name':SERVICE},'webhooks':[{'name':'research.carbonflow.local','admissionReviewVersions':['v1'],'sideEffects':'None','failurePolicy':'Fail','timeoutSeconds':3,'matchPolicy':'Exact','namespaceSelector':{'matchLabels':{'kubernetes.io/metadata.name':NS,'carbonflow.io/edge-webhook':'enabled'}},'objectSelector':{'matchLabels':{'carbonflow.io/edge-preview':'true'}},'rules':[{'operations':['CREATE'],'apiGroups':[''],'apiVersions':['v1'],'resources':['pods'],'scope':'Namespaced'}],'clientConfig':{'service':{'namespace':NS,'name':SERVICE,'path':'/admission','port':443},'caBundle':ca}}]}
    return [ns,deployment,svc,net],webhook


def build(directory,image,live_annotation=False):
    directory=Path(directory);directory.mkdir(mode=0o700,parents=False,exist_ok=False);os.chmod(directory,0o700)
    old=os.umask(0o077)
    try:
        def openssl(*args):subprocess.run(['openssl',*args],cwd=directory,check=True,capture_output=True,timeout=30)
        openssl('req','-x509','-newkey','rsa:2048','-nodes','-days','30','-keyout','ca.key','-out','ca.crt','-subj','/CN=CarbonFlow Research CA','-addext','basicConstraints=critical,CA:TRUE','-addext','keyUsage=critical,keyCertSign,cRLSign')
        openssl('req','-newkey','rsa:2048','-nodes','-keyout','tls.key','-out','tls.csr','-subj',f'/CN={SERVICE}.{NS}.svc')
        (directory/'ext.cnf').write_text(f'subjectAltName=DNS:{SERVICE}.{NS}.svc,DNS:{SERVICE}.{NS}.svc.cluster.local\nbasicConstraints=critical,CA:FALSE\nkeyUsage=critical,digitalSignature,keyEncipherment\nextendedKeyUsage=serverAuth\n')
        openssl('x509','-req','-in','tls.csr','-CA','ca.crt','-CAkey','ca.key','-CAcreateserial','-out','tls.crt','-days','14','-extfile','ext.cnf')
        openssl('verify','-CAfile','ca.crt','-verify_hostname',f'{SERVICE}.{NS}.svc','tls.crt')
        enc=lambda f:base64.b64encode((directory/f).read_bytes()).decode()
        base,webhook=resources(image,enc('ca.crt'),live_annotation=live_annotation)
        secret={'apiVersion':'v1','kind':'Secret','type':'kubernetes.io/tls','metadata':{'name':SERVICE+'-tls','namespace':NS},'data':{'tls.crt':enc('tls.crt'),'tls.key':enc('tls.key')}}
        (directory/'namespace.json').write_text(json.dumps(base[0],indent=2))
        (directory/'components.json').write_text(json.dumps({'apiVersion':'v1','kind':'List','items':[secret,*base[1:]]},indent=2))
        (directory/'register.json').write_text(json.dumps(webhook,indent=2))
        print('Generated and verified TLS bundle locally; nothing installed:',directory)
    finally:os.umask(old)


def main():
    p=argparse.ArgumentParser();p.add_argument('--output',required=True,type=Path);p.add_argument('--image',required=True);p.add_argument('--live-annotation',action='store_true');a=p.parse_args();build(a.output,a.image,a.live_annotation)
if __name__=='__main__':main()
