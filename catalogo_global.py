"""Catálogo global de planes de estudio: estandarización, validación y alertas a gestión."""
from datetime import datetime, timezone
import json
import os
import re
import secrets
from threading import RLock
import unicodedata
from pathlib import Path

from supabase_client import sb_delete, sb_insert, sb_patch, sb_select, supabase_activo

BASE = Path(__file__).resolve().parent
CATALOG_FILE = BASE / 'assets' / 'uam-catalog.json'
STORAGE = (
    Path('/tmp') / '.ruta_academica_datos'
    if (os.environ.get('VERCEL') or os.environ.get('AWS_LAMBDA_FUNCTION_NAME'))
    else Path.home() / '.ruta_academica_datos'
)
DATOS = STORAGE / 'datos'
GLOBAL_PLANS_FILE = DATOS / 'planes_globales.json'
NOTIFS_FILE = DATOS / 'notificaciones_academicas.json'
LOCK = RLock()

FACULTADES_VALIDAS = ('FCAE', 'FCJHRI', 'FCM', 'FIA', 'FMDCC', 'FUC', 'FO')
PLAN_CODE_RE = re.compile(r'^\d{2}-[A-Z]{3,5}\d{2}[A-Z]?$')
COURSE_CODE_RE = re.compile(r'^[A-Z]{2,8}-?\d{3,4}[A-Z]?$')


def _iso_utc():
    return datetime.now(timezone.utc).isoformat()


def _sin_acentos(texto):
    norm = unicodedata.normalize('NFD', str(texto or ''))
    return ''.join(c for c in norm if unicodedata.category(c) != 'Mn')


def _norm_key(code):
    return re.sub(r'[^A-Z0-9]', '', _sin_acentos(code).upper())


def _leer_local(path, default):
    try:
        if path.exists():
            data = json.loads(path.read_text(encoding='utf-8'))
            if isinstance(data, type(default)):
                return data
    except Exception:
        pass
    return default


def _guardar_local(path, data):
    DATOS.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix('.tmp')
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding='utf-8')
    tmp.replace(path)


def inferir_facultad(plan_code='', name=''):
    raw = _sin_acentos(f'{plan_code} {name}').upper()
    if any(k in raw for k in ('LPOL', 'DIPLOMACIA', 'DERECHO', 'JURID', 'HUMANID', 'RELACIONES')):
        return 'FCJHRI'
    if any(k in raw for k in ('LTEC', 'INGENIER', 'CIVIL', 'ARQUITEC', 'SISTEMAS', 'INDUSTRIAL')):
        return 'FIA'
    if any(k in raw for k in ('LECO', 'LEC0', 'ADMIN', 'CONTAB', 'ECONOM', 'NEGOCIOS', 'FINANZ')):
        return 'FCAE'
    if 'MEDIC' in raw:
        return 'FCM'
    if any(k in raw for k in ('MARKETING', 'DISENO', 'COMUNICACION', 'PUBLICIDAD')):
        return 'FMDCC'
    if 'COLLEGE' in raw:
        return 'FUC'
    if 'ODONTOLOG' in raw:
        return 'FO'
    return 'FCAE'


def _cargar_catalogo_base():
    try:
        if CATALOG_FILE.exists():
            data = json.loads(CATALOG_FILE.read_text(encoding='utf-8'))
            if isinstance(data, list):
                return data
    except Exception:
        pass
    return []


