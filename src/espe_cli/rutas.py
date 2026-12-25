"""Validaciones de rutas comunes a calendarios, exportaciones y datos locales."""

import ntpath
import re
from pathlib import Path, PureWindowsPath


class ErrorRuta(OSError):
    """Error de ruta cuyo mensaje se puede mostrar sin revelar el nombre del archivo."""


def _nombre_reservado(ruta: PureWindowsPath) -> bool:
    if hasattr(ntpath, "isreserved"):
        return ntpath.isreserved(ruta)

    # Python 3.12 comprueba los dispositivos reservados solo en el último componente.
    componentes = ruta.parts[1:] if ruta.anchor else ruta.parts
    return any(
        PureWindowsPath(nombre).is_reserved()
        or nombre.endswith((" ", "."))
        or re.search(r'[\x00-\x1f:*?"<>|]', nombre)
        for nombre in componentes
        if nombre != ".."
    )


def validar_ruta_local(ruta: Path) -> None:
    """Descarta rutas UNC explícitas antes de consultar el sistema de archivos."""
    windows = PureWindowsPath(ruta)
    # El prefijo extendido de una unidad local también comienza con dos barras.
    unidad_extendida = re.fullmatch(r"\\\\\?\\[a-zA-Z]:", windows.drive)
    if windows.drive.startswith("\\\\") and not unidad_extendida:
        raise ErrorRuta("Las rutas de red no están admitidas en esta versión.")
    if _nombre_reservado(windows):
        raise ErrorRuta("La ruta contiene un nombre reservado o no válido en Windows.")
