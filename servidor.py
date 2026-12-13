"""API local Ruta Académica: almacenamiento exclusivo en JSON, sin SQL."""
from calendario import obtener_calendario
import json
import sys
import traceback
from pathlib import Path
from urllib.parse import parse_qs
from wsgiref.simple_server import make_server
from academico import evaluar, alternar_cursada
from grafo_requisitos import crear_grafo, ruta_requisitos
from cola_enlazada import recorrido_bfs
from simulador_rendimiento import ejecutar
from chatbot_academico import consultar_chatbot, aplicar_accion_academica, generar_pdf_academico
from autenticacion import (preparar_archivos, registrar, autenticar, crear_sesion,
                           usuario_actual, cerrar_sesion, cookie_sesion, cookie_borrada,
                           leer_estado, guardar_estado, leer_perfil, guardar_perfil, eliminar_cuenta,
                           tiene_rol_gestion, es_administrador, listar_usuarios_roles, actualizar_rol_usuario, obtener_resumen_academico_admin)
from catalogo_global import (listar_planes_globales, guardar_plan_global,
                             listar_notificaciones_gestion, actualizar_estado_notificacion,
                             revisar_plan_global, obtener_tematica_global, guardar_tematica_global)

BASE = Path(__file__).resolve().parent
MAX_BYTES = 18 * 1024 * 1024
ALLOWED_ORIGINS = {'http://127.0.0.1:5500', 'http://localhost:5500',
                   'http://127.0.0.1:5051', 'http://127.0.0.1:5501',
                   'http://localhost:5501',
                   'http://127.0.0.1:5050', 'http://localhost:5050'}


def es_origen_permitido(origin, environ):
    if not origin:
        return True
    origin = origin.strip()
    if origin in ALLOWED_ORIGINS:
        return True
    host = (environ.get('HTTP_X_FORWARDED_HOST') or environ.get('HTTP_HOST') or '').strip()
    if host and origin in {f'https://{host}', f'http://{host}'}:
        return True
    if origin.startswith('https://') and origin.endswith('.vercel.app'):
        return True
    return False


def responder(start_response, status, payload, origin=None, cookie=None):
    contenido = json.dumps(payload, ensure_ascii=False).encode('utf-8')
    headers = [('Content-Type', 'application/json; charset=utf-8'),
               ('Content-Length', str(len(contenido))), ('Cache-Control', 'no-store'),
               ('X-Content-Type-Options', 'nosniff')]
    if origin:
        headers += [('Access-Control-Allow-Origin', origin), ('Vary', 'Origin'),
                    ('Access-Control-Allow-Credentials', 'true'),
                    ('Access-Control-Allow-Methods', 'GET, POST, OPTIONS'),
                    ('Access-Control-Allow-Headers', 'Content-Type')]
    if cookie:
        headers.append(('Set-Cookie', cookie))
    start_response(status, headers)
    return [contenido]


def recibir_json(environ):
    try:
        size = int(environ.get('CONTENT_LENGTH') or '0')
    except ValueError:
        raise ValueError('Tamaño de solicitud inválido') from None
    if not 0 < size <= MAX_BYTES:
        raise ValueError('Se requiere un JSON válido de tamaño permitido.')
    data = json.loads(environ['wsgi.input'].read(size))
    if not isinstance(data, dict):
        raise ValueError('Se requiere un objeto JSON.')
    return data


