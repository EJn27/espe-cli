import errno
import sqlite3
import sys
from collections.abc import Iterator
from contextlib import closing, contextmanager
from pathlib import Path

from .configuracion import ruta_configuracion
from .errores import ErrorOperacion
from .tareas import consultar_vencimientos, informar_omisiones, obtener_zona, uid_utilizable
from .textos import preparar_texto_terminal

ESTADOS = ("pendiente", "entregada", "sin-registrar")


def ruta_registro() -> Path:
    return ruta_configuracion().with_name("entregas.sqlite3")


def _mensaje_registro(error: sqlite3.DatabaseError | OSError, escritura: bool) -> str:
    # Los ocho bits bajos identifican el código principal, incluso en errores extendidos.
    codigo = getattr(error, "sqlite_errorcode", 0) & 0xFF
    if codigo in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED):
        return "El registro de entregas está bloqueado. Inténtalo en unos momentos."
    if codigo in (sqlite3.SQLITE_CORRUPT, sqlite3.SQLITE_NOTADB):
        return "El registro de entregas está dañado. Revisa tu copia de seguridad."
    if isinstance(error, sqlite3.IntegrityError):
        return "No se pudo guardar el estado por un error de integridad del registro."
    if codigo == sqlite3.SQLITE_FULL or getattr(error, "errno", None) == errno.ENOSPC:
        return "No hay espacio para actualizar el registro de entregas."
    if isinstance(error, PermissionError) or codigo in (
        sqlite3.SQLITE_READONLY, sqlite3.SQLITE_PERM
    ):
        return "Revisa los permisos de acceso al registro de entregas."
    if codigo == sqlite3.SQLITE_CANTOPEN:
        return "No se pudo abrir el registro de entregas. Revisa la carpeta y los permisos."
    accion = "actualizar" if escritura else "leer"
    return f"No se pudo {accion} el registro de entregas. Revisa el almacenamiento local."


def _crear_tabla(registro: sqlite3.Connection) -> None:
    registro.execute(
        """
        CREATE TABLE entregas (
            uid TEXT PRIMARY KEY NOT NULL,
            estado TEXT NOT NULL CHECK (estado IN ('pendiente', 'entregada'))
        )
        """
    )


def _validar_tabla(registro: sqlite3.Connection) -> None:
    columnas = registro.execute("PRAGMA table_info(entregas)").fetchall()
    esquema = [
        (nombre, tipo, obligatorio, pk) for _, nombre, tipo, obligatorio, _, pk in columnas
    ]
    if esquema != [("uid", "TEXT", 1, 1), ("estado", "TEXT", 1, 0)]:
        raise ErrorOperacion("La tabla de entregas es incompatible. Revisa la base local.")
    invalido = registro.execute(
        """
        SELECT 1 FROM entregas
        WHERE typeof(uid) != 'text' OR uid = '' OR estado IS NULL OR estado NOT IN (?, ?)
        LIMIT 1
        """,
        ESTADOS[:2],
    ).fetchone()
    if invalido:
        raise ErrorOperacion("El registro de entregas contiene datos inválidos.")


@contextmanager
def _abrir_registro(*, escritura: bool) -> Iterator[sqlite3.Connection | None]:
    """Solo el primer guardado crea la base. Toda consulta usa modo de solo lectura."""
    ruta = ruta_registro()
    try:
        try:
            ruta.stat()
        except FileNotFoundError:
            if not escritura:
                yield None
                return
            ruta.parent.mkdir(parents=True, exist_ok=True)
            modo = "rwc"
        else:
            modo = "rw" if escritura else "ro"

        uri = f"{ruta.absolute().as_uri()}?mode={modo}"
        with closing(sqlite3.connect(uri, uri=True)) as registro, registro:
            # Un primer INSERT fallido debe dejar una tabla vacía utilizable.
            if modo == "rwc":
                _crear_tabla(registro)
            # Valida y opera en la misma transacción. El contexto revierte al fallar.
            registro.execute("BEGIN IMMEDIATE" if escritura else "BEGIN")
            _validar_tabla(registro)
            yield registro
    except sqlite3.ProgrammingError:
        raise
    except (OSError, sqlite3.DatabaseError) as error:
        raise ErrorOperacion(_mensaje_registro(error, escritura)) from error


def leer_estados() -> dict[str, str]:
    with _abrir_registro(escritura=False) as registro:
        if registro is None:
            return {}
        return dict(registro.execute("SELECT uid, estado FROM entregas"))


def guardar_estado(uid: str, estado: str) -> None:
    with _abrir_registro(escritura=True) as registro:
        assert registro is not None
        if estado == "sin-registrar":
            registro.execute("DELETE FROM entregas WHERE uid = ?", (uid,))
        else:
            registro.execute(
                """
                INSERT INTO entregas (uid, estado) VALUES (?, ?)
                ON CONFLICT(uid) DO UPDATE SET estado = excluded.estado
                """,
                (uid, estado),
            )


def marcar_entrega(archivo: Path, uid: str, estado: str) -> int:
    if not uid_utilizable(uid):
        print("El ID no es utilizable. Consulta espe tareas --estados.", file=sys.stderr)
        return 1
    consulta = consultar_vencimientos(archivo, obtener_zona())
    if consulta is None:
        return 1
    vencimientos, avisos = consulta
    informar_omisiones(avisos)
    coincidencias = [entrega for entrega in vencimientos if entrega.uid == uid]
    if len(coincidencias) != 1 or not coincidencias[0].admite_estado:
        print(
            "El ID no identifica una sola instancia activa. Consulta espe tareas --estados.",
            file=sys.stderr,
        )
        return 1

    entrega = coincidencias[0]
    guardar_estado(uid, estado)

    titulo = preparar_texto_terminal(entrega.titulo)
    estado_visible = preparar_texto_terminal(estado.replace("-", " "))
    print(f"{titulo} | Estado local: {estado_visible}")
    return 0