def _fila_a_plan(row):
    courses = row.get('courses') if isinstance(row.get('courses'), list) else []
    discrepancies = row.get('discrepancies') if isinstance(row.get('discrepancies'), list) else []
    return {
        'id': str(row.get('id') or ''),
        'planCode': str(row.get('plan_code') or row.get('planCode') or ''),
        'name': str(row.get('name') or ''),
        'title': str(row.get('title') or ''),
        'year': str(row.get('year') or ''),
        'faculty': str(row.get('faculty') or 'FCAE'),
        'filename': str(row.get('filename') or ''),
        'creditTotal': float(row.get('credit_total') if row.get('credit_total') is not None else (row.get('creditTotal') or 0)),
        'sourceTotal': float(row.get('source_total') if row.get('source_total') is not None else (row.get('sourceTotal') or 0)),
        'semesterCount': int(row.get('semester_count') if row.get('semester_count') is not None else (row.get('semesterCount') or 0)),
        'courses': courses,
        'pdf': str(row.get('pdf') or ''),
        'discrepancies': discrepancies,
        'estadoRevision': str(row.get('estado_revision') or row.get('estadoRevision') or 'verificado'),
        'uploadedBy': str(row.get('subido_por_nombre') or row.get('uploadedBy') or ''),
        'uploadedEmail': str(row.get('subido_por_correo') or row.get('uploadedEmail') or ''),
        'createdAt': str(row.get('creado_en') or row.get('createdAt') or ''),
        'isGlobal': True,
    }


def listar_planes_globales():
    if supabase_activo():
        try:
            rows = sb_select('planes_globales', select='*', order='creado_en.desc')
            return [_fila_a_plan(r) for r in rows if isinstance(r, dict)]
        except Exception:
            pass
    with LOCK:
        items = _leer_local(GLOBAL_PLANS_FILE, [])
        return [_fila_a_plan(r) for r in items if isinstance(r, dict)]


