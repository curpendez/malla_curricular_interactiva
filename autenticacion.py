"""Autenticación y persistencia académica con soporte para Supabase Postgres y respaldo local."""
from datetime import datetime, timezone
import hashlib
import hmac
import json
import os
import re
import secrets
import tempfile
import time
from http.cookies import SimpleCookie
from pathlib import Path
from threading import RLock

from supabase_client import sb_delete, sb_insert, sb_patch, sb_select, supabase_activo

BASE = Path(__file__).resolve().parent
STORAGE = (
    Path('/tmp') / '.ruta_academica_datos'
    if (os.environ.get('VERCEL') or os.environ.get('AWS_LAMBDA_FUNCTION_NAME'))
    else Path.home() / '.ruta_academica_datos'
)
DATOS = STORAGE / 'datos'
USUARIOS = STORAGE / 'datos_usuarios'
INDICE = DATOS / 'indice_usuarios.json'
SESSION_SECONDS = 7 * 24 * 3600
ITERATIONS = 310_000
LOCK = RLock()
MAX_EVENTOS_LOGIN = 100
PILA_LOGIN = {'cima': None, 'tamano': 0}
DOMINIO_INSTITUCIONAL = '@uamv.edu.ni'


def _iso_utc(ts=None):
    return datetime.fromtimestamp(ts if ts is not None else time.time(), tz=timezone.utc).isoformat()


def _parse_iso(value):
    try:
        return datetime.fromisoformat(str(value).replace('Z', '+00:00')).timestamp()
    except Exception:
        return 0.0


def preparar_archivos():
    for folder in (DATOS, USUARIOS):
        folder.mkdir(parents=True, exist_ok=True)
        try:
            folder.chmod(0o700)
        except OSError:
            pass
    if not INDICE.exists():
        guardar_json(INDICE, {'correos': {}, 'version': 1})


def leer_json(path, default=None):
    try:
        with Path(path).open('r', encoding='utf-8') as file:
            return json.load(file)
    except FileNotFoundError:
        return default


def guardar_json(path, value):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temp_name = tempfile.mkstemp(prefix='.tmp-', suffix='.json', dir=str(path.parent))
    try:
        with os.fdopen(fd, 'w', encoding='utf-8') as file:
            json.dump(value, file, ensure_ascii=False, indent=2)
            file.flush()
            os.fsync(file.fileno())
        try:
            os.chmod(temp_name, 0o600)
        except OSError:
            pass
        os.replace(temp_name, path)
    finally:
        if os.path.exists(temp_name):
            os.unlink(temp_name)


def ruta_usuario(usuario_id):
    if not isinstance(usuario_id, str) or not re.fullmatch(r'[a-f0-9]{32}', usuario_id):
        raise ValueError('Identificador de usuario inválido')
    return USUARIOS / (usuario_id + '.json')


def usuario_archivo(usuario_id):
    return leer_json(ruta_usuario(usuario_id))


def apilar_login(pila, evento):
    pila['cima'] = {'valor': evento, 'siguiente': pila['cima']}
    pila['tamano'] += 1
    return pila['tamano']


def desapilar_login(pila):
    if pila['cima'] is None:
        raise IndexError('Pila vacía')
    nodo = pila['cima']
    pila['cima'] = nodo['siguiente']
    pila['tamano'] -= 1
    return nodo['valor']


def cima_login(pila):
    return pila['cima']['valor'] if pila['cima'] else None


def listar_login(pila, limite=10, usuario_id=None):
    actual = pila['cima']
    salida = []
    while actual and len(salida) < limite:
        if usuario_id is None or actual['valor']['usuario_id'] == usuario_id:
            salida.append(dict(actual['valor']))
        actual = actual['siguiente']
    return salida



ROLES_VALIDOS = {'estudiante', 'coordinador', 'administrador'}
ROLES_GESTION = {'coordinador', 'administrador'}
ROLES_ADMIN = {'administrador'}


def normalizar_rol(rol):
    r = str(rol or 'estudiante').strip().lower()
    return r if r in ROLES_VALIDOS else 'estudiante'


