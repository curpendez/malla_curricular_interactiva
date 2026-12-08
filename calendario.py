from datetime import datetime, timedelta
from urllib.parse import parse_qs
import calendar

DIAS = [
    "Lunes", "Martes", "Miércoles",
    "Jueves", "Viernes", "Sábado", "Domingo"
]

MESES = [
    "Enero", "Febrero", "Marzo", "Abril",
    "Mayo", "Junio", "Julio", "Agosto",
    "Septiembre", "Octubre", "Noviembre", "Diciembre"
]

COLORES = [
    "#E0F5EC",
    "#EAE3FA",
    "#FCE8D5",
    "#DDEBFA",
    "#FBE2EB",
    "#FFF2CC"
]


def generar_mes(anio, mes):
    semanas = calendar.Calendar(
        firstweekday=0
    ).monthdatescalendar(anio, mes)

    hoy = datetime.now().date()

    return [
        [
            {
                "dia": fecha.day,
                "fecha": fecha.isoformat(),
                "mes_actual": fecha.month == mes,
                "hoy": fecha == hoy
            }
            for fecha in semana
        ]
        for semana in semanas
    ]


def generar_semana(fecha):
    lunes = fecha - timedelta(days=fecha.weekday())
    hoy = datetime.now().date()

    return [
        {
            "nombre": DIAS[i],
            "dia": (lunes + timedelta(days=i)).day,
            "fecha": (lunes + timedelta(days=i)).isoformat(),
            "hoy": (lunes + timedelta(days=i)) == hoy
        }
        for i in range(7)
    ]


def generar_horas(inicio=7, fin=22):
    return [
        f"{hora:02d}:00"
        for hora in range(inicio, fin + 1)
    ]


def color_materia(nombre):
    texto = str(nombre or "Materia")
    indice = sum(ord(letra) for letra in texto)
    return COLORES[indice % len(COLORES)]


def normalizar_dia(dia):
    if isinstance(dia, int) and 0 <= dia <= 6:
        return DIAS[dia]

    texto = str(dia or "").strip().lower()

    if texto.isdigit() and 0 <= int(texto) <= 6:
        return DIAS[int(texto)]

    for nombre in DIAS:
        if texto in (nombre.lower(), nombre[:3].lower()):
            return nombre

    equivalencias = {
        "miercoles": "Miércoles",
        "sabado": "Sábado",
        "mie": "Miércoles",
        "sab": "Sábado"
    }

    return equivalencias.get(texto)


def hora_minutos(hora):
    try:
        valor = datetime.strptime(str(hora).strip(), "%H:%M")
        return valor.hour * 60 + valor.minute
    except (ValueError, TypeError, AttributeError):
        return None


def organizar_horario(eventos):
    horario = {dia: [] for dia in DIAS}

    for evento in (eventos or []):
        if not isinstance(evento, dict):
            continue

        dia = normalizar_dia(evento.get("day"))
        if dia not in horario:
            continue

        inicio = hora_minutos(evento.get("start"))
        fin = hora_minutos(evento.get("end"))
        if inicio is None or fin is None or fin <= inicio:
            continue

        nombre = evento.get("title") or "Materia"

        horario[dia].append({
            "id": evento.get("id"),
            "key": evento.get("key"),
            "nombre": nombre,
            "inicio": evento.get("start"),
            "fin": evento.get("end"),
            "inicio_min": inicio,
            "fin_min": fin,
            "aula": evento.get("room", ""),
            "docente": evento.get("teacher", ""),
            "carrera": evento.get("career"),
            "planId": evento.get("planId"),
            "semestre": evento.get("semester"),
            "color": color_materia(nombre)
        })

    for dia in DIAS:
        horario[dia].sort(
            key=lambda materia: materia["inicio_min"]
        )

    return horario


def detectar_conflictos(horario):
    conflictos = []

    for dia, materias in horario.items():
        for i in range(len(materias)):
            for j in range(i + 1, len(materias)):
                a = materias[i]
                b = materias[j]

                if (
                    a["inicio_min"] < b["fin_min"]
                    and b["inicio_min"] < a["fin_min"]
                ):
                    conflictos.append({
                        "dia": dia,
                        "materia_1": a["nombre"],
                        "materia_2": b["nombre"],
                        "id_1": a["id"],
                        "id_2": b["id"]
                    })

    return conflictos


def _resolver_fecha(fecha_texto=None, query_string=None):
    candidata = (fecha_texto or "").strip()
    if not candidata and query_string:
        params = parse_qs(query_string)
        candidata = (params.get("fecha") or [""])[0].strip()

    if candidata:
        try:
            return datetime.strptime(candidata[:10], "%Y-%m-%d").date()
        except ValueError:
            pass

    return datetime.now().date()


def obtener_calendario(estado, fecha_texto=None, query_string=None):
    estado_dict = estado if isinstance(estado, dict) else {}
    fecha = _resolver_fecha(fecha_texto=fecha_texto, query_string=query_string)

    eventos = estado_dict.get("events") or []
    horario = organizar_horario(eventos)

    return {
        "fecha": fecha.isoformat(),
        "mes": MESES[fecha.month - 1],
        "anio": fecha.year,
        "calendario_mensual": generar_mes(fecha.year, fecha.month),
        "calendario_semanal": generar_semana(fecha),
        "horas": generar_horas(),
        "horario": horario,
        "conflictos": detectar_conflictos(horario)
    }