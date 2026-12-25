import errno
import json
import os
import sys
from pathlib import Path
from tempfile import NamedTemporaryFile

from .errores import ErrorOperacion, retirar_incompleto
from .rutas import ErrorRuta, validar_ruta_local
from .tareas import PATRON_CODIGO_MATERIA, cargar_calendario

RESELECCION = 'Selecciona de nuevo con espe calendario usar "ruta.ics" o usa --archivo.'


def ruta_configuracion() -> Path:
    if sys.platform == "win32":
        base = os.environ.get("LOCALAPPDATA") or Path.home() / "AppData" / "Local"
    else:
        base = os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config"
    ruta = Path(base) / "ESPE-CLI" / "configuracion.json"
    validar_ruta_local(ruta)
    return ruta


def calendario_guardado() -> Path | None:
    configuracion = ruta_configuracion()
    try:
        contenido = configuracion.read_text(encoding="utf-8")
    except FileNotFoundError:
        return None
    except UnicodeDecodeError as error:
        raise ErrorOperacion(f"La configuración no está en UTF-8. {RESELECCION}") from error
    except PermissionError as error:
        raise ErrorRuta(
            "Faltan permisos para leer la configuración. Usa --archivo."
        ) from error
    except OSError as error:
        raise ErrorRuta("No se pudo leer la configuración. Usa --archivo.") from error

    if not contenido.strip():
        raise ErrorOperacion(f"La configuración del calendario está vacía. {RESELECCION}")
    try:
        datos = json.loads(contenido)
    except (ValueError, RecursionError) as error:
        raise ErrorOperacion(f"La configuración está dañada. {RESELECCION}") from error

    if not isinstance(datos, dict) or not isinstance(datos.get("archivo_calendario"), str):
        raise ErrorOperacion(f"La configuración del calendario es incompatible. {RESELECCION}")
    archivo = Path(datos["archivo_calendario"])
    if not archivo.is_absolute():
        raise ErrorOperacion(f"La ruta guardada debe ser absoluta. {RESELECCION}")
    if archivo.suffix.lower() != ".ics":
        raise ErrorOperacion(f"La ruta guardada debe tener extensión .ics. {RESELECCION}")
    try:
        str(archivo).encode("utf-8")
        validar_ruta_local(archivo)
    except (UnicodeEncodeError, ErrorRuta) as error:
        raise ErrorOperacion(f"La ruta guardada no es válida. {RESELECCION}") from error
    return archivo


def guardar_calendario(archivo: Path) -> Path:
    cargar_calendario(archivo)
    try:
        archivo = archivo.absolute()
    except OSError as error:
        raise ErrorRuta("No se pudo resolver la ruta del calendario.") from error

    contenido = json.dumps({"archivo_calendario": str(archivo)}, ensure_ascii=False)
    guardar_texto(ruta_configuracion(), contenido)
    return archivo


def guardar_texto(destino: Path, contenido: str) -> None:
    temporal = None
    original = None
    try:
        destino.parent.mkdir(parents=True, exist_ok=True)
        # Completa el archivo temporal antes de reemplazar la configuración anterior.
        with NamedTemporaryFile(
            mode="w", encoding="utf-8", dir=destino.parent, delete=False
        ) as salida:
            temporal = Path(salida.name)
            original = os.fstat(salida.fileno())
            if salida.write(contenido) != len(contenido):
                raise OSError("Escritura incompleta.")
        temporal.replace(destino)
        temporal = None
    except PermissionError as error:
        raise ErrorRuta("No se dispone de permisos para guardar la configuración.") from error
    except UnicodeEncodeError as error:
        raise ErrorRuta("No se pudo codificar la configuración en UTF-8.") from error
    except OSError as error:
        if error.errno == errno.ENOSPC:
            raise ErrorRuta("No hay espacio para guardar la configuración.") from error
        raise ErrorRuta("No se pudo guardar la configuración local.") from error
    finally:
        if temporal is not None:
            retirar_incompleto(temporal, original, "el temporal de configuración")


def guardar_nombre_materia(codigo: str, nombre: str) -> None:
    if not PATRON_CODIGO_MATERIA.fullmatch(codigo):
        raise ErrorOperacion("Indica un NRC (37824) o un código con período (202651_37824).")
    if not nombre or not nombre.isprintable() or PATRON_CODIGO_MATERIA.fullmatch(nombre):
        raise ErrorOperacion("Escribe un nombre de materia que se distinga de un NRC.")

    carpeta = ruta_configuracion().with_name("materias")
    guardar_texto(carpeta / f"{codigo}.txt", nombre)


def leer_nombres_materias() -> dict[str, str]:
    carpeta = ruta_configuracion().with_name("materias")
    try:
        archivos = list(carpeta.iterdir())
    except FileNotFoundError:
        return {}

    nombres = {}
    for archivo in archivos:
        if archivo.suffix == ".txt" and PATRON_CODIGO_MATERIA.fullmatch(archivo.stem):
            nombre = archivo.read_text(encoding="utf-8").strip()
            if nombre and nombre.isprintable():
                nombres[archivo.stem] = nombre
    return nombres
