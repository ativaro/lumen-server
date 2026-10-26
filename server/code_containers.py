"""Trusted, fixed-template container control. Never imported into a project process."""
import http.client
import json
import os
from pathlib import Path
import secrets
import socket
import ssl
import time
from urllib.parse import quote
from fastapi import HTTPException


class UnixHTTP(http.client.HTTPConnection):
    def connect(self):
        self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.sock.settimeout(self.timeout)
        self.sock.connect('/var/run/docker.sock')


class Containers:
    def __init__(self, root):
        self.root = Path(root).resolve()
        self.storage_root = Path(os.environ.get('LUMEN_CODE_ROOT',str(self.root))).resolve()
        self.backend = os.environ.get('LUMEN_CODE_BACKEND', 'docker')
        if self.backend not in ('docker', 'kubernetes'):
            raise RuntimeError('Choose docker or kubernetes for Code execution')
        self.image = os.environ['LUMEN_CODE_EXECUTION_IMAGE']
        self.owner = os.environ.get('LUMEN_CODE_INSTALLATION', 'lumen')
        self.namespace = os.environ.get('LUMEN_CODE_NAMESPACE', '')
        self.prefix = os.environ.get('LUMEN_CODE_STORAGE_SUBPATH', 'code-projects').strip('/')
        self.volume = os.environ.get('LUMEN_CODE_STORAGE_VOLUME')
        self.storage = os.environ.get('LUMEN_CODE_STORAGE_PATH')
        self.gateway = os.environ.get('LUMEN_CODE_DOCKER_GATEWAY')
        if self.backend == 'docker' and not (self.volume or self.storage):
            current = self.api('GET', '/containers/' + quote(os.environ['HOSTNAME'], safe='') + '/json')
            mount = next(m for m in current['Mounts'] if m['Destination'] == str(self.storage_root))
            if mount['Type'] == 'volume':self.volume = mount['Name']
            else:self.storage, self.prefix = mount['Source'], ''
            network = current['HostConfig']['NetworkMode']
            self.gateway = network.removeprefix('container:') if network.startswith('container:') else None if network=='host' else current['Id']

    def api(self, method, path, value=None, *, raw=False, missing=False):
        if self.backend == 'docker':
            connection = UnixHTTP('localhost', timeout=60)
            headers = {}
        else:
            sa = Path('/var/run/secrets/kubernetes.io/serviceaccount')
            connection = http.client.HTTPSConnection(os.environ['KUBERNETES_SERVICE_HOST'],
                int(os.environ.get('KUBERNETES_SERVICE_PORT_HTTPS', '443')),
                context=ssl.create_default_context(cafile=str(sa/'ca.crt')), timeout=60)
            headers = {'Authorization': 'Bearer ' + (sa/'token').read_text().strip()}
        if value is not None:headers['Content-Type'] = 'application/json'
        try:
            connection.request(method, path, None if value is None else json.dumps(value).encode(), headers)
            response = connection.getresponse(); data = response.read()
            if response.status == 404 and missing:return None
            if response.status >= 300:
                # Platform messages can contain project env values. Do not echo them to users/logs.
                raise HTTPException(503, 'Containerverwaltung: HTTP ' + str(response.status))
            return data if raw else json.loads(data) if data else None
        finally:connection.close()

    def labels(self, root):
        import hashlib
        return {'app.kubernetes.io/managed-by': 'lumen-code', 'lumen-installation': self.owner,
                'lumen-project': hashlib.sha256((self.owner+'\0'+str(root)).encode()).hexdigest()[:32]}

    def cleanup(self, root=None):
        labels=self.labels(root) if root is not None else {'app.kubernetes.io/managed-by':'lumen-code','lumen-installation':self.owner}
        if self.backend=='docker':
            from urllib.parse import urlencode
            query=urlencode({'all':'true','filters':json.dumps({'label':[k+'='+v for k,v in labels.items()]})})
            for item in self.api('GET','/containers/json?'+query):
                self.api('DELETE','/containers/'+item['Id']+'?force=true',missing=True)
            query=urlencode({'filters':json.dumps({'label':[k+'='+v for k,v in labels.items()]})})
            for item in self.api('GET','/networks?'+query):
                detail=self.api('GET','/networks/'+item['Id'])
                if self.gateway and any(v['Name']==self.gateway or key.startswith(self.gateway) for key,v in detail.get('Containers',{}).items()):
                    self.api('POST','/networks/'+item['Id']+'/disconnect',{'Container':self.gateway,'Force':True})
                self.api('DELETE','/networks/'+item['Id'],missing=True)
        else:
            selector=quote(','.join(k+'='+v for k,v in labels.items()),safe='')
            for item in self.api('GET',self.pods()+'?labelSelector='+selector)['items']:
                Container(self,item['metadata']['name'],'').terminate()
            path='/apis/networking.k8s.io/v1/namespaces/'+quote(self.namespace,safe='')+'/networkpolicies'
            for item in self.api('GET',path+'?labelSelector='+selector)['items']:
                self.api('DELETE',path+'/'+item['metadata']['name'],missing=True)

    def policy(self, root, connect=()):
        if self.backend!='kubernetes':return
        labels=self.labels(root);name='lc-'+labels['lumen-project']
        project={'podSelector':{'matchLabels':labels}}
        controller={'podSelector':{'matchLabels':{'lumen-code-controller':'true'}}}
        external={'ipBlock':{'cidr':'0.0.0.0/0','except':['10.0.0.0/8','172.16.0.0/12','192.168.0.0/16','127.0.0.0/8','169.254.0.0/16']}}
        value={'apiVersion':'networking.k8s.io/v1','kind':'NetworkPolicy','metadata':{'name':name,'labels':labels},
            'spec':{'podSelector':{'matchLabels':labels},'policyTypes':['Ingress','Egress'],
                'ingress':[{'from':[project,controller]}],
                'egress':[{'to':[project,controller]},
                    {'ports':[{'port':53,'protocol':'UDP'},{'port':53,'protocol':'TCP'}]},
                    {'to':[external],'ports':[{'port':80},{'port':443}]},
                    *([{'ports':[{'port':port} for port in connect]}] if connect else [])]}}
        path='/apis/networking.k8s.io/v1/namespaces/'+quote(self.namespace,safe='')+'/networkpolicies'
        previous=self.api('GET',path+'/'+name,missing=True)
        if previous:
            value['metadata']['resourceVersion']=previous['metadata']['resourceVersion']
            self.api('PUT',path+'/'+name,value)
        else:self.api('POST',path,value)

    def mounts(self, root, *, profile=None, mode='build'):
        root = Path(root)
        if not root.resolve().is_relative_to(self.root):raise ValueError('Foreign project root')
        items = [(root/'working', mode == 'plan')]
        items += [(Path(profile), False)] if profile is not None else [(root/'shell-home', False), (root/'shell-tmp', False),(root/'jobs'/mode,False)]
        result = []
        for path, read_only in items:
            if path.is_symlink() or not path.resolve().is_relative_to(root.resolve()):
                raise HTTPException(409, 'Das Projektverzeichnis wurde ersetzt.')
            path.mkdir(mode=0o700, parents=True, exist_ok=True)
            relative = path.relative_to(self.storage_root).as_posix()
            result.append((str(path), '/'.join(filter(None, [self.prefix, relative])), read_only))
        return result

    def network(self, root):
        name = 'lc-' + self.labels(root)['lumen-project']
        if self.api('GET', '/networks/' + name, missing=True) is None:
            self.api('POST', '/networks/create', {'Name': name, 'Labels': self.labels(root), 'CheckDuplicate': True})
        if self.gateway:
            network = self.api('GET', '/networks/' + name)
            if not any(v['Name'] == self.gateway or key.startswith(self.gateway) for key,v in network.get('Containers', {}).items()):
                self.api('POST', '/networks/' + name + '/connect', {'Container': self.gateway})
        return name

    def create(self, root, args, env, *, mode='build', profile=None):
        mounts = self.mounts(root, profile=profile, mode=mode)
        name = 'lc-' + secrets.token_hex(16)
        labels = self.labels(root)
        if self.backend == 'docker':
            network = self.network(root)
            spec = dict(Image=self.image, User='10001:10001', WorkingDir=str(Path(root)/'working'),
                Entrypoint=args, Cmd=[], Env=[key+'='+str(value) for key,value in env.items()], Labels=labels,
                HostConfig=dict(NetworkMode=network, ReadonlyRootfs=True, CapDrop=['ALL'],
                    SecurityOpt=['no-new-privileges:true'], Init=True, LogConfig={'Type':'json-file','Config':{'max-size':'10m','max-file':'2'}}, PidsLimit=int(os.environ.get('LUMEN_CODE_PIDS','4096')),
                    Tmpfs={'/tmp': 'rw,nosuid,nodev,mode=1777,size=64m'}, Mounts=[]))
            for target, subpath, read_only in mounts:
                mount = dict(Type='volume' if self.volume else 'bind', Source=self.volume or str(Path(self.storage)/Path(target).relative_to(self.storage_root)), Target=target, ReadOnly=read_only)
                if self.volume:mount['VolumeOptions'] = {'Subpath': subpath, 'NoCopy': True}
                spec['HostConfig']['Mounts'].append(mount)
            if value := os.environ.get('LUMEN_CODE_MEMORY_BYTES'):spec['HostConfig']['Memory'] = int(value)
            if value := os.environ.get('LUMEN_CODE_CPUS'):spec['HostConfig']['NanoCpus'] = int(float(value)*1e9)
            self.api('POST', '/containers/create?name='+name, spec)
            try:
                self.api('POST', '/containers/'+name+'/start')
                info = self.api('GET', '/containers/'+name+'/json')
                address = info['NetworkSettings']['Networks'][network]['IPAddress']
            except BaseException:
                self.api('DELETE', '/containers/'+name+'?force=true');raise
        else:
            self.policy(root,json.loads(env.get('LUMEN_CODE_CONNECT_PORTS','[]')))
            spec = {'apiVersion':'v1','kind':'Pod','metadata':{'name':name,'labels':labels}, 'spec':{
                'restartPolicy':'Never','automountServiceAccountToken':False,
                'securityContext':{'runAsNonRoot':True,'runAsUser':10001,'runAsGroup':10001,'seccompProfile':{'type':'RuntimeDefault'}},
                'containers':[{'name':'project','image':self.image,'command':args,'workingDir':str(Path(root)/'working'),
                    'env':[{'name':key,'value':str(value)} for key,value in env.items()],
                    'securityContext':{'allowPrivilegeEscalation':False,'readOnlyRootFilesystem':True,'capabilities':{'drop':['ALL']}},
                    'resources':json.loads(os.environ.get('LUMEN_CODE_RESOURCES','{}')).get('engine' if profile is not None else mode,{}),
                    'volumeMounts':[{'name':'projects','mountPath':target,'subPath':subpath,'readOnly':read_only} for target,subpath,read_only in mounts]+[{'name':'tmp','mountPath':'/tmp'}]}],
                'volumes':[{'name':'projects','persistentVolumeClaim':{'claimName':os.environ['LUMEN_CODE_PVC']}},{'name':'tmp','emptyDir':{'sizeLimit':'64Mi'}}]}}
            resources=spec['spec']['containers'][0]['resources']
            resources.setdefault('requests',{}).setdefault('ephemeral-storage','16Mi')
            resources.setdefault('limits',{}).setdefault('ephemeral-storage','128Mi')
            if secret := os.environ.get('LUMEN_CODE_IMAGE_PULL_SECRET'):spec['spec']['imagePullSecrets']=[{'name':secret}]
            if node := os.environ.get('LUMEN_CODE_NODE_NAME'):
                spec['spec']['affinity']={'nodeAffinity':{'requiredDuringSchedulingIgnoredDuringExecution':{'nodeSelectorTerms':[{'matchFields':[{'key':'metadata.name','operator':'In','values':[node]}]}]}}}
            if owner := os.environ.get('LUMEN_CODE_POD_UID'):
                spec['metadata']['ownerReferences']=[{'apiVersion':'v1','kind':'Pod','name':os.environ['LUMEN_CODE_POD_NAME'],'uid':owner}]
            self.api('POST', self.pods(), spec)
            deadline = time.monotonic()+120
            try:
                while True:
                    info = self.api('GET', self.pods()+'/'+name)
                    status = info.get('status', {})
                    if status.get('phase') == 'Running' and status.get('podIP'):
                        address = status['podIP'];break
                    if status.get('phase') in ('Failed','Succeeded') or time.monotonic()>deadline:
                        raise HTTPException(503, 'Der Projektcontainer konnte nicht starten. Bitte die Serverkapazität prüfen.')
                    time.sleep(.2)
            except BaseException:
                self.api('DELETE', self.pods()+'/'+name);raise
        return Container(self, name, address)

    def pods(self):
        return '/api/v1/namespaces/'+quote(self.namespace, safe='')+'/pods'


