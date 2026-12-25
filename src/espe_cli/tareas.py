import re
import stat
import sys
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from pathlib import Path
from unicodedata import combining, normalize
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from icalendar import Calendar, Event
from icalendar.prop import vCategory

from .errores import ErrorOperacion
from .rutas import ErrorRuta, validar_ruta_local
from .textos import preparar_texto_terminal

ZONA_ECUADOR = "America/Guayaquil"
PATRON_CODIGO_MATERIA = re.compile(r"(?:[0-9]{6}_)?[0-9]{5}")
BYTES_POR_MIB = 1024 * 1024
MAX_BYTES_ICS = 10 * BYTES_POR_MIB
MAX_EVENTOS_ICS = 10_000
MAX_CARACTERES_TITULO = 1_000
MAX_CARACTERES_UID = 512
MAX_CATEGORIAS_POR_EVENTO = 100
DELIMITADOR_ICS = re.compile(r"^(BEGIN|END):([^\r\n]*)", re.IGNORECASE | re.MULTILINE)


class ErrorValidacionICS(ValueError):
    """Rechazo del calendario con un mensaje seguro para mostrar en la CLI."""


def obtener_zona() -> ZoneInfo:
    """Exige la hora de Ecuador continental incluso si el equipo usa otra zona."""
    try:
        return ZoneInfo(ZONA_ECUADOR)
    except ZoneInfoNotFoundError as error:
        raise ErrorOperacion(
            "No se encontró la zona horaria de Ecuador. Revisa la instalación de tzdata."
        ) from error


@dataclass(frozen=True)
class Vencimiento:
    dia: date
    hora: time | None
    titulo: str
    codigos_materia: tuple[str, ...]
    uid: str = ""

    @property
    def nrcs(self) -> tuple[str, ...]:
        return tuple(sorted({codigo.rsplit("_", 1)[-1] for codigo in self.codigos_materia}))

    def nombres_materias(self, nombres_por_codigo: dict[str, str]) -> tuple[str, ...]:
        nombres = (
            nombres_por_codigo.get(codigo) or nombres_por_codigo.get(codigo.rsplit("_", 1)[-1])
            for codigo in self.codigos_materia
        )
        return tuple(dict.fromkeys(nombre for nombre in nombres if nombre))


def uid_utilizable(uid: str) -> bool:
    """Un ID debe poder mostrarse y copiarse sin recortarlo ni sustituir caracteres."""
    return bool(uid) and uid.isprintable() and uid == uid.strip()


def normalizar_nombre(nombre: str) -> str:
    descompuesto = normalize("NFD", nombre.casefold())
    sin_tildes = "".join(letra for letra in descompuesto if not combining(letra))
    return " ".join(sin_tildes.split())


def _validar_tamano(tamano: int) -> None:
    if tamano == 0:
        raise ErrorValidacionICS("El archivo de calendario está vacío.")
    if tamano > MAX_BYTES_ICS:
        raise ErrorValidacionICS(
            f"El calendario supera el límite de {MAX_BYTES_ICS / BYTES_POR_MIB:g} MiB "
            f"({MAX_BYTES_ICS} bytes)."
        )


def _leer_ics(archivo: Path) -> bytes:
    validar_ruta_local(archivo)
    try:
        datos = archivo.stat()
        if not stat.S_ISREG(datos.st_mode):
            raise ErrorValidacionICS("El calendario debe ser un archivo regular.")
        if archivo.suffix.lower() != ".ics":
            raise ErrorValidacionICS("El archivo seleccionado debe tener extensión .ics.")
        _validar_tamano(datos.st_size)

        # El archivo puede crecer tras stat(). Un byte extra distingue el límite del exceso.
        with archivo.open("rb") as entrada:
            contenido = entrada.read(MAX_BYTES_ICS + 1)
    except FileNotFoundError as error:
        raise ErrorRuta(
            "No se pudo leer el calendario. No se encontró el archivo. "
            'Revisa la ruta o elige otro con espe calendario usar "ruta.ics".'
        ) from error
    except NotADirectoryError as error:
        raise ErrorRuta("La ruta del calendario usa un archivo como directorio.") from error
    except PermissionError as error:
        raise ErrorRuta("No se dispone de permisos para leer el calendario.") from error
    except OSError as error:
        raise ErrorRuta("Falló la lectura del calendario. Comprueba el archivo.") from error
    _validar_tamano(len(contenido))
    return contenido


