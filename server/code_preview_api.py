"""Static preview for paired native clients; browser previews use their own origin."""
from urllib.parse import quote
from uuid import UUID
from fastapi import APIRouter, Depends, HTTPException, Request
from .devices import device_user
from .code_runtime_api import project_proxy

router = APIRouter(prefix='/bridge/code-library')


@router.api_route('/{identity}/preview/{path:path}', methods=['GET', 'HEAD', 'POST', 'PUT', 'PATCH', 'DELETE', 'OPTIONS'])
async def preview(identity: UUID, path: str, request: Request, user=Depends(device_user)):
    if 'lumen_session' in request.cookies:
        raise HTTPException(403, 'Die Vorschau benötigt einen eigenen Browserbereich.')
    return await project_proxy(identity, 'preview/' + quote(path, safe='/'), request, user)
