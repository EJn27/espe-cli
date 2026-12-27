import csv
import json
import os
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from datetime import datetime
from io import StringIO
from pathlib import Path
from unittest.mock import patch
from zoneinfo import ZoneInfo

from icalendar import Calendar, Event

from espe_cli import cli, configuracion, entregas, exportacion, tareas
from espe_cli.textos import preparar_texto_terminal

TITULO = "Vencimiento de Análisis\n\t\x1b[31mparte ñ\x1b[0m \u202efinal"
TITULO_VISIBLE = "Vencimiento de Análisis parte ñ final"
UID = "diseño  7@espe-cli.example.invalid"
CODIGO = "202651_90001"


class PruebasTextoTerminal(unittest.TestCase):
    def test_conserva_texto_academico_y_unicode(self):
        for texto in (
            "Informe 2 (grupo A): 9/10, 90%.",
            "Álgebra, cálculo y física",
            "Año y diseño",
            "Lingüística bilingüe",
            "∑ x² ≥ π · √2 ≠ ∞",
            "Ελληνικά 日本語 العربية 👩‍💻",
            "cafe\u0301",
        ):
            with self.subTest(texto=texto):
                self.assertEqual(preparar_texto_terminal(texto), texto)

    def test_separadores_forman_una_sola_linea(self):
        separadores = ("\n", "\r", "\t", "\r\n", " \t \n   \r", "\u2028", "\u2029", "\x85")
        for separador in separadores:
            with self.subTest(separador=separador):
                texto = f"Primera{separador}parte"
                self.assertEqual(preparar_texto_terminal(texto), "Primera parte")

    def test_vacios_espacios_y_controles_solos(self):
        casos = ("", "    ", "\n\r\t", "\0\a\b\x7f\x80", "\u202e\u2069", "\x1b[2J", "\u200d")
        for texto in casos:
            with self.subTest(texto=texto):
                self.assertEqual(preparar_texto_terminal(texto), "")

    def test_controles_invisibles_y_direccionales(self):
        controles = ("\0", "\a", "\b", "\x7f", "\x80", "\u202e", "\u2066", "\u200b", "\ufeff")
        for control in controles:
            with self.subTest(control=control):
                self.assertEqual(preparar_texto_terminal("Te" + control + "ma"), "Tema")

    def test_secuencias_ansi_y_enlaces(self):
        for texto in (
            "\x1b[1;31mTema\x1b[0m",
            "\x9b2JTema\x9b0m",
            "\x1b]0;Título de ventana\aTema",
            "\x1b]8;;enlace-ficticio\x1b\\Tema\x1b]8;;\x1b\\",
            "\x9d0;Título de ventana\x9cTema",
        ):
            with self.subTest(texto=texto):
                self.assertEqual(preparar_texto_terminal(texto), "Tema")


