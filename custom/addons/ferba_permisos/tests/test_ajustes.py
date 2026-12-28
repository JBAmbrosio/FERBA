# -*- coding: utf-8 -*-
"""La pantalla de Ajustes de Recursos Humanos (Ausencias > Configuración > Pedir con NIP)."""
from odoo.exceptions import AccessError, UserError
from odoo.tests import tagged

from ..models import config
from .comun import ComunPermisos, RED


@tagged('post_install', '-at_install')
class TestAjustes(ComunPermisos):

    def abrir(self, usuario=None):
        Ajustes = self.env['ferba.permisos.ajustes'].with_user(usuario or self.rh)
        return Ajustes.create({})

    def test_abre_con_lo_guardado(self):
        aj = self.abrir()
        self.assertEqual(aj.redes, RED)
        self.assertFalse(aj.abierta)
        self.assertEqual((aj.intentos, aj.minutos_bloqueo, aj.intentos_ip, aj.minutos_sesion,
                          aj.dias_atras), (5, 15, 20, 3, 31))
        # Solo los tipos marcados, no el interno.
        self.assertIn(self.tipo_vac, aj.tipo_ids)
        self.assertNotIn(self.tipo_interno, aj.tipo_ids)

    def test_titulo_legible(self):
        self.assertEqual(self.abrir().display_name, 'Pedir con NIP')

    def test_guardar_escribe_la_configuracion(self):
        aj = self.abrir()
        aj.write({'redes': '10.9.9.0/24\n187.1.2.3', 'intentos': 4, 'avisar_ids': [(6, 0, self.rh.ids)]})
        accion = aj.action_guardar()
        cfg = config.leer(self.env)
        self.assertEqual([str(r) for r in cfg.redes], ['10.9.9.0/24', '187.1.2.3/32'])
        self.assertEqual(cfg.intentos, 4)
        self.assertEqual(cfg.avisar_ids, (self.rh.id,))
        # Reabre en el mismo lugar, sin apilar otra pantalla en la ruta, con lo recién leído.
        self.assertEqual(accion['target'], 'main')
        self.assertFalse(accion.get('res_id'))

    def test_red_mal_escrita_no_se_guarda(self):
        aj = self.abrir()
        aj.redes = '10.9.9.0/24, oficina'
        with self.assertRaisesRegex(UserError, 'oficina'):
            aj.action_guardar()
        self.assertEqual(config.leer(self.env).redes_texto, RED)

    def test_solo_administrador_de_ausencias(self):
        # Quien no administra Ausencias ni siquiera abre la pantalla...
        with self.assertRaises(AccessError):
            self.abrir(self.oficinista)
        # ...y aunque llegara al botón, guardar revisa el grupo antes de escribir nada.
        aj = self.abrir()
        aj.redes = '10.9.9.0/24'
        with self.assertRaisesRegex(UserError, 'Administrador de Ausencias'):
            aj.with_user(self.oficinista).action_guardar()
        self.assertEqual(config.leer(self.env).redes_texto, RED)

    def test_sin_peticion_no_inventa_una_ip(self):
        # Fuera de una petición web no hay IP que agregar: avisa en lugar de escribir algo.
        aj = self.abrir()
        with self.assertRaisesRegex(UserError, 'No se pudo leer la IP'):
            aj.action_usar_ip_actual()
        self.assertEqual(aj.redes, RED)