def _validar_campos(evento: Event) -> None:
    if len(str(evento.get("SUMMARY", ""))) > MAX_CARACTERES_TITULO:
        raise ErrorValidacionICS(
            f"El título de un evento supera el límite de {MAX_CARACTERES_TITULO} caracteres."
        )
    if len(str(evento.get("UID", ""))) > MAX_CARACTERES_UID:
        raise ErrorValidacionICS(
            f"El UID de un evento supera el límite de {MAX_CARACTERES_UID} caracteres."
        )

    # evento.categories fusiona propiedades repetidas antes de poder medirlas.
    grupos = evento.get("CATEGORIES", [])
    if not isinstance(grupos, list):
        grupos = [grupos]
    cantidad = 0
    for grupo in grupos:
        if not isinstance(grupo, vCategory):
            raise ErrorValidacionICS("Las categorías del calendario no son válidas.")
        cantidad += len(grupo.cats)
        if cantidad > MAX_CATEGORIAS_POR_EVENTO:
            raise ErrorValidacionICS(
                f"Un evento supera el límite de {MAX_CATEGORIAS_POR_EVENTO} categorías."
            )


def _interpretar_ics(contenido: bytes) -> Calendar:
    # icalendar puede sustituir bytes ilegibles y aceptar cierres de otro componente.
    try:
        texto = contenido.decode("utf-8-sig")
    except UnicodeDecodeError as error:
        raise ErrorValidacionICS("El calendario debe estar codificado en UTF-8.") from error

    estructura = "El archivo no contiene un calendario .ics válido. Expórtalo de nuevo."
    abiertos = []
    for marca in DELIMITADOR_ICS.finditer(texto):
        tipo, nombre = marca[1].upper(), marca[2].upper()
        if tipo == "BEGIN":
            if not nombre or (not abiertos and nombre != "VCALENDAR"):
                raise ErrorValidacionICS(estructura)
            if abiertos and nombre == "VCALENDAR":
                raise ErrorValidacionICS(estructura)
            if nombre == "VEVENT" and abiertos != ["VCALENDAR"]:
                raise ErrorValidacionICS(estructura)
            abiertos.append(nombre)
        elif not abiertos or abiertos.pop() != nombre:
            raise ErrorValidacionICS(estructura)
    if abiertos:
        raise ErrorValidacionICS(estructura)

    try:
        calendario = Calendar.from_ical(texto)
    except (ValueError, TypeError, OverflowError) as error:
        raise ErrorValidacionICS(estructura) from error
    if not isinstance(calendario, Calendar) or calendario.errors:
        raise ErrorValidacionICS(estructura)
    return calendario


def _cargar_calendario_validado(archivo: Path) -> tuple[Calendar, list[Event]]:
    calendario = _interpretar_ics(_leer_ics(archivo))

    # icalendar ya construyó el calendario. Reutiliza la lista de todos los VEVENT.
    eventos = calendario.events
    if len(eventos) > MAX_EVENTOS_ICS:
        raise ErrorValidacionICS(
            f"El calendario supera el límite de {MAX_EVENTOS_ICS} eventos."
        )
    for evento in eventos:
        _validar_campos(evento)
    return calendario, eventos


def cargar_calendario(archivo: Path) -> Calendar:
    calendario, _ = _cargar_calendario_validado(archivo)
    return calendario


