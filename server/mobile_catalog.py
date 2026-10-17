"""Mobile navigation advertises supported modules without widening device grants."""
from fastapi import APIRouter, Depends
from .auth import current_user

router = APIRouter(prefix='/api/mobile')
APPS = {'drive':'drive','notes':'notes','photos':'photos','vault':'vault_sync',
        'memory':'memory_sync','projects':'projects','code':'code','translate':'translate'}

@router.get('/catalog')
def catalog(user=Depends(current_user)):
    scopes = set(user.get('capabilities', APPS.values()))
    return dict(version=1, apps=[name for name, area in APPS.items() if area in scopes and (name != 'translate' or 'tasks' in scopes)])