def tiene_rol_gestion(usuario):
    return isinstance(usuario, dict) and normalizar_rol(usuario.get('rol')) in ROLES_GESTION


def es_administrador(usuario):
    return isinstance(usuario, dict) and normalizar_rol(usuario.get('rol')) in ROLES_ADMIN


def registrar_evento_login(usuario_id, accion, exitoso):
    evento = {'usuario_id': usuario_id, 'accion': accion, 'exitoso': bool(exitoso), 'fecha': int(time.time())}
    with LOCK:
        apilar_login(PILA_LOGIN, evento)
        if PILA_LOGIN['tamano'] > MAX_EVENTOS_LOGIN:
            actual = PILA_LOGIN['cima']
            for _ in range(MAX_EVENTOS_LOGIN - 1):
                actual = actual['siguiente']
            actual['siguiente'] = None
            PILA_LOGIN['tamano'] = MAX_EVENTOS_LOGIN
    return evento


def historial_login_usuario(usuario_id, limite=10):
    with LOCK:
        return listar_login(PILA_LOGIN, max(1, min(int(limite), 30)), usuario_id)


def normalizar_correo(correo):
    limpio = str(correo or '').strip().lower()
    if limpio and '@' not in limpio:
        limpio = f'{limpio}{DOMINIO_INSTITUCIONAL}'
    return limpio


def validar_registro(nombre, correo, clave):
    nombre = str(nombre or '').strip()
    correo = str(correo or '').strip().lower()
    if not 2 <= len(nombre) <= 80:
        raise ValueError('El nombre debe tener entre 2 y 80 caracteres.')
    if len(correo) > 254 or not re.fullmatch(r'[^\s@]+@uamv\.edu\.ni', correo):
        raise ValueError('Para crear tu cuenta debes escribir tu correo completo terminado en @uamv.edu.ni.')
    if not isinstance(clave, str) or not 6 <= len(clave) <= 128:
        raise ValueError('La contraseña debe tener entre 6 y 128 caracteres.')
    return nombre, correo


def derivar_clave(clave, sal):
    return hashlib.pbkdf2_hmac('sha256', clave.encode('utf-8'), sal, ITERATIONS)


ADMINS_BASE = {'cupena@uamv.edu.ni'}


def _es_admin_env(correo):
    correos = set(ADMINS_BASE)
    raw = os.environ.get('ADMIN_EMAILS', '')
    if raw:
        correos.update(c.strip().lower() for c in raw.split(',') if c.strip())
    return str(correo or '').strip().lower() in correos


def _rol_desde_fila(usuario):
    if not isinstance(usuario, dict):
        return 'estudiante'
    if usuario.get('rol') is not None:
        return normalizar_rol(usuario.get('rol'))
    datos = usuario.get('datos')
    if isinstance(datos, dict) and datos.get('rol') is not None:
        return normalizar_rol(datos.get('rol'))
    return 'estudiante'


def publico(usuario):
    correo = usuario.get('correo', '')
    rol = 'administrador' if _es_admin_env(correo) else _rol_desde_fila(usuario)
    return {'id': usuario['id'], 'nombre': usuario['nombre'], 'correo': correo, 'rol': rol}


