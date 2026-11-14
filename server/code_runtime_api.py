"""The project route still owned by Python: the turn producer."""
from uuid import UUID
from fastapi import APIRouter, Depends, Request
from .auth import current_user
from .devices import device_user
from .code_native_turns import Turn

router = APIRouter(prefix='/api/code-library')


def principal(request: Request):
    return device_user(request) if request.url.path.startswith('/bridge/') else current_user(request)


@router.post('/{identity}/runtime/turns')
def start_turn(identity: UUID, body: Turn, user=Depends(principal)):
    from .code_native_turns import start
    return start(identity, body, user)


bridge = APIRouter()


for route in router.routes:
    bridge.add_api_route(route.path.replace('/api/', '/bridge/', 1), route.endpoint, methods=list(route.methods))
