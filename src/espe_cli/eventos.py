"""Selección de revisiones e instancias explícitas dentro de un único ICS.

El UID identifica el conjunto y RECURRENCE-ID la fecha original de una instancia.
ESPE-CLI no expande RRULE. Usa únicamente DTSTART, fechas simples de RDATE e
instancias explícitas, con preferencia de EXDATE sobre las inclusiones.
"""

from collections import defaultdict
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

from icalendar import Event
from icalendar.prop import vDDDLists, vDDDTypes, vInt

PROPIEDADES_SERIE = ("RRULE", "RDATE", "EXDATE")


@dataclass
class AvisosEventos:
    """Contadores de la consulta sin títulos, identificadores ni rutas."""

    invalidos: int = 0
    fechas_invalidas: int = 0
    cancelados: int = 0
    duplicados: int = 0
    anteriores: int = 0
    ambiguos: int = 0
    series_incompletas: int = 0
    excluidos: int = 0

    @property
    def incompleto(self) -> bool:
        return bool(
            self.invalidos or self.fechas_invalidas or self.ambiguos or self.series_incompletas
        )


@dataclass(frozen=True)
class EventoVigente:
    """Un componente académico y sus fechas explícitas tras aplicar excepciones."""

    evento: Event
    fechas: list[date]
    recurrente: bool


def _propiedades(evento: Event, nombre: str) -> list:
    valor = evento.get(nombre, [])
    return valor if isinstance(valor, list) else [valor]


def cantidad_fechas(evento: Event, nombre: str) -> int:
    """Cuenta las referencias antes de descartar revisiones o duplicados."""
    return sum(
        len(grupo.dts) for grupo in _propiedades(evento, nombre)
        if isinstance(grupo, vDDDLists)
    )


def _fecha(propiedad, zona: ZoneInfo, parametros=None) -> date | None:
    """Distingue días, horas flotantes e instantes convertidos a Ecuador."""
    if not isinstance(propiedad, vDDDTypes):
        return None
    fecha = propiedad.dt
    parametros = parametros if parametros is not None else propiedad.params
    tipo = str(parametros.get("VALUE", "")).upper()
    if isinstance(fecha, datetime):
        if tipo not in ("", "DATE-TIME"):
            return None
        if fecha.tzinfo is None:
            return None if "TZID" in parametros else fecha
        try:
            return fecha.astimezone(zona)
        except (ValueError, OverflowError):
            return None
    if isinstance(fecha, date) and tipo in ("", "DATE") and "TZID" not in parametros:
        return fecha
    return None


def _compatibles(primera: date, otra: date) -> bool:
    if isinstance(primera, datetime) and isinstance(otra, datetime):
        return (primera.tzinfo is None) == (otra.tzinfo is None)
    return not isinstance(primera, datetime) and not isinstance(otra, datetime)


def _modificacion(evento: Event, con_metodo: bool) -> datetime | None:
    # Con METHOD, DTSTAMP puede fechar el mensaje en lugar de la revisión.
    marca = evento.get("LAST-MODIFIED")
    if marca is None and not con_metodo:
        marca = evento.get("DTSTAMP")
    if not isinstance(marca, vDDDTypes) or "TZID" in marca.params:
        return None
    if str(marca.params.get("VALUE", "DATE-TIME")).upper() != "DATE-TIME":
        return None
    fecha = marca.dt
    if isinstance(fecha, datetime) and fecha.utcoffset() == timedelta(0):
        return fecha
    return None


def _sin_duplicados(candidatas: list[Event], avisos: AvisosEventos) -> list[Event]:
    """Compara componentes completos solo cuando coinciden identidad y secuencia."""
    vistas = set()
    unicas = []
    for evento in candidatas:
        # Al serializar, icalendar puede omitir líneas que no logró interpretar.
        if not evento.errors:
            contenido = evento.to_ical()
            if contenido in vistas:
                avisos.duplicados += 1
                continue
            vistas.add(contenido)
        unicas.append(evento)
    return unicas


def _vigente(
    grupo: list[Event], con_metodo: bool, avisos: AvisosEventos
) -> Event | None:
    """Elige una revisión solo con datos comparables. Luego aplica su estado."""
    por_secuencia: dict[int, list[Event]] = defaultdict(list)
    for evento in grupo:
        secuencia = evento.get("SEQUENCE")
        if secuencia is None:
            secuencia = 0
        elif not isinstance(secuencia, vInt) or not 0 <= secuencia <= 2_147_483_647:
            if len(grupo) > 1:
                avisos.ambiguos += 1
            else:
                avisos.invalidos += 1
            return None
        por_secuencia[secuencia].append(evento)

    candidatas = por_secuencia[max(por_secuencia)]
    avisos.anteriores += len(grupo) - len(candidatas)
    if len(candidatas) > 1:
        candidatas = _sin_duplicados(candidatas, avisos)
    if len(candidatas) > 1:
        por_fecha: dict[datetime, list[Event]] = defaultdict(list)
        for evento in candidatas:
            marca = _modificacion(evento, con_metodo)
            if marca is None:
                avisos.ambiguos += 1
                return None
            por_fecha[marca].append(evento)
        recientes = por_fecha[max(por_fecha)]
        avisos.anteriores += len(candidatas) - len(recientes)
        if len(recientes) != 1:
            avisos.ambiguos += 1
            return None
        candidatas = recientes

    vigente = candidatas[0]
    estado = vigente.get("STATUS", "CONFIRMED")
    if isinstance(estado, str) and estado.upper() == "CANCELLED":
        avisos.cancelados += 1
        return None
    if not isinstance(estado, str) or estado.upper() not in ("CONFIRMED", "TENTATIVE"):
        avisos.invalidos += 1
        return None
    return vigente


