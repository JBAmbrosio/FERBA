# -*- coding: utf-8 -*-
from unittest.mock import patch

from odoo.tests.common import BaseCase

from ..controllers.sesion import CLAVE, SesionTrabajador


class _SesionFalsa(dict):
    should_rotate = False


class _PeticionFalsa:
    def __init__(self):
        self.session = _SesionFalsa()


RELOJ = 'odoo.addons.ferba_permisos.controllers.sesion.time.time'


class TestSesion(BaseCase):

    def setUp(self):
        super().setUp()
        self.peticion = _PeticionFalsa()
        self.sesion = SesionTrabajador(self.peticion)

    def test_iniciar_rota_y_guarda(self):
        with patch(RELOJ, return_value=1000.0):
            self.sesion.iniciar(7, 99, 'computadora', 3, token_liga='abc')
        self.assertTrue(self.peticion.session.should_rotate)
        self.assertEqual(self.peticion.session[CLAVE],
                         {'emp': 7, 'acceso': 99, 'canal': 'computadora', 'liga': 'abc',
                          'vence': 1180.0})

    def test_vence_por_inactividad_y_se_renueva_con_uso(self):
        with patch(RELOJ, return_value=1000.0):
            self.sesion.iniciar(7, 99, 'computadora', 3)
        with patch(RELOJ, return_value=1170.0):
            self.assertEqual(self.sesion.vigente(3)['emp'], 7)   # se renueva hasta 1350
        with patch(RELOJ, return_value=1340.0):
            self.assertIsNotNone(self.sesion.vigente(3))
        with patch(RELOJ, return_value=1600.0):
            self.assertIsNone(self.sesion.vigente(3))
        self.assertNotIn(CLAVE, self.peticion.session)

    def test_cerrar_solo_rota_si_se_pide(self):
        self.sesion.iniciar(7, 99, 'computadora', 3)
        self.peticion.session.should_rotate = False
        self.sesion.cerrar()
        self.assertFalse(self.peticion.session.should_rotate)
        self.sesion.iniciar(7, 99, 'computadora', 3)
        self.peticion.session.should_rotate = False
        self.assertEqual(self.sesion.cerrar(rotar=True)['emp'], 7)
        self.assertTrue(self.peticion.session.should_rotate)

    def test_basura_en_la_sesion_no_cuenta(self):
        self.peticion.session[CLAVE] = 'basura'
        self.assertIsNone(self.sesion.vigente(3))
        self.peticion.session[CLAVE] = {'emp': 0}
        self.assertIsNone(self.sesion.vigente(3))

    def test_avisos_se_leen_una_vez(self):
        self.sesion.avisar('ok', 'Listo')
        self.assertEqual(self.sesion.tomar_aviso(), {'tipo': 'ok', 'texto': 'Listo'})
        self.assertIsNone(self.sesion.tomar_aviso())