def leer_vencimientos(
    archivo: Path, zona: ZoneInfo
) -> tuple[list[Vencimiento], int]:
    _, eventos = _cargar_calendario_validado(archivo)
    vencimientos = []
    omitidos = 0
    for evento in eventos:
        resumen = evento.get("SUMMARY")
        if not isinstance(resumen, str) or not resumen.strip():
            omitidos += 1
            continue
        titulo = resumen.strip()
        if not titulo.casefold().startswith("vencimiento de "):
            continue

        # icalendar conserva errores de propiedades en VEVENT sin rechazar todo el ICS.
        if evento.errors:
            omitidos += 1
            continue
        propiedad_fecha = evento.get("DTSTART")
        try:
            fecha = getattr(propiedad_fecha, "dt", None)
            if isinstance(fecha, datetime) and fecha.tzinfo is not None:
                fecha = fecha.astimezone(zona)
        except (ValueError, OverflowError):
            omitidos += 1
            continue

        if isinstance(fecha, datetime):
            if fecha.tzinfo is None and "TZID" in propiedad_fecha.params:
                omitidos += 1
                continue
            dia, hora = fecha.date(), fecha.time()
        elif isinstance(fecha, date):
            dia, hora = fecha, None
        else:
            omitidos += 1
            continue

        categorias = (texto.strip() for texto in evento.categories)
        codigos_materia = tuple(
            sorted({codigo for codigo in categorias if PATRON_CODIGO_MATERIA.fullmatch(codigo)})
        )
        uid = evento.get("UID", "")
        identificador = str(uid) if isinstance(uid, str) else ""
        vencimientos.append(Vencimiento(dia, hora, titulo, codigos_materia, identificador))

    vencimientos.sort(key=lambda entrega: (entrega.dia, entrega.hora or time.min))
    return vencimientos, omitidos


def consultar_vencimientos(
    archivo: Path, zona: ZoneInfo
) -> tuple[list[Vencimiento], int] | None:
    try:
        return leer_vencimientos(archivo, zona)
    except (ErrorValidacionICS, ErrorRuta) as error:
        print(preparar_texto_terminal(str(error)), file=sys.stderr)
    return None


def imprimir_vencimientos(
    vencimientos: list[Vencimiento],
    nombres_materias: dict[str, str],
    estados: dict[str, str] | None = None,
) -> None:
    for entrega in vencimientos:
        hora = entrega.hora.strftime("%H:%M") if entrega.hora is not None else "sin hora"
        nrcs = ", ".join(entrega.nrcs)
        materia_texto = f"  [NRC {nrcs}]" if nrcs else ""
        nombres = " / ".join(
            preparar_texto_terminal(nombre)
            for nombre in entrega.nombres_materias(nombres_materias)
        )
        nombre_texto = f"  {nombres}" if nombres else ""
        titulo = preparar_texto_terminal(entrega.titulo)
        linea = f"{entrega.dia:%d/%m/%Y}  {hora}  {titulo}{nombre_texto}{materia_texto}"
        if estados is not None:
            if uid_utilizable(entrega.uid):
                estado = preparar_texto_terminal(estados.get(entrega.uid, "sin registrar"))
                linea += f"  [Estado local: {estado} | ID: {entrega.uid}]"
            else:
                motivo = "ID no utilizable" if entrega.uid else "sin ID"
                linea += f"  [Estado local: no disponible | {motivo}]"
        print(linea)


def informar_omisiones(omitidos: int) -> None:
    if omitidos:
        print(
            f"Eventos omitidos por datos incompletos o inválidos: {omitidos}. "
            "Revisa el calendario.",
            file=sys.stderr,
        )


