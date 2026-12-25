"""Errores esperados de la CLI y recuperación de escrituras fallidas."""

import os
import stat
import sys
from pathlib import Path


class ErrorOperacion(Exception):
    """Fallo operativo con un mensaje seguro para el usuario."""


def retirar_incompleto(
    ruta: Path, original: os.stat_result | None, descripcion: str
) -> None:
    """Intenta retirar solo el archivo creado, sin sustituir el error principal."""
    try:
        actual = ruta.lstat()
        if (
            original is not None
            and original.st_ino
            and stat.S_ISREG(actual.st_mode)
            and os.path.samestat(original, actual)
        ):
            ruta.unlink()
            return
    except FileNotFoundError:
        return
    except OSError:
        print(f"No se pudo retirar {descripcion}. Revisa los permisos.", file=sys.stderr)
        return
    print(
        f"No se pudo identificar con seguridad {descripcion}. Revisa el destino.",
        file=sys.stderr,
    )
