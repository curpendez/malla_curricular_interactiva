"""Cliente ligero para Supabase REST API usando solo librería estándar de Python."""
import json
import os
from urllib import error, parse, request


def supabase_config():
    url = (os.environ.get('SUPABASE_URL') or '').strip().rstrip('/')
    if url.endswith('/rest/v1'):
        url = url[:-8]
    key = (
        os.environ.get('SUPABASE_SERVICE_ROLE_KEY')
        or os.environ.get('SUPABASE_KEY')
        or ''
    ).strip()
    return url, key


def supabase_activo():
    url, key = supabase_config()
    return bool(url and key)


def _request(method, tabla, params=None, payload=None, prefer=None):
    url, key = supabase_config()
    if not url or not key:
        raise RuntimeError('Supabase no está configurado.')
    endpoint = f'{url}/rest/v1/{tabla}'
    if params:
        endpoint += '?' + parse.urlencode(params, safe='(),.*:')
    headers = {
        'apikey': key,
        'Accept': 'application/json',
    }
    if not key.startswith('sb_secret_'):
        headers['Authorization'] = f'Bearer {key}'
    data = None
    if payload is not None:
        data = json.dumps(payload, ensure_ascii=False).encode('utf-8')
        headers['Content-Type'] = 'application/json'
    if prefer:
        headers['Prefer'] = prefer

    req = request.Request(endpoint, data=data, headers=headers, method=method)
    try:
        with request.urlopen(req, timeout=15) as resp:
            raw = resp.read().decode('utf-8')
            return json.loads(raw) if raw else None
    except error.HTTPError as exc:
        detail = exc.read().decode('utf-8', errors='replace')
        raise RuntimeError(f'Error Supabase ({exc.code}) en {tabla}: {detail}') from exc


def sb_select(tabla, **params):
    return _request('GET', tabla, params=params) or []


def sb_insert(tabla, payload, upsert=False, on_conflict=None):
    params = {'on_conflict': on_conflict} if on_conflict else None
    prefer = 'resolution=merge-duplicates,return=representation' if upsert else 'return=representation'
    return _request('POST', tabla, params=params, payload=payload, prefer=prefer) or []


def sb_patch(tabla, payload, **params):
    return _request('PATCH', tabla, params=params, payload=payload, prefer='return=representation') or []


def sb_delete(tabla, **params):
    return _request('DELETE', tabla, params=params, prefer='return=minimal')