def _extraer_resumen_academico(usuario_id, state):
    careers = state.get('careers') or []
    records = state.get('careerRecords') or []
    legacy_taken = state.get('taken') if isinstance(state.get('taken'), dict) else {}
    current_map = state.get('currentCoursesByPlan') if isinstance(state.get('currentCoursesByPlan'), dict) else {}
    ahora = _iso_utc()

    carreras_rows = []
    clases_rows = []

    for slot, career in enumerate(careers):
        if not isinstance(career, dict):
            continue
        courses = career.get('courses') or []
        rec = records[slot] if slot < len(records) and isinstance(records[slot], dict) else {}
        taken_dict = rec.get('taken') if isinstance(rec.get('taken'), dict) else legacy_taken
        taken_keys = {k for k, v in taken_dict.items() if v}

        current_keys = set()
        suffix = f'::{slot}'
        for map_key, keys_list in current_map.items():
            if str(map_key).endswith(suffix) and isinstance(keys_list, list):
                current_keys.update(str(k) for k in keys_list)

        aprobadas = 0
        seen_codes = set()
        for course in courses:
            if not isinstance(course, dict):
                continue
            c_key = str(course.get('key') or course.get('code') or '').strip()
            if not c_key or c_key in seen_codes:
                continue
            seen_codes.add(c_key)

            prereqs = [str(p) for p in (course.get('prereqs') or []) if p and str(p) != c_key]
            if c_key in taken_keys:
                estado = 'aprobada'
                aprobadas += 1
            elif c_key in current_keys:
                estado = 'cursando'
            elif all(p in taken_keys for p in prereqs):
                estado = 'disponible'
            else:
                estado = 'bloqueada'

            try:
                semestre = max(1, int(course.get('semester') or 1))
            except (TypeError, ValueError):
                semestre = 1

            clases_rows.append({
                'usuario_id': usuario_id,
                'carrera_slot': slot,
                'codigo_clase': c_key,
                'nombre_clase': str(course.get('name') or c_key)[:160],
                'semestre': semestre,
                'estado': estado,
                'actualizado_en': ahora,
            })

        carreras_rows.append({
            'usuario_id': usuario_id,
            'slot': slot,
            'nombre': str(career.get('name') or f'Carrera {slot + 1}')[:160],
            'plan_id': str(career.get('id') or career.get('planId') or career.get('name') or '')[:120],
            'total_materias': len(seen_codes),
            'aprobadas': aprobadas,
            'actualizado_en': ahora,
        })

    return carreras_rows, clases_rows


def registrar(nombre, correo, clave):
    nombre, correo = validar_registro(nombre, correo, clave)
    usuario_id = secrets.token_hex(16)
    sal = secrets.token_bytes(16)
    seguridad = {'sal': sal.hex(), 'clave_hash': derivar_clave(clave, sal).hex(), 'iteraciones': ITERATIONS}
    perfil = {
        'name': nombre, 'subtitle': 'Estudiante universitario', 'career': '',
        'semester': '', 'status': '', 'bio': '', 'avatarStyle': 'rounded'
    }

    if supabase_activo():
        existentes = sb_select('usuarios', select='id', correo=f'eq.{correo}', limit='1')
        if existentes:
            raise ValueError('Ya existe una cuenta con ese correo.')
        ahora = _iso_utc()
        nuevo_usuario = {
            'id': usuario_id,
            'nombre': nombre,
            'correo': correo,
            'rol': 'administrador' if _es_admin_env(correo) else 'estudiante',
            'datos': {'seguridad': seguridad},
            'perfil': perfil,
            'creado_en': ahora,
            'actualizado_en': ahora,
        }
        try:
            sb_insert('usuarios', nuevo_usuario)
        except Exception:
            nuevo_usuario.pop('rol', None)
            sb_insert('usuarios', nuevo_usuario)
        return {'id': usuario_id, 'nombre': nombre, 'correo': correo, 'rol': 'estudiante'}

    with LOCK:
        preparar_archivos()
        indice = leer_json(INDICE, {'correos': {}})
        if correo in indice['correos']:
            raise ValueError('Ya existe una cuenta con ese correo.')
        usuario = {
            'id': usuario_id, 'nombre': nombre, 'correo': correo,
            'seguridad': seguridad, 'creado': int(time.time()), 'sesiones': [],
            'perfil': perfil, 'estado_academico': None
        }
        guardar_json(ruta_usuario(usuario_id), usuario)
        indice['correos'][correo] = usuario_id
        guardar_json(INDICE, indice)
    return publico(usuario)


