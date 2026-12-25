import csv
import json
import stat
import sys
from io import StringIO
from pathlib import Path
from zoneinfo import ZoneInfo

from .rutas import ErrorRuta, validar_ruta_local
from .tareas import ZONA_ECUADOR, Vencimiento, consultar_vencimientos, informar_omisiones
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
    creado = False
    try:
        # Otro proceso podría crear el destino después de la validación.
        with ruta.open("xb") as salida:
            creado = True
            if salida.write(contenido) != len(contenido):
                raise OSError("Escritura incompleta.")
    except OSError:
        if creado:
            try:
                ruta.unlink(missing_ok=True)
            except OSError as error:
                raise ErrorRuta("No se pudo retirar la exportación incompleta.") from error
        raise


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
        texto = StringIO(newline="")
        escritor = csv.writer(texto, delimiter=";", quoting=csv.QUOTE_ALL)
        escritor.writerow(CAMPOS_CSV)
        escritor.writerows(
            [celda_csv(registro[campo]) for campo in CAMPOS_CSV] for registro in registros
        )
        return texto.getvalue().encode("utf-8-sig")
    datos = {"zona_horaria": ZONA_ECUADOR, "vencimientos": registros}
    return (json.dumps(datos, ensure_ascii=False, indent=2) + "\n").encode("utf-8")


def exportar_vencimientos(
    archivo: Path, nombres_materias: dict[str, str], formato: str, salida: Path
) -> int:
    try:
        _validar_destino(salida, formato)
        consulta = consultar_vencimientos(archivo, ZoneInfo(ZONA_ECUADOR))
        if consulta is None:
            return 1
        vencimientos, omitidos = consulta
        guardar_archivo_nuevo(salida, _serializar(vencimientos, nombres_materias, formato))
    except ErrorRuta as error:
        print(preparar_texto_terminal(str(error)), file=sys.stderr)
    except FileNotFoundError:
        print("El directorio de destino no existe.", file=sys.stderr)
    except NotADirectoryError:
        print("La ruta de destino usa un archivo como directorio.", file=sys.stderr)
    except IsADirectoryError:
        print("El destino es un directorio. Indica un archivo.", file=sys.stderr)
    except FileExistsError:
        print("El archivo de destino ya existe. Usa otro nombre con --salida.", file=sys.stderr)
    except PermissionError:
        print("No se dispone de permisos para escribir el archivo.", file=sys.stderr)
    except OSError:
        print(
            "No se pudo escribir la exportación. Revisa el destino y el espacio disponible.",
            file=sys.stderr,
        )
    else:
        destino = preparar_texto_terminal(str(salida.absolute()))
        print(f"Vencimientos exportados: {len(vencimientos)}. Archivo: {destino}")
        informar_omisiones(omitidos)
        return 0
    return 1
