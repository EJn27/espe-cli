import argparse
import sys
import webbrowser
from importlib.metadata import version
from pathlib import Path
from typing import NoReturn

from .configuracion import (
    calendario_guardado,
    guardar_calendario,
    guardar_nombre_materia,
    leer_nombres_materias,
)
from .entregas import ESTADOS, leer_estados, marcar_entrega
from .errores import ErrorOperacion
from .exportacion import exportar_vencimientos
from .rutas import ErrorRuta
from .tareas import (
    PATRON_CODIGO_MATERIA,
    ErrorValidacionICS,
    mostrar_panel,
    mostrar_vencimientos,
)
from .textos import preparar_texto_terminal

URL_MICAMPUS = "https://micampus.espe.edu.ec/"


class AnalizadorCLI(argparse.ArgumentParser):
    """Protege los diagnósticos que argparse construye con argumentos externos."""

    def error(self, message: str) -> NoReturn:
        # argparse puede incluir rutas y valores privados en sus propios mensajes.
        self.error_uso(f"Argumentos no válidos. Consulta {self.prog} --help.")

    def error_uso(self, mensaje: str) -> NoReturn:
        super().error(preparar_texto_terminal(mensaje))


def abrir_micampus() -> int:
    try:
        abierto = webbrowser.open(URL_MICAMPUS, new=2)
    except (webbrowser.Error, OSError):
        abierto = False

    if abierto:
        print("Abriendo MiCampus en tu navegador.")
        return 0

    print(f"No se pudo abrir el navegador. Abre {URL_MICAMPUS}", file=sys.stderr)
    return 1


def usar_calendario(archivo: Path) -> int:
    try:
        ruta = guardar_calendario(archivo)
    except ErrorValidacionICS:
        raise
    except ValueError as error:
        raise ErrorOperacion("Calendario no válido. Revisa el archivo .ics.") from error

    print(f"Calendario guardado en la configuración: {preparar_texto_terminal(ruta.name)}")
    return 0


def nombrar_materia(codigo: str, nombre: str) -> int:
    guardar_nombre_materia(codigo, nombre)
    print(f"Nombre guardado para {codigo}: {preparar_texto_terminal(nombre)}")
    return 0


def resolver_calendario(archivo: Path | None, analizador: AnalizadorCLI) -> Path:
    archivo = archivo or calendario_guardado()
    if archivo is None:
        analizador.error_uso(
            'Elige un calendario con espe calendario usar "ruta.ics" o indica --archivo.'
        )
    return archivo


def preparar_consulta(
    archivo: Path | None, analizador: AnalizadorCLI, materia: str | None = None
) -> tuple[Path, dict[str, str]]:
    archivo = resolver_calendario(archivo, analizador)
    try:
        nombres_materias = leer_nombres_materias()
    except (OSError, UnicodeDecodeError) as error:
        mensaje = "No se pudieron leer los nombres guardados de las materias."
        if materia and not PATRON_CODIGO_MATERIA.fullmatch(materia):
            raise ErrorOperacion(f"{mensaje} Filtra por NRC.") from error
        print(f"{mensaje} Se usarán los códigos.", file=sys.stderr)
        nombres_materias = {}
    return archivo, nombres_materias


def principal() -> int:
    """Presenta únicamente diagnósticos controlados por la aplicación."""
    try:
        return _ejecutar()
    except (ErrorOperacion, ErrorRuta, ErrorValidacionICS) as error:
        print(preparar_texto_terminal(str(error)), file=sys.stderr)
        return 1