def autenticar(correo, clave):
    correo = normalizar_correo(correo)
    if not re.fullmatch(r'[^\s@]+@uamv\.edu\.ni', correo):
        raise ValueError('Utilizá tu usuario o correo institucional @uamv.edu.ni.')

    if supabase_activo():
        try:
            filas = sb_select('usuarios', select='id,nombre,correo,rol,datos', correo=f'eq.{correo}', limit='1')
        except Exception:
            filas = sb_select('usuarios', select='id,nombre,correo,datos', correo=f'eq.{correo}', limit='1')
        usuario = filas[0] if filas else None
        sec = (usuario.get('datos') or {}).get('seguridad', {}) if usuario else {}
        valido = False
        if usuario and isinstance(clave, str):
            try:
                sal = bytes.fromhex(sec['sal'])
                iters = int(sec.get('iteraciones') or ITERATIONS)
                actual = derivar_clave(clave, sal) if iters == ITERATIONS else hashlib.pbkdf2_hmac('sha256', clave.encode('utf-8'), sal, iters)
                valido = hmac.compare_digest(actual, bytes.fromhex(sec['clave_hash']))
            except (KeyError, ValueError, TypeError):
                pass
        if not valido:
            registrar_evento_login(None, 'intento_fallido', False)
            raise ValueError('Correo o contraseña incorrectos.')
        registrar_evento_login(usuario['id'], 'inicio_sesion', True)
        return publico(usuario)

    with LOCK:
        preparar_archivos()
        indice = leer_json(INDICE, {'correos': {}})
        usuario_id = indice['correos'].get(correo)
        usuario = usuario_archivo(usuario_id) if usuario_id else None
        sec = usuario.get('seguridad', {}) if usuario else {}
        valido = False
        if usuario and isinstance(clave, str):
            try:
                sal = bytes.fromhex(sec['sal'])
                actual = derivar_clave(clave, sal) if sec.get('iteraciones') == ITERATIONS else hashlib.pbkdf2_hmac('sha256', clave.encode(), sal, sec['iteraciones'])
                valido = hmac.compare_digest(actual, bytes.fromhex(sec['clave_hash']))
            except (KeyError, ValueError, TypeError):
                pass
        if not valido:
            registrar_evento_login(None, 'intento_fallido', False)
            raise ValueError('Correo o contraseña incorrectos.')
        registrar_evento_login(usuario['id'], 'inicio_sesion', True)
        return publico(usuario)


def crear_sesion(usuario_id):
    token = secrets.token_urlsafe(32)
    token_hash = hashlib.sha256(token.encode()).hexdigest()

    if supabase_activo():
        ahora = time.time()
        sb_insert('sesiones', {
            'token': token_hash,
            'usuario_id': usuario_id,
            'creado_en': _iso_utc(ahora),
            'expira_en': _iso_utc(ahora + SESSION_SECONDS),
        })
        return token

    with LOCK:
        preparar_archivos()
        usuario = usuario_archivo(usuario_id)
        if not usuario:
            raise ValueError('Usuario no encontrado')
        ahora = int(time.time())
        sesiones = [x for x in usuario.get('sesiones', []) if x.get('vence', 0) > ahora]
        sesiones.append({'token_hash': token_hash, 'vence': ahora + SESSION_SECONDS})
        usuario['sesiones'] = sesiones[-20:]
        guardar_json(ruta_usuario(usuario_id), usuario)
    return token


def leer_cookie(environ):
    cookie = SimpleCookie()
    try:
        cookie.load(environ.get('HTTP_COOKIE', ''))
        return cookie['ra_sesion'].value if 'ra_sesion' in cookie else None
    except Exception:
        return None


def usuario_actual(environ):
    token = leer_cookie(environ)
    if not token:
        return None
    token_hash = hashlib.sha256(token.encode()).hexdigest()

    if supabase_activo():
        sesiones = sb_select('sesiones', select='usuario_id,expira_en', token=f'eq.{token_hash}', limit='1')
        if not sesiones:
            return None
        sesion = sesiones[0]
        if _parse_iso(sesion.get('expira_en')) <= time.time():
            try:
                sb_delete('sesiones', token=f'eq.{token_hash}')
            except Exception:
                pass
            return None
        try:
            usuarios = sb_select('usuarios', select='id,nombre,correo,rol', id=f"eq.{sesion['usuario_id']}", limit='1')
        except Exception:
            usuarios = sb_select('usuarios', select='id,nombre,correo,datos', id=f"eq.{sesion['usuario_id']}", limit='1')
        return publico(usuarios[0]) if usuarios else None

    with LOCK:
        if not USUARIOS.exists():
            return None
        for path in USUARIOS.glob('*.json'):
            usuario = leer_json(path)
            if usuario and any(hmac.compare_digest(x.get('token_hash', ''), token_hash) and x.get('vence', 0) > time.time() for x in usuario.get('sesiones', [])):
                return publico(usuario)
    return None