def estandarizar_plan_global(payload, usuario):
    """Estandariza un plan subido al esquema exacto de assets/uam-catalog.json y detecta discrepancias."""
    if not isinstance(payload, dict):
        raise ValueError('Datos del plan inválidos.')

    raw_courses = payload.get('courses')
    if not isinstance(raw_courses, list) or not raw_courses:
        raise ValueError('El plan debe contener al menos una asignatura legible.')

    discrepancies = []

    def add_disc(codigo, severidad, detalle):
        discrepancies.append({'codigo': codigo, 'severidad': severidad, 'detalle': detalle})

    name = re.sub(r'\s+', ' ', str(payload.get('name') or payload.get('title') or '').strip())
    if len(name) < 3:
        raise ValueError('Escribe el nombre completo de la carrera.')
    title = _sin_acentos(payload.get('title') or name).upper().strip()

    raw_plan_code = re.sub(r'\s+', '', _sin_acentos(payload.get('planCode') or '').upper())
    if not raw_plan_code:
        slug = re.sub(r'[^A-Z0-9]', '', title)[:6] or 'PLAN'
        raw_year = str(payload.get('year') or datetime.now(timezone.utc).year).strip()
        yy = raw_year[-2:] if len(raw_year) >= 2 and raw_year[-2:].isdigit() else '26'
        raw_plan_code = f'{yy}-{slug}'
        add_disc('codigo_plan_generado', 'media', f'El PDF no incluía código de plan estándar; se asignó provisionalmente «{raw_plan_code}».')
    elif not PLAN_CODE_RE.match(raw_plan_code):
        add_disc('codigo_plan_no_estandar', 'media', f'El código de plan «{raw_plan_code}» no sigue el formato institucional habitual (ej. 25-LTEC01).')

    year = re.sub(r'[^0-9]', '', str(payload.get('year') or ''))[:4]
    code_yy = re.match(r'^(\d{2})-', raw_plan_code)
    if not year or len(year) != 4:
        year = f'20{code_yy.group(1)}' if code_yy else str(datetime.now(timezone.utc).year)
        add_disc('anio_inferido', 'baja', f'Se completó automáticamente el año del plan como {year}.')
    elif code_yy and year[-2:] != code_yy.group(1):
        add_disc('anio_vs_codigo', 'media', f'El año indicado ({year}) no coincide con el prefijo del código de plan ({raw_plan_code}).')

    faculty_in = str(payload.get('faculty') or '').strip().upper()
    faculty_inf = inferir_facultad(raw_plan_code, name)
    if faculty_in not in FACULTADES_VALIDAS:
        faculty = faculty_inf
        add_disc('facultad_inferida', 'baja', f'Se asignó automáticamente la facultad {faculty}.')
    else:
        faculty = faculty_in
        if ('LTEC' in raw_plan_code and faculty != 'FIA') or ('LECO' in raw_plan_code and faculty != 'FCAE') or ('LPOL' in raw_plan_code and faculty != 'FCJHRI'):
            add_disc('facultad_vs_codigo', 'alta', f'La facultad seleccionada ({faculty}) no concuerda con el prefijo del plan «{raw_plan_code}» (se esperaba {faculty_inf}).')

    if payload.get('strict') is False or payload.get('usedAiStandardizer'):
        add_disc('formato_pdf_no_estandar', 'alta', 'El documento original no cumplía el formato tabular estándar UAM y requirió estandarización automática.')

    filename = re.sub(r'[^A-Za-z0-9._() -]+', '', str(payload.get('filename') or f'{raw_plan_code}.pdf')).strip() or f'{raw_plan_code}.pdf'

    # Normalizar asignaturas al formato exacto de uam-catalog.json
    standardized = []
    seen_keys = set()
    dup_codes = []
    bad_codes = []
    missing_credits = []
    inferred_hours = 0

    for idx, item in enumerate(raw_courses, start=1):
        if not isinstance(item, dict):
            continue
        c_name = re.sub(r'\s+', ' ', _sin_acentos(item.get('name') or '').upper()).strip()
        if not c_name:
            continue

        raw_code = re.sub(r'\s+', '', _sin_acentos(item.get('code') or item.get('key') or '').upper())
        key = _norm_key(raw_code)
        if not key:
            key = f'MAT{idx:03d}'
            raw_code = key
            bad_codes.append(f'{c_name} (sin código -> {key})')
        elif not COURSE_CODE_RE.match(raw_code):
            bad_codes.append(raw_code)

        if key in seen_keys:
            dup_codes.append(raw_code)
            continue
        seen_keys.add(key)

        try:
            sem = int(float(item.get('semester') or 1))
        except (TypeError, ValueError):
            sem = 1
        sem = max(1, min(14, sem))

        raw_cr = item.get('credits')
        try:
            cr_val = float(raw_cr) if raw_cr not in (None, '') else 0.0
            if cr_val < 0 or cr_val > 30:
                cr_val = 0.0
        except (TypeError, ValueError):
            cr_val = 0.0
        cr_num = int(cr_val) if cr_val.is_integer() else round(cr_val, 2)
        if cr_num <= 0 or cr_num > 12:
            missing_credits.append(f'{raw_code} ({cr_num} cr)')

        raw_hrs = item.get('hours')
        try:
            hrs = int(float(raw_hrs)) if raw_hrs not in (None, '') else 0
        except (TypeError, ValueError):
            hrs = 0
        if hrs <= 0 and cr_num > 0:
            hrs = int(round(cr_num * 16))
            inferred_hours += 1

        prereqs_raw = item.get('prereqs') if isinstance(item.get('prereqs'), list) else []
        coreqs_raw = item.get('coreqs') if isinstance(item.get('coreqs'), list) else []
        prereqs = list(dict.fromkeys(_norm_key(p) for p in prereqs_raw if _norm_key(p) and _norm_key(p) != key))
        coreqs = list(dict.fromkeys(_norm_key(p) for p in coreqs_raw if _norm_key(p) and _norm_key(p) != key))

        relation = re.sub(r'\s+', ' ', str(item.get('relation') or '').strip().upper())

        standardized.append({
            'sourceIndex': len(standardized) + 1,
            'semester': sem,
            'code': raw_code,
            'key': key,
            'name': c_name,
            'relation': relation,
            'credits': cr_num,
            'hours': hrs,
            'prereqs': prereqs,
            'coreqs': coreqs,
        })

    if not standardized:
        raise ValueError('No se encontraron asignaturas válidas tras la estandarización.')

    standardized.sort(key=lambda x: (x['semester'], x['sourceIndex']))
    for i, c in enumerate(standardized, start=1):
        c['sourceIndex'] = i

    if len(standardized) < 20 or len(standardized) > 95:
        add_disc('cantidad_materias_inusual', 'alta', f'El plan contiene {len(standardized)} asignaturas (el rango habitual de grado es de 20 a 95).')
    if dup_codes:
        add_disc('codigos_duplicados', 'media', f'Se omitieron {len(dup_codes)} códigos duplicados: {", ".join(dup_codes[:5])}.')
    if bad_codes:
        add_disc('codigos_no_estandar', 'media', f'{len(bad_codes)} asignaturas presentan códigos fuera del patrón UAM: {", ".join(bad_codes[:5])}.')
    if missing_credits:
        add_disc('creditos_invalidos', 'alta', f'{len(missing_credits)} asignaturas tienen créditos faltantes o fuera de rango: {", ".join(missing_credits[:5])}.')
    if inferred_hours:
        add_disc('horas_inferidas', 'baja', f'Se estimaron las horas (16 h/crédito) en {inferred_hours} asignaturas sin columna de horas.')

    # Validar secuencia de semestres y prerrequisitos
    sem_map = {c['key']: c['semester'] for c in standardized}
    sems_present = sorted({c['semester'] for c in standardized})
    max_sem = max(sems_present)
    missing_sems = [s for s in range(1, max_sem + 1) if s not in sems_present]
    if missing_sems:
        add_disc('semestres_faltantes', 'alta', f'Faltan asignaturas en los semestres: {", ".join(str(s) + "°" for s in missing_sems)}.')

    orphan_prereqs = []
    backward_prereqs = []
    for c in standardized:
        valid_prereqs = []
        for req in c['prereqs']:
            if req not in sem_map:
                orphan_prereqs.append(f'{c["code"]}→{req}')
            else:
                if sem_map[req] >= c['semester']:
                    backward_prereqs.append(f'{c["code"]}({c["semester"]}°)→{req}({sem_map[req]}°)')
                valid_prereqs.append(req)
        c['prereqs'] = valid_prereqs

    if orphan_prereqs:
        add_disc('prerrequisitos_inexistentes', 'alta', f'Se detectaron {len(orphan_prereqs)} prerrequisitos que no existen en el plan: {", ".join(orphan_prereqs[:5])}.')
    if backward_prereqs:
        add_disc('prerrequisitos_orden', 'media', f'{len(backward_prereqs)} prerrequisitos están en el mismo semestre o uno posterior: {", ".join(backward_prereqs[:5])}.')

    credit_total = sum(c['credits'] for c in standardized)
    credit_total = int(credit_total) if float(credit_total).is_integer() else round(float(credit_total), 2)
    try:
        source_total = float(payload.get('sourceTotal')) if payload.get('sourceTotal') not in (None, '') else float(credit_total)
        source_total = int(source_total) if source_total.is_integer() else round(source_total, 2)
    except (TypeError, ValueError):
        source_total = credit_total

    if source_total and abs(float(source_total) - float(credit_total)) >= 1:
        add_disc('diferencia_creditos_totales', 'alta', f'El total de créditos del documento ({source_total}) difiere de la suma de las materias ({credit_total}).')

    # Comparar contra catálogo oficial y planes globales ya existentes
    existentes = _cargar_catalogo_base() + listar_planes_globales()
    mismo_codigo = next((p for p in existentes if str(p.get('planCode') or '').upper() == raw_plan_code), None)
    mismo_nombre = next(
        (p for p in existentes if _sin_acentos(p.get('name')).upper().strip() == title and str(p.get('year') or '') == year),
        None
    )
    ref_plan = mismo_codigo or mismo_nombre
    plan_id = f'uam_{raw_plan_code}'

    if ref_plan:
        ref_courses = ref_plan.get('courses') or []
        ref_keys = {_norm_key(x.get('key') or x.get('code')) for x in ref_courses}
        new_keys = {c['key'] for c in standardized}
        solo_nuevo = sorted(new_keys - ref_keys)
        solo_ref = sorted(ref_keys - new_keys)
        ref_cr = float(ref_plan.get('creditTotal') or 0)
        diffs = []
        if len(ref_courses) != len(standardized):
            diffs.append(f'materias ({len(standardized)} vs {len(ref_courses)})')
        if abs(ref_cr - float(credit_total)) >= 1:
            diffs.append(f'créditos ({credit_total} vs {int(ref_cr) if ref_cr.is_integer() else ref_cr})')
        if solo_nuevo:
            diffs.append(f'+{len(solo_nuevo)} nuevas ({", ".join(solo_nuevo[:3])})')
        if solo_ref:
            diffs.append(f'-{len(solo_ref)} ausentes ({", ".join(solo_ref[:3])})')
        if diffs:
            add_disc(
                'conflicto_con_plan_existente',
                'alta',
                f'Discrepancia frente al plan existente «{ref_plan.get("name")}» ({ref_plan.get("planCode")}): {"; ".join(diffs)}.'
            )
        else:
            add_disc(
                'plan_duplicado',
                'media',
                f'Ya existe un plan equivalente en la biblioteca ({ref_plan.get("planCode")} · {ref_plan.get("name")}).'
            )
        # Evitar sobrescribir silenciosamente un plan base oficial
        if not ref_plan.get('isGlobal'):
            plan_id = f'global_{raw_plan_code}_{secrets.token_hex(3)}'

    pdf_b64 = str(payload.get('pdf') or '')
    if len(pdf_b64) > 3_200_000:
        pdf_b64 = ''

    ahora = _iso_utc()
    estado_revision = 'pendiente_revision' if discrepancies else 'verificado'

    registro = {
        'id': plan_id,
        'plan_code': raw_plan_code,
        'name': name,
        'title': title,
        'year': year,
        'faculty': faculty,
        'filename': filename,
        'credit_total': credit_total,
        'source_total': source_total,
        'semester_count': max_sem,
        'courses': standardized,
        'pdf': pdf_b64,
        'discrepancies': discrepancies,
        'estado_revision': estado_revision,
        'subido_por_id': str(usuario.get('id') or ''),
        'subido_por_nombre': str(usuario.get('nombre') or ''),
        'subido_por_correo': str(usuario.get('correo') or ''),
        'creado_en': ahora,
        'actualizado_en': ahora,
    }
    return registro, discrepancies