class Container:
    def __init__(self, control, name, address):
        self.control, self.name, self.address = control, name, address
        self.deleted = False

    def poll(self):
        if self.deleted:return 0
        c = self.control
        if c.backend == 'docker':
            value = c.api('GET','/containers/'+self.name+'/json',missing=True)
            return None if value and value['State']['Running'] else value['State']['ExitCode'] if value else 0
        value = c.api('GET',c.pods()+'/'+self.name,missing=True)
        if value is None:return 0
        status = value.get('status',{})
        terminated = status.get('containerStatuses',[{}])[0].get('state',{}).get('terminated')
        return terminated['exitCode'] if terminated else None

    def terminate(self):
        if self.deleted:return
        c = self.control
        if c.backend=='docker':c.api('DELETE','/containers/'+self.name+'?force=true',missing=True)
        else:
            c.api('DELETE',c.pods()+'/'+self.name,{'gracePeriodSeconds':5},missing=True)
            deadline=time.monotonic()+60
            while c.api('GET',c.pods()+'/'+self.name,missing=True) is not None:
                if time.monotonic()>deadline:raise HTTPException(503,'Der Projektcontainer konnte noch nicht bestätigt beendet werden.')
                time.sleep(.1)
        self.deleted = True

    kill = terminate

    def wait(self, timeout=None):
        deadline = time.monotonic()+timeout if timeout is not None else float('inf')
        while (code := self.poll()) is None:
            if time.monotonic()>deadline:
                import subprocess
                raise subprocess.TimeoutExpired(self.name, timeout)
            time.sleep(.1)
        return code
