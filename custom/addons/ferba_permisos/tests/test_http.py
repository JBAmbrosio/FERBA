# -*- coding: utf-8 -*-
"""La pagina de punta a punta, por HTTP, como la usa el trabajador.

El servidor de pruebas ve a este cliente como 127.0.0.1: esa es "la oficina".
"""
import re
from datetime import date, timedelta

from odoo.tests import HttpCase, new_test_user, tagged

from ..models import config
from .comun import calendario_lunes_a_viernes

NIP = '5937'
PDF = b'%PDF-1.4\n1 0 obj<<>>endobj\ntrailer<<>>\n%%EOF'


def _proximo_martes():
    hoy = date.today()
    return hoy + timedelta(days=((1 - hoy.weekday()) % 7) or 7)


@tagged('post_install', '-at_install')
class TestHttp(HttpCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        rh = new_test_user(cls.env, login='rh_http', groups='base.group_user,hr_holidays.group_hr_holidays_manager')
        cls.emp = cls.env['hr.employee'].create({
            'name': 'Lucia Http Prueba', 'pin': NIP, 'tz': 'America/Mexico_City',
            'resource_calendar_id': calendario_lunes_a_viernes(cls.env, cls.env.company).id})
        cls.tipo = cls.env['hr.leave.type'].create({
            'name': 'Permiso HTTP', 'request_unit': 'day', 'requires_allocation': False,
            'leave_validation_type': 'hr', 'responsible_ids': [(6, 0, rh.ids)],
            'ferba_autoservicio': True, 'support_document': True})
        config.guardar(cls.env, {'redes': '127.0.0.1', 'abierta': False})
        cls.dia = _proximo_martes().isoformat()

    # ------------------------------------------------------------ ayudas
    def get(self, url, **kw):
        return self.url_open(url, allow_redirects=False, **kw)

    def csrf(self, html):
        m = re.search(r'name="csrf_token" value="([^"]+)"', html)
        self.assertTrue(m, 'la pagina trae CSRF')
        return m.group(1)

    def post(self, url, datos, html_csrf, files=None):
        datos = dict(datos, csrf_token=self.csrf(html_csrf))
        return self.url_open(url, data=datos, files=files, allow_redirects=False)

    def entrar(self, nip=NIP):
        pagina = self.get('/permisos')
        return self.post('/permisos/entrar', {'empleado': self.emp.id, 'nip': nip}, pagina.text)

    # ----------------------------------------------------------- pruebas
    def test_pagina_de_entrada_y_cabeceras(self):
        r = self.get('/permisos')
        self.assertEqual(r.status_code, 200)
        self.assertIn('Tu NIP', r.text)
        self.assertIn('no-store', r.headers.get('Cache-Control', ''))
        self.assertEqual(r.headers.get('Referrer-Policy'), 'no-referrer')
        self.assertIn('noindex', r.text)
        # El CSS/JS lleva la huella de su contenido: un cambio no se queda en la cache.
        self.assertRegex(r.text, r'permisos\.css\?v=[0-9a-f]{12}"')
        self.assertRegex(r.text, r'permisos\.js\?v=[0-9a-f]{12}"')

    def test_fuera_de_la_red(self):
        config.guardar(self.env, {'redes': '10.9.9.0/24'})
        r = self.get('/permisos')
        self.assertEqual(r.status_code, 403)
        self.assertIn('Solo desde la oficina', r.text)
        self.assertEqual(self.get('/permisos/buscar?q=lucia').status_code, 403)

    def test_buscar(self):
        r = self.get('/permisos/buscar?q=lucia http')
        self.assertEqual(r.json()['resultados'][0]['id'], self.emp.id)
        self.assertNotIn('pin', r.text.lower())

    def test_post_sin_csrf_se_rechaza(self):
        self.get('/permisos')
        r = self.url_open('/permisos/entrar', data={'empleado': self.emp.id, 'nip': NIP},
                          allow_redirects=False)
        self.assertEqual(r.status_code, 400)

    def test_nip_malo(self):
        r = self.entrar(nip='0000')
        self.assertEqual(r.status_code, 401)
        self.assertIn('NIP incorrecto', r.text)

    def test_flujo_completo(self):
        r = self.entrar()
        self.assertEqual(r.status_code, 303)
        inicio = self.get('/permisos')
        self.assertIn('Lucia Http Prueba', inicio.text)
        self.assertIn('Mis solicitudes', inicio.text)

        nueva = self.get('/permisos/nueva')
        self.assertEqual(nueva.status_code, 200)
        datos = {'tipo': self.tipo.id, 'desde': self.dia, 'hasta': self.dia, 'motivo': 'Cita medica'}
        calculo = self.post('/permisos/calcular', datos, nueva.text)
        self.assertEqual(calculo.status_code, 200)
        self.assertTrue(calculo.json()['ok'], calculo.json())

        r = self.post('/permisos/nueva', datos, nueva.text,
                      files={'documentos': ('cita.pdf', PDF, 'application/pdf')})
        self.assertEqual(r.status_code, 303)
        leave = self.env['hr.leave'].search([('employee_id', '=', self.emp.id)])
        self.assertEqual(len(leave), 1)
        self.assertEqual((leave.state, leave.ferba_origen), ('confirm', 'computadora'))
        self.assertTrue(leave.ferba_acceso_id)
        self.assertIn('127.0.0.1', leave.ferba_origen_detalle)
        self.assertEqual(self.env['ir.attachment'].search_count(
            [('res_model', '=', 'hr.leave'), ('res_id', '=', leave.id)]), 1)

        inicio = self.get('/permisos')
        self.assertIn('Listo: tu solicitud se mandó', inicio.text)
        self.assertIn('Por aprobar', inicio.text)

        r = self.post('/permisos/cancelar/%d' % leave.id, {}, inicio.text)
        self.assertEqual(r.status_code, 303)
        self.assertEqual(leave.state, 'cancel')

        inicio = self.get('/permisos')
        r = self.post('/permisos/salir', {}, inicio.text)
        self.assertEqual(r.status_code, 303)
        despues = self.get('/permisos')
        self.assertIn('Tu NIP', despues.text)
        self.assertNotIn('Mis solicitudes', despues.text)
        self.assertEqual(self.get('/permisos/nueva').status_code, 303, 'sin sesion regresa a entrar')

    def test_error_al_pedir_conserva_lo_escrito(self):
        self.entrar()
        nueva = self.get('/permisos/nueva')
        sabado = (date.fromisoformat(self.dia) + timedelta(days=4)).isoformat()
        r = self.post('/permisos/nueva', {'tipo': self.tipo.id, 'desde': sabado, 'hasta': sabado,
                                          'motivo': 'Texto que no se pierde'}, nueva.text)
        self.assertEqual(r.status_code, 422)
        self.assertIn('no te toca trabajar', r.text)
        self.assertIn('Texto que no se pierde', r.text)

    def test_liga_personal_con_la_red_cerrada(self):
        config.guardar(self.env, {'redes': '10.9.9.0/24'})
        self.emp.sudo().ferba_permisos_token = 'liga-de-prueba-0123456789abcdef'
        r = self.get('/permisos/l/liga-de-prueba-0123456789abcdef')
        self.assertEqual(r.status_code, 200)
        self.assertIn('Lucia Http Prueba', r.text)
        r = self.post('/permisos/entrar', {'nip': NIP, 'liga': 'liga-de-prueba-0123456789abcdef'}, r.text)
        self.assertEqual(r.status_code, 303)
        self.assertIn('Mis solicitudes', self.get('/permisos').text)
        self.assertEqual(self.get('/permisos/l/otra-liga-que-no-existe-000000').status_code, 404)

    def test_sesion_de_la_oficina_se_cierra_fuera_de_la_red(self):
        self.assertEqual(self.entrar().status_code, 303)
        self.assertIn('Mis solicitudes', self.get('/permisos').text)
        config.guardar(self.env, {'redes': '10.9.9.0/24'})
        r = self.get('/permisos')
        self.assertEqual(r.status_code, 403)
        self.assertNotIn('Mis solicitudes', r.text)
        self.assertEqual(self.get('/permisos/nueva').status_code, 303)
        config.guardar(self.env, {'redes': '127.0.0.1'})
        self.assertIn('Tu NIP', self.get('/permisos').text, 'la sesion quedo cerrada, no en pausa')

    def test_liga_quitada_cierra_la_sesion(self):
        config.guardar(self.env, {'redes': '10.9.9.0/24'})
        token = 'liga-que-se-quita-0123456789ab'
        self.emp.sudo().ferba_permisos_token = token
        pagina = self.get('/permisos/l/%s' % token)
        self.assertEqual(self.post('/permisos/entrar', {'nip': NIP, 'liga': token}, pagina.text).status_code, 303)
        self.assertIn('Mis solicitudes', self.get('/permisos').text)
        self.emp.sudo().ferba_permisos_token = False
        r = self.get('/permisos')
        self.assertEqual(r.status_code, 403)
        self.assertNotIn('Mis solicitudes', r.text)
        self.assertEqual(self.get('/permisos/l/%s' % token).status_code, 404)

    def test_bloqueo_desde_la_pagina_lo_avisa_odoobot(self):
        for _ in range(4):
            self.assertEqual(self.entrar(nip='0000').status_code, 401)
        r = self.entrar(nip='0000')
        self.assertIn('Intenta en 15 minutos', r.text)
        nota = self.emp.message_ids.filtered(lambda m: 'NIP incorrectos seguidos' in (m.body or ''))
        self.assertEqual(len(nota), 1)
        self.assertEqual(nota.author_id, self.env.ref('base.partner_root'),
                         'la pagina no tiene usuario: firma OdooBot, no "Public user"')

    def test_otra_persona_no_ve_nada_sin_sesion(self):
        self.assertEqual(self.get('/permisos/calcular').status_code, 405)
        pagina = self.get('/permisos')
        r = self.post('/permisos/calcular', {'tipo': self.tipo.id, 'desde': self.dia}, pagina.text)
        self.assertEqual(r.status_code, 401)