def guardar_plan_global(payload, usuario):
    registro, discrepancies = estandarizar_plan_global(payload, usuario)

    guardado_sb = False
    if supabase_activo():
        try:
            sb_insert('planes_globales', registro, upsert=True, on_conflict='id')
            guardado_sb = True
        except Exception:
            guardado_sb = False

    if not guardado_sb:
        with LOCK:
            items = _leer_local(GLOBAL_PLANS_FILE, [])
            items = [x for x in items if str(x.get('id')) != registro['id']]
            items.insert(0, registro)
            _guardar_local(GLOBAL_PLANS_FILE, items)

    notificacion = None
    if discrepancies:
        notificacion = crear_notificacion_discrepancia(registro, discrepancies, usuario)

    return {
        'ok': True,
        'plan': _fila_a_plan(registro),
        'discrepancies': discrepancies,
        'notificationSent': bool(notificacion),
        'notificacion': notificacion,
    }


def crear_notificacion_discrepancia(plan_row, discrepancies, usuario):
    ahora = _iso_utc()
    nid = f'notif_{secrets.token_hex(8)}'
    altas = sum(1 for d in discrepancies if d.get('severidad') == 'alta')
    resumen = f'{len(discrepancies)} discrepancia(s) detectada(s)' + (f' ({altas} crítica(s))' if altas else '')
    notif = {
        'id': nid,
        'tipo': 'discrepancia_plan',
        'titulo': f'Discrepancias en plan global: {plan_row["name"]} ({plan_row["plan_code"]})',
        'mensaje': f'{usuario.get("nombre") or usuario.get("correo")} subió un plan en {plan_row["faculty"]} ({plan_row["year"]}) con {resumen}.',
        'plan_id': plan_row['id'],
        'plan_code': plan_row['plan_code'],
        'plan_name': plan_row['name'],
        'faculty': plan_row['faculty'],
        'discrepancias': discrepancies,
        'origen_usuario_id': str(usuario.get('id') or ''),
        'origen_usuario_nombre': str(usuario.get('nombre') or ''),
        'origen_usuario_correo': str(usuario.get('correo') or ''),
        'roles_destino': ['coordinador', 'administrador'],
        'estado': 'pendiente',
        'leida_por': [],
        'resuelta_por': '',
        'creado_en': ahora,
        'actualizado_en': ahora,
    }

    guardada_sb = False
    if supabase_activo():
        try:
            sb_insert('notificaciones_academicas', notif)
            guardada_sb = True
        except Exception:
            guardada_sb = False

    if not guardada_sb:
        with LOCK:
            items = _leer_local(NOTIFS_FILE, [])
            items.insert(0, notif)
            _guardar_local(NOTIFS_FILE, items[:200])

    return notif