def _inicio(evento: Event, zona: ZoneInfo, avisos: AvisosEventos) -> date | None:
    resumen = evento.get("SUMMARY")
    if not isinstance(resumen, str) or not resumen.strip():
        avisos.invalidos += 1
        return None
    if not resumen.strip().casefold().startswith("vencimiento de "):
        return None
    inicio = _fecha(evento.get("DTSTART"), zona)
    if inicio is None:
        avisos.fechas_invalidas += 1
        return None
    # Las propiedades de serie se validan por separado para poder conservar
    # fechas explícitas fiables aunque no se pueda interpretar una inclusión.
    if any(campo not in PROPIEDADES_SERIE for campo, _ in evento.errors):
        avisos.invalidos += 1
        return None
    return inicio


def _fechas_explicitas(
    evento: Event, nombre: str, zona: ZoneInfo
) -> Iterator[date | None]:
    for grupo in _propiedades(evento, nombre):
        if not isinstance(grupo, vDDDLists):
            yield None
            continue
        for valor in grupo.dts:
            yield _fecha(valor, zona, grupo.params)


def _inclusiones(
    base: Event, inicio: date, zona: ZoneInfo, avisos: AvisosEventos
) -> tuple[set[date], bool]:
    fechas = {inicio}
    incompleta = "RRULE" in base
    for fecha in _fechas_explicitas(base, "RDATE", zona):
        if fecha is None or not _compatibles(inicio, fecha):
            incompleta = True
        elif fecha in fechas:
            avisos.duplicados += 1
        else:
            fechas.add(fecha)
    return fechas, incompleta


def _serie(
    grupo: list[Event], zona: ZoneInfo, con_metodo: bool, avisos: AvisosEventos
) -> Iterator[EventoVigente]:
    principales = []
    instancias: dict[date, list[Event]] = defaultdict(list)
    for evento in grupo:
        if "RECURRENCE-ID" not in evento:
            principales.append(evento)
            continue
        propiedad = evento["RECURRENCE-ID"]
        original = _fecha(propiedad, zona)
        if original is None or "RANGE" in propiedad.params:
            # Una excepción cuyo alcance se desconoce podría cancelar la serie.
            avisos.series_incompletas += 1
            return
        instancias[original].append(evento)

    exclusiones = set()
    # Sin el componente principal solo conocemos las excepciones incluidas en el ICS.
    incompleta = not principales
    if principales:
        base = _vigente(principales, con_metodo, avisos)
        if base is None:
            return
        recurrente = bool(instancias) or any(k in base for k in PROPIEDADES_SERIE)
        inicio = _inicio(base, zona, avisos)
        if not recurrente:
            if inicio is not None:
                yield EventoVigente(base, [inicio], False)
            return

        incompleta = "RRULE" in base
        for fecha in _fechas_explicitas(base, "EXDATE", zona):
            if fecha is None or (inicio is not None and not _compatibles(inicio, fecha)):
                avisos.series_incompletas += 1
                return
            exclusiones.add(fecha)
        if inicio is not None:
            if any(not _compatibles(inicio, original) for original in instancias):
                avisos.series_incompletas += 1
                return
            fechas, incompleta = _inclusiones(base, inicio, zona, avisos)
            # Una excepción sustituye a la fecha original, incluso si resulta
            # cancelada o ambigua. Nunca se recupera la fecha vieja por defecto.
            avisos.excluidos += len(exclusiones.intersection(fechas.union(instancias)))
            fechas.difference_update(exclusiones, instancias)
            if fechas:
                yield EventoVigente(base, list(fechas), True)

    for original, revisiones in instancias.items():
        # EXDATE ya quitó la fecha de la serie. RECURRENCE-ID identifica
        # la instancia original incluso cuando la revisión cambia su inicio.
        vigente = _vigente(revisiones, con_metodo, avisos)
        if vigente is None:
            continue
        if any(k in vigente for k in PROPIEDADES_SERIE):
            incompleta = True
            continue
        inicio = _inicio(vigente, zona, avisos)
        if inicio is None:
            continue
        if not _compatibles(original, inicio):
            avisos.fechas_invalidas += 1
        elif inicio == original and original in exclusiones:
            # ESPE-CLI no reactiva una fecha excluida sin un traslado inequívoco.
            avisos.ambiguos += 1
        else:
            yield EventoVigente(vigente, [inicio], True)
    if incompleta:
        avisos.series_incompletas += 1


def eventos_vigentes(
    eventos: list[Event], zona: ZoneInfo, con_metodo: bool, avisos: AvisosEventos
) -> Iterator[EventoVigente]:
    """Agrupa por UID exacto en memoria. Cada evento sin UID es independiente."""
    grupos: dict[str | int, list[Event]] = defaultdict(list)
    ambiguos = set()
    for indice, evento in enumerate(eventos):
        uid = evento.get("UID", "")
        if not isinstance(uid, str):
            # Una cancelación con varios UID no permite decidir a cuál afecta.
            if isinstance(uid, list):
                ambiguos.update(valor for valor in uid if isinstance(valor, str))
            avisos.ambiguos += 1
            continue
        grupos[uid if uid.strip() else indice].append(evento)
    for clave, grupo in grupos.items():
        if clave not in ambiguos:
            yield from _serie(grupo, zona, con_metodo, avisos)
