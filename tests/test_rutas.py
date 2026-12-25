import json
import os
import stat
import sys
import tempfile
import unittest
from contextlib import chdir, contextmanager, redirect_stderr, redirect_stdout
from io import StringIO
from pathlib import Path
from unittest.mock import Mock, patch

from espe_cli import cli, configuracion, exportacion, tareas
from espe_cli.rutas import ErrorRuta, validar_ruta_local

DEMO = Path(__file__).resolve().parents[1] / "ejemplos" / "calendario-demo.ics"


class PruebasRutas(unittest.TestCase):
    def setUp(self):
        self.base = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(chdir(self.base))
        perfil = str(self.base / "perfil privado")
        entorno = {"LOCALAPPDATA": perfil, "XDG_CONFIG_HOME": perfil}
        self.enterContext(patch.dict(os.environ, entorno))
        self.archivo = self.base / "Diseño académico Ñ.ICS"
        self.archivo.write_bytes(DEMO.read_bytes())

    def ejecutar(self, *argumentos, error: str | None = None) -> str:
        salida, errores = StringIO(), StringIO()
        with (
            patch.object(sys, "argv", ["espe", *map(str, argumentos)]),
            redirect_stdout(salida),
            redirect_stderr(errores),
        ):
            codigo = cli.principal()
        if error is None:
            self.assertEqual(codigo, 0, errores.getvalue())
            self.assertEqual(errores.getvalue(), "")
        else:
            self.assertNotEqual(codigo, 0)
            self.assertEqual(salida.getvalue(), "")
            self.assertIn(error, errores.getvalue())
            for dato in (str(self.base), "perfil privado", self.archivo.name, "Traceback"):
                self.assertNotIn(dato, errores.getvalue())
        return salida.getvalue()

    def exportar(self, formato: str, destino: Path, error: str | None = None) -> None:
        self.ejecutar(
            "exportar", "--archivo", self.archivo, "--formato", formato,
            "--salida", destino, error=error,
        )

    def test_ics_unicode_absoluto_y_relativo_con_componentes(self):
        Path("subcarpeta").mkdir()
        relativa = Path("subcarpeta") / ".." / self.archivo.name
        salida = self.ejecutar("tareas", "--archivo", self.archivo)
        self.assertIn("Revisión del diseño", salida)
        self.ejecutar("calendario", "usar", relativa)
        self.assertTrue(configuracion.calendario_guardado().samefile(self.archivo))
        self.assertEqual(self.ejecutar("tareas"), salida)

    def test_extension_final_ics_y_conservacion_de_configuracion(self):
        configuracion.guardar_calendario(self.archivo)
        anterior = configuracion.ruta_configuracion().read_bytes()
        for nombre in ("calendario.txt", "calendario", "calendario.ics.txt"):
            with self.subTest(nombre=nombre):
                ruta = self.base / nombre
                ruta.write_bytes(DEMO.read_bytes())
                self.ejecutar("calendario", "usar", ruta, error="extensión .ics")
                self.ejecutar("tareas", "--archivo", ruta, error="extensión .ics")
                self.assertEqual(configuracion.ruta_configuracion().read_bytes(), anterior)

    def test_configuracion_previa_se_revalida_al_consultar(self):
        ruta = self.archivo.with_suffix(".txt")
        ruta.write_bytes(DEMO.read_bytes())
        configuracion.guardar_texto(
            configuracion.ruta_configuracion(), json.dumps({"archivo_calendario": str(ruta)})
        )
        self.ejecutar("dashboard", error="extensión .ics")

    def test_extension_correcta_no_sustituye_al_contenido(self):
        self.archivo.write_text("Esto no es un calendario.", encoding="utf-8")
        self.ejecutar("calendario", "usar", self.archivo, error="válido")
        self.assertFalse(configuracion.ruta_configuracion().exists())

    def test_lectura_sin_permisos(self):
        with patch.object(Path, "open", side_effect=PermissionError(str(self.archivo))):
            with self.assertRaisesRegex(ErrorRuta, "permisos para leer") as rechazo:
                configuracion.guardar_calendario(self.archivo)
        self.assertNotIn(str(self.base), str(rechazo.exception))

    def test_fallo_al_reemplazar_configuracion_conserva_la_anterior(self):
        configuracion.guardar_calendario(self.archivo)
        ruta = configuracion.ruta_configuracion()
        original = ruta.read_bytes()
        with patch.object(Path, "replace", side_effect=PermissionError(str(ruta))):
            self.ejecutar("calendario", "usar", DEMO, error="permisos para guardar")
        self.assertEqual(ruta.read_bytes(), original)
        self.assertEqual(list(ruta.parent.iterdir()), [ruta])

    def test_destinos_personalizados_con_extension_mixta(self):
        csv = Path("Mi planificación.CsV")
        datos = self.base / "período.2026.JSON"
        self.exportar("csv", csv)
        self.exportar("json", datos)
        self.assertIn("Revisión del diseño", csv.read_text(encoding="utf-8-sig"))
        contenido = json.loads(datos.read_text(encoding="utf-8"))
        self.assertEqual(len(contenido["vencimientos"]), 3)

    def test_formato_incompatible_o_sin_extension(self):
        for formato, nombre in (
            ("csv", "datos.json"), ("json", "datos.csv"),
            ("csv", "datos.csv.txt"), ("csv", "datos"), ("json", "datos"),
        ):
            with self.subTest(formato=formato, nombre=nombre):
                self.exportar(formato, Path(nombre), error=f"extensión .{formato}")
                self.assertFalse(Path(nombre).exists())
                self.assertFalse(Path(f"datos.{formato}").exists())

    def test_carpeta_inexistente_no_se_crea(self):
        carpeta = self.base / "inexistente"
        self.exportar("csv", carpeta / "salida.csv", error="directorio de destino no existe")
        self.assertFalse(carpeta.exists())

    def test_archivo_como_carpeta_de_destino(self):
        self.exportar("csv", self.archivo / "salida.csv", error="archivo como directorio")
        self.assertEqual(self.archivo.read_bytes(), DEMO.read_bytes())

    def test_directorio_como_destino(self):
        carpeta = self.base / "salida.json"
        carpeta.mkdir()
        self.exportar("json", carpeta, error="es un directorio")
        self.assertEqual(list(carpeta.iterdir()), [])

    def test_archivo_creado_despues_de_validar_se_conserva(self):
        destino = self.base / "existente.json"
        guardar = exportacion.guardar_archivo_nuevo

        def crear_antes_de_escribir(ruta, contenido):
            ruta.write_bytes(b"contenido previo")
            guardar(ruta, contenido)

        with patch.object(exportacion, "guardar_archivo_nuevo", crear_antes_de_escribir):
            self.exportar("json", destino, error="ya existe")
        self.assertEqual(destino.read_bytes(), b"contenido previo")

    def test_permiso_de_exportacion_sin_rutas_en_el_error(self):
        destino = self.base / "privado.csv"
        with patch.object(
            exportacion, "guardar_archivo_nuevo", side_effect=PermissionError(str(destino))
        ):
            self.exportar("csv", destino, error="permisos para escribir")
        self.assertFalse(destino.exists())

    def test_escritura_incompleta_elimina_solo_el_archivo_nuevo(self):
        destino = self.base / "incompleto.csv"

        @contextmanager
        def escritura_corta(ruta, modo):
            with open(ruta, modo) as archivo:
                yield Mock(write=lambda datos: archivo.write(datos[:2]))

        with patch.object(Path, "open", escritura_corta):
            with self.assertRaises(OSError):
                exportacion.guardar_archivo_nuevo(destino, b"datos ficticios")
        self.assertFalse(destino.exists())
        self.assertEqual(self.archivo.read_bytes(), DEMO.read_bytes())

    def test_unc_y_reservados_se_rechazan_antes_de_acceder(self):
        casos = (
            (r"\\servidor.invalid\datos\demo", "rutas de red"),
            ("//servidor.invalid/datos/demo", "rutas de red"),
            (r"\\?\UNC\servidor.invalid\datos\demo", "rutas de red"),
            ("CON", "reservado"), ("aux", "reservado"), ("LPT1", "reservado"),
            ("COM¹", "reservado"), (r"datos\NUL\prueba", "reservado"),
        )
        with (
            patch.object(Path, "stat", side_effect=AssertionError("stat inesperado")),
            patch.object(Path, "lstat", side_effect=AssertionError("lstat inesperado")),
            patch.object(Path, "open", side_effect=AssertionError("apertura inesperada")),
        ):
            for nombre, mensaje in casos:
                with self.subTest(nombre=nombre):
                    with self.assertRaisesRegex(ErrorRuta, mensaje):
                        configuracion.guardar_calendario(Path(nombre + ".ics"))
                    with self.assertRaisesRegex(ErrorRuta, mensaje):
                        exportacion._validar_destino(Path(nombre + ".json"), "json")

    def test_unidades_y_nombres_locales_legitimos(self):
        for ruta in (r"C:\Mis datos\COM10.ics", r"D:\cursos\..\tarea.ics", r"\\?\C:\a.ics"):
            with self.subTest(ruta=ruta):
                validar_ruta_local(Path(ruta))

    def test_enlace_de_destino_existente_no_se_sigue(self):
        enlace = Mock(st_mode=stat.S_IFLNK)
        with (
            patch.object(Path, "lstat", return_value=enlace),
            patch.object(Path, "stat", side_effect=AssertionError("Se siguió el enlace")),
            self.assertRaises(FileExistsError),
        ):
            exportacion._validar_destino(Path("enlace.csv"), "csv")

    def test_limite_de_lectura_se_aplica_al_calendario_guardado(self):
        configuracion.guardar_calendario(self.archivo)
        with patch.object(tareas, "MAX_BYTES_ICS", self.archivo.stat().st_size - 1):
            self.ejecutar("tareas", error="supera el límite")