def listar_notificaciones_gestion(usuario):
    rol = str((usuario or {}).get('rol') or 'estudiante').strip().lower()
    if rol not in ('coordinador', 'administrador'):
        return []
    if supabase_activo():
        try:
            rows = sb_select('notificaciones_academicas', select='*', order='creado_en.desc', limit='100')
            return [r for r in rows if isinstance(r, dict)]
        except Exception:
            pass
    with LOCK:
        items = _leer_local(NOTIFS_FILE, [])
        return [r for r in items if isinstance(r, dict)][:100]


def actualizar_estado_notificacion(notif_id, accion, usuario):
    notif_id = str(notif_id or '').strip()
    if not notif_id:
        raise ValueError('Notificación inválida.')
    uid = str(usuario.get('id') or '')
    nombre = str(usuario.get('nombre') or usuario.get('correo') or '')
    ahora = _iso_utc()

    if supabase_activo():
        try:
            rows = sb_select('notificaciones_academicas', select='*', id=f'eq.{notif_id}', limit='1')
            if rows:
                actual = rows[0]
                leida_por = list(actual.get('leida_por') or [])
                if uid and uid not in leida_por:
                    leida_por.append(uid)
                patch = {'leida_por': leida_por, 'actualizado_en': ahora}
                if accion == 'resuelta':
                    patch['estado'] = 'resuelta'
                    patch['resuelta_por'] = nombre
                sb_patch('notificaciones_academicas', patch, id=f'eq.{notif_id}')
                return {'ok': True, 'notificaciones': listar_notificaciones_gestion(usuario)}
        except Exception:
            pass

    with LOCK:
        items = _leer_local(NOTIFS_FILE, [])
        for it in items:
            if str(it.get('id')) == notif_id:
                leida_por = list(it.get('leida_por') or [])
                if uid and uid not in leida_por:
                    leida_por.append(uid)
                it['leida_por'] = leida_por
                it['actualizado_en'] = ahora
                if accion == 'resuelta':
                    it['estado'] = 'resuelta'
                    it['resuelta_por'] = nombre
                break
        _guardar_local(NOTIFS_FILE, items)
    return {'ok': True, 'notificaciones': listar_notificaciones_gestion(usuario)}