def _ejecutar() -> int:
    analizador = AnalizadorCLI(
        prog="espe",
        description="Asistente académico para estudiantes de la ESPE.",
    )
    analizador.add_argument(
        "--version",
        action="version",
        version=f"ESPE-CLI {preparar_texto_terminal(version('espe-cli'))}",
        help="Muestra la versión instalada.",
    )
    comandos = analizador.add_subparsers(dest="comando")
    comandos.add_parser("login", help="Abre el acceso oficial de MiCampus.")
    calendario = comandos.add_parser(
        "calendario", help="Configura el calendario local y los nombres de materias."
    )
    acciones_calendario = calendario.add_subparsers(dest="accion", required=True)
    usar = acciones_calendario.add_parser(
        "usar", help="Guarda la ruta del calendario habitual."
    )
    usar.add_argument("archivo", type=Path, help="Ruta al archivo .ics exportado.")
    nombrar = acciones_calendario.add_parser(
        "nombrar-materia", help="Guarda un nombre para un NRC o código con período."
    )
    nombrar.add_argument("codigo", type=str.strip, metavar="NRC")
    nombrar.add_argument("nombre", type=str.strip, help="Nombre que mostrará la CLI.")

    tareas = comandos.add_parser(
        "tareas", help="Lee vencimientos de un calendario de MiCampus."
    )
    tareas.add_argument(
        "--estados", action="store_true", help="Muestra el ID y el estado local de cada tarea."
    )
    tareas.add_argument(
        "--pendientes", action="store_true", help="Muestra las tareas que marcaste como pendientes."
    )
    entregas = comandos.add_parser(
        "entrega", help="Registra el estado de una tarea en este equipo."
    )
    acciones_entrega = entregas.add_subparsers(required=True)
    marcar = acciones_entrega.add_parser(
        "marcar",
        help="Cambia el estado local de una tarea.",
        epilog=(
            "Si el ID empieza por guion, escribe -- antes del ID. "
            "Coloca la opción --archivo antes del separador. "
            "Por ejemplo, espe entrega marcar --archivo clase.ics -- -tarea pendiente"
        ),
    )
    marcar.add_argument("id_evento", metavar="ID", help="ID de espe tareas --estados.")
    marcar.add_argument("estado", choices=ESTADOS)
    panel = comandos.add_parser(
        "dashboard", help="Resume los vencimientos de hoy y de los seis días siguientes."
    )
    exportar = comandos.add_parser(
        "exportar", help="Guarda todos los vencimientos del calendario en CSV o JSON."
    )
    exportar.add_argument("--formato", choices=("csv", "json"), required=True)
    exportar.add_argument(
        "--salida",
        type=Path,
        help="Destino del archivo. Por defecto, vencimientos.csv o vencimientos.json.",
    )
    for consulta in (tareas, panel, exportar, marcar):
        consulta.add_argument(
            "--archivo", type=Path, help="Lee este .ics en lugar del calendario guardado."
        )
    tareas.add_argument(
        "--materia",
        type=str.strip,
        metavar="NOMBRE_O_NRC",
        help="Filtra por nombre guardado, NRC (37824) o código con período (202651_37824).",
    )
    filtro_fechas = tareas.add_mutually_exclusive_group()
    filtro_fechas.add_argument(
        "--semana", action="store_true", help="Muestra la semana actual, de lunes a domingo."
    )
    filtro_fechas.add_argument(
        "--proximos",
        type=int,
        metavar="DÍAS",
        help="Muestra vencimientos desde ahora, contando hoy como el primer día.",
    )

    argumentos = analizador.parse_args()
    if argumentos.comando == "login":
        return abrir_micampus()
    if argumentos.comando == "calendario":
        if argumentos.accion == "nombrar-materia":
            return nombrar_materia(argumentos.codigo, argumentos.nombre)
        return usar_calendario(argumentos.archivo)
    if argumentos.comando == "dashboard":
        archivo, nombres_materias = preparar_consulta(argumentos.archivo, panel)
        return mostrar_panel(archivo, nombres_materias)
    if argumentos.comando == "exportar":
        archivo, nombres_materias = preparar_consulta(argumentos.archivo, exportar)
        salida = argumentos.salida or Path(f"vencimientos.{argumentos.formato}")
        return exportar_vencimientos(archivo, nombres_materias, argumentos.formato, salida)
    if argumentos.comando == "entrega":
        archivo = resolver_calendario(argumentos.archivo, marcar)
        return marcar_entrega(archivo, argumentos.id_evento, argumentos.estado)
    if argumentos.comando == "tareas":
        if argumentos.proximos is not None and argumentos.proximos < 1:
            tareas.error_uso("--proximos requiere un número de días mayor que cero.")
        if argumentos.materia == "":
            tareas.error_uso("--materia requiere un nombre, un NRC o un código con período.")
        archivo, nombres_materias = preparar_consulta(
            argumentos.archivo, tareas, argumentos.materia
        )
        estados = None
        if argumentos.estados or argumentos.pendientes:
            estados = leer_estados()
        return mostrar_vencimientos(
            archivo,
            argumentos.semana,
            proximos=argumentos.proximos,
            materia=argumentos.materia,
            nombres_materias=nombres_materias,
            estados=estados,
            pendientes=argumentos.pendientes,
        )

    analizador.print_help()
    return 0
