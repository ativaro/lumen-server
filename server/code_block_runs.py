"""Run admission still used by the Python scheduler, event test and worker guards; HTTP is native."""
import json
from uuid import UUID
from fastapi import HTTPException
from .code_app_access import effects

def source_ref(value):
    from .context import ContextRef
    if not isinstance(value,dict):raise ValueError('Ungültige Quellenreferenz.')
    if value.get('kind') not in ('note','file'):
        raise HTTPException(422,'Diese Funktion unterstützt derzeit nur Notizen und Dateien. Bitte eine dieser Quellen auswählen.')
    return ContextRef(**value).model_dump(mode='json')


def check_sources(db,plan,user,destination=None):
    effects(db,user,plan)
    for n in plan['nodes']:
        if n['kind']=='read_file':source(db,json.loads(n['config']),user,destination,metadata_only=True)
        elif n['kind']=='create_task':
            from .project_collections import project
            project(db,UUID(json.loads(n['config'])['project_id']),write=True)


def source(db,ref,user,destination=None,metadata_only=False):
    from .context import read
    from .files import file_record
    ref=source_ref(ref)
    pdf=False
    if ref['kind']=='file':
        row=file_record(UUID(ref['id']),user)
        pdf=row['mime']=='application/pdf'
    result=read(db,ref,metadata_only=metadata_only,destination=destination)
    if result.get('next_offset') is not None:
        raise HTTPException(413,'Dieser Textbaustein kann die Quelle nicht vollständig übernehmen. Für vollständiges Lesen die paginierten Lumen-Dateiwerkzeuge verwenden.')
    if pdf and not metadata_only:
        # Existing text actions consume plain content; the shared reader keeps page evidence separately.
        parts=[]
        for block in result.get('blocks',[]):
            if page:=block['location'].get('page'):
                parts.append(result['text'][block['start']:block['end']].removeprefix(f'Page {page}\n'))
        if parts:
            result={**result,'text':''.join(parts)}
            result.pop('blocks',None)
    if '\0' in result['text']:raise HTTPException(422,'Die Datei enthält nicht unterstützte Steuerzeichen.')
    return {**result,'pdf':pdf}