def revisar_plan_global(plan_id, accion, notif_id, usuario):
    plan_id = str(plan_id or '').strip()
    if not plan_id:
        raise ValueError('Plan inválido.')
    ahora = _iso_utc()

    if accion == 'aprobar':
        hecho_sb = False
        if supabase_activo():
            try:
                sb_patch('planes_globales', {'estado_revision': 'verificado', 'actualizado_en': ahora}, id=f'eq.{plan_id}')
                hecho_sb = True
            except Exception:
                hecho_sb = False
        if not hecho_sb:
            with LOCK:
                items = _leer_local(GLOBAL_PLANS_FILE, [])
                for it in items:
                    if str(it.get('id')) == plan_id:
                        it['estado_revision'] = 'verificado'
                        it['actualizado_en'] = ahora
                _guardar_local(GLOBAL_PLANS_FILE, items)
    elif accion == 'eliminar':
        hecho_sb = False
        if supabase_activo():
            try:
                sb_delete('planes_globales', id=f'eq.{plan_id}')
                hecho_sb = True
            except Exception:
                hecho_sb = False
        if not hecho_sb:
            with LOCK:
                items = _leer_local(GLOBAL_PLANS_FILE, [])
                items = [it for it in items if str(it.get('id')) != plan_id]
                _guardar_local(GLOBAL_PLANS_FILE, items)
    else:
        raise ValueError('Acción de revisión no válida.')

    if notif_id:
        actualizar_estado_notificacion(notif_id, 'resuelta', usuario)

    return {
        'ok': True,
        'globalPlans': listar_planes_globales(),
        'notificaciones': listar_notificaciones_gestion(usuario),
    }