def cerrar_sesion(environ):
    usuario = usuario_actual(environ)
    token = leer_cookie(environ)
    if not token:
        return
    token_hash = hashlib.sha256(token.encode()).hexdigest()

    if supabase_activo():
        try:
            sb_delete('sesiones', token=f'eq.{token_hash}')
        except Exception:
            pass
        if usuario:
            registrar_evento_login(usuario['id'], 'cierre_sesion', True)
        return

    if usuario:
        with LOCK:
            data = usuario_archivo(usuario['id'])
            data['sesiones'] = [x for x in data.get('sesiones', []) if not hmac.compare_digest(x.get('token_hash', ''), token_hash)]
            guardar_json(ruta_usuario(usuario['id']), data)
        registrar_evento_login(usuario['id'], 'cierre_sesion', True)


def leer_estado(usuario_id):
    if supabase_activo():
        filas = sb_select('estados_academicos', select='estado', usuario_id=f'eq.{usuario_id}', limit='1')
        return filas[0].get('estado') if filas else None

    with LOCK:
        data = usuario_archivo(usuario_id)
        return data.get('estado_academico') if data else None


def guardar_estado(usuario_id, state):
    if not isinstance(state, dict):
        raise ValueError('Estado académico inválido')

    if supabase_activo():
        ahora = _iso_utc()
        sb_insert(
            'estados_academicos',
            {'usuario_id': usuario_id, 'estado': state, 'actualizado_en': ahora},
            upsert=True,
            on_conflict='usuario_id',
        )
        carreras_rows, clases_rows = _extraer_resumen_academico(usuario_id, state)
        sb_delete('carreras_usuario', usuario_id=f'eq.{usuario_id}')
        if carreras_rows:
            sb_insert('carreras_usuario', carreras_rows)
        sb_delete('clases_usuario', usuario_id=f'eq.{usuario_id}')
        if clases_rows:
            sb_insert('clases_usuario', clases_rows)
        return

    with LOCK:
        preparar_archivos()
        data = usuario_archivo(usuario_id)
        if not data:
            raise ValueError('Usuario no encontrado')
        if data.get('estado_academico') == state:
            return
        data['estado_academico'] = state
        data['actualizado'] = int(time.time())
        guardar_json(ruta_usuario(usuario_id), data)


def leer_perfil(usuario_id):
    if supabase_activo():
        filas = sb_select('usuarios', select='perfil', id=f'eq.{usuario_id}', limit='1')
        return (filas[0].get('perfil') or {}) if filas else {}

    with LOCK:
        data = usuario_archivo(usuario_id)
        return data.get('perfil') or {} if data else {}


def guardar_perfil(usuario_id, changes):
    if not isinstance(changes, dict):
        raise ValueError('Perfil inválido')
    allowed = {'name': 80, 'subtitle': 100, 'career': 100, 'semester': 12,
               'status': 28, 'bio': 160, 'avatarStyle': 12}

    if supabase_activo():
        profile = leer_perfil(usuario_id)
        for key, limit in allowed.items():
            if key in changes:
                profile[key] = str(changes[key] or '')[:limit]
        if 'foto_base64' in changes:
            foto = changes['foto_base64']
            if foto is not None and (not isinstance(foto, str) or len(foto) > 1_048_576 or not re.fullmatch(r'data:image/(?:png|jpeg|webp);base64,[A-Za-z0-9+/=]+', foto)):
                raise ValueError('Imagen de perfil no válida o demasiado grande')
            profile['foto_base64'] = foto
        sb_patch('usuarios', {'perfil': profile, 'actualizado_en': _iso_utc()}, id=f'eq.{usuario_id}')
        return profile

    with LOCK:
        preparar_archivos()
        data = usuario_archivo(usuario_id)
        if not data:
            raise ValueError('Usuario no encontrado')
        profile = data.get('perfil') or {}
        for key, limit in allowed.items():
            if key in changes:
                profile[key] = str(changes[key] or '')[:limit]
        if 'foto_base64' in changes:
            foto = changes['foto_base64']
            if foto is not None and (not isinstance(foto, str) or len(foto) > 1_048_576 or not re.fullmatch(r'data:image/(?:png|jpeg|webp);base64,[A-Za-z0-9+/=]+', foto)):
                raise ValueError('Imagen de perfil no válida o demasiado grande')
            profile['foto_base64'] = foto
        data['perfil'] = profile
        guardar_json(ruta_usuario(usuario_id), data)
        return profile



