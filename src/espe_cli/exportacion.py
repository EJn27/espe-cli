import csv
import errno
import json
import os
import stat
import sys
from io import StringIO
from pathlib import Path

from .errores import ErrorOperacion, retirar_incompleto
from .rutas import ErrorRuta, validar_ruta_local
from .tareas import (
    ZONA_ECUADOR,
    Vencimiento,
    consultar_vencimientos,
    informar_omisiones,
    obtener_zona,
)
from .textos import preparar_texto_terminal

CAMPOS_CSV = ("fecha", "hora", "titulo", "materias", "nrcs", "codigos_materia")


def celda_csv(valor: str | list[str] | None) -> str:
    texto = " | ".join(valor) if isinstance(valor, list) else (valor or "")
    # Mantiene como texto los valores que una hoja de cálculo podría tratar como fórmulas.
    parece_formula = texto.lstrip().startswith(("=", "+", "-", "@", "＝", "＋", "－", "＠"))
    if parece_formula or texto.startswith(("\t", "\r", "\n")):
        return "'" + texto
    return texto


def _validar_destino(ruta: Path, formato: str) -> None:
    validar_ruta_local(ruta)
    # lstat permite rechazar un enlace existente sin seguir su destino.
    try:
        modo = ruta.lstat().st_mode
    except FileNotFoundError:
        if not stat.S_ISDIR(ruta.parent.stat().st_mode):
            raise NotADirectoryError
    else:
        if stat.S_ISDIR(modo):
            raise IsADirectoryError
        raise FileExistsError

    if ruta.suffix.lower() != f".{formato}":
        raise ErrorRuta(f"El destino de exportación debe tener extensión .{formato}.")


def guardar_archivo_nuevo(ruta: Path, contenido: bytes) -> None:
    incompleto = False
    escrito = False
    original = None
    try:
        # Otro proceso podría crear el destino después de la validación.
        with ruta.open("xb") as salida:
            incompleto = True
            descriptor = salida.fileno()
            original = os.fstat(descriptor) if isinstance(descriptor, int) else ruta.lstat()
            if salida.write(contenido) != len(contenido):
                raise ErrorRuta("La escritura de la exportación quedó incompleta.")
            escrito = True
        incompleto = False
    except OSError as error:
        if escrito and error.errno != errno.ENOSPC and not isinstance(error, InterruptedError):
            raise ErrorRuta("No se pudo cerrar la exportación. Revisa el destino.") from error
        raise
    finally:
        if incompleto:
            retirar_incompleto(ruta, original, "la exportación incompleta")


def _serializar(
    vencimientos: list[Vencimiento], nombres_materias: dict[str, str], formato: str
) -> bytes:
    registros = [
        {
            "fecha": entrega.dia.isoformat(),
            "hora": entrega.hora.isoformat() if entrega.hora is not None else None,
            "titulo": entrega.titulo,
            "materias": list(entrega.nombres_materias(nombres_materias)),
            "nrcs": list(entrega.nrcs),
            "codigos_materia": list(entrega.codigos_materia),
        }
        for entrega in vencimientos
    ]

    if formato == "csv":
        with StringIO(newline="") as texto:
            escritor = csv.writer(texto, delimiter=";", quoting=csv.QUOTE_ALL)
            escritor.writerow(CAMPOS_CSV)
            escritor.writerows(
                [celda_csv(registro[campo]) for campo in CAMPOS_CSV] for registro in registros
            )
            return texto.getvalue().encode("utf-8-sig")
    datos = {"zona_horaria": ZONA_ECUADOR, "vencimientos": registros}
    try:
        contenido = json.dumps(datos, ensure_ascii=False, indent=2)
    except (TypeError, ValueError, OverflowError) as error:
        raise ErrorOperacion("No se pudieron convertir los datos a JSON.") from error
    return (contenido + "\n").encode("utf-8")


def _mensaje_destino(error: OSError) -> str:
    if isinstance(error, ErrorRuta):
        return str(error)
    if isinstance(error, FileNotFoundError):
        return "El directorio de destino no existe."
    if isinstance(error, NotADirectoryError):
        return "La ruta de destino usa un archivo como directorio."
    if isinstance(error, IsADirectoryError):
        return "El destino es un directorio. Indica un archivo."
    if isinstance(error, FileExistsError):
        return "El archivo de destino ya existe. Usa otro nombre con --salida."
    if isinstance(error, PermissionError):
        return "No se dispone de permisos para escribir el archivo."
    if error.errno == errno.ENOSPC:
        return "No hay suficiente espacio para guardar la exportación."
    if isinstance(error, InterruptedError):
        return "Se interrumpió la escritura de la exportación. Inténtalo de nuevo."
    return "No se pudo completar la exportación. Revisa el destino."


def exportar_vencimientos(
    archivo: Path, nombres_materias: dict[str, str], formato: str, salida: Path
) -> int:
    try:
        _validar_destino(salida, formato)
    except OSError as error:
        raise ErrorRuta(_mensaje_destino(error)) from error

    consulta = consultar_vencimientos(archivo, obtener_zona())
    if consulta is None:
        return 1
    vencimientos, omitidos = consulta
    try:
        contenido = _serializar(vencimientos, nombres_materias, formato)
    except csv.Error as error:
        raise ErrorOperacion("No se pudieron convertir los datos a CSV.") from error
    except UnicodeEncodeError as error:
        raise ErrorOperacion("No se pudo codificar la exportación en UTF-8.") from error
    try:
        guardar_archivo_nuevo(salida, contenido)
    except OSError as error:
        raise ErrorRuta(_mensaje_destino(error)) from error

    destino = preparar_texto_terminal(salida.name)
    print(f"Vencimientos exportados: {len(vencimientos)}. Archivo: {destino}")
    informar_omisiones(omitidos)
    return 0
