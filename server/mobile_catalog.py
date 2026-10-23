"""Mobile navigation advertises supported modules without widening device grants."""
from fastapi import APIRouter, Depends, Query
from .auth import current_user

router = APIRouter(prefix='/api/mobile')
APPS = {'drive':'drive','notes':'notes','photos':'photos','vault':'vault_sync',
        'memory':'memory_sync','projects':'projects','code':'code','translate':'translate','media':'media'}
MOBILE_APPS = dict(APPS, routines='code', backups='backup', devices='device_control',
                   inbox='inbox', calendar='inbox', household='household')

@router.get('/catalog')
def catalog(client: int = Query(1, ge=1, le=3), user=Depends(current_user)):
    supported = MOBILE_APPS if client >= 3 else APPS
    scopes = set(user.get('capabilities', supported.values()))
    return dict(version=3 if client >= 3 else 2, supported_apps=list(supported), apps=[name for name, area in supported.items() if area in scopes and (name != 'media' or client >= 2) and (name != 'translate' or 'tasks' in scopes)])