def eliminar_cuenta(usuario_id, clave):
    if not isinstance(clave, str) or not clave:
        raise ValueError('Ingresa tu contraseña para confirmar la eliminación.')

    if supabase_activo():
        filas = sb_select('usuarios', select='id,datos', id=f'eq.{usuario_id}', limit='1')
        usuario = filas[0] if filas else None
        if not usuario:
            raise ValueError('Usuario no encontrado.')
        sec = (usuario.get('datos') or {}).get('seguridad', {})
        try:
            sal = bytes.fromhex(sec['sal'])
            iters = int(sec.get('iteraciones') or ITERATIONS)
            actual = derivar_clave(clave, sal) if iters == ITERATIONS else hashlib.pbkdf2_hmac('sha256', clave.encode('utf-8'), sal, iters)
            valido = hmac.compare_digest(actual, bytes.fromhex(sec['clave_hash']))
        except (KeyError, ValueError, TypeError):
            valido = False
        if not valido:
            raise ValueError('Contraseña incorrecta.')
        sb_delete('usuarios', id=f'eq.{usuario_id}')
        registrar_evento_login(usuario_id, 'eliminar_cuenta', True)
        return

    with LOCK:
        preparar_archivos()
        usuario = usuario_archivo(usuario_id)
        if not usuario:
            raise ValueError('Usuario no encontrado.')
        sec = usuario.get('seguridad', {})
        try:
            sal = bytes.fromhex(sec['sal'])
            iters = int(sec.get('iteraciones') or ITERATIONS)
            actual = derivar_clave(clave, sal) if iters == ITERATIONS else hashlib.pbkdf2_hmac('sha256', clave.encode('utf-8'), sal, iters)
            valido = hmac.compare_digest(actual, bytes.fromhex(sec['clave_hash']))
        except (KeyError, ValueError, TypeError):
            valido = False
        if not valido:
            raise ValueError('Contraseña incorrecta.')
        correo = usuario.get('correo')
        indice = leer_json(INDICE, {'correos': {}})
        if correo and correo in indice.get('correos', {}):
            del indice['correos'][correo]
            guardar_json(INDICE, indice)
        ruta = ruta_usuario(usuario_id)
        if ruta.exists():
            ruta.unlink()
        registrar_evento_login(usuario_id, 'eliminar_cuenta', True)


def cookie_sesion(token, environ):
    es_https = (
        environ.get('wsgi.url_scheme') == 'https'
        or environ.get('HTTP_X_FORWARDED_PROTO') == 'https'
        or bool(os.environ.get('VERCEL'))
    )
    secure = '; Secure' if es_https else ''
    return f'ra_sesion={token}; HttpOnly; SameSite=Lax; Path=/; Max-Age={SESSION_SECONDS}{secure}'


def cookie_borrada():
    secure = '; Secure' if os.environ.get('VERCEL') else ''
    return f'ra_sesion=; HttpOnly; SameSite=Lax; Path=/; Max-Age=0{secure}'



_ORDEN_ROLES = {'administrador': 0, 'coordinador': 1, 'estudiante': 2}


