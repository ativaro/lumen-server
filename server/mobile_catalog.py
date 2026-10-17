"""Mobile navigation advertises supported modules without widening device grants."""
from fastapi import APIRouter, Depends, Query
from .auth import current_user

router = APIRouter(prefix='/api/mobile')
APPS = {'drive':'drive','notes':'notes','photos':'photos','vault':'vault_sync',
        'memory':'memory_sync','projects':'projects','code':'code','translate':'translate','media':'media'}

@router.get('/catalog')
def catalog(client: int = Query(1, ge=1, le=2), user=Depends(current_user)):
    scopes = set(user.get('capabilities', APPS.values()))
    return dict(version=2, supported_apps=list(APPS), apps=[name for name, area in APPS.items() if area in scopes and (name != 'media' or client >= 2) and (name != 'translate' or 'tasks' in scopes)])
