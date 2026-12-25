import os
import subprocess
import sysconfig
import tempfile
import unittest
from datetime import date
from io import BytesIO
from pathlib import Path
from unittest.mock import patch
from zoneinfo import ZoneInfo

from icalendar import Calendar, Event

from espe_cli import configuracion, entregas, tareas

ZONA = ZoneInfo("America/Guayaquil")
TITULO = "Vencimiento de Diseño y programación"
UID = "prueba-ñ@espe-cli.example.invalid"


def evento(titulo: str = TITULO, uid: str = UID) -> Event:
    actividad = Event()
    actividad.add("uid", uid)
    actividad.add("summary", titulo)
    actividad.add("dtstart", date(2026, 12, 2))
    return actividad


class PruebasLimitesICS(unittest.TestCase):
    def setUp(self):
        self.directorio = Path(self.enterContext(tempfile.TemporaryDirectory()))
        perfil = str(self.directorio / "perfil")
        entorno = {
            "LOCALAPPDATA": perfil,
            "XDG_CONFIG_HOME": perfil,
            "PYTHONIOENCODING": "utf-8",
        }
        self.enterContext(patch.dict(os.environ, entorno))
        self.archivo = self.directorio / "calendario-ficticio.ics"

    def escribir(self, *eventos: Event) -> None:
        calendario = Calendar()
        calendario.add("version", "2.0")
        calendario.add("prodid", "-//ESPE-CLI//Pruebas de límites//ES")
        for actividad in eventos:
            calendario.add_component(actividad)
        self.archivo.write_bytes(calendario.to_ical())

    def comprobar_rechazo(self, *argumentos, mensaje: str) -> None:
        ejecutable = "espe.exe" if os.name == "nt" else "espe"
        comando = Path(sysconfig.get_path("scripts")) / ejecutable
        resultado = subprocess.run(
            [comando, *argumentos],
            cwd=self.directorio,
            capture_output=True,
            encoding="utf-8",
            timeout=20,
        )
        self.assertEqual(resultado.returncode, 1, resultado)
        self.assertEqual(resultado.stdout, "")
        self.assertIn(mensaje, resultado.stderr)
        for privado in ("Traceback", str(self.directorio), self.archivo.name, TITULO, UID):
            self.assertNotIn(privado, resultado.stderr)

    def test_calendario_valido_con_unicode(self):
        self.escribir(evento())
        original = self.archivo.read_bytes()
        vencimientos, omitidos = tareas.leer_vencimientos(self.archivo, ZONA)
        self.assertEqual(omitidos, 0)
        self.assertEqual(len(vencimientos), 1)
        self.assertEqual(vencimientos[0].titulo, TITULO)
        self.assertEqual(vencimientos[0].uid, UID)
        self.assertIsNone(vencimientos[0].hora)
        self.assertEqual(self.archivo.read_bytes(), original)

    def test_archivo_vacio(self):
        self.archivo.touch()
        with self.assertRaisesRegex(tareas.ErrorValidacionICS, "vacío"):
            tareas.cargar_calendario(self.archivo)

    def test_tamano_exacto(self):
        self.escribir(evento())
        with patch.object(tareas, "MAX_BYTES_ICS", self.archivo.stat().st_size):
            calendario = tareas.cargar_calendario(self.archivo)
        self.assertEqual(len(calendario.events), 1)

    def test_exceso_de_tamano_se_rechaza_antes_de_abrir(self):
        self.escribir(evento())
        limite = self.archivo.stat().st_size - 1
        with (
            patch.object(tareas, "MAX_BYTES_ICS", limite),
            patch.object(Path, "open") as abrir,
            self.assertRaisesRegex(tareas.ErrorValidacionICS, f"{limite} bytes"),
        ):
            tareas.cargar_calendario(self.archivo)
        abrir.assert_not_called()

    def test_directorio(self):
        with self.assertRaisesRegex(tareas.ErrorValidacionICS, "archivo regular"):
            tareas.cargar_calendario(self.directorio)

    def test_archivo_inexistente(self):
        self.comprobar_rechazo("tareas", "--archivo", self.archivo, mensaje="No se pudo leer")

    def test_cantidad_exacta_de_eventos(self):
        self.escribir(evento(), evento(uid="otro"))
        with patch.object(tareas, "MAX_EVENTOS_ICS", 2):
            vencimientos, _ = tareas.leer_vencimientos(self.archivo, ZONA)
        self.assertEqual(len(vencimientos), 2)

    def test_exceso_de_eventos_incluye_los_descartados(self):
        self.escribir(evento(), evento(uid="otro"), evento("Reunión", "tercero"))
        with (
            patch.object(tareas, "MAX_EVENTOS_ICS", 2),
            self.assertRaisesRegex(tareas.ErrorValidacionICS, "2 eventos"),
        ):
            tareas.leer_vencimientos(self.archivo, ZONA)

    def test_titulo_excesivo_antes_de_filtrar(self):
        self.escribir(evento("Á" * (tareas.MAX_CARACTERES_TITULO + 1)))
        with self.assertRaisesRegex(tareas.ErrorValidacionICS, "título.*1000 caracteres"):
            tareas.leer_vencimientos(self.archivo, ZONA)

    def test_uid_excesivo_sin_truncar(self):
        self.escribir(evento(uid="x" * (tareas.MAX_CARACTERES_UID + 1)))
        with self.assertRaisesRegex(tareas.ErrorValidacionICS, "UID.*512 caracteres"):
            tareas.cargar_calendario(self.archivo)

    def test_exceso_de_categorias_en_varias_propiedades(self):
        actividad = evento()
        actividad.add("categories", ["90001"] * tareas.MAX_CATEGORIAS_POR_EVENTO)
        actividad.add("categories", ["otra"])
        self.escribir(actividad)
        with self.assertRaisesRegex(tareas.ErrorValidacionICS, "100 categorías"):
            tareas.cargar_calendario(self.archivo)

    def test_categorias_repetidas_se_validan_sin_fusionar(self):
        actividad = evento()
        actividad.add("categories", ["90001", "Texto, con coma"])
        actividad.add("categories", ["90002"])
        self.escribir(actividad)
        with patch.object(tareas, "MAX_CATEGORIAS_POR_EVENTO", 3):
            calendario = tareas.cargar_calendario(self.archivo)
        self.assertEqual(len(calendario.events[0]["CATEGORIES"]), 2)

    def test_conserva_configuracion_anterior(self):
        self.escribir(evento())
        anterior = self.archivo.rename(self.directorio / "anterior.ics")
        configuracion.guardar_calendario(anterior)
        original = configuracion.ruta_configuracion().read_bytes()
        self.escribir(evento(uid="x" * (tareas.MAX_CARACTERES_UID + 1)))
        self.comprobar_rechazo("calendario", "usar", self.archivo, mensaje="512 caracteres")
        self.assertEqual(configuracion.ruta_configuracion().read_bytes(), original)
        self.assertEqual(configuracion.calendario_guardado(), anterior)

    def test_sin_exportaciones_parciales(self):
        self.escribir(evento(), evento("x" * (tareas.MAX_CARACTERES_TITULO + 1), "otro"))
        for formato in ("csv", "json"):
            with self.subTest(formato=formato):
                self.comprobar_rechazo(
                    "exportar", "--formato", formato, "--archivo", self.archivo,
                    mensaje="1000 caracteres",
                )
                self.assertFalse((self.directorio / f"vencimientos.{formato}").exists())

    def test_conserva_estados_ante_rechazo(self):
        entregas.guardar_estado(UID, "pendiente")
        original = entregas.ruta_registro().read_bytes()
        self.escribir(evento(), evento(uid="x" * (tareas.MAX_CARACTERES_UID + 1)))
        self.comprobar_rechazo(
            "entrega", "marcar", UID, "entregada", "--archivo", self.archivo,
            mensaje="512 caracteres",
        )
        self.assertEqual(entregas.ruta_registro().read_bytes(), original)
        self.assertEqual(entregas.leer_estados(), {UID: "pendiente"})

    def test_mensajes_y_codigo_de_salida_sin_datos_privados(self):
        titulo = TITULO.ljust(tareas.MAX_CARACTERES_TITULO + 1, "x")
        self.escribir(evento(), evento(titulo, "otro"))
        for comando in ("tareas", "dashboard"):
            with self.subTest(comando=comando):
                self.comprobar_rechazo(
                    comando, "--archivo", self.archivo, mensaje="1000 caracteres"
                )

    def test_crecimiento_durante_la_lectura(self):
        self.escribir(evento())
        limite = self.archivo.stat().st_size
        entrada = BytesIO(self.archivo.read_bytes() + b"datos adicionales")
        with (
            patch.object(tareas, "MAX_BYTES_ICS", limite),
            patch.object(Path, "open", return_value=entrada),
            patch.object(entrada, "read", wraps=entrada.read) as leer,
            patch.object(Calendar, "from_ical") as interpretar,
            self.assertRaisesRegex(tareas.ErrorValidacionICS, f"{limite} bytes"),
        ):
            tareas.cargar_calendario(self.archivo)
        leer.assert_called_once_with(limite + 1)
        self.assertTrue(entrada.closed)
        interpretar.assert_not_called()

    def test_campos_exactamente_en_el_limite(self):
        titulo = TITULO.ljust(tareas.MAX_CARACTERES_TITULO, "á")
        uid = "ñ" * tareas.MAX_CARACTERES_UID
        actividad = evento(titulo, uid)
        actividad.add("categories", ["90001"] * tareas.MAX_CATEGORIAS_POR_EVENTO)
        self.escribir(actividad)
        vencimientos, _ = tareas.leer_vencimientos(self.archivo, ZONA)
        self.assertEqual(vencimientos[0].titulo, titulo)
        self.assertEqual(vencimientos[0].uid, uid)
        self.assertEqual(vencimientos[0].nrcs, ("90001",))