def aplicacion(environ, start_response):
    ruta = environ.get('PATH_INFO', '')
    metodo = environ.get('REQUEST_METHOD', 'GET')
    origin = environ.get('HTTP_ORIGIN')
    origin_ok = origin if (origin and es_origen_permitido(origin, environ)) else None

    if metodo == 'OPTIONS':
        if not origin_ok:
            return responder(start_response, '403 Forbidden', {'error': 'Origen no permitido'})
        return responder(start_response, '200 OK', {}, origin_ok)
    if origin and not origin_ok:
        return responder(start_response, '403 Forbidden', {'error': 'Origen no permitido'})

    if metodo == 'GET' and ruta == '/api/salud':
        return responder(start_response, '200 OK', {'ok': True, 'almacenamiento': 'JSON', 'sin_sql': True}, origin_ok)
    if metodo == 'GET' and ruta == '/api/configuracion-global':
        return responder(start_response, '200 OK', {'ok': True, 'tematica': obtener_tematica_global()}, origin_ok)
    try:
        if metodo == 'POST' and ruta in ('/api/auth/registro', '/api/auth/login'):
            try:
                datos = recibir_json(environ)
                if ruta.endswith('registro'):
                    usuario = registrar(datos.get('nombre'), datos.get('correo'), datos.get('clave'))
                else:
                    usuario = autenticar(datos.get('correo'), datos.get('clave'))
                token = crear_sesion(usuario['id'])
                return responder(start_response, '200 OK', {'ok': True, 'usuario': usuario}, origin_ok, cookie_sesion(token, environ))
            except ValueError as exc:
                return responder(start_response, '400 Bad Request', {'error': str(exc)}, origin_ok)
        usuario = usuario_actual(environ)
        if not usuario:
            return responder(start_response, '401 Unauthorized', {'error': 'Iniciá sesión para continuar.'}, origin_ok)
        uid = usuario['id']
        if metodo == 'GET' and ruta == '/api/auth/me':
            return responder(start_response, '200 OK', {'usuario': usuario}, origin_ok)
        if metodo == 'POST' and ruta == '/api/auth/logout':
            cerrar_sesion(environ)
            return responder(start_response, '200 OK', {'ok': True}, origin_ok, cookie_borrada())
        if metodo == 'POST' and ruta == '/api/auth/eliminar-cuenta':
            datos_del = recibir_json(environ)
            eliminar_cuenta(uid, datos_del.get('clave', ''))
            return responder(start_response, '200 OK', {'ok': True}, origin_ok, cookie_borrada())
        if metodo == 'GET' and ruta == '/api/bootstrap':
            return responder(start_response, '200 OK', {
                'usuario': usuario,
                'state': leer_estado(uid),
                'perfil': leer_perfil(uid),
                'globalPlans': listar_planes_globales(),
                'notificaciones': listar_notificaciones_gestion(usuario),
                'globalTheme': obtener_tematica_global(),
            }, origin_ok)
        if metodo == 'GET' and ruta == '/api/estado':
            return responder(start_response, '200 OK', {'state': leer_estado(uid)}, origin_ok)
        if metodo == 'GET' and ruta == '/api/exportar-pdf':
            pdf_bytes = generar_pdf_academico(usuario, leer_perfil(uid), leer_estado(uid))
            headers = [
                ('Content-Type', 'application/pdf'),
                ('Content-Disposition', 'attachment; filename="ruta-academica-reporte.pdf"'),
                ('Content-Length', str(len(pdf_bytes))),
                ('X-Content-Type-Options', 'nosniff'),
            ]
            if origin_ok:
                headers.append(('Access-Control-Allow-Origin', origin_ok))
                headers.append(('Access-Control-Allow-Credentials', 'true'))
                headers.append(('Vary', 'Origin'))
            start_response('200 OK', headers)
            return [pdf_bytes]
        if metodo == 'GET' and ruta == '/api/calendario':
            qs = parse_qs(environ.get('QUERY_STRING', ''))
            fecha_param = (qs.get('fecha') or [None])[0]
            estado_cal = leer_estado(uid) or {}
            return responder(start_response, '200 OK', {'ok': True, 'calendario': obtener_calendario(estado_cal, fecha_param)}, origin_ok)
        if metodo == 'GET' and ruta == '/api/perfil':
            return responder(start_response, '200 OK', {'perfil': leer_perfil(uid)}, origin_ok)
        if metodo == 'GET' and ruta == '/api/planes-globales':
            return responder(start_response, '200 OK', {'ok': True, 'plans': listar_planes_globales()}, origin_ok)
        if metodo == 'GET' and ruta == '/api/notificaciones':
            if not tiene_rol_gestion(usuario):
                return responder(start_response, '403 Forbidden', {'error': 'Solo coordinadores y administradores pueden consultar alertas.'}, origin_ok)
            return responder(start_response, '200 OK', {'ok': True, 'notificaciones': listar_notificaciones_gestion(usuario)}, origin_ok)
        if metodo == 'GET' and ruta == '/api/admin/usuarios':
            if not es_administrador(usuario):
                return responder(start_response, '403 Forbidden', {'error': 'Solo administradores pueden gestionar roles.'}, origin_ok)
            return responder(start_response, '200 OK', {'ok': True, 'usuarios': listar_usuarios_roles()}, origin_ok)
        if metodo == 'GET' and ruta == '/api/admin/resumen-academico':
            if not es_administrador(usuario):
                return responder(start_response, '403 Forbidden', {'error': 'Solo administradores pueden consultar el resumen académico.'}, origin_ok)
            return responder(start_response, '200 OK', obtener_resumen_academico_admin(), origin_ok)
        if metodo != 'POST' or ruta not in ('/api/perfil', '/api/simulacion', '/api/sincronizar', '/api/evaluar', '/api/alternar-materia', '/api/grafo', '/api/chat', '/api/estandarizar-plan', '/api/calendario', '/api/planes-globales', '/api/planes-globales/revisar', '/api/notificaciones/estado', '/api/admin/usuarios/rol', '/api/admin/tematica'):
            return responder(start_response, '404 Not Found', {'error': 'Ruta no encontrada'}, origin_ok)
        datos = recibir_json(environ)
        if ruta == '/api/chat':
            estado_actual = leer_estado(uid) or (datos.get('state') if isinstance(datos.get('state'), dict) else {})
            perfil_actual = leer_perfil(uid)
            respuesta_raw = consultar_chatbot(
                mensaje_usuario=datos.get('mensaje'),
                historial=datos.get('historial'),
                usuario=usuario,
                perfil=perfil_actual,
                state=estado_actual,
                api_key=datos.get('apiKey', ''),
                audio_base64=datos.get('audio', ''),
                audio_mime=datos.get('audioMime', '')
            )
            from chatbot_academico import extraer_transcripcion
            respuesta_sin_tr, transcripcion = extraer_transcripcion(respuesta_raw)
            mensaje_efectivo = transcripcion or datos.get('mensaje', '')
            respuesta_limpia, accion, estado_actualizado = aplicar_accion_academica(estado_actual, respuesta_sin_tr, mensaje_efectivo)
            if accion is not None:
                guardar_estado(uid, estado_actualizado)
            result = {'ok': True, 'respuesta': respuesta_limpia, 'transcripcion': transcripcion, 'accion': accion, 'state': estado_actualizado if accion is not None else None}
        elif ruta == '/api/estandarizar-plan':
            from chatbot_academico import estandarizar_plan_con_ia
            result = estandarizar_plan_con_ia(
                texto_pdf=datos.get('texto', ''),
                nombre_archivo=datos.get('nombreArchivo', ''),
                api_key=datos.get('apiKey', '')
            )
        elif ruta == '/api/perfil':
            result = {'perfil': guardar_perfil(uid, datos.get('perfil'))}
        elif ruta == '/api/planes-globales':
            result = guardar_plan_global(datos.get('plan') if isinstance(datos.get('plan'), dict) else datos, usuario)
        elif ruta == '/api/planes-globales/revisar':
            if not tiene_rol_gestion(usuario):
                return responder(start_response, '403 Forbidden', {'error': 'Solo coordinadores y administradores pueden revisar planes globales.'}, origin_ok)
            result = revisar_plan_global(datos.get('planId'), datos.get('accion'), datos.get('notifId'), usuario)
        elif ruta == '/api/notificaciones/estado':
            if not tiene_rol_gestion(usuario):
                return responder(start_response, '403 Forbidden', {'error': 'Solo coordinadores y administradores pueden gestionar notificaciones.'}, origin_ok)
            result = actualizar_estado_notificacion(datos.get('id'), datos.get('accion', 'leida'), usuario)
        elif ruta == '/api/admin/usuarios/rol':
            if not es_administrador(usuario):
                return responder(start_response, '403 Forbidden', {'error': 'Solo administradores pueden cambiar roles.'}, origin_ok)
            try:
                result = actualizar_rol_usuario(datos.get('usuarioId'), datos.get('rol'), usuario)
            except ValueError as exc:
                return responder(start_response, '400 Bad Request', {'error': str(exc)}, origin_ok)
        elif ruta == '/api/admin/tematica':
            if not es_administrador(usuario):
                return responder(start_response, '403 Forbidden', {'error': 'Solo administradores pueden cambiar la temática global.'}, origin_ok)
            try:
                result = guardar_tematica_global(datos.get('tematica'), usuario)
            except ValueError as exc:
                return responder(start_response, '400 Bad Request', {'error': str(exc)}, origin_ok)
        elif ruta == '/api/simulacion':
            result = ejecutar(datos.get('cantidad'), datos.get('repeticiones', 10), datos.get('conectar_todos', True))
        elif ruta == '/api/alternar-materia':
            state, key = datos.get('state'), datos.get('key')
            ci = int(datos.get('career', 0))
            if not isinstance(state, dict) or not isinstance(key, str) or ci not in (0, 1):
                raise ValueError('Estado, materia o carrera inválidos.')
            updated = alternar_cursada(state, key, ci, datos.get('value'))
            guardar_estado(uid, updated)
            result = {'state': updated, 'evaluation': evaluar(updated)}
        elif ruta == '/api/calendario':
            estado_cal = datos.get('state') if isinstance(datos.get('state'), dict) else (leer_estado(uid) or {})
            result = {'ok': True, 'calendario': obtener_calendario(estado_cal, datos.get('fecha'))}
        elif ruta == '/api/grafo':
            state, ci = datos.get('state') or datos, int(datos.get('career', 0))
            if ci not in (0, 1):
                raise ValueError('Carrera inválida.')
            careers = state.get('careers') or []
            courses = ((careers[ci] or {}).get('courses') or []) if ci < len(careers) else []
            grafo = crear_grafo(courses)
            key = str(datos.get('key') or '')
            result = {'vertices': list(grafo['materias']), 'adyacencia': grafo['adyacencia'], 'requisitos': grafo['requisitos']}
            if key:
                result['cadena_requisitos'] = ruta_requisitos(grafo, key)
                result['dependientes_bfs'] = recorrido_bfs(grafo, key)
        else:
            result = evaluar(datos)
            if ruta == '/api/sincronizar':
                guardar_estado(uid, datos)
        return responder(start_response, '200 OK', result, origin_ok)
    except (ValueError, TypeError, KeyError, json.JSONDecodeError) as exc:
        return responder(start_response, '400 Bad Request', {'error': str(exc)}, origin_ok)
    except RuntimeError as exc:
        return responder(start_response, '502 Bad Gateway', {'error': str(exc)}, origin_ok)
    except Exception as exc:
        traceback.print_exc(file=sys.stderr)
        return responder(start_response, '500 Internal Server Error', {'error': f'Error interno del servidor: {exc}'}, origin_ok)


def iniciar():
    preparar_archivos()
    with make_server('127.0.0.1', 5050, aplicacion) as server:
        print('Ruta Académica con JSON: http://127.0.0.1:5050/api/salud', flush=True)
        print('Abrí login.html con Go Live (puerto 5500).', flush=True)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            print('Servidor detenido.')


if __name__ == '__main__':
    iniciar()