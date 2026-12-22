"""Private control plane for the optional, isolated OpenVPN gateway."""

from pathlib import PureWindowsPath
import secrets
import time
from urllib.parse import urlsplit

from app.state_files import locked_file, read_json, write_json
from app.vpn_gateway.profile import validate_profile


class VPNError(ConnectionError):
    pass


def directory(settings):
    return settings.state_dir / 'knowledge-vpn'


def origin(value):
    try:
        parsed = urlsplit(value)
        port = parsed.port or (443 if parsed.scheme == 'https' else 80)
        host = parsed.hostname
        if parsed.scheme not in {'http', 'https'} or not host or parsed.username is not None or parsed.password is not None:
            raise ValueError()
        host = host.encode('idna').decode('ascii').lower()
        if any(c.isspace() for c in host):
            raise ValueError()
        host = f'[{host}]' if ':' in host else host
        return f'{parsed.scheme}://{host}:{port}'
    except (ValueError, UnicodeError):
        raise ValueError('Configure a valid HTTP or HTTPS model endpoint.') from None


def _update(settings, mutation):
    root = directory(settings)
    with locked_file(root / 'control.lock'):
        control = read_json(root / 'control.json', {})
        control.setdefault('token', secrets.token_urlsafe(32))
        control.setdefault('desired', False)
        control.setdefault('generation', 0)
        mutation(control)
        write_json(root / 'control.json', control)


def sync_target(settings, config):
    allowed = origin(config.get('base_url', '')) if config.get('provider') == 'openai_compatible' and config.get('vpn_enabled') else None
    _update(settings, lambda control: control.update(origin=allowed))


def status(settings):
    root = directory(settings)
    control = read_json(root / 'control.json', {})
    gateway = read_json(root / 'status.json', {})
    desired = bool(control.get('desired'))
    fresh = (isinstance(gateway.get('updated_at'), (int, float))
             and 0 <= time.time() - gateway['updated_at'] < 10
             and gateway.get('generation') == control.get('generation'))
    state = gateway.get('status') if fresh else ('unavailable' if desired else 'disconnected')
    if state not in {'connected', 'connecting', 'disconnected', 'error', 'unavailable'}:
        state = 'unavailable'
    if not desired:
        state = 'disconnected'
    error = {'error': 'The VPN connection failed. Check the profile and credentials.',
             'unavailable': 'The VPN gateway is unavailable. Start the optional VPN service.'}.get(state)
    return {'configured': bool(control.get('profile')), 'profile_name': control.get('profile_name', ''),
            'desired': desired, 'status': state, 'connected': state == 'connected', 'error': error,
            'credentials_set': bool(control.get('username') and control.get('password'))}


def save_profile(settings, filename, data, username='', password=''):
    profile = validate_profile(data)
    if any(c in username + password for c in '\r\n\x00') or len(username) > 1024 or len(password) > 4096:
        raise ValueError('VPN credentials must be single-line values within the size limit.')
    name = PureWindowsPath(filename or 'profile.ovpn').name[:120]
    def change(control):
        control.update(profile=profile, profile_name=name, desired=False, generation=control['generation'] + 1)
        if username:
            control['username'] = username
        if password:
            control['password'] = password
    _update(settings, change)
    return status(settings)


def connect(settings):
    def change(control):
        if not control.get('profile'):
            raise ValueError('Upload an OpenVPN profile before connecting.')
        if 'auth-user-pass\n' in control['profile'] and not (control.get('username') and control.get('password')):
            raise ValueError('This profile requires a VPN username and password.')
        control.update(desired=True, generation=control['generation'] + 1)
    _update(settings, change)
    return status(settings)


def disconnect(settings):
    _update(settings, lambda control: control.update(desired=False, generation=control['generation'] + 1))
    return status(settings)


def proxy_url(settings, config):
    if config.get('provider') != 'openai_compatible' or not config.get('vpn_enabled'):
        return None
    control = read_json(directory(settings) / 'control.json', {})
    if (not status(settings)['connected'] or not control.get('token')
            or control.get('origin') != origin(config.get('base_url', ''))):
        raise VPNError('The private model VPN is disconnected or unavailable.')
    return f"http://vpn:{control['token']}@vpn:8888"
