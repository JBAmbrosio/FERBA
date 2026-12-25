# -*- coding: utf-8 -*-
from datetime import date

from odoo.tests.common import BaseCase

from ..models import formato, redes


class TestRedes(BaseCase):

    def test_parsear_separa_buenas_y_malas(self):
        buenas, malas = redes.parsear('187.1.2.3, 10.0.0.0/24;\n fe80::/64  hola 300.1.1.1')
        self.assertEqual([str(r) for r in buenas], ['187.1.2.3/32', '10.0.0.0/24', 'fe80::/64'])
        self.assertEqual(malas, ['hola', '300.1.1.1'])

    def test_vacio(self):
        self.assertEqual(redes.parsear(''), ([], []))
        self.assertEqual(redes.parsear(None), ([], []))

    def test_ip_en_redes(self):
        lista, _ = redes.parsear('10.0.0.0/24 187.1.2.3')
        self.assertTrue(redes.ip_en_redes('10.0.0.200', lista))
        self.assertTrue(redes.ip_en_redes('187.1.2.3', lista))
        self.assertFalse(redes.ip_en_redes('187.1.2.4', lista))
        self.assertFalse(redes.ip_en_redes('', lista))
        self.assertFalse(redes.ip_en_redes('no-es-ip', lista))
        self.assertFalse(redes.ip_en_redes('10.0.0.1', []))

    def test_ipv4_escrita_como_ipv6(self):
        lista, _ = redes.parsear('187.1.2.3')
        self.assertTrue(redes.ip_en_redes('::ffff:187.1.2.3', lista))


class TestFormato(BaseCase):

    def test_rango(self):
        self.assertEqual(formato.rango(date(2027, 1, 18), date(2027, 1, 22)),
                         'del lunes 18 al viernes 22 de enero')
        self.assertEqual(formato.rango(date(2027, 1, 29), date(2027, 2, 2)),
                         'del viernes 29 de enero al martes 2 de febrero')
        self.assertEqual(formato.rango(date(2027, 1, 18), date(2027, 1, 18)),
                         'el lunes 18 de enero')
        self.assertEqual(formato.rango(date(2026, 12, 31), date(2027, 1, 4), date(2027, 1, 11)),
                         'del jueves 31 de diciembre de 2026 al lunes 4 de enero de 2027')

    def test_duracion_y_cantidad(self):
        self.assertEqual(formato.duracion(5, 40, 'day'), '5 días')
        self.assertEqual(formato.duracion(1, 8, 'day'), '1 día')
        self.assertEqual(formato.duracion(0.5, 4, 'half_day'), '0.5 días')
        self.assertEqual(formato.duracion(0.25, 2, 'hour'), '2:00 h')
        self.assertEqual(formato.cantidad(1, 'hour'), '1 hora')
        self.assertEqual(formato.cantidad(12.5, 'day'), '12.5 días')
        self.assertEqual(formato.hora(13.75), '13:45')

    def test_iniciales(self):
        self.assertEqual(formato.iniciales('Rosa Elena Prueba'), 'RE')
        self.assertEqual(formato.iniciales('rosa'), 'RO')
        self.assertEqual(formato.iniciales(''), '?')
