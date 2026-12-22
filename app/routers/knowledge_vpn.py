"""Admin session and CSRF checks protect every VPN mutation."""

from fastapi import APIRouter, Depends, File, Form, HTTPException, UploadFile

from app.admin_access import require_admin
from app.knowledge import vpn
from app.settings import get_base_settings
from app.vpn_gateway.profile import MAX_PROFILE

router = APIRouter(prefix='/api/v1/admin/knowledge/vpn', tags=['knowledge-admin'], dependencies=[Depends(require_admin)])


def operation(function, *args):
    try:
        return function(get_base_settings(), *args)
    except ValueError as exc:
        raise HTTPException(422, detail={'error': {'code': 'invalid_vpn', 'message': str(exc)}}) from exc


@router.get('')
def status():
    return operation(vpn.status)


@router.post('/profile')
def profile(file: UploadFile = File(...), username: str = Form(''), password: str = Form('')):
    return operation(vpn.save_profile, file.filename, file.file.read(MAX_PROFILE + 1), username, password)


@router.post('/connect')
def connect():
    return operation(vpn.connect)


@router.post('/disconnect')
def disconnect():
    return operation(vpn.disconnect)
