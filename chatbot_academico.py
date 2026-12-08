"""Agente Asesor Académico con Context Injection y ejecución de acciones sobre el estado."""
import datetime
import json
import os
import re
import time
import urllib.error
import urllib.request

from academico import (
    APROBACION,
    CONVOCATORIA,
    _identidad,
    _planes,
    alternar_cursada,
    cursada,
    cursos,
    equivalencias,
    evaluar,
    nota as calcular_nota,
    registros,
    sincronizar_compartidas,
)
from cola_enlazada import recorrido_bfs
from grafo_requisitos import crear_grafo, dependientes_directas, requisitos_pendientes

GEMINI_API_KEY = os.environ.get("GEMINI_API_KEY", "").strip()
GEMINI_MODEL = "gemini-3.5-flash-lite"

GEMINI_FALLBACK_MODELS = [
    "gemini-2.5-flash",
    "gemini-2.5-flash-lite",
    "gemini-2.0-flash",
]


def _llamar_gemini_con_respaldo(clave: str, payload: dict, timeout: int = 30) -> dict:
    modelos = []
    for m in [GEMINI_MODEL, *GEMINI_FALLBACK_MODELS]:
        if m and m not in modelos:
            modelos.append(m)

    ultimo_codigo = None
    ultimo_detalle = ""
    datos = json.dumps(payload).encode("utf-8")

    for modelo in modelos:
        url = f"https://generativelanguage.googleapis.com/v1beta/models/{modelo}:generateContent?key={clave}"
        for intento in range(2):
            req = urllib.request.Request(
                url,
                data=datos,
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            try:
                with urllib.request.urlopen(req, timeout=timeout) as resp:
                    return json.loads(resp.read().decode("utf-8"))
            except urllib.error.HTTPError as e:
                ultimo_codigo = e.code
                ultimo_detalle = e.read().decode("utf-8", errors="ignore")
                if e.code in (429, 503):
                    time.sleep(0.8 * (intento + 1))
                    continue
                if e.code == 404:
                    break
                raise RuntimeError(f"Error de API ({e.code}): {ultimo_detalle[:180]}") from e
            except urllib.error.URLError as e:
                raise RuntimeError(f"No se pudo conectar con el servicio de IA: {e.reason}") from e

    if ultimo_codigo in (429, 503):
        raise RuntimeError("El servicio de IA tiene mucha demanda en este momento. Intenta de nuevo en unos segundos.")
    raise RuntimeError(f"No se pudo obtener respuesta de la IA ({ultimo_codigo}): {ultimo_detalle[:180]}")


VISTAS_VALIDAS = {
    "inicio", "plan", "notas", "horario", "recom", "req", "shared",
    "prog", "estudio", "mapa", "graduacion", "riesgos", "perfil", "rendimiento",
}


def _plan_key(state: dict, ci: int) -> str:
    plan = _planes(state)[ci]
    return f"{_identidad(plan, ci)}::{ci}"


def _resolver_key_curso(state: dict, ci: int, raw_key: str):
    lista = cursos(state, ci)
    limpio = str(raw_key or "").strip().upper()
    for c in lista:
        if str(c.get("key") or "").strip().upper() == limpio or str(c.get("code") or "").strip().upper() == limpio:
            return c.get("key")
    norm = " ".join(re.findall(r"[a-z0-9]+", str(raw_key or "").lower()))
    for c in lista:
        cnorm = " ".join(re.findall(r"[a-z0-9]+", str(c.get("name") or "").lower()))
        if norm and (cnorm == norm or norm in cnorm):
            return c.get("key")
    return None


def _hora_a_minutos(hhmm: str):
    m = re.fullmatch(r"(\d{1,2}):(\d{2})", str(hhmm or "").strip())
    if not m:
        return None
    h, mn = int(m.group(1)), int(m.group(2))
    return h * 60 + mn if 0 <= h <= 23 and 0 <= mn <= 59 else None


def _normalizar_dia(valor: str) -> str:
    v = str(valor or "").strip().lower()
    mapa = {
        "lun": "Lun", "lunes": "Lun", "1": "Lun",
        "mar": "Mar", "martes": "Mar", "2": "Mar",
        "mie": "Mié", "mié": "Mié", "miercoles": "Mié", "miércoles": "Mié", "3": "Mié",
        "jue": "Jue", "jueves": "Jue", "4": "Jue",
        "vie": "Vie", "viernes": "Vie", "5": "Vie",
        "sab": "Sáb", "sáb": "Sáb", "sabado": "Sáb", "sábado": "Sáb", "6": "Sáb",
    }
    return mapa.get(v, "Lun")


def construir_contexto_academico(usuario: dict, perfil: dict, state: dict) -> str:
    """Construye una fotografía completa del estado académico, agenda, horario y estudio."""
    if not isinstance(state, dict):
        state = {}

    eval_data = evaluar(state)
    records = registros(state)
    planes = _planes(state)
    active_idx = int(state.get("active") or 0)
    current_by_plan = state.get("currentCoursesByPlan") or {}
    hoy = datetime.date.today().isoformat()

    lineas = [
        "=== DATOS DEL ESTUDIANTE ===",
        f"Fecha actual: {hoy}",
        f"Nombre: {perfil.get('name') or usuario.get('nombre') or 'Estudiante'}",
        f"Correo: {usuario.get('correo') or 'No especificado'}",
        f"Semestre declarado: {perfil.get('semester') or 'No especificado'}",
        f"Estado académico: {perfil.get('status') or 'No especificado'}",
        f"Vista actual: {state.get('view') or 'inicio'} | Carrera activa: Espacio {active_idx + 1} (índice {active_idx})",
        "",
    ]

    planes_cargados = 0
    for ci, plan in enumerate(planes):
        if not plan:
            continue
        planes_cargados += 1
        nombre_carrera = plan.get("name") or f"Carrera {ci + 1}"
        plan_code = plan.get("planCode") or "Sin código"
        lista_cursos = cursos(state, ci)
        grafo = crear_grafo(lista_cursos)
        stats = eval_data["statistics"].get(str(ci), {})
        statuses = eval_data["statuses"].get(str(ci), {})
        grades = eval_data["grades"].get(str(ci), {})
        aprobadas_set = {c["key"] for c in lista_cursos if c.get("key") and cursada(state, records, c["key"], ci)}

        cursando_keys = set()
        for k_plan, lista_k in current_by_plan.items():
            if k_plan.endswith(f"::{ci}") and isinstance(lista_k, list):
                cursando_keys.update(lista_k)

        lineas.append(f"=== PLAN {ci + 1} (índice {ci}): {nombre_carrera} (Código: {plan_code}) ===")
        lineas.append(
            f"Resumen: {stats.get('taken', 0)}/{stats.get('total', 0)} aprobadas "
            f"({round(stats.get('pct', 0) * 100, 1)}%), "
            f"{stats.get('available', 0)} disponibles, {stats.get('blocked', 0)} bloqueadas. "
            f"Créditos: {stats.get('creditsTaken', 0)}/{stats.get('credits', 0)}."
        )
        lineas.append("Asignaturas (Sem | Código | Nombre | Estado | Nota/Meta | Req | Abre | Impacto BFS | Compartida):")

        for c in sorted(lista_cursos, key=lambda x: (int(x.get("semester") or 1), str(x.get("code") or ""))):
            key = c.get("key", "")
            code = c.get("code", key)
            name = c.get("name", "Sin nombre")
            sem = c.get("semester", 1)
            cr = c.get("credits", 0)
            st = statuses.get(key, "blocked")

            if key in cursando_keys and st != "taken":
                estado_txt = "CURSANDO"
            elif st == "taken":
                estado_txt = "APROBADA"
            elif st == "available":
                estado_txt = "DISPONIBLE"
            else:
                pend = requisitos_pendientes(grafo, key, aprobadas_set)
                estado_txt = f"BLOQUEADA (faltan: {', '.join(pend)})"

            g_info = grades.get(key)
            if g_info and g_info.get("avg") is not None:
                extra = ""
                if g_info.get("needed") is not None:
                    extra = f" [necesita {g_info['needed']} para 70, {g_info.get('neededConvocatoria')} para 60]"
                nota_txt = f"{g_info['avg']}% ({g_info['status']}){extra}"
            else:
                nota_txt = "Sin nota"

            reqs = c.get("prereqs") or []
            reqs_txt = ", ".join(reqs) if reqs else "Ninguno"
            desbloquea = dependientes_directas(grafo, key)
            desb_txt = ", ".join(desbloquea) if desbloquea else "Ninguna"
            impacto_bfs = max(0, len(recorrido_bfs(grafo, key)) - 1) if key else 0
            es_compartida = "SI" if len(equivalencias(state, key, ci)) > 1 else "NO"

            lineas.append(
                f"- S{sem} | {code} ({key}): {name} [{cr} cr] -> {estado_txt} | Nota: {nota_txt} | "
                f"Req: [{reqs_txt}] | Abre: [{desb_txt}] | Impacto BFS: {impacto_bfs} | Compartida: {es_compartida}"
            )
        lineas.append("")

    if planes_cargados == 0:
        lineas.append("AVISO: El estudiante aún no tiene ninguna malla curricular cargada.\n")

    # Agenda / Tareas
    tareas = state.get("tasks") or []
    lineas.append("=== AGENDA Y TAREAS ===")
    if tareas:
        for t in tareas[:25]:
            est = "COMPLETADA" if t.get("done") else "PENDIENTE"
            lineas.append(f"- [{est}] {t.get('title')} (Tipo: {t.get('type', 'tarea')}, Fecha: {t.get('due') or 'sin fecha'}, Prioridad: {t.get('priority', 2)}, Materia: {t.get('key') or '-'})")
    else:
        lineas.append("Sin tareas registradas.")
    lineas.append("")

    # Horario
    eventos = state.get("events") or []
    lineas.append("=== HORARIO SEMANAL ===")
    if eventos:
        for ev in eventos[:30]:
            lineas.append(f"- {ev.get('day')} {ev.get('start')}-{ev.get('end')}: {ev.get('title')} (Materia: {ev.get('key') or '-'}, Aula: {ev.get('room') or '-'})")
    else:
        lineas.append("Sin bloques registrados en el horario.")
    lineas.append("")

    # Estudio
    study_log = state.get("studyLog") or []
    meta_estudio = state.get("studyDailyGoal") or 60
    lineas.append(f"=== ESTUDIO (Meta diaria: {meta_estudio} min) ===")
    if study_log:
        for s in study_log[-10:]:
            lineas.append(f"- {s.get('date') or s.get('fecha') or '-'}: {s.get('minutes') or s.get('minutos') or 0} min ({s.get('key') or s.get('materia') or 'General'})")
    else:
        lineas.append("Sin sesiones de estudio registradas.")

    return "\n".join(lineas)



_PALABRAS_ACADEMICAS = {
    "malla", "curricular", "carrera", "carreras", "semestre", "semestres", "ciclo",
    "materia", "materias", "asignatura", "asignaturas", "clase", "clases", "curso", "cursos",
    "requisito", "requisitos", "prerrequisito", "prerrequisitos", "correquisito", "abre",
    "bloquea", "bloqueadas", "disponible", "disponibles", "cursando", "aprobada", "aprobadas",
    "aprobar", "reprobar", "repruebo", "convocatoria", "parcial", "parciales", "corte", "cortes",
    "nota", "notas", "promedio", "credito", "creditos", "crédito", "créditos", "matricula",
    "matrícula", "matricular", "inscribir", "retirar", "horario", "horarios", "agenda",
    "tarea", "tareas", "examen", "examenes", "exámenes", "estudio", "estudiar", "meta diaria",
    "graduacion", "graduación", "avance", "progreso", "plan de estudios", "ruta academica",
    "ruta académica", "uam", "recomendada", "recomendadas", "simular", "simulacion", "simulación",
    "cerrar semestre", "exportar pdf", "pdf", "vista", "perfil", "rendimiento"
}

_SALUDOS_CORTOS = {
    "hola", "buenas", "buen dia", "buen día", "buenas tardes", "buenas noches",
    "ayuda", "que puedes hacer", "qué puedes hacer", "gracias", "ok", "vale"
}


def _normalizar_texto(texto: str) -> str:
    t = re.sub(r"[^\wáéíóúñü\s-]", " ", (texto or "").lower())
    return re.sub(r"\s+", " ", t).strip()


def _es_consulta_academica_valida(mensaje: str, historial: list, contexto_academico: str) -> bool:
    limpio = _normalizar_texto(mensaje)
    if not limpio:
        return True  # Si solo viene audio, se delega a Gemini con la instrucción estricta

    if len(limpio) > 1200:
        return False

    if limpio in _SALUDOS_CORTOS:
        return True

    for frase in _PALABRAS_ACADEMICAS:
        if frase in limpio:
            return True

    # Buscar coincidencia con códigos de asignatura (ej. INF101, MAT-202) o palabras clave del contexto académico
    codigos_msg = set(re.findall(r"\b[a-z]{2,6}-?\d{2,4}\b", limpio))
    if codigos_msg and contexto_academico:
        ctx_upper = contexto_academico.upper()
        for cod in codigos_msg:
            if cod.upper().replace("-", "") in ctx_upper.replace("-", ""):
                return True

    tokens_msg = {w for w in limpio.split() if len(w) >= 5}
    if tokens_msg and contexto_academico:
        ctx_norm = _normalizar_texto(contexto_academico)
        for tok in tokens_msg:
            if tok in ctx_norm:
                return True

    # Si el último turno del asistente pidió datos académicos (ej. notas de parciales) y el mensaje es corto
    if historial and len(limpio.split()) <= 6:
        ultimo = historial[-1] if isinstance(historial[-1], dict) else {}
        if ultimo.get("role") == "model":
            ult_txt = _normalizar_texto(str(ultimo.get("text") or ""))
            if any(p in ult_txt for p in ("corte", "parcial", "nota", "semestre", "requisito", "materia")):
                return True

    return False


def consultar_chatbot(mensaje_usuario: str, historial: list, usuario: dict, perfil: dict, state: dict, api_key: str = "", audio_base64: str = "", audio_mime: str = "") -> str:
    clave = (api_key or GEMINI_API_KEY).strip()
    if not clave:
        raise ValueError("Falta configurar GEMINI_API_KEY en el servidor (o enviarla en la configuración).")

    mensaje = str(mensaje_usuario or "").strip()
    audio_b64 = str(audio_base64 or "").strip()
    if not mensaje and not audio_b64:
        raise ValueError("El mensaje o el audio no pueden estar vacíos.")

    contexto_academico = construir_contexto_academico(usuario, perfil, state)

    if mensaje and not _es_consulta_academica_valida(mensaje, historial or [], contexto_academico):
        return (
            "Solo puedo ayudarte con temas relacionados con tu malla curricular y planificación académica "
            "en Ruta Académica (asignaturas, prerrequisitos, créditos, semestres, notas, horario, agenda y progreso). "
            "Reformulemos tu consulta enfocada en tu carrera o materias."
        )

    system_instruction = (
        "Eres Asy, la asesora académica de 'Ruta Académica' (UAM). Tenés una personalidad cercana, clara, motivadora y resolutiva, "
        "hablando con calidez y precisión sin rodeos. Respondés dudas y ejecutás acciones reales sobre la malla, notas, matrícula, "
        "agenda, horario, estudio y navegación del estudiante usando estrictamente el contexto.\n\n"
        "REGLAS DE ESTILO:\n"
        "1. Nunca inventes materias, códigos, notas ni prerrequisitos que no estén en el contexto.\n"
        "2. Hablá en español natural, cercano y directo como Asy. Usá párrafos breves y, SIEMPRE que hables de clases o materias "
        "(requisitos, disponibles, bloqueadas, recomendadas o en curso), presentalas en formato de lista con viñetas ('- ') para no sobrecargar los párrafos. Evitá encabezados '#' innecesarios.\n"
        "3. Está estrictamente prohibido aprobar o marcar como aprobada una materia si tiene prerrequisitos pendientes; si lo piden, explicalo y listá los requisitos faltantes.\n"
        "3. Para simulaciones 'qué pasa si repruebo X', usa los campos 'Abre' e 'Impacto BFS' para explicar exactamente qué materias se bloquean y si afecta el avance.\n"
        "4. Para metas de nota, usa la información de 'necesita X para 70' o calcula el promedio exacto con base 70 para aprobar y 60 para convocatoria.\n\n"
        "PROTOCOLO DE ACCIONES DEL AGENTE:\n"
        "Cuando el estudiante te pida ejecutar una o más acciones, respóndele de forma natural confirmando lo que harás "
        "y añade al final en una línea aparte uno o más bloques con este formato JSON exacto:\n"
        "[[ACCION_ACADEMICA: {\"tipo\": \"...\", ...}]]\n\n"
        "ACCIONES DISPONIBLES:\n"
        "- Registrar 1 parcial: {\"tipo\": \"registrar_parcial\", \"key\": \"COD\", \"corte\": 1, \"nota\": 85}\n"
        "- Registrar los 3 cortes: {\"tipo\": \"registrar_tres_cortes\", \"key\": \"COD\", \"cortes\": [80, 85, 90]} (si pide marcar aprobada con notas y faltan cortes, pídelos antes de emitir la acción).\n"
        "- Marcar/desmarcar cursada directa (solo si dice explícitamente marcar/desmarcar sin dar notas): {\"tipo\": \"alternar_materia\", \"key\": \"COD\", \"aprobada\": true}\n"
        "- Cerrar semestre actual (aprueba cursando con promedio >= 70 y limpia ciclo): {\"tipo\": \"cerrar_semestre\"}\n"
        "- Inscribir materias en curso: {\"tipo\": \"inscribir_materias\", \"keys\": [\"COD1\", \"COD2\"]}\n"
        "- Retirar materias en curso: {\"tipo\": \"retirar_materias\", \"keys\": [\"COD1\"]}\n"
        "- Armar matrícula óptima: {\"tipo\": \"armar_matricula\", \"max_creditos\": 18, \"paridad\": \"todas\", \"priorizar_compartidas\": true} (paridad: 'par', 'impar' o 'todas').\n"
        "- Crear tarea/examen en agenda: {\"tipo\": \"crear_tarea\", \"titulo\": \"...\", \"key\": \"COD\", \"tipo_tarea\": \"tarea\", \"fecha\": \"YYYY-MM-DD\", \"prioridad\": 1, \"notas\": \"...\"}\n"
        "- Completar tarea: {\"tipo\": \"completar_tarea\", \"titulo\": \"...\"}\n"
        "- Agregar clase/estudio al horario: {\"tipo\": \"agregar_horario\", \"key\": \"COD\", \"titulo\": \"...\", \"dia\": \"Lun\", \"inicio\": \"08:00\", \"fin\": \"10:00\", \"aula\": \"\"}\n"
        "- Registrar estudio o meta diaria: {\"tipo\": \"registrar_estudio\", \"key\": \"COD\", \"minutos\": 60, \"meta_diaria\": null}\n"
        "- Cambiar vista o carrera activa: {\"tipo\": \"cambiar_vista\", \"vista\": \"notas\", \"carrera\": null} (vistas: inicio, plan, notas, horario, recom, req, shared, prog, estudio, mapa, graduacion, riesgos, perfil, rendimiento; carrera: 0 o 1).\n"
        "- Exportar reporte a PDF: {\"tipo\": \"exportar_pdf\"}\n\n"
        f"{contexto_academico}"
    )

    contents = []
    for turno in (historial or [])[-10:]:
        rol = "user" if turno.get("role") == "user" else "model"
        texto = str(turno.get("text") or "").strip()
        if texto:
            contents.append({"role": rol, "parts": [{"text": texto}]})
    user_parts = []
    if audio_b64:
        mime_limpio = str(audio_mime or "audio/webm").split(";")[0].strip() or "audio/webm"
        user_parts.append({"inline_data": {"mime_type": mime_limpio, "data": audio_b64}})
        user_parts.append({
            "text": (
                mensaje
                or "Escucha el audio del estudiante. Primero escribe en una sola línea exacta la transcripción literal "
                   "de lo que dijo usando este formato: [[TRANSCRIPCION: texto exacto que dijo el estudiante]] "
                   "y en la siguiente línea responde o ejecuta exactamente la acción académica que pide."
            )
        })
    else:
        user_parts.append({"text": mensaje})
    contents.append({"role": "user", "parts": user_parts})

    payload = {
        "system_instruction": {"parts": [{"text": system_instruction}]},
        "contents": contents,
        "generationConfig": {"temperature": 0.4, "maxOutputTokens": 1200},
    }

    body = _llamar_gemini_con_respaldo(clave, payload, timeout=30)
    candidatos = body.get("candidates") or []
    if not candidatos:
        raise RuntimeError("El modelo no devolvió una respuesta válida.")
    partes = candidatos[0].get("content", {}).get("parts") or []
    return "".join(p.get("text", "") for p in partes).strip()


def _aplicar_notas_convalidadas(state: dict, recs: list, ci: int, key: str, cortes: list):
    """Guarda parciales en la carrera activa y los replica en la equivalente si existe."""
    refs = equivalencias(state, key, ci) or [(ci, {"key": key})]
    llenados = [x for x in cortes if x is not None]
    promedio = round(sum(llenados) / 3.0, 2) if len(llenados) == 3 else None
    aprobada = promedio is not None and promedio >= APROBACION

    for other, course in refs:
        ck = course["key"]
        recs[other]["grades"][ck] = list(cortes)
        if len(llenados) == 3:
            if aprobada:
                recs[other]["taken"][ck] = True
                pid = _plan_key(state, other)
                actuales = (state.get("currentCoursesByPlan") or {}).get(pid)
                if isinstance(actuales, list):
                    actuales[:] = [m for m in actuales if m != ck]
            else:
                recs[other]["taken"].pop(ck, None)
    return promedio, aprobada


def _ejecutar_una_accion(state: dict, payload: dict):
    tipo = str(payload.get("tipo") or "").strip()
    ci = int(state.get("active") or 0)
    recs = registros(state)

    if tipo == "exportar_pdf":
        return {"tipo": "exportar_pdf", "url": "/api/exportar-pdf"}, None

    if tipo == "registrar_parcial":
        key = _resolver_key_curso(state, ci, payload.get("key"))
        if not key:
            return None, None
        try:
            corte = int(payload.get("corte"))
            valor = round(min(100.0, max(0.0, float(payload.get("nota")))), 2)
        except (TypeError, ValueError):
            return None, None
        if corte not in (1, 2, 3):
            return None, None
        cortes = list((recs[ci]["grades"].get(key) or [None, None, None])[:3])
        while len(cortes) < 3:
            cortes.append(None)
        cortes[corte - 1] = valor
        prom, aprob = _aplicar_notas_convalidadas(state, recs, ci, key, cortes)
        state["careerRecords"] = recs
        state["taken"] = recs[ci]["taken"]
        state["grades"] = recs[ci]["grades"]
        return {"tipo": tipo, "key": key, "corte": corte, "nota": valor, "promedio": prom, "aprobada": aprob}, None

    if tipo == "registrar_tres_cortes":
        key = _resolver_key_curso(state, ci, payload.get("key"))
        cortes_raw = payload.get("cortes")
        if not key or not isinstance(cortes_raw, list) or len(cortes_raw) != 3:
            return None, None
        try:
            cortes = [round(min(100.0, max(0.0, float(x))), 2) for x in cortes_raw]
        except (TypeError, ValueError):
            return None, None
        prom, aprob = _aplicar_notas_convalidadas(state, recs, ci, key, cortes)
        state["careerRecords"] = recs
        state["taken"] = recs[ci]["taken"]
        state["grades"] = recs[ci]["grades"]
        return {"tipo": tipo, "key": key, "cortes": cortes, "promedio": prom, "aprobada": aprob, "umbral": APROBACION}, None

    if tipo == "alternar_materia":
        key = _resolver_key_curso(state, ci, payload.get("key"))
        if not key:
            return None, None
        val = payload.get("aprobada")
        alternar_cursada(state, key, ci, None if val is None else bool(val))
        return {"tipo": tipo, "key": key, "aprobada": bool(val)}, None

    if tipo == "cerrar_semestre":
        pid = _plan_key(state, ci)
        actuales = list((state.get("currentCoursesByPlan") or {}).get(pid) or [])
        aprobadas, reprobadas = [], []
        for k in actuales:
            g = calcular_nota(recs[ci]["grades"].get(k), recs[ci]["history"].get(k))
            if g["avg"] is not None and g["avg"] >= APROBACION:
                alternar_cursada(state, k, ci, True)
                aprobadas.append(k)
            else:
                reprobadas.append(k)
        state.setdefault("currentCoursesByPlan", {})[pid] = []
        nota_extra = f"Se cerró el ciclo: {len(aprobadas)} aprobadas y {len(reprobadas)} sin nota aprobatoria."
        return {"tipo": tipo, "aprobadas": aprobadas, "reprobadas": reprobadas}, nota_extra

    if tipo in ("inscribir_materias", "retirar_materias"):
        keys_raw = payload.get("keys") or ([payload.get("key")] if payload.get("key") else [])
        resueltas = [k for k in (_resolver_key_curso(state, ci, rk) for rk in keys_raw) if k]
        if not resueltas:
            return None, None
        pid = _plan_key(state, ci)
        actuales = list((state.get("currentCoursesByPlan") or {}).get(pid) or [])
        if tipo == "inscribir_materias":
            eval_data = evaluar(state)
            st_map = (eval_data.get("statuses") or {}).get(str(ci)) or {}
            agregadas = []
            for k in resueltas:
                if st_map.get(k) == "available" and k not in actuales:
                    actuales.append(k)
                    agregadas.append(k)
            state.setdefault("currentCoursesByPlan", {})[pid] = actuales
            return {"tipo": tipo, "keys": agregadas}, None
        else:
            actuales = [k for k in actuales if k not in set(resueltas)]
            state.setdefault("currentCoursesByPlan", {})[pid] = actuales
            return {"tipo": tipo, "keys": resueltas}, None

    if tipo == "armar_matricula":
        max_cr = float(payload.get("max_creditos") or 18)
        paridad = str(payload.get("paridad") or "todas").lower()
        priorizar_comp = bool(payload.get("priorizar_compartidas", True))
        lista = cursos(state, ci)
        eval_data = evaluar(state)
        st_map = (eval_data.get("statuses") or {}).get(str(ci)) or {}
        grafo = crear_grafo(lista)

        candidatas = []
        for c in lista:
            k = c.get("key")
            if not k or st_map.get(k) != "available":
                continue
            sem = int(c.get("semester") or 1)
            if paridad == "par" and sem % 2 != 0:
                continue
            if paridad == "impar" and sem % 2 == 0:
                continue
            comp = 1 if (priorizar_comp and len(equivalencias(state, k, ci)) > 1) else 0
            impacto = max(0, len(recorrido_bfs(grafo, k)) - 1)
            candidatas.append((comp, impacto, -sem, c))

        candidatas.sort(key=lambda item: (item[0], item[1], item[2]), reverse=True)
        elegidas, total_cr = [], 0.0
        for _, _, _, c in candidatas:
            cr = float(c.get("credits") or 0)
            if total_cr + cr <= max_cr or not elegidas:
                elegidas.append(c["key"])
                total_cr += cr
        pid = _plan_key(state, ci)
        state.setdefault("currentCoursesByPlan", {})[pid] = elegidas
        return {"tipo": tipo, "keys": elegidas, "creditos": total_cr}, None

    if tipo == "crear_tarea":
        titulo = str(payload.get("titulo") or "").strip()
        if not titulo:
            return None, None
        key = _resolver_key_curso(state, ci, payload.get("key")) or ""
        t_tipo = str(payload.get("tipo_tarea") or "tarea").lower()
        if t_tipo not in ("tarea", "examen", "proyecto", "entrega"):
            t_tipo = "tarea"
        fecha = str(payload.get("fecha") or "").strip()
        if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", fecha):
            fecha = ""
        try:
            prio = max(1, min(3, int(payload.get("prioridad") or 2)))
        except (TypeError, ValueError):
            prio = 2
        tarea = {
            "id": int(time.time() * 1000) + len(state.get("tasks") or []),
            "title": titulo[:120],
            "key": key,
            "type": t_tipo,
            "due": fecha,
            "priority": prio,
            "notes": str(payload.get("notas") or "")[:300],
            "done": False,
        }
        state.setdefault("tasks", []).append(tarea)
        return {"tipo": tipo, "tarea": tarea}, None

    if tipo == "completar_tarea":
        busq = str(payload.get("titulo") or "").strip().lower()
        if not busq:
            return None, None
        for t in state.get("tasks") or []:
            if busq in str(t.get("title") or "").lower() and not t.get("done"):
                t["done"] = True
                return {"tipo": tipo, "titulo": t.get("title")}, None
        return None, None

    if tipo == "agregar_horario":
        dia = _normalizar_dia(payload.get("dia"))
        ini = str(payload.get("inicio") or "").strip()
        fin = str(payload.get("fin") or "").strip()
        m_ini, m_fin = _hora_a_minutos(ini), _hora_a_minutos(fin)
        if m_ini is None or m_fin is None or m_fin <= m_ini:
            return None, None
        key = _resolver_key_curso(state, ci, payload.get("key")) or ""
        course = next((c for c in cursos(state, ci) if c.get("key") == key), None)
        titulo = str(payload.get("titulo") or (course.get("name") if course else "") or "Bloque de estudio").strip()

        # Verificar traslapes en el mismo día
        for ev in state.get("events") or []:
            if _normalizar_dia(ev.get("day")) != dia:
                continue
            e_ini, e_fin = _hora_a_minutos(ev.get("start")), _hora_a_minutos(ev.get("end"))
            if e_ini is not None and e_fin is not None and not (m_fin <= e_ini or m_ini >= e_fin):
                aviso = f"Aviso: no se agregó al horario porque choca el {dia} con {ev.get('title')} ({ev.get('start')}-{ev.get('end')})."
                return {"tipo": "conflicto_horario", "conflicto": ev.get("title")}, aviso

        plan = _planes(state)[ci]
        evento = {
            "id": int(time.time() * 1000) + len(state.get("events") or []),
            "career": ci,
            "planId": _identidad(plan, ci),
            "semester": int((course or {}).get("semester") or 0),
            "key": key,
            "title": titulo[:100],
            "day": dia,
            "start": ini,
            "end": fin,
            "room": str(payload.get("aula") or "")[:40],
            "color": "navy",
        }
        state.setdefault("events", []).append(evento)
        state["scheduleCareer"] = ci
        return {"tipo": tipo, "evento": evento}, None

    if tipo == "registrar_estudio":
        cambio = {}
        minutos = payload.get("minutos")
        if minutos is not None:
            try:
                mins = max(1, min(720, int(round(float(minutos)))))
                key = _resolver_key_curso(state, ci, payload.get("key")) or ""
                entrada = {
                    "id": int(time.time() * 1000),
                    "date": datetime.date.today().isoformat(),
                    "key": key,
                    "minutes": mins,
                }
                state.setdefault("studyLog", []).append(entrada)
                cambio["entrada"] = entrada
            except (TypeError, ValueError):
                pass
        meta = payload.get("meta_diaria")
        if meta is not None:
            try:
                state["studyDailyGoal"] = max(15, min(600, int(round(float(meta)))))
                cambio["meta_diaria"] = state["studyDailyGoal"]
            except (TypeError, ValueError):
                pass
        return ({"tipo": tipo, **cambio}, None) if cambio else (None, None)

    if tipo == "cambiar_vista":
        vista = str(payload.get("vista") or "").strip().lower()
        carrera = payload.get("carrera")
        res = {"tipo": tipo}
        if vista in VISTAS_VALIDAS:
            state["view"] = vista
            res["vista"] = vista
        if carrera in (0, 1, "0", "1"):
            idx = int(carrera)
            if _planes(state)[idx]:
                state["active"] = idx
                res["carrera"] = idx
        return (res, None) if len(res) > 1 else (None, None)

    return None, None


def extraer_transcripcion(respuesta_cruda: str):
    """Extrae [[TRANSCRIPCION: ...]] si existe y devuelve (respuesta_sin_etiqueta, transcripcion)."""
    if not respuesta_cruda:
        return "", ""
    m = re.search(r"\[\[TRANSCRIPCION:\s*(.*?)\s*\]\]", respuesta_cruda, flags=re.DOTALL)
    if not m:
        return respuesta_cruda, ""
    transcripcion = " ".join(m.group(1).strip().split())
    limpio = (respuesta_cruda[:m.start()] + respuesta_cruda[m.end():]).strip()
    return limpio, transcripcion


def aplicar_accion_academica(state: dict, respuesta_cruda: str, mensaje_usuario: str = ""):
    """Extrae uno o varios bloques [[ACCION_ACADEMICA: ...]], los aplica al estado y devuelve (texto_limpio, accion, state)."""
    if not isinstance(state, dict):
        return respuesta_cruda, None, state

    patron = re.compile(r"\[\[ACCION_ACADEMICA:\s*(\{.*?\})\s*\]\]", flags=re.DOTALL)
    matches = list(patron.finditer(respuesta_cruda))

    if not matches:
        msg_norm = (mensaje_usuario or "").lower()
        if re.search(r"\b(exporta\w*|descarg\w*|genera\w*)\b.*\bpdf\b|\ben\s+un\s+pdf\b|\ba\s+pdf\b", msg_norm):
            return respuesta_cruda.strip(), {"tipo": "exportar_pdf", "url": "/api/exportar-pdf"}, state
        return respuesta_cruda.strip(), None, state

    texto_limpio = patron.sub("", respuesta_cruda).strip()
    acciones_aplicadas = []
    avisos = []

    for m in matches:
        try:
            payload = json.loads(m.group(1))
        except Exception:
            continue
        if not isinstance(payload, dict):
            continue
        res, aviso = _ejecutar_una_accion(state, payload)
        if res:
            acciones_aplicadas.append(res)
        if aviso:
            avisos.append(aviso)

    if avisos:
        texto_limpio = (texto_limpio + "\n\n" + " ".join(avisos)).strip()

    if not acciones_aplicadas:
        return texto_limpio, None, state

    sincronizar_compartidas(state, registros(state))
    evaluar(state)

    if len(acciones_aplicadas) == 1:
        return texto_limpio, acciones_aplicadas[0], state
    return texto_limpio, {"tipo": "lote", "acciones": acciones_aplicadas}, state


def _escape_pdf_text(texto: str) -> str:
    limpio = "".join(ch if 32 <= ord(ch) <= 126 else "?" for ch in str(texto or ""))
    return limpio.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")


def _wrap_pdf_line(linea: str, ancho_max: int = 88):
    palabras = str(linea or "").split()
    if not palabras:
        return [""]
    out, actual = [], palabras[0]
    for p in palabras[1:]:
        if len(actual) + 1 + len(p) <= ancho_max:
            actual += " " + p
        else:
            out.append(actual)
            actual = p
    out.append(actual)
    return out


def generar_pdf_academico(usuario: dict, perfil: dict, state: dict) -> bytes:
    """Respaldo PDF en servidor si el navegador no invoca exportPlanPDF()."""
    nombre_u = (perfil or {}).get("name") or (usuario or {}).get("nombre") or "Estudiante"
    correo_u = (usuario or {}).get("correo") or ""
    ci = int((state or {}).get("active") or 0)
    recs = registros(state or {})
    rec = recs[ci] if ci < len(recs) else {"grades": {}, "taken": {}}
    evaluacion = evaluar(state or {})
    stats = (evaluacion.get("statistics") or {}).get(str(ci)) or {}
    grades_eval = (evaluacion.get("grades") or {}).get(str(ci)) or {}
    statuses_eval = (evaluacion.get("statuses") or {}).get(str(ci)) or {}
    lista_cursos = cursos(state or {}, ci)

    lineas = [
        "RUTA ACADEMICA - REPORTE ACADEMICO",
        f"Estudiante: {nombre_u}" + (f" ({correo_u})" if correo_u else ""),
        f"Aprobadas: {stats.get('taken', 0)}/{stats.get('total', len(lista_cursos))} | "
        f"Creditos: {stats.get('creditsTaken', 0)}/{stats.get('credits', 0)} | "
        f"Avance: {round(float(stats.get('pct', 0)) * 100, 1)}%",
        "-" * 88,
    ]
    for c in lista_cursos:
        key = c.get("key") or ""
        est = statuses_eval.get(key, "blocked")
        g_info = grades_eval.get(key) or {}
        avg_txt = f" | Prom: {g_info['avg']}" if g_info.get("avg") is not None else ""
        lineas.append(f"[S{c.get('semester') or '-'}] {key} - {c.get('name') or key} -> {est.upper()}{avg_txt}")

    envueltas = []
    for l in lineas:
        envueltas.extend(_wrap_pdf_line(l, 88))
    paginas = [envueltas[i:i + 46] for i in range(0, max(1, len(envueltas)), 46)]

    objetos, page_obj_ids, content_objs = [], [], []
    next_id = 4
    for pagina_lineas in paginas:
        page_id, content_id = next_id, next_id + 1
        next_id += 2
        page_obj_ids.append(page_id)
        ops = ["BT", "/F1 10 Tf", "45 755 Td", "15 TL"]
        for idx, l in enumerate(pagina_lineas):
            ops.append(f"{'' if idx == 0 else 'T* '}({_escape_pdf_text(l)}) Tj")
        ops.append("ET")
        stream_bytes = ("\n".join(ops) + "\n").encode("latin-1", errors="replace")
        content_objs.append((content_id, b"<< /Length " + str(len(stream_bytes)).encode("ascii") + b" >>\nstream\n" + stream_bytes + b"endstream"))
        objetos.append((page_id, f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Resources << /Font << /F1 3 0 R >> >> /Contents {content_id} 0 R >>".encode("ascii")))

    kids_str = " ".join(f"{pid} 0 R" for pid in page_obj_ids)
    todos = sorted([
        (1, b"<< /Type /Catalog /Pages 2 0 R >>"),
        (2, f"<< /Type /Pages /Kids [{kids_str}] /Count {len(page_obj_ids)} >>".encode("ascii")),
        (3, b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>"),
    ] + objetos + content_objs, key=lambda x: x[0])

    pdf = bytearray(b"%PDF-1.4\n")
    offsets = {0: 0}
    for obj_id, body in todos:
        offsets[obj_id] = len(pdf)
        pdf.extend(f"{obj_id} 0 obj\n".encode("ascii") + body + b"\nendobj\n")
    xref_pos = len(pdf)
    max_obj = max(offsets.keys())
    pdf.extend(f"xref\n0 {max_obj + 1}\n0000000000 65535 f \n".encode("ascii"))
    for oid in range(1, max_obj + 1):
        pdf.extend(f"{offsets.get(oid, 0):010d} 00000 n \n".encode("ascii"))
    pdf.extend(f"trailer\n<< /Size {max_obj + 1} /Root 1 0 R >>\nstartxref\n{xref_pos}\n%%EOF\n".encode("ascii"))
    return bytes(pdf)


def estandarizar_plan_con_ia(texto_pdf: str, nombre_archivo: str = "", api_key: str = "") -> dict:
    """Convierte un PDF no estandarizado al formato estándar de Ruta Académica o informa qué le hace falta."""
    texto = str(texto_pdf or "").strip()
    if len(texto) < 60:
        return {
            "estandarizable": False,
            "faltantes": [
                "El PDF no contiene texto seleccionable suficiente (posiblemente está escaneado como imagen).",
                "Se requiere un PDF con texto seleccionable que incluya semestres, códigos o nombres de asignaturas."
            ],
            "courses": []
        }

    clave = (api_key or GEMINI_API_KEY).strip()
    if not clave:
        return {
            "estandarizable": False,
            "faltantes": [
                "El PDF no sigue la tabla estándar de Ruta Académica (columnas CÓDIGO, ASIGNATURA, REQUISITO, CR, HORAS).",
                "No se pudo activar la estandarización automática porque falta configurar GEMINI_API_KEY en el servidor."
            ],
            "courses": []
        }

    prompt = (
        "Eres un validador y estandarizador estricto de planes de estudio universitarios para el sistema Ruta Académica.\n"
        "Analiza el texto extraído de un PDF que NO sigue la plantilla estándar y decide si contiene los datos mínimos "
        "para reconstruir un plan de estudios válido.\n\n"
        "REQUISITOS MÍNIMOS DEL ESTÁNDAR:\n"
        "1. Lista clara de asignaturas con su nombre real.\n"
        "2. Organización por semestres, periodos, ciclos o niveles (1 a 12).\n"
        "3. Códigos de asignatura (si faltan códigos explícitos pero existen nombres y semestres claros, indica en advertencias; "
        "si no hay asignaturas reales o no se distingue a qué semestre pertenece cada materia, marca estandarizable=false).\n"
        "4. Nunca inventes materias, créditos ni prerrequisitos que no aparezcan en el texto.\n\n"
        "Devuelve ÚNICAMENTE un JSON válido (sin markdown ni texto adicional) con esta estructura exacta:\n"
        "{\n"
        "  \"estandarizable\": true o false,\n"
        "  \"title\": \"Nombre de la carrera\",\n"
        "  \"planCode\": \"Código del plan o vacío\",\n"
        "  \"faltantes\": [\"Lista exacta de lo que le falta al documento si estandarizable es false\"],\n"
        "  \"warnings\": [\"Advertencias menores si faltaron datos opcionales como horas o algunos créditos\"],\n"
        "  \"courses\": [\n"
        "    {\"code\": \"MTM0108\", \"name\": \"Matemática Básica\", \"semester\": 1, \"credits\": 4, \"hours\": 180, \"prereqs\": [\"COD1\"]}\n"
        "  ]\n"
        "}\n\n"
        f"Archivo: {nombre_archivo or 'plan.pdf'}\n"
        f"TEXTO EXTRAÍDO DEL PDF:\n{texto[:45000]}"
    )

    payload = {
        "contents": [{"role": "user", "parts": [{"text": prompt}]}],
        "generationConfig": {"temperature": 0.1, "maxOutputTokens": 8192, "responseMimeType": "application/json"},
    }
    try:
        body = _llamar_gemini_con_respaldo(clave, payload, timeout=45)
        partes = (body.get("candidates") or [{}])[0].get("content", {}).get("parts") or []
        raw_json = "".join(p.get("text", "") for p in partes).strip()
        raw_json = re.sub(r"^```(?:json)?\s*|\s*```$", "", raw_json, flags=re.IGNORECASE).strip()
        data = json.loads(raw_json)
    except Exception as e:
        return {
            "estandarizable": False,
            "faltantes": [
                "El PDF no sigue el formato estándar de columnas (CÓDIGO, ASIGNATURA, REQUISITO, CR, HORAS).",
                f"No se pudo completar la estandarización automática ({str(e)[:140]})."
            ],
            "courses": []
        }

    faltantes = [str(x).strip() for x in (data.get("faltantes") or []) if str(x).strip()]
    warnings = [str(x).strip() for x in (data.get("warnings") or []) if str(x).strip()]
    raw_courses = data.get("courses") if isinstance(data.get("courses"), list) else []

    if not data.get("estandarizable") or not raw_courses:
        if not faltantes:
            faltantes = [
                "No se encontraron asignaturas estructuradas con semestre y nombre.",
                "El documento debe incluir al menos: semestre/periodo, código, nombre de asignatura y requisitos."
            ]
        return {"estandarizable": False, "faltantes": faltantes, "courses": []}

    cursos_limpios = []
    vistos = set()
    sin_semestre = 0
    for idx, c in enumerate(raw_courses, 1):
        if not isinstance(c, dict):
            continue
        nombre = " ".join(str(c.get("name") or "").split())
        if not nombre:
            continue
        try:
            sem = int(c.get("semester"))
        except (TypeError, ValueError):
            sin_semestre += 1
            continue
        if not (1 <= sem <= 12):
            sin_semestre += 1
            continue

        code_raw = re.sub(r"\s+", "", str(c.get("code") or "")).upper()
        if not code_raw:
            code_raw = f"MAT{sem:02d}{idx:02d}"
        key = re.sub(r"[\s\-._]", "", code_raw)
        if key in vistos:
            continue
        vistos.add(key)

        cr = c.get("credits")
        try:
            cr = float(cr) if cr is not None and str(cr).strip() != "" else None
            if cr is not None and not (0 < cr <= 30):
                cr = None
        except (TypeError, ValueError):
            cr = None

        hrs = c.get("hours")
        try:
            hrs = int(round(float(hrs))) if hrs is not None and str(hrs).strip() != "" else None
            if hrs is not None and not (0 < hrs <= 1000):
                hrs = None
        except (TypeError, ValueError):
            hrs = None

        prereqs = []
        for pr in (c.get("prereqs") or []):
            pk = re.sub(r"[\s\-._]", "", str(pr or "").upper())
            if pk and pk != key and pk not in prereqs:
                prereqs.append(pk)

        cursos_limpios.append({
            "key": key,
            "code": code_raw,
            "name": nombre,
            "credits": cr,
            "hours": hrs,
            "semester": sem,
            "prereqs": prereqs,
            "coreqs": [],
            "relation": "",
            "sourceIndex": idx,
        })

    if not cursos_limpios:
        faltantes.append("Las materias detectadas no tenían un semestre válido (1 a 12) o nombre legible.")
        return {"estandarizable": False, "faltantes": faltantes, "courses": []}

    if sin_semestre:
        warnings.append(f"Se omitieron {sin_semestre} fila(s) porque no indicaban un semestre válido.")
    warnings.insert(0, "Plan convertido automáticamente al formato estándar de Ruta Académica a partir de un PDF no estandarizado.")

    return {
        "estandarizable": True,
        "title": str(data.get("title") or "").strip(),
        "planCode": str(data.get("planCode") or "").strip(),
        "courses": cursos_limpios,
        "semestersDetected": True,
        "warnings": warnings,
        "format": "ai-standardized",
        "strict": True,
    }
