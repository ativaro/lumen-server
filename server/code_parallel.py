"""Independent Code work copies and an all-conflicts-first file merge."""
import json
from pathlib import Path
import tempfile
try:
    from . import code_git_actions, code_transfer
    from .code_workload_client import Process, request
except ImportError:
    import code_git_actions, code_transfer
    from code_workload_client import Process, request
from fastapi import HTTPException


def manifest(root):
    with open('/dev/null','wb') as output:
        return code_transfer.snapshot(root,output,metadata_only=True)


def git_action(projects, repo, payload):
    identity=projects.run(repo,code_git_actions.command(payload),title='Git · Parallelen Arbeitsbranch vorbereiten')
    job=projects.job(repo,identity)
    if Process(job['process'].box,identity,None).wait(timeout=60)!=0:
        raise HTTPException(409,'Der unabhängige Git-Arbeitsbranch konnte nicht vorbereitet werden.')
    result=request(job['process'].box,'GET','/jobs/'+identity)
    import base64
    return json.loads(base64.b64decode(result['output']))


def fork(projects, source, target, branch):
    receipt=target.root/'.fork.json'
    signature=dict(source=source.root.name,branch=branch)
    if receipt.exists():
        proof=json.loads(receipt.read_text())
        if proof['request']!=signature:raise HTTPException(409,'Diese Kopie wurde bereits anders angelegt.')
        if proof.get('ready'):return dict(head=target.head(),source=source.root.name)
    else:
        if target.root.exists():raise HTTPException(409,'Diese Zielkopie enthält bereits Dateien.')
        settings=projects.execution(source)
        if not settings['available']:raise HTTPException(409,'Bitte zuerst ein Build- und Testziel für getrennte Git-Arbeitsbranches einrichten.')
        with tempfile.TemporaryFile(dir=source.root) as archive:
            before=code_transfer.snapshot(source.working,archive)
            if before!=manifest(source.working):raise HTTPException(409,'Dateien wurden beim Kopieren verändert. Bitte erneut versuchen.')
            archive.seek(0)
            head=target.create(archive=iter(lambda:archive.read(65536),b''))
        proof=dict(request=signature,base=before,ready=False)
        receipt.write_text(json.dumps(proof))
        projects.execution(target,settings['target'],settings.get('mcp',[]))
    current=git_action(projects,target,dict(operation='inspect'))
    if current.get('branch')!=branch:
        git_action(projects,target,dict(operation='branch',branch=branch,expected_head=current.get('head','')))
    proof['ready']=True;receipt.write_text(json.dumps(proof))
    return dict(head=target.head(),source=source.root.name)


def merge(projects, source, target):
    receipt=target.root/'.fork.json'
    if not receipt.exists():raise HTTPException(409,'Diese Kopie hat keine gemeinsame Ausgangsfassung.')
    proof=json.loads(receipt.read_text())
    if proof['request']['source']!=source.root.name or not proof.get('ready'):
        raise HTTPException(409,'Diese Kopie gehört zu einem anderen Ausgangsprojekt.')
    for repo in (source,target):
        for key,box in list(projects.boxes.items()):
            if key[0]==str(repo.root) and any(row['exit_code'] is None for row in request(box,'GET','/jobs')['items']):
                raise HTTPException(409,'Bitte laufende Prozesse in beiden Kopien vor der Übernahme beenden.')
    include=lambda values:{k:v for k,v in values.items() if k!='.git' and not k.startswith('.git/')}
    with source.locked(),target.locked():
        before=include(proof['base']);after=include(manifest(target.working));current=include(manifest(source.working))
        changed={name for name in before.keys()|after.keys() if before.get(name)!=after.get(name)}
        conflicts=[name for name in sorted(changed) if current.get(name) not in (before.get(name),after.get(name)) or before.get(name,{}).get('directory') and name not in after and any(child.startswith(name+'/') and child not in before for child in current)]
        if conflicts:return dict(merged=False,conflicts=conflicts)
        conflicts=code_transfer.receive(source.working,target.working,before,after,'parallel')
        return dict(merged=not conflicts,conflicts=conflicts,files=len(changed))
