"""Python Drive routes kept for the historical binding/Mobile upload migrations; Drive itself is native."""

from fastapi import APIRouter
from .drive_binding_migration import router as migration_router
from .mobile_upload_migration import review as review_mobile_upload,adopt as adopt_mobile_upload

router = APIRouter(prefix="/bridge/drive")
web_router = APIRouter(prefix="/api/drive")
router.include_router(migration_router)
web_router.add_api_route('/uploads/{request_id}/review',review_mobile_upload,methods=['POST'])
web_router.add_api_route('/uploads/{request_id}/adopt',adopt_mobile_upload,methods=['POST'])