def mostrar_vencimientos(
    archivo: Path,
    semana: bool,
    *,
    proximos: int | None = None,
    materia: str | None = None,
    nombres_materias: dict[str, str] | None = None,
    estados: dict[str, str] | None = None,
    pendientes: bool = False,
) -> int:
    zona = obtener_zona()
    consulta = consultar_vencimientos(archivo, zona)
    if consulta is None:
        return 1
    vencimientos, omitidos = consulta

    if pendientes:
        estados = estados or {}
        seleccionados = []
        sin_id = 0
        for entrega in vencimientos:
            if not uid_utilizable(entrega.uid):
                sin_id += 1
            elif estados.get(entrega.uid) == "pendiente":
                seleccionados.append(entrega)
        if sin_id:
            print(
                f"Vencimientos omitidos por falta de un ID utilizable: {sin_id}",
                file=sys.stderr,
            )
        vencimientos = seleccionados

    nombres_materias = nombres_materias or {}
    if materia is not None and PATRON_CODIGO_MATERIA.fullmatch(materia):
        vencimientos = [
            entrega
            for entrega in vencimientos
            if materia in entrega.codigos_materia or materia in entrega.nrcs
        ]
    elif materia is not None:
        nombre_buscado = normalizar_nombre(materia)
        vencimientos = [
            entrega
            for entrega in vencimientos
            if any(
                normalizar_nombre(nombre) == nombre_buscado
                for nombre in entrega.nombres_materias(nombres_materias)
            )
        ]

    if semana:
        hoy = datetime.now(zona).date()
        lunes = hoy - timedelta(days=hoy.weekday())
        proximo_lunes = lunes + timedelta(days=7)
        vencimientos = [
            entrega for entrega in vencimientos if lunes <= entrega.dia < proximo_lunes
        ]
    elif proximos is not None:
        ahora = datetime.now(zona)
        hoy = ahora.date()
        hora_actual = ahora.time()
        vencimientos = [
            entrega
            for entrega in vencimientos
            if 0 <= (entrega.dia - hoy).days < proximos
            and (entrega.dia != hoy or entrega.hora is None or entrega.hora >= hora_actual)
        ]

    if vencimientos:
        print("Vencimientos de MiCampus (hora de Ecuador continental)")
        imprimir_vencimientos(vencimientos, nombres_materias, estados)
    elif omitidos:
        print("No hay vencimientos que mostrar entre los eventos válidos con estos filtros.")
    elif pendientes:
        print("No se encontraron tareas marcadas como pendientes con los filtros indicados.")
    elif materia is not None:
        materia_visible = preparar_texto_terminal(materia)
        print(
            f"No se encontraron vencimientos para la materia {materia_visible} "
            "con los filtros indicados."
        )
    elif semana:
        print("No se encontraron vencimientos para la semana actual.")
    elif proximos is not None:
        print("No se encontraron vencimientos para los días indicados.")
    else:
        print("No se encontraron vencimientos en el archivo.")

    informar_omisiones(omitidos)
    return 0


def mostrar_panel(archivo: Path, nombres_materias: dict[str, str]) -> int:
    zona = obtener_zona()
    consulta = consultar_vencimientos(archivo, zona)
    if consulta is None:
        return 1
    vencimientos, omitidos = consulta

    hoy = datetime.now(zona).date()
    manana = hoy + timedelta(days=1)
    ultimo_dia = hoy + timedelta(days=6)
    de_hoy = [entrega for entrega in vencimientos if entrega.dia == hoy]
    siguientes = [entrega for entrega in vencimientos if manana <= entrega.dia <= ultimo_dia]
    secciones = (
        (f"Hoy, {hoy:%d/%m/%Y}", de_hoy),
        (f"Del {manana:%d/%m/%Y} al {ultimo_dia:%d/%m/%Y}", siguientes),
    )

    print("ESPE-CLI | Vencimientos de MiCampus (hora de Ecuador continental)")
    for titulo, entregas in secciones:
        print(f"\n{titulo} ({len(entregas)})")
        if entregas:
            imprimir_vencimientos(entregas, nombres_materias)
        else:
            print("Sin vencimientos en el calendario exportado.")
    informar_omisiones(omitidos)
    return 0