def listar_usuarios_roles():
    """Devuelve todos los usuarios registrados con su rol vigente."""
    filas = []
    if supabase_activo():
        try:
            datos = sb_select('usuarios', select='id,nombre,correo,rol,creado_en', order='nombre.asc', limit='500')
        except Exception:
            datos = sb_select('usuarios', select='id,nombre,correo,datos,creado_en', order='nombre.asc', limit='500')
        for u in (datos or []):
            if not isinstance(u, dict) or not u.get('id'):
                continue
            correo = str(u.get('correo') or '').strip().lower()
            protegido = _es_admin_env(correo)
            rol = 'administrador' if protegido else _rol_desde_fila(u)
            filas.append({
                'id': str(u['id']),
                'nombre': str(u.get('nombre') or correo),
                'correo': correo,
                'rol': rol,
                'protegido': protegido,
                'creado_en': str(u.get('creado_en') or ''),
            })
    else:
        with LOCK:
            if USUARIOS.exists():
                for path in USUARIOS.glob('*.json'):
                    u = leer_json(path)
                    if not isinstance(u, dict) or not u.get('id'):
                        continue
                    correo = str(u.get('correo') or '').strip().lower()
                    protegido = _es_admin_env(correo)
                    rol = 'administrador' if protegido else _rol_desde_fila(u)
                    filas.append({
                        'id': str(u['id']),
                        'nombre': str(u.get('nombre') or correo),
                        'correo': correo,
                        'rol': rol,
                        'protegido': protegido,
                        'creado_en': str(u.get('creado_en') or ''),
                    })

    filas.sort(key=lambda x: (_ORDEN_ROLES.get(x['rol'], 9), x['nombre'].lower(), x['correo']))
    return filas


def actualizar_rol_usuario(target_id, nuevo_rol, actor):
    """Cambia el rol de un usuario; solo permitido para administradores."""
    if not es_administrador(actor):
        raise ValueError('Solo los administradores pueden cambiar roles.')
    target_id = str(target_id or '').strip()
    rol_norm = str(nuevo_rol or '').strip().lower()
    if not target_id:
        raise ValueError('Usuario inválido.')
    if rol_norm not in ROLES_VALIDOS:
        raise ValueError('Rol inválido. Usa estudiante, coordinador o administrador.')

    todos = listar_usuarios_roles()
    objetivo = next((u for u in todos if u['id'] == target_id), None)
    if not objetivo:
        raise ValueError('No se encontró el usuario indicado.')
    if objetivo.get('protegido') and rol_norm != 'administrador':
        raise ValueError('Este correo es administrador principal de la plataforma y no puede ser degradado.')

    admins_actuales = [u for u in todos if u['rol'] == 'administrador']
    if objetivo['rol'] == 'administrador' and rol_norm != 'administrador' and len(admins_actuales) <= 1:
        raise ValueError('Debe permanecer al menos un administrador activo en la plataforma.')

    ahora = _iso_utc()
    if supabase_activo():
        guardado = False
        for payload in ({'rol': rol_norm, 'actualizado_en': ahora}, {'rol': rol_norm}):
            try:
                sb_patch('usuarios', payload, id=f'eq.{target_id}')
                guardado = True
                break
            except Exception:
                continue
        if not guardado:
            try:
                filas = sb_select('usuarios', select='datos', id=f'eq.{target_id}', limit='1')
                datos_actuales = dict((filas[0].get('datos') or {}) if filas else {})
                datos_actuales['rol'] = rol_norm
                sb_patch('usuarios', {'datos': datos_actuales}, id=f'eq.{target_id}')
            except Exception as exc:
                raise ValueError(f'No se pudo actualizar el rol en Supabase: {exc}') from exc
    else:
        with LOCK:
            actualizado = False
            if USUARIOS.exists():
                for path in USUARIOS.glob('*.json'):
                    u = leer_json(path)
                    if isinstance(u, dict) and str(u.get('id')) == target_id:
                        u['rol'] = rol_norm
                        u['actualizado_en'] = ahora
                        tmp = path.with_suffix('.tmp')
                        tmp.write_text(json.dumps(u, ensure_ascii=False, indent=2), encoding='utf-8')
                        tmp.replace(path)
                        actualizado = True
                        break
            if not actualizado:
                raise ValueError('No se encontró el archivo del usuario en almacenamiento local.')

    lista_actualizada = listar_usuarios_roles()
    usuario_actualizado = next((u for u in lista_actualizada if u['id'] == target_id), {**objetivo, 'rol': rol_norm})
    return {'ok': True, 'usuario': usuario_actualizado, 'usuarios': lista_actualizada}
