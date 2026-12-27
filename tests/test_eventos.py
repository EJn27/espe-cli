"""Revisiones e instancias de calendarios ficticios en un perfil temporal."""

import csv
import json
import os
import sys
import tempfile
import unittest
from contextlib import chdir, redirect_stderr, redirect_stdout
from datetime import date, datetime, time, timedelta
from io import StringIO
from pathlib import Path
from unittest.mock import patch

from espe_cli import cli, entregas, tareas

UID = "actividad@prueba.example.invalid"
TITULO = "Informe ficticio"


def evento(*propiedades, uid=UID, fecha="20261215", titulo=TITULO):
    """Permite omitir propiedades y repetirlas incluso en entradas malformadas."""
    lineas = ["BEGIN:VEVENT"]
    if uid is not None:
        lineas.append(f"UID:{uid}")
    if titulo is not None:
        lineas.append(f"SUMMARY:Vencimiento de {titulo}")
    if fecha is not None:
        lineas.append(f"DTSTART;VALUE=DATE:{fecha}")
    return "\n".join([*lineas, *propiedades, "END:VEVENT"])


def cancelacion(*propiedades):
    return evento("STATUS:CANCELLED", *propiedades, fecha=None, titulo=None)


class PruebasEventos(unittest.TestCase):
    def setUp(self):
        self.base = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(chdir(self.base))
        perfil = str(self.base / "perfil ficticio")
        self.enterContext(
            patch.dict(os.environ, {"LOCALAPPDATA": perfil, "XDG_CONFIG_HOME": perfil})
        )
        self.archivo = self.base / "prueba.ics"
        self.zona = tareas.obtener_zona()

    def escribir(self, *eventos, metodo=None):
        lineas = ["BEGIN:VCALENDAR", "VERSION:2.0", "PRODID:-//ESPE-CLI//Prueba//ES"]
        if metodo:
            lineas.append(f"METHOD:{metodo}")
        self.archivo.write_text(
            "\n".join([*lineas, *eventos, "END:VCALENDAR", ""]), encoding="utf-8"
        )

    def ejecutar(self, *argumentos, codigo=0):
        salida, avisos = StringIO(), StringIO()
        with (
            patch.object(sys, "argv", ["espe", *argumentos, "--archivo", str(self.archivo)]),
            redirect_stdout(salida),
            redirect_stderr(avisos),
        ):
            resultado = cli.principal()
        self.assertEqual(resultado, codigo, avisos.getvalue())
        if codigo:
            self.assertEqual(salida.getvalue(), "")
        for dato in (TITULO, UID, str(self.base), "Traceback"):
            self.assertNotIn(dato, avisos.getvalue())
        return salida.getvalue(), avisos.getvalue()

    def consultar(self):
        resultado = tareas.consultar_vencimientos(self.archivo, self.zona)
        self.assertIsNotNone(resultado)
        return resultado

    def leer_exportacion(self, formato):
        ruta = self.base / f"vencimientos.{formato}"
        with ruta.open(encoding="utf-8-sig", newline="") as archivo:
            if formato == "csv":
                return list(csv.DictReader(archivo, delimiter=";"))
            return json.load(archivo)["vencimientos"]

    def test_estados_y_actividades_distintas_con_igual_titulo_y_fecha(self):
        self.escribir(
            evento(), evento("STATUS:CONFIRMED", uid="otro"),
            evento("STATUS:TENTATIVE", uid="tentativo"),
            evento("STATUS:cancelled", uid="cancelado"),
        )
        actividades, avisos = self.consultar()
        self.assertCountEqual([a.uid for a in actividades], [UID, "otro", "tentativo"])
        self.assertEqual(avisos.cancelados, 1)
        self.assertEqual(avisos.duplicados, 0)
        self.assertTrue(all(a.hora is None and not a.codigos_materia for a in actividades))

    def test_duplicados_inequivocos_y_advertencias_agrupadas(self):
        self.escribir(
            evento(), evento(), evento(), evento("STATUS:CANCELLED", uid="a"),
            evento("STATUS:CANCELLED", uid="b"),
        )
        salida, avisos = self.ejecutar("tareas")
        self.assertEqual(salida.count(TITULO), 1)
        self.assertIn("Duplicados descartados: 2", avisos)
        self.assertIn("Eventos cancelados: 2", avisos)
        self.assertEqual(len(avisos.splitlines()), 2)

    def test_sin_uid_son_independientes_y_no_admiten_estado(self):
        self.escribir(evento(uid=None), evento(uid=None), evento(uid=None, titulo="Otra"))
        salida, avisos = self.ejecutar("tareas", "--estados")
        self.assertEqual(salida.count("sin ID"), 3)
        self.assertEqual(avisos, "")
        salida, avisos = self.ejecutar("tareas", "--pendientes")
        self.assertNotIn(TITULO, salida)
        self.assertIn("ID utilizable: 3", avisos)
        self.ejecutar("entrega", "marcar", "", "pendiente", codigo=1)
        self.assertFalse(entregas.ruta_registro().exists())

    def test_reprogramacion_en_ambos_sentidos_y_en_ambos_ordenes(self):
        antigua = evento("DTSTAMP:20260102T100000Z")
        for dia in (11, 24):
            nueva = evento(
                "SEQUENCE:2", "DTSTAMP:20260101T100000Z", "CATEGORIES:202651_90001",
                fecha=f"202612{dia}", titulo="Nuevo título",
            )
            for orden in ((antigua, nueva), (nueva, antigua)):
                with self.subTest(dia=dia, nueva_primera=orden[0] == nueva):
                    self.escribir(*orden)
                    actividades, avisos = self.consultar()
                    self.assertEqual(len(actividades), 1)
                    self.assertEqual(actividades[0].dia, date(2026, 12, dia))
                    self.assertEqual(actividades[0].titulo, "Vencimiento de Nuevo título")
                    self.assertEqual(actividades[0].nrcs, ("90001",))
                    self.assertEqual(avisos.anteriores, 1)

    def test_cancelacion_minima_y_reactivacion_posterior(self):
        for orden in (
            (evento("SEQUENCE:1"), cancelacion("SEQUENCE:2")),
            (cancelacion("SEQUENCE:2"), evento("SEQUENCE:1")),
        ):
            with self.subTest(cancelacion_primera="CANCELLED" in orden[0]):
                self.escribir(*orden)
                actividades, avisos = self.consultar()
                self.assertEqual(actividades, [])
                self.assertEqual((avisos.anteriores, avisos.cancelados), (1, 1))
                self.assertEqual(avisos.invalidos, 0)
        self.escribir(cancelacion("SEQUENCE:2"), evento("SEQUENCE:3"))
        self.assertEqual(len(self.consultar()[0]), 1)

    def test_desempate_con_marcas_utc_comparables(self):
        for propiedad in ("LAST-MODIFIED", "DTSTAMP"):
            with self.subTest(propiedad=propiedad):
                self.escribir(
                    cancelacion(f"{propiedad}:20261201T090000Z", "SEQUENCE:0"),
                    evento(f"{propiedad}:20261130T090000Z"),
                )
                actividades, avisos = self.consultar()
                self.assertEqual(actividades, [])
                self.assertEqual(avisos.cancelados, 1)

    def test_dtstamp_con_metodo_no_demuestra_una_revision(self):
        self.escribir(
            evento("DTSTAMP:20261101T120000Z"),
            evento("DTSTAMP:20261102T120000Z", fecha="20261210"),
            metodo="PUBLISH",
        )
        actividades, avisos = self.consultar()
        self.assertEqual(actividades, [])
        self.assertEqual(avisos.ambiguos, 1)

    def test_conflictos_sin_evidencia_no_permiten_marcar(self):
        for conflicto in (
            evento(fecha="20261210"), evento(titulo="Distinto"), cancelacion(),
            evento("SEQUENCE:incorrecto"), evento("SEQUENCE:-1"),
            evento("SEQUENCE;VALUE=BOOLEAN:TRUE"),
            evento("SEQUENCE:2", "SEQUENCE:1"), evento("DTSTAMP:20260101T000000Z"),
        ):
            with self.subTest(conflicto=conflicto):
                self.escribir(evento(), conflicto)
                salida, avisos = self.ejecutar("tareas", "--pendientes")
                self.assertIn("ambiguos", avisos)
                self.assertIn("eventos válidos", salida)
                self.ejecutar("entrega", "marcar", UID, "entregada", codigo=1)
                self.assertFalse(entregas.ruta_registro().exists())

    def test_linea_ilegible_no_se_confunde_con_un_duplicado_valido(self):
        defectuoso = evento("línea incorrecta")
        for orden in ((evento(), defectuoso), (defectuoso, evento())):
            with self.subTest(primero_defectuoso=orden[0] == defectuoso):
                self.escribir(*orden)
                actividades, avisos = self.consultar()
                self.assertEqual(actividades, [])
                self.assertEqual((avisos.ambiguos, avisos.duplicados), (1, 0))

    def test_cancelacion_con_uid_repetido_bloquea_solo_los_ids_implicados(self):
        self.escribir(
            evento(), evento(uid="otro"), evento(uid="libre"),
            cancelacion("UID:otro", "SEQUENCE:2"),
        )
        actividades, avisos = self.consultar()
        self.assertEqual([a.uid for a in actividades], ["libre"])
        self.assertEqual(avisos.ambiguos, 1)
        self.ejecutar("entrega", "marcar", UID, "pendiente", codigo=1)
        self.assertFalse(entregas.ruta_registro().exists())

    def test_una_revision_incompleta_no_reactiva_la_anterior(self):
        for incompleta in (
            evento("SEQUENCE:1", "DTEND;VALUE=DATE:20261231", fecha=None),
            evento("SEQUENCE:1", titulo=None), evento("SEQUENCE:1", fecha="20261301"),
            evento("SEQUENCE:1", "DTSTART;TZID=Area/Desconocida:20261218T100000", fecha=None),
            evento("SEQUENCE:1", "STATUS:CANCELLED", "STATUS:CONFIRMED"),
            evento("SEQUENCE:1", "DTSTART;VALUE=DATE:20261215T120000Z", fecha=None),
        ):
            with self.subTest(incompleta=incompleta):
                self.escribir(incompleta, evento())
                actividades, avisos = self.consultar()
                self.assertEqual(actividades, [])
                self.assertTrue(avisos.incompleto)

    def test_rrule_finita_o_ilimitada_solo_con_fecha_explicita(self):
        for regla in ("FREQ=DAILY;COUNT=3", "FREQ=SECONDLY"):
            with self.subTest(regla=regla):
                self.escribir(evento(f"RRULE:{regla}"))
                salida, avisos = self.ejecutar("tareas")
                self.assertEqual(salida.count(TITULO), 1)
                self.assertIn("15/12/2026  sin hora", salida)
                self.assertIn("Series recurrentes incompletas: 1", avisos)
                self.assertIn("RRULE", avisos)

    def test_rdate_exdate_repetidas_incluyen_y_excluyen_el_inicio(self):
        self.escribir(evento(
            "RDATE;VALUE=DATE:20261215,20261216,20261217",
            "RDATE;VALUE=DATE:20261217,20261218",
            "EXDATE;VALUE=DATE:20261215", "EXDATE;VALUE=DATE:20261217",
        ))
        actividades, avisos = self.consultar()
        self.assertEqual([a.dia.day for a in actividades], [16, 18])
        self.assertTrue(all(a.hora is None for a in actividades))
        self.assertEqual((avisos.excluidos, avisos.duplicados), (2, 2))
        self.assertFalse(avisos.incompleto)

    def test_exclusion_en_utc_equivale_al_instante_de_ecuador(self):
        self.escribir(evento(
            "DTSTART;TZID=America/Guayaquil:20261215T230000",
            "RDATE;TZID=America/Guayaquil:20261216T230000",
            "EXDATE:20261216T040000Z", fecha=None,
        ))
        actividades, avisos = self.consultar()
        self.assertEqual([(a.dia.day, a.hora) for a in actividades], [(16, time(23))])
        self.assertEqual(avisos.excluidos, 1)

    def test_instancias_sueltas_del_mismo_uid_con_revisiones_independientes(self):
        primera = "RECURRENCE-ID;VALUE=DATE:20261211"
        segunda = "RECURRENCE-ID;VALUE=DATE:20261212"
        self.escribir(
            evento(primera, "SEQUENCE:3", fecha="20261210"),
            evento(segunda, "SEQUENCE:1", fecha="20261212"),
            evento(primera, "SEQUENCE:2", fecha="20261211"),
            evento(segunda, "SEQUENCE:1", fecha="20261212"),
        )
        actividades, avisos = self.consultar()
        self.assertEqual([a.dia.day for a in actividades], [10, 12])
        self.assertEqual((avisos.anteriores, avisos.duplicados), (1, 1))
        self.assertEqual(avisos.series_incompletas, 1)

    def test_cancelar_y_mover_instancias_sustituye_sus_fechas_originales(self):
        primera = "RECURRENCE-ID;VALUE=DATE:20261215"
        self.escribir(
            cancelacion(primera, "SEQUENCE:2"),
            evento("RECURRENCE-ID;VALUE=DATE:20261216", fecha="20261220"),
            evento("RDATE;VALUE=DATE:20261216,20261217"),
            evento(primera, "SEQUENCE:1"),
        )
        actividades, avisos = self.consultar()
        self.assertEqual([a.dia.day for a in actividades], [17, 20])
        self.assertEqual(avisos.cancelados, 1)

    def test_exdate_conserva_el_traslado_vigente_sin_duplicar_la_instancia(self):
        base = evento(
            "RDATE;VALUE=DATE:20270111,20270118", "EXDATE;VALUE=DATE:20270111",
            fecha="20270104",
        )
        original = "RECURRENCE-ID;VALUE=DATE:20270111"
        antigua = evento(original, "SEQUENCE:1", fecha="20270112")
        for dia in (9, 13):
            nueva = evento(original, "SEQUENCE:2", fecha=f"202701{dia:02d}")
            for orden in ((antigua, nueva), (nueva, antigua)):
                with self.subTest(dia=dia, nueva_primera=orden[0] == nueva):
                    self.escribir(base, *orden, nueva)
                    actividades, avisos = self.consultar()
                    self.assertEqual(
                        [a.dia for a in actividades], [date(2027, 1, d) for d in (4, dia, 18)]
                    )
                    self.assertTrue(all(a.hora is None for a in actividades))
                    self.assertEqual(avisos.excluidos, 1)
                    self.assertEqual((avisos.anteriores, avisos.duplicados), (1, 1))
                    self.assertFalse(avisos.incompleto)

    def test_exdate_no_oculta_cancelaciones_ni_contradicciones(self):
        base = evento("RDATE;VALUE=DATE:20261216", "EXDATE;VALUE=DATE:20261216")
        original = "RECURRENCE-ID;VALUE=DATE:20261216"
        traslado = evento(original, "SEQUENCE:1", fecha="20261217")
        baja = cancelacion(original, "SEQUENCE:2")
        conflicto = evento(original, "SEQUENCE:1", fecha="20261218")
        for revisiones, aviso in (
            ((baja,), "Eventos cancelados: 1"),
            ((traslado, baja), "Eventos cancelados: 1"),
            ((baja, traslado), "Eventos cancelados: 1"),
            ((traslado, conflicto), "Eventos ambiguos omitidos: 1"),
            ((evento(original, fecha="20261216"),), "Eventos ambiguos omitidos: 1"),
        ):
            with self.subTest(revisiones=revisiones):
                self.escribir(base, *revisiones)
                salida, avisos = self.ejecutar("tareas")
                self.assertEqual(salida.count("Vencimiento de"), 1)
                self.assertIn("15/12/2026", salida)
                self.assertIn(aviso, avisos)

    def test_traslado_con_exdate_equivalente_en_utc_y_ecuador(self):
        self.escribir(
            evento(
                "DTSTART;TZID=America/Guayaquil:20270104T230000",
                "RRULE:FREQ=WEEKLY", "EXDATE:20270112T040000Z", fecha=None,
            ),
            evento(
                "RECURRENCE-ID;TZID=America/Guayaquil:20270111T230000",
                "DTSTART:20270114T040000Z", fecha=None,
            ),
        )
        actividades, avisos = self.consultar()
        self.assertEqual(
            [(a.dia, a.hora) for a in actividades],
            [(date(2027, 1, d), time(23)) for d in (4, 13)],
        )
        self.assertEqual((avisos.excluidos, avisos.series_incompletas), (1, 1))

    def test_traslado_con_exdate_coincide_en_consultas_y_exportaciones(self):
        hoy = datetime.now(self.zona).date()
        original = hoy + timedelta(days=1)
        destino = hoy + timedelta(days=2)
        self.escribir(
            evento(
                f"RDATE;VALUE=DATE:{original:%Y%m%d}", f"EXDATE;VALUE=DATE:{original:%Y%m%d}",
                fecha=hoy.strftime("%Y%m%d"),
            ),
            evento(
                f"RECURRENCE-ID;VALUE=DATE:{original:%Y%m%d}",
                fecha=destino.strftime("%Y%m%d"), titulo="Traslado",
            ),
        )
        for comando in ("tareas", "dashboard"):
            with self.subTest(comando=comando):
                salida, avisos = self.ejecutar(comando)
                self.assertIn("Fechas excluidas: 1", avisos)
                self.assertEqual(salida.count("Vencimiento de"), 2)
                self.assertIn(f"{destino:%d/%m/%Y}  sin hora  Vencimiento de Traslado", salida)
                self.assertNotIn(f"{original:%d/%m/%Y}  sin hora", salida)
        for formato in ("csv", "json"):
            with self.subTest(formato=formato):
                _, avisos = self.ejecutar("exportar", "--formato", formato)
                self.assertIn("Fechas excluidas: 1", avisos)
                filas = self.leer_exportacion(formato)
                self.assertEqual(
                    [fila["fecha"] for fila in filas], [hoy.isoformat(), destino.isoformat()]
                )
                self.assertEqual(filas[1]["titulo"], "Vencimiento de Traslado")

        # Los dos VEVENT y la RDATE cuentan antes de resolver exclusiones.
        with patch.object(tareas, "MAX_EVENTOS_ICS", 2):
            _, avisos = self.ejecutar("tareas", codigo=1)
            self.assertIn("límite de 2 eventos", avisos)

    def test_una_excepcion_ambigua_no_recupera_la_fecha_original(self):
        original = "RECURRENCE-ID;VALUE=DATE:20261215"
        self.escribir(
            evento("RDATE;VALUE=DATE:20261216"),
            evento(original, fecha="20261218"), evento(original, fecha="20261219"),
        )
        actividades, avisos = self.consultar()
        self.assertEqual([a.dia.day for a in actividades], [16])
        self.assertEqual(avisos.ambiguos, 1)

    def test_cancelacion_de_serie_impide_recuperar_una_instancia(self):
        self.escribir(
            evento("RRULE:FREQ=WEEKLY"), cancelacion("SEQUENCE:2"),
            evento("RECURRENCE-ID;VALUE=DATE:20261222", fecha="20261223"),
        )
        actividades, avisos = self.consultar()
        self.assertEqual(actividades, [])
        self.assertEqual(avisos.cancelados, 1)

    def test_periodos_y_rangos_no_soportados_se_comunican(self):
        for propiedad in ("RDATE;VALUE=PERIOD:20261216T130000Z/PT1H", "RDATE:incorrecta"):
            with self.subTest(propiedad=propiedad):
                self.escribir(evento(propiedad))
                actividades, avisos = self.consultar()
                self.assertEqual([a.dia.day for a in actividades], [15])
                self.assertEqual(avisos.series_incompletas, 1)
        self.escribir(
            evento("RDATE;VALUE=DATE:20261216"),
            cancelacion("RECURRENCE-ID;VALUE=DATE;RANGE=THISANDFUTURE:20261215"),
        )
        actividades, avisos = self.consultar()
        self.assertEqual(actividades, [])
        self.assertTrue(avisos.incompleto)

    def test_limites_antes_de_descartar_fechas_o_crear_exportaciones(self):
        with patch.object(tareas, "MAX_EVENTOS_ICS", 2):
            self.escribir(evento("RDATE;VALUE=DATE:20261216"))
            self.assertEqual(len(self.consultar()[0]), 2)
            for propiedad in (
                "RDATE;VALUE=DATE:20261215,20261215",
                "EXDATE;VALUE=DATE:20261215,20261216,20261217",
            ):
                with self.subTest(propiedad=propiedad):
                    self.escribir(evento(propiedad, "STATUS:CANCELLED"))
                    _, avisos = self.ejecutar("exportar", "--formato", "json", codigo=1)
                    self.assertIn("límite", avisos)
                    self.assertFalse(Path("vencimientos.json").exists())

    def test_consultas_panel_y_exportaciones_comparten_la_seleccion(self):
        hoy = datetime.now(self.zona).strftime("%Y%m%d")
        nueva = evento(
            "SEQUENCE:2", "CATEGORIES:202651_90001", uid="activa", fecha=hoy, titulo="Vigente"
        )
        self.escribir(
            evento(fecha=hoy), cancelacion("SEQUENCE:1"),
            evento("SEQUENCE:1", uid="activa", fecha=hoy, titulo="Anterior"), nueva, nueva,
        )
        original = self.archivo.read_bytes()
        for uid in (UID, "activa"):
            entregas.guardar_estado(uid, "pendiente")
        registro = entregas.ruta_registro().read_bytes()
        for comando in (
            ("tareas",), ("tareas", "--estados"), ("tareas", "--pendientes"),
            ("tareas", "--materia", "90001"), ("dashboard",),
        ):
            with self.subTest(comando=comando):
                salida, avisos = self.ejecutar(*comando)
                self.assertEqual(salida.count("Vencimiento de Vigente"), 1)
                self.assertNotIn(TITULO, salida)
                self.assertNotIn("Anterior", salida)
                self.assertNotIn(UID, salida)
                self.assertIn("cancelados: 1", avisos)
                self.assertIn("antiguas descartadas: 2", avisos)

        for formato in ("csv", "json"):
            with self.subTest(formato=formato):
                _, avisos = self.ejecutar("exportar", "--formato", formato)
                self.assertIn("cancelados: 1", avisos)
                filas = self.leer_exportacion(formato)
                self.assertEqual([f["titulo"] for f in filas], ["Vencimiento de Vigente"])
                self.assertEqual(
                    set(filas[0]),
                    {"fecha", "hora", "titulo", "materias", "nrcs", "codigos_materia"},
                )
        self.ejecutar("entrega", "marcar", UID, "entregada", codigo=1)
        self.assertEqual(self.archivo.read_bytes(), original)
        self.assertEqual(entregas.ruta_registro().read_bytes(), registro)
        self.assertEqual(entregas.leer_estados()[UID], "pendiente")

    def test_no_asocia_el_estado_del_uid_a_instancias_ni_modifica_su_historial(self):
        entregas.guardar_estado(UID, "pendiente")
        anterior = entregas.ruta_registro().read_bytes()
        for propiedad in (
            "RDATE;VALUE=DATE:20261216", "RECURRENCE-ID;VALUE=DATE:20261214",
            "RRULE:FREQ=DAILY",
        ):
            with self.subTest(propiedad=propiedad):
                self.escribir(evento(propiedad))
                salida, _ = self.ejecutar("tareas", "--estados")
                self.assertIn("ID de serie", salida)
                self.assertNotIn("pendiente", salida)
                pendientes, _ = self.ejecutar("tareas", "--pendientes")
                self.assertNotIn(TITULO, pendientes)
                _, error = self.ejecutar("entrega", "marcar", UID, "entregada", codigo=1)
                self.assertIn("una sola instancia", error)
                self.assertEqual(entregas.ruta_registro().read_bytes(), anterior)

    def test_serie_incompleta_se_advierte_en_panel_y_exportacion(self):
        self.escribir(evento("RRULE:FREQ=WEEKLY", "EXDATE;VALUE=DATE:20261215"))
        salida, avisos = self.ejecutar("dashboard")
        self.assertIn("eventos válidos", salida)
        self.assertIn("incompletas: 1", avisos)
        _, avisos = self.ejecutar("exportar", "--formato", "json")
        self.assertIn("incompletas: 1", avisos)
        contenido = json.loads(Path("vencimientos.json").read_text(encoding="utf-8"))
        self.assertEqual(contenido["vencimientos"], [])