TEMATICAS_VALIDAS = {'usual', 'navidena'}
CONFIG_GLOBAL_FILE = DATOS / 'configuracion_global.json'


def normalizar_tematica_global(valor):
    raw = _sin_acentos(str(valor or 'usual')).strip().lower()
    if raw in ('navidena', 'navidad', 'christmas'):
        return 'navidena'
    return 'usual'


def _leer_tematica_desde_usuarios():
    for params in (
        {'select': 'datos', 'correo': 'eq.cupena@uamv.edu.ni', 'limit': '1'},
        {'select': 'datos', 'limit': '50'},
    ):
        try:
            filas = sb_select('usuarios', **params)
            for row in (filas or []):
                datos = row.get('datos') if isinstance(row, dict) else None
                if isinstance(datos, dict) and datos.get('tematica_global'):
                    return normalizar_tematica_global(datos.get('tematica_global'))
        except Exception:
            continue
    return None


def _guardar_tematica_en_usuarios(raw, usuario):
    filas = sb_select('usuarios', select='id,datos', correo='eq.cupena@uamv.edu.ni', limit='1')
    if not filas and isinstance(usuario, dict) and usuario.get('id'):
        filas = sb_select('usuarios', select='id,datos', id=f"eq.{usuario['id']}", limit='1')
    if not filas:
        raise ValueError('No se encontró un registro base en public.usuarios para guardar la temática global.')
    row = filas[0]
    datos_actuales = dict(row.get('datos') or {})
    datos_actuales['tematica_global'] = raw
    sb_patch('usuarios', {'datos': datos_actuales}, id=f"eq.{row['id']}")


def obtener_tematica_global():
    """Devuelve la temática global vigente ('usual' o 'navidena') para todos los usuarios."""
    if supabase_activo():
        try:
            rows = sb_select('configuracion_global', select='valor', clave='eq.tematica_global', limit='1')
            if rows and isinstance(rows[0], dict):
                val = rows[0].get('valor')
                if isinstance(val, dict):
                    return normalizar_tematica_global(val.get('tematica'))
                return normalizar_tematica_global(val)
        except Exception:
            respaldo = _leer_tematica_desde_usuarios()
            if respaldo:
                return respaldo
    with LOCK:
        cfg = _leer_local(CONFIG_GLOBAL_FILE, {})
        if isinstance(cfg, dict) and cfg.get('tematica'):
            return normalizar_tematica_global(cfg.get('tematica'))
    return 'usual'


def guardar_tematica_global(tematica, usuario):
    """Guarda la temática global en Supabase (o respaldo en usuarios.datos) para todos los usuarios."""
    raw = _sin_acentos(str(tematica or '')).strip().lower()
    if raw not in ('usual', 'navidena'):
        raise ValueError('Temática inválida. Opciones permitidas: usual o navidena.')

    ahora = _iso_utc()
    autor = str((usuario or {}).get('nombre') or (usuario or {}).get('correo') or 'administrador')
    registro = {
        'clave': 'tematica_global',
        'valor': {'tematica': raw},
        'actualizado_por': autor,
        'actualizado_en': ahora,
    }

    if supabase_activo():
        try:
            sb_insert('configuracion_global', registro, upsert=True, on_conflict='clave')
        except Exception:
            try:
                _guardar_tematica_en_usuarios(raw, usuario)
            except Exception as exc:
                raise ValueError(f'No se pudo guardar la temática global en Supabase: {exc}') from exc

    try:
        with LOCK:
            _guardar_local(CONFIG_GLOBAL_FILE, {'tematica': raw, 'actualizado_por': autor, 'actualizado_en': ahora})
    except Exception:
        pass

    return {'ok': True, 'tematica': raw, 'actualizadoPor': autor, 'actualizadoEn': ahora}