class PruebasPresentacionCLI(unittest.TestCase):
    def setUp(self):
        self.base = Path(self.enterContext(tempfile.TemporaryDirectory()))
        perfil = str(self.base / "perfil")
        entorno = {
            "LOCALAPPDATA": perfil,
            "XDG_CONFIG_HOME": perfil,
            "PYTHON_COLORS": "0",
        }
        self.enterContext(patch.dict(os.environ, entorno))
        self.archivo = self.base / "prueba\u202e.ics"
        self.hoy = datetime.now(ZoneInfo(tareas.ZONA_ECUADOR)).date()

    def escribir(self, *eventos: tuple[str, str]) -> None:
        calendario = Calendar()
        calendario.add("version", "2.0")
        calendario.add("prodid", "-//ESPE-CLI//Pruebas de texto//ES")
        for uid, titulo in eventos:
            evento = Event()
            evento.add("uid", uid)
            evento.add("summary", titulo)
            evento.add("dtstart", self.hoy)
            evento.add("categories", [CODIGO])
            calendario.add_component(evento)
        self.archivo.write_bytes(calendario.to_ical())

    def ejecutar(self, *argumentos, codigo=0, aviso=None) -> str:
        salida, errores = StringIO(), StringIO()
        with (
            patch.object(sys, "argv", ["espe", *map(str, argumentos)]),
            redirect_stdout(salida),
            redirect_stderr(errores),
        ):
            resultado = cli.principal()
        self.assertEqual(resultado, codigo, errores.getvalue())
        if aviso is None:
            self.assertEqual(errores.getvalue(), "")
        else:
            self.assertIn(aviso, errores.getvalue())
        for linea in (salida.getvalue() + errores.getvalue()).split("\n"):
            self.assertTrue(linea.isprintable(), repr(linea))
        return salida.getvalue()

    def test_tareas_y_filtros_conservan_el_formato(self):
        self.escribir((UID, TITULO))
        self.ejecutar("calendario", "usar", self.archivo)
        self.assertEqual(configuracion.calendario_guardado(), self.archivo)
        self.ejecutar("calendario", "nombrar-materia", CODIGO, "Álgebra")
        for argumentos in ((), ("--semana",), ("--proximos", "1"), ("--materia", "algebra")):
            with self.subTest(argumentos=argumentos):
                salida = self.ejecutar("tareas", *argumentos)
                esperado = [
                    "Vencimientos de MiCampus (hora de Ecuador continental)",
                    f"{self.hoy:%d/%m/%Y}  sin hora  {TITULO_VISIBLE}  Álgebra  [NRC 90001]",
                ]
                self.assertEqual(salida.splitlines(), esperado)

    def test_confirmacion_de_materia_y_rechazo_de_controles(self):
        nombre = "Diseño y lingüística"
        salida = self.ejecutar("calendario", "nombrar-materia", CODIGO, nombre)
        self.assertEqual(salida, f"Nombre guardado para {CODIGO}: {nombre}\n")
        self.ejecutar(
            "calendario", "nombrar-materia", CODIGO, "Nombre\nalterado",
            codigo=1, aviso="Escribe un nombre",
        )
        self.assertEqual(configuracion.leer_nombres_materias(), {CODIGO: nombre})

    def test_filtro_no_utiliza_la_representacion_visual(self):
        self.escribir((UID, TITULO))
        configuracion.guardar_nombre_materia(CODIGO, "Álgebra")
        salida = self.ejecutar(
            "tareas", "--archivo", self.archivo, "--materia", "\x1b[32mÁlgebra\x1b[0m"
        )
        self.assertIn("No se encontraron vencimientos para la materia Álgebra", salida)
        self.assertNotIn(TITULO_VISIBLE, salida)

    def test_panel_preserva_saltos_de_seccion(self):
        self.escribir((UID, TITULO))
        salida = self.ejecutar("dashboard", "--archivo", self.archivo)
        self.assertIn(f"\n\nHoy, {self.hoy:%d/%m/%Y} (1)\n", salida)
        self.assertIn(f"  {TITULO_VISIBLE}  [NRC 90001]\n\nDel ", salida)

    def test_titulo_en_el_limite_sin_recortar(self):
        titulo = "Vencimiento de ".ljust(tareas.MAX_CARACTERES_TITULO, "ü")
        self.escribir((UID, titulo))
        self.assertIn(titulo, self.ejecutar("tareas", "--archivo", self.archivo))

    def test_nombres_y_estados_externos_se_preparan_por_separado(self):
        actividad = tareas.Vencimiento(self.hoy, None, TITULO, (CODIGO,), UID)
        nombres = {CODIGO: "Diseño\nI"}
        estados = {UID: "\x1b[31mpendiente\x1b[0m"}
        salida = StringIO()
        with redirect_stdout(salida):
            tareas.imprimir_vencimientos([actividad], nombres, estados)
        self.assertIn(f"{TITULO_VISIBLE}  Diseño I  [NRC 90001]", salida.getvalue())
        self.assertIn(f"[Estado local: pendiente | ID: {UID}]", salida.getvalue())
        self.assertEqual(len(salida.getvalue().splitlines()), 1)
        self.assertEqual(nombres[CODIGO], "Diseño\nI")
        self.assertEqual(estados[UID], "\x1b[31mpendiente\x1b[0m")

    def test_confirmacion_y_estados_preservan_uid_distintos(self):
        otro = UID.replace("  ", " ")
        self.escribir((UID, TITULO), (otro, "Vencimiento de Otra actividad"))
        configuracion.guardar_calendario(self.archivo)
        entregas.guardar_estado(otro, "entregada")
        salida = self.ejecutar("entrega", "marcar", UID, "pendiente")
        self.assertEqual(salida, f"{TITULO_VISIBLE} | Estado local: pendiente\n")
        self.assertEqual(entregas.leer_estados(), {UID: "pendiente", otro: "entregada"})
        pendientes = self.ejecutar("tareas", "--pendientes")
        self.assertIn(f"pendiente | ID: {UID}", pendientes)
        self.assertNotIn("Otra actividad", pendientes)

    def test_uid_no_utilizables_no_comparten_estado_ni_modifican_sqlite(self):
        for uid in (" " + UID, UID + "\n", UID + "\u202e", "\x1b[31m" + UID):
            with self.subTest(uid=uid):
                self.escribir((UID, TITULO), (uid, "Vencimiento de Otra actividad"))
                configuracion.guardar_calendario(self.archivo)
                entregas.guardar_estado(UID, "pendiente")
                original = entregas.ruta_registro().read_bytes()
                salida = self.ejecutar("tareas", "--estados")
                self.assertEqual(salida.count("Estado local: pendiente"), 1)
                self.assertIn("ID no utilizable", salida)
                pendientes = self.ejecutar("tareas", "--pendientes", aviso="ID utilizable")
                self.assertNotIn("Otra actividad", pendientes)
                self.ejecutar(
                    "entrega", "marcar", uid, "entregada", codigo=1, aviso="ID no es utilizable"
                )
                self.assertEqual(entregas.ruta_registro().read_bytes(), original)

    def test_exportaciones_conservan_texto_original_y_proteccion_csv(self):
        self.escribir((UID, TITULO))
        nombre = "=1+2"
        configuracion.guardar_nombre_materia(CODIGO, nombre)
        for formato in ("json", "csv"):
            ruta = self.base / f"salida\u202e.{formato}"
            self.ejecutar(
                "exportar", "--formato", formato, "--archivo", self.archivo, "--salida", ruta
            )
            if formato == "json":
                fila = json.loads(ruta.read_text(encoding="utf-8"))["vencimientos"][0]
                self.assertEqual(fila["materias"], [nombre])
            else:
                with ruta.open(encoding="utf-8-sig", newline="") as archivo:
                    fila = next(csv.DictReader(archivo, delimiter=";"))
                self.assertEqual(fila["materias"], "'" + nombre)
            self.assertEqual(fila["titulo"], TITULO)

    def test_json_conserva_el_titulo_interpretado_y_la_terminal_lo_prepara(self):
        configuracion.guardar_nombre_materia(CODIGO, "Álgebra")
        casos = (
            ("Vencimiento de Informe  ", "Vencimiento de Informe"),
            ("  Vencimiento de Diseño", "Vencimiento de Diseño"),
            ("Vencimiento de A   y   B", "Vencimiento de A   y   B"),
            ("  Vencimiento de π ≥ 3 · ñ ü 日本語  ", "Vencimiento de π ≥ 3 · ñ ü 日本語"),
            ("  " + TITULO + "\t  ", TITULO_VISIBLE),
        )
        for indice, (titulo, visible) in enumerate(casos):
            with self.subTest(titulo=titulo):
                self.escribir((UID, titulo))
                original = self.archivo.read_bytes()
                interpretado = str(Calendar.from_ical(original).events[0]["SUMMARY"])
                self.assertEqual(interpretado, titulo)
                salida = self.ejecutar(
                    "tareas", "--archivo", self.archivo, "--materia", "algebra", "--estados"
                )
                self.assertEqual(len(salida.splitlines()), 2)
                self.assertIn(f"sin hora  {visible}  Álgebra", salida)
                self.assertIn(f"ID: {UID}]", salida)
                ruta = self.base / f"texto-{indice}.json"
                self.ejecutar(
                    "exportar", "--formato", "json", "--archivo", self.archivo,
                    "--salida", ruta,
                )
                datos = json.loads(ruta.read_text(encoding="utf-8"))
                self.assertEqual(datos["vencimientos"][0]["titulo"], interpretado)
                self.assertEqual(self.archivo.read_bytes(), original)

    def test_prefijos_csv_en_celdas_y_archivos(self):
        titulo = 'Vencimiento de Diseño; "parte A"'
        self.escribir((UID, titulo))
        prefijos = ("=", "+", "-", "@", "＝", "＋", "－", "＠", "\t", "\r", "\n", "  +")
        for indice, prefijo in enumerate(prefijos):
            with self.subTest(prefijo=prefijo):
                nombre = prefijo + "1+2"
                esperado = "'" + nombre
                self.assertEqual(exportacion.celda_csv(nombre), esperado)
                self.assertEqual(exportacion.celda_csv([nombre]), esperado)
                ruta = self.base / f"datos-{indice}.csv"
                # Inyectar el valor ya leído permite probar incluso controles que
                # la configuración rechaza al guardar un nombre de materia.
                with patch.object(cli, "leer_nombres_materias", return_value={CODIGO: nombre}):
                    self.ejecutar(
                        "exportar", "--formato", "csv", "--archivo", self.archivo,
                        "--salida", ruta,
                    )
                with ruta.open(encoding="utf-8-sig", newline="") as archivo:
                    (fila,) = csv.DictReader(archivo, delimiter=";")
                self.assertEqual(fila["materias"], esperado)
                self.assertEqual(fila["titulo"], titulo)
                self.assertEqual(fila["hora"], "")

    def test_celdas_csv_normales_listas_y_valores_vacios(self):
        for valor, esperado in (
            (None, ""), ("", ""), ([], ""), ("  Diseño ñ  ", "  Diseño ñ  "),
            (['A; "B"', "Álgebra"], 'A; "B" | Álgebra'),
            (["=1+2", "Cálculo"], "'=1+2 | Cálculo"),
            (["Cálculo", "+1"], "Cálculo | +1"),
        ):
            with self.subTest(valor=valor):
                self.assertEqual(exportacion.celda_csv(valor), esperado)

    def test_separador_preserva_ids_con_guion_en_el_registro(self):
        ids = (UID, "-prueba", "--doble", "--help", "--archivo")
        self.escribir(*[(uid, "Vencimiento de Prueba") for uid in ids])
        for uid in ids:
            with self.subTest(uid=uid):
                separador = ("--",) if uid.startswith("-") else ()
                self.ejecutar(
                    "entrega", "marcar", "--archivo", self.archivo,
                    *separador, uid, "pendiente",
                )
        self.assertEqual(entregas.leer_estados(), dict.fromkeys(ids, "pendiente"))
        estados = self.ejecutar("tareas", "--archivo", self.archivo, "--estados")
        for uid in ids:
            self.assertIn(f"pendiente | ID: {uid}]", estados)
        self.ejecutar(
            "entrega", "marcar", "--archivo", self.archivo, "--", "-prueba\n", "entregada",
            codigo=1, aviso="ID no es utilizable",
        )
        self.assertEqual(entregas.leer_estados(), dict.fromkeys(ids, "pendiente"))

    def test_ayuda_de_marcar_explica_el_separador(self):
        salida, errores = StringIO(), StringIO()
        with (
            patch.object(sys, "argv", ["espe", "entrega", "marcar", "--help"]),
            redirect_stdout(salida),
            redirect_stderr(errores),
            self.assertRaises(SystemExit) as fin,
        ):
            cli.principal()
        self.assertEqual(fin.exception.code, 0)
        self.assertEqual(errores.getvalue(), "")
        ayuda = " ".join(salida.getvalue().split())
        self.assertIn("--archivo", ayuda)
        self.assertIn("guion", ayuda)
        self.assertIn("-- -tarea pendiente", ayuda)
        self.assertFalse(entregas.ruta_registro().exists())

    def test_argumentos_invalidos_no_inyectan_lineas_en_el_error(self):
        errores = StringIO()
        argumentos = ["espe", "tareas", "--desconocido=valor\n\x1b[31mOTRA LÍNEA\x1b[0m"]
        with (
            patch.object(sys, "argv", argumentos),
            redirect_stderr(errores),
            self.assertRaises(SystemExit) as fin,
        ):
            cli.principal()
        self.assertEqual(fin.exception.code, 2)
        self.assertNotIn("\x1b", errores.getvalue())
        self.assertNotIn("\nOTRA LÍNEA", errores.getvalue())
        self.assertIn("error:", errores.getvalue())

    def test_error_de_calendario_respeta_la_linea_de_diagnostico(self):
        error = ValueError("Calendario\r\n\t\x1b[31mno válido\x1b[0m")
        with patch.object(cli, "guardar_calendario", side_effect=error):
            self.ejecutar(
                "calendario", "usar", self.archivo, codigo=1, aviso="Calendario no válido"
            )
