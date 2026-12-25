"""Recuperación ante fallos operativos con perfiles y datos ficticios."""

import csv
import errno
import json
import os
import sqlite3
import sys
import tempfile
import unittest
import webbrowser
from contextlib import chdir, closing, contextmanager, redirect_stderr, redirect_stdout
from io import StringIO
from pathlib import Path
from unittest.mock import Mock, patch
from zoneinfo import ZoneInfoNotFoundError

from espe_cli import cli, configuracion, entregas, tareas
from espe_cli.errores import ErrorOperacion

DEMO = Path(__file__).resolve().parents[1] / "ejemplos" / "calendario-demo.ics"
UID = "demo-usabilidad-1@espe-cli.example.invalid"
PRIVADO = "dato-ficticio-privado"


class PruebasErrores(unittest.TestCase):
    def setUp(self):
        self.base = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(chdir(self.base))
        perfil = str(self.base / PRIVADO)
        self.enterContext(
            patch.dict(os.environ, {"LOCALAPPDATA": perfil, "XDG_CONFIG_HOME": perfil})
        )
        self.archivo = self.base / f"{PRIVADO}.ics"
        self.archivo.write_bytes(DEMO.read_bytes())
        self.config = configuracion.ruta_configuracion()
        self.registro = entregas.ruta_registro()
        self.consulta = ("tareas", "--estados", "--archivo", self.archivo)
        self.marcar = ("entrega", "marcar", UID, "entregada", "--archivo", self.archivo)

    def ejecutar(self, *argumentos, codigo=1, mensaje="") -> str:
        salida, errores = StringIO(), StringIO()
        with (
            patch.object(sys, "argv", ["espe", *map(str, argumentos)]),
            redirect_stdout(salida),
            redirect_stderr(errores),
        ):
            if codigo == 2:
                with self.assertRaises(SystemExit) as fin:
                    cli.principal()
                resultado = fin.exception.code
            else:
                resultado = cli.principal()
        diagnostico = errores.getvalue()
        self.assertEqual(resultado, codigo, diagnostico)
        if codigo:
            self.assertEqual(salida.getvalue(), "")
            self.assertTrue(diagnostico)
        if mensaje:
            for fragmento in (mensaje,) if isinstance(mensaje, str) else mensaje:
                self.assertIn(fragmento, diagnostico)
        else:
            self.assertEqual(diagnostico, "")
        for dato in (str(self.base), PRIVADO, UID, "Revisión del diseño", "Traceback", "\x1b"):
            self.assertNotIn(dato, diagnostico)
        return salida.getvalue()

    def exportar(self, formato, mensaje):
        self.ejecutar(
            "exportar", "--formato", formato, "--archivo", self.archivo, mensaje=mensaje
        )

    def fallo_lectura(self, destino, causa):
        abrir = Path.open

        def apertura(ruta, *args, **kwargs):
            if ruta == destino:
                raise causa
            return abrir(ruta, *args, **kwargs)

        return patch.object(Path, "open", apertura)

    def test_calendarios_invalidos_no_reemplazan_la_seleccion(self):
        configuracion.guardar_calendario(DEMO)
        original = self.config.read_bytes()
        for contenido, mensaje in (
            (b"BEGIN:VCALENDAR\ncampo-invalido\nEND:VCALENDAR", "válido"),
            (b"BEGIN:VEVENT\nEND:VEVENT", "válido"),
            (b"BEGIN:VCALENDAR\nBEGIN:VEVENT\nEND:VTODO\nEND:VCALENDAR", "válido"),
            (b"BEGIN:VCALENDAR\nBEGIN:VEVENT\nEND:VEVENT", "válido"),
            (b"BEGIN:VCALENDAR\nBEGIN:VEVENT\nCATEGORIES;VALUE=DATE:xxx\n"
             b"END:VEVENT\nEND:VCALENDAR", "válido"),
            (b"BEGIN:VCALENDAR\nX-NAME:\xff\nEND:VCALENDAR", "UTF-8"),
        ):
            with self.subTest(contenido=contenido):
                self.archivo.write_bytes(contenido)
                self.ejecutar("calendario", "usar", self.archivo, mensaje=mensaje)
                self.ejecutar("tareas", "--archivo", self.archivo, mensaje=mensaje)
                self.assertEqual(self.config.read_bytes(), original)
                self.assertEqual(self.archivo.read_bytes(), contenido)

    def test_fallo_de_lectura_conserva_la_causa(self):
        causa = OSError(errno.EIO, PRIVADO)
        with self.fallo_lectura(self.archivo, causa):
            self.ejecutar(
                "tareas", "--archivo", self.archivo, mensaje="lectura del calendario"
            )
            with self.assertRaises(OSError) as fallo:
                tareas.cargar_calendario(self.archivo)
        self.assertIs(fallo.exception.__cause__, causa)

    def test_eventos_incompletos_y_fechas_invalidas_no_ocultan_los_validos(self):
        defectos = (
            "DTSTART:20260230",
            "DTSTART:00010101T000000Z",
            "DTSTART;TZID=Area/NoExiste:20261225T120000",
            "DTSTART:20261220\nDTSTART:20261221",
            "DESCRIPTION:Sin fecha",
        )
        adicionales = "".join(
            f"BEGIN:VEVENT\nSUMMARY:Vencimiento de {PRIVADO}\n{campo}\nEND:VEVENT\n"
            for campo in defectos
        )
        adicionales += "BEGIN:VEVENT\nDTSTART:20261220\nEND:VEVENT\n"
        texto = DEMO.read_text(encoding="utf-8").replace(
            "END:VCALENDAR", adicionales + "END:VCALENDAR"
        )
        self.archivo.write_text(texto, encoding="utf-8-sig")
        panel = ("dashboard", "--archivo", self.archivo)
        for argumentos in (self.consulta, self.marcar, panel):
            with self.subTest(comando=argumentos[0]):
                salida = self.ejecutar(*argumentos, codigo=0, mensaje="inválidos: 6")
                self.assertNotIn(PRIVADO, salida)
                if argumentos == self.consulta:
                    self.assertIn("Revisión del diseño", salida)

    def test_consulta_con_solo_eventos_incompletos_advierte_de_la_omision(self):
        self.archivo.write_text(
            "BEGIN:VCALENDAR\nBEGIN:VEVENT\nSUMMARY:Vencimiento de Ejemplo\n"
            "END:VEVENT\nEND:VCALENDAR\n",
            encoding="utf-8",
        )
        salida = self.ejecutar(*self.consulta, codigo=0, mensaje="inválidos: 1")
        self.assertIn("eventos válidos", salida)

    def test_falta_de_zona_detiene_todas_las_operaciones_afectadas(self):
        with patch.object(tareas, "ZoneInfo", side_effect=ZoneInfoNotFoundError(PRIVADO)):
            for argumentos in (
                self.consulta, self.marcar, ("dashboard", "--archivo", self.archivo),
                ("exportar", "--formato", "csv", "--archivo", self.archivo),
            ):
                with self.subTest(comando=argumentos[0]):
                    self.ejecutar(*argumentos, mensaje="tzdata")
        self.assertFalse(self.registro.exists())
        self.assertFalse(Path("vencimientos.csv").exists())

    def test_primer_uso_sin_seleccion_ni_registro(self):
        self.assertIsNone(configuracion.calendario_guardado())
        self.ejecutar("tareas", codigo=2, mensaje="Elige un calendario")
        self.assertIn("sin registrar", self.ejecutar(*self.consulta, codigo=0))
        self.assertFalse(self.config.parent.exists())

    def test_configuracion_danada_se_conserva_hasta_la_reseleccion(self):
        self.config.parent.mkdir(parents=True)
        reservado = json.dumps({"archivo_calendario": str(self.base / "CON.ics")}).encode()
        for contenido, motivo in (
            (b"", "vacía"), (b"  \n", "vacía"), (b"{", "dañada"), (b"\xff", "UTF-8"),
            (b"[]", "incompatible"), (b"{}", "incompatible"),
            (b'{"archivo_calendario":false}', "incompatible"),
            (b'{"archivo_calendario":"relativo.ics"}', "absoluta"),
            (reservado, "válida"),
        ):
            with self.subTest(contenido=contenido):
                self.config.write_bytes(contenido)
                self.ejecutar("tareas", mensaje=motivo)
                self.ejecutar("dashboard", mensaje="espe calendario usar")
                self.assertEqual(self.config.read_bytes(), contenido)
        self.ejecutar(*self.consulta, codigo=0)
        self.assertEqual(self.config.read_bytes(), contenido)
        self.ejecutar("calendario", "usar", self.archivo, codigo=0)
        self.assertEqual(configuracion.calendario_guardado(), self.archivo)

    def test_confirmaciones_omiten_los_directorios_personales(self):
        destino = self.base / "ejemplo.json"
        guardado = self.ejecutar("calendario", "usar", self.archivo, codigo=0)
        exportado = self.ejecutar(
            "exportar", "--formato", "json", "--salida", destino, codigo=0
        )
        self.assertIn(self.archivo.name, guardado)
        self.assertIn(destino.name, exportado)
        self.assertNotIn(str(self.base), guardado + exportado)

    def test_permiso_de_lectura_de_la_configuracion(self):
        with self.fallo_lectura(self.config, PermissionError(PRIVADO)):
            self.ejecutar("dashboard", mensaje="permisos para leer la configuración")

    def test_nombres_ilegibles_no_producen_falsos_negativos(self):
        carpeta = self.config.with_name("materias")
        carpeta.mkdir(parents=True)
        (carpeta / "90001.txt").write_bytes(b"\xff")
        self.ejecutar(
            "tareas", "--archivo", self.archivo, "--materia", PRIVADO, mensaje="Filtra por NRC"
        )
        salida = self.ejecutar(*self.consulta, codigo=0, mensaje="Se usarán los códigos")
        self.assertIn("90001", salida)

    def test_escritura_del_temporal_fallida_conserva_la_configuracion(self):
        configuracion.guardar_calendario(DEMO)
        original = self.config.read_bytes()

        @contextmanager
        def temporal_con_fallo(**opciones):
            with tempfile.NamedTemporaryFile(**opciones) as salida:
                with patch.object(salida, "write", side_effect=OSError(errno.ENOSPC, PRIVADO)):
                    yield salida

        with patch.object(configuracion, "NamedTemporaryFile", temporal_con_fallo):
            self.ejecutar("calendario", "usar", self.archivo, mensaje="espacio")
        self.assertEqual(self.config.read_bytes(), original)
        self.assertEqual(list(self.config.parent.iterdir()), [self.config])

    def test_fallo_al_limpiar_temporal_no_oculta_el_del_reemplazo(self):
        configuracion.guardar_calendario(DEMO)
        original = self.config.read_bytes()
        with (
            patch.object(Path, "replace", side_effect=PermissionError(PRIVADO)),
            patch.object(Path, "unlink", side_effect=OSError(PRIVADO)),
        ):
            self.ejecutar(
                "calendario", "usar", self.archivo,
                mensaje=("temporal de configuración", "permisos para guardar"),
            )
        self.assertEqual(self.config.read_bytes(), original)

    def test_registro_bloqueado_no_se_confunde_con_uno_vacio(self):
        entregas.guardar_estado(UID, "pendiente")
        conectar = sqlite3.connect
        with closing(conectar(self.registro)) as bloqueo:
            bloqueo.execute("BEGIN EXCLUSIVE")
            def sin_espera(*args, **kwargs):
                return conectar(*args, **kwargs, timeout=0)

            with patch.object(sqlite3, "connect", sin_espera):
                for argumentos in (self.consulta, self.marcar):
                    with self.subTest(comando=argumentos[0]):
                        self.ejecutar(*argumentos, mensaje="bloqueado")
            bloqueo.rollback()
        self.assertEqual(entregas.leer_estados(), {UID: "pendiente"})

    def test_registro_danado_o_incompatible_no_se_reconstruye(self):
        self.registro.parent.mkdir(parents=True)
        for contenido, mensaje in (
            (b"Esto no es SQLite", "dañado"), (b"", "incompatible"), (None, "incompatible"),
        ):
            with self.subTest(contenido=contenido):
                if contenido is None:
                    with closing(sqlite3.connect(self.registro)) as base:
                        base.execute("CREATE TABLE entregas (otro TEXT)")
                else:
                    self.registro.write_bytes(contenido)
                anterior = self.registro.read_bytes()
                for argumentos in (self.consulta, self.marcar):
                    self.ejecutar(*argumentos, mensaje=mensaje)
                    self.assertEqual(self.registro.read_bytes(), anterior)

    def test_registro_con_estados_invalidos(self):
        entregas.guardar_estado(UID, "pendiente")
        with closing(sqlite3.connect(self.registro)) as base, base:
            base.execute("PRAGMA ignore_check_constraints = ON")
            base.execute("UPDATE entregas SET estado = ?", (PRIVADO,))
        self.ejecutar(*self.consulta, mensaje="datos inválidos")

    def test_fallos_de_acceso_al_registro(self):
        entregas.guardar_estado(UID, "pendiente")
        for argumentos, causa, mensaje in (
            (self.consulta, sqlite3.OperationalError(PRIVADO), "leer"),
            (self.marcar, sqlite3.OperationalError(PRIVADO), "actualizar"),
            (self.marcar, PermissionError(PRIVADO), "permisos"),
        ):
            with (
                self.subTest(mensaje=mensaje),
                patch.object(sqlite3, "connect", side_effect=causa),
            ):
                self.ejecutar(*argumentos, mensaje=mensaje)
        self.assertEqual(entregas.leer_estados(), {UID: "pendiente"})

    def test_fallo_despues_de_actualizar_revierte_y_cierra_la_conexion(self):
        entregas.guardar_estado(UID, "pendiente")
        with closing(sqlite3.connect(self.registro)) as base:
            # FAIL deja activo el cambio hasta que la aplicación revierte la transacción.
            base.execute(
                """CREATE TRIGGER fallo AFTER UPDATE ON entregas BEGIN
                   SELECT RAISE(FAIL, 'dato-ficticio-privado');
                   END"""
            )
        conexion = sqlite3.connect(self.registro)
        sentencias = []
        conexion.set_trace_callback(sentencias.append)
        with patch.object(sqlite3, "connect", return_value=conexion):
            self.ejecutar(*self.marcar, mensaje="integridad")
        self.assertIn("ROLLBACK", sentencias)
        with self.assertRaises(sqlite3.ProgrammingError):
            conexion.execute("SELECT 1")
        self.assertEqual(entregas.leer_estados(), {UID: "pendiente"})

    def test_un_primer_guardado_fallido_permite_reintentar(self):
        with self.assertRaisesRegex(ErrorOperacion, "integridad") as fallo:
            entregas.guardar_estado(UID, "estado inválido")
        self.assertIsInstance(fallo.exception.__cause__, sqlite3.IntegrityError)
        self.assertEqual(entregas.leer_estados(), {})
        self.ejecutar(*self.marcar, codigo=0)
        self.assertEqual(entregas.leer_estados(), {UID: "entregada"})

    def test_error_de_serializacion_no_crea_destino(self):
        for formato, modulo, funcion, error in (
            ("csv", csv, "writer", csv.Error(PRIVADO)),
            ("json", json, "dumps", TypeError(PRIVADO)),
        ):
            with (
                self.subTest(formato=formato),
                patch.object(modulo, funcion, side_effect=error),
            ):
                self.exportar(formato, f"convertir los datos a {formato.upper()}")
                self.assertFalse(Path(f"vencimientos.{formato}").exists())

    def fallo_exportacion(self, error, *, al_cerrar=False, reemplazo=None):
        abrir = Path.open

        @contextmanager
        def apertura(ruta, *args, **kwargs):
            with abrir(ruta, *args, **kwargs) as salida:
                if salida.mode != "xb":
                    yield salida
                    return
                if al_cerrar:
                    yield salida
                else:
                    salida.write(b"incompleto")
                    yield Mock(wraps=salida, write=Mock(side_effect=error))
                    return
            if reemplazo:
                reemplazo.replace(ruta)
            raise error

        return patch.object(Path, "open", apertura)

    def test_exportacion_fallida_durante_escritura_o_cierre(self):
        for error, cierre, mensaje in (
            (OSError(errno.ENOSPC, PRIVADO), False, "espacio"),
            (InterruptedError(PRIVADO), False, "interrumpió"),
            (OSError(errno.EIO, PRIVADO), True, "cerrar la exportación"),
        ):
            with (
                self.subTest(mensaje=mensaje),
                self.fallo_exportacion(error, al_cerrar=cierre),
            ):
                self.exportar("csv", mensaje)
                self.assertFalse(Path("vencimientos.csv").exists())

    def test_fallo_de_limpieza_informa_tambien_del_disco_lleno(self):
        with (
            self.fallo_exportacion(OSError(errno.ENOSPC, PRIVADO)),
            patch.object(Path, "unlink", side_effect=PermissionError(PRIVADO)),
        ):
            self.exportar("json", ("retirar la exportación incompleta", "espacio"))
        self.assertEqual(Path("vencimientos.json").read_bytes(), b"incompleto")

    def test_limpieza_no_elimina_otro_archivo_en_la_misma_ruta(self):
        reemplazo = self.base / "reemplazo.json"
        reemplazo.write_bytes(b"otro archivo")
        with self.fallo_exportacion(
            InterruptedError(PRIVADO), al_cerrar=True, reemplazo=reemplazo
        ):
            self.exportar("json", ("identificar con seguridad", "interrumpió"))
        self.assertEqual(Path("vencimientos.json").read_bytes(), b"otro archivo")

    def test_navegador_simulado(self):
        for respuesta in (False, webbrowser.Error(PRIVADO), OSError(PRIVADO), True):
            with (
                self.subTest(respuesta=respuesta),
                patch.object(webbrowser, "open", side_effect=[respuesta]) as abrir,
            ):
                if respuesta is True:
                    self.assertIn("Abriendo", self.ejecutar("login", codigo=0))
                else:
                    self.ejecutar(
                        "login", mensaje=("navegador", "https://micampus.espe.edu.ec/")
                    )
                abrir.assert_called_once_with("https://micampus.espe.edu.ec/", new=2)

    def test_argumentos_invalidos_no_exponen_datos(self):
        self.ejecutar("exportar", "--formato", self.archivo, codigo=2, mensaje="--help")
        self.ejecutar("tareas", "--proximos", 0, codigo=2, mensaje="mayor que cero")

    def test_los_defectos_de_programacion_y_las_interrupciones_se_propagan(self):
        for error in (RuntimeError(), KeyboardInterrupt(), SystemExit(3)):
            with (
                self.subTest(error=type(error)),
                self.fallo_exportacion(error),
                self.assertRaises(type(error)),
            ):
                self.exportar("csv", "")
            self.assertFalse(Path("vencimientos.csv").exists())
        with patch.object(sqlite3, "connect", side_effect=sqlite3.ProgrammingError):
            with self.assertRaises(sqlite3.ProgrammingError):
                entregas.guardar_estado(UID, "pendiente")
