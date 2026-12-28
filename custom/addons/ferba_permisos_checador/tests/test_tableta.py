# -*- coding: utf-8 -*-
"""De punta a punta, por HTTP, como lo usa la app: la tableta pide la entrada con el
NIP y su vista web la canjea por la sesion del trabajador en /permisos.

La red de la oficina queda CERRADA para el servidor de pruebas (127.0.0.1 no esta en
ella): asi se prueba que la tableta no depende de la red, y que sin tableta no se entra.
"""
import json
import re
from datetime import date, timedelta

from odoo import fields
from odoo.tests import HttpCase, new_test_user, tagged

from odoo.addons.ferba_permisos.models import config

NIP = '6043'
PDF = b'%PDF-1.4\n1 0 obj<<>>endobj\ntrailer<<>>\n%%EOF'


def _proximo_martes():
    hoy = date.today()
    return hoy + timedelta(days=((1 - hoy.weekday()) % 7) or 7)


@tagged('post_install', '-at_install')
class TestTableta(HttpCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        rh = new_test_user(cls.env, login='rh_tableta',
                           groups='base.group_user,hr_holidays.group_hr_holidays_manager')
        cls.empresa = cls.env.company
        cls.emp = cls.env['hr.employee'].create({
            'name': 'Tomas Tableta Prueba', 'pin': NIP, 'tz': 'America/Mexico_City',
            'company_id': cls.empresa.id})
        cls.tipo = cls.env['hr.leave.type'].create({
            'name': 'Permiso Tableta', 'request_unit': 'day', 'requires_allocation': False,
            'leave_validation_type': 'hr', 'responsible_ids': [(6, 0, rh.ids)],
            'ferba_autoservicio': True, 'support_document': True})
        config.guardar(cls.env, {'redes': '10.9.9.0/24', 'abierta': False, 'intentos': 5,
                                 'minutos_bloqueo': 15, 'intentos_ip': 20,
                                 'minutos_sesion': 3, 'empresa_ids': []})
        cls.checador = cls.env['ferba.checador'].create({
            'name': 'Tableta pruebas permisos', 'company_id': cls.empresa.id})
        cls.checador.action_generar_codigo()
        _c, cls.token = cls.env['ferba.checador']._dar_de_alta(cls.checador.codigo_alta, {})
        cls.dia = _proximo_martes().isoformat()

    # ------------------------------------------------------------ ayudas
    def api(self, ruta, cuerpo=None, token=None):
        """POST a la API de la app, como lo manda la tableta."""
        encabezados = {'Content-Type': 'application/json'}
        if token is not False:
            encabezados['X-Checador-Token'] = token or self.token
        return self.url_open('/ferba/checador/v1/permisos/' + ruta, data=json.dumps(cuerpo or {}),
                             headers=encabezados, allow_redirects=False)

    def ticket(self, nip=NIP, emp=None):
        return self.api('ticket', {'empleado': (emp or self.emp).id, 'nip': nip})

    def abrir(self, url, token=None):
        """La vista web abre la entrada con la credencial de la tableta en el encabezado."""
        encabezados = {} if token is False else {'X-Checador-Token': token or self.token}
        return self.url_open(url, headers=encabezados, allow_redirects=False)

    def get(self, url):
        return self.url_open(url, allow_redirects=False)

    def post(self, url, datos, html_csrf, files=None):
        m = re.search(r'name="csrf_token" value="([^"]+)"', html_csrf)
        self.assertTrue(m, 'la pagina trae CSRF')
        return self.url_open(url, data=dict(datos, csrf_token=m.group(1)), files=files,
                             allow_redirects=False)

    def entrar_por_tableta(self):
        r = self.ticket()
        self.assertEqual(r.status_code, 200)
        self.assertTrue(r.json()['ok'], r.json())
        abierta = self.abrir(r.json()['url'])
        self.assertEqual(abierta.status_code, 303)
        self.assertTrue(abierta.headers['Location'].endswith('/permisos'))
        return r.json()

    def ultimo_acceso(self):
        return self.env['ferba.permisos.acceso'].search([], order='id desc', limit=1)

    # ----------------------------------------------------------- estado
    def test_estado_dice_si_hay_algo_que_pedir(self):
        self.assertEqual(self.api('estado', token=False).status_code, 401)
        self.assertEqual(self.api('estado', token='credencial-que-no-existe').status_code, 401)
        self.assertEqual(self.api('estado').json(), {'ok': True, 'activo': True})
        otra = self.env['res.company'].create({'name': 'Otra empresa tableta'})
        config.guardar(self.env, {'empresa_ids': [otra.id]})
        self.assertFalse(self.api('estado').json()['activo'], 'su empresa no esta permitida')
        config.guardar(self.env, {'empresa_ids': []})
        self.env['hr.leave.type'].search([('ferba_autoservicio', '=', True)]).write(
            {'ferba_autoservicio': False})
        self.assertFalse(self.api('estado').json()['activo'], 'ningun tipo marcado')

    # ----------------------------------------------------------- ticket
    def test_sin_credencial_de_la_tableta_no_hay_ticket(self):
        self.assertEqual(self.api('ticket', {'empleado': self.emp.id, 'nip': NIP},
                                  token=False).status_code, 401)
        self.checador.action_revocar()
        self.assertEqual(self.ticket().status_code, 401, 'tableta revocada')

    def test_nip_malo_deja_reintentar_y_el_bloqueo_no(self):
        for _ in range(4):
            r = self.ticket(nip='0000').json()
            self.assertEqual((r['ok'], r['reintentar']), (False, True))
            self.assertIn('NIP incorrecto', r['mensaje'])
        r = self.ticket(nip='0000').json()
        self.assertEqual((r['ok'], r['reintentar']), (False, False), 'el quinto bloquea')
        self.assertIn('se bloqueó', r['mensaje'])
        r = self.ticket().json()
        self.assertEqual((r['ok'], r['reintentar']), (False, False), 'bloqueado: ni con el bueno')

    def test_empleado_de_otra_empresa_mensaje_generico(self):
        otra = self.env['res.company'].create({'name': 'Otra empresa ticket'})
        ajeno = self.env['hr.employee'].create({
            'name': 'Ajeno Prueba', 'pin': '1111', 'company_id': otra.id})
        r = self.ticket(nip='1111', emp=ajeno).json()
        self.assertEqual((r['ok'], r['mensaje'], r['reintentar']),
                         (False, 'Revisa tu nombre y tu NIP.', False))
        self.assertEqual(self.ultimo_acceso().resultado, 'empleado_invalido')

    def test_la_bitacora_dice_tableta_y_cual(self):
        datos = self.entrar_por_tableta()
        self.assertEqual(datos['minutos'], 3)
        acceso = self.ultimo_acceso()
        self.assertEqual((acceso.resultado, acceso.canal, acceso.equipo, acceso.employee_id),
                         ('entrada', 'tableta', 'Tableta pruebas permisos', self.emp))

    # ----------------------------------------------------------- canjear
    def test_el_ticket_sirve_una_vez_y_solo_en_su_tableta(self):
        url = self.ticket().json()['url']
        self.assertEqual(self.abrir(url, token=False).status_code, 404, 'sin la credencial')
        otro = self.env['ferba.checador'].create({
            'name': 'Otra tableta', 'company_id': self.empresa.id})
        otro.action_generar_codigo()
        _c, token_otro = self.env['ferba.checador']._dar_de_alta(otro.codigo_alta, {})
        self.assertEqual(self.abrir(url, token=token_otro).status_code, 404, 'otra tableta')
        self.assertEqual(self.abrir(url).status_code, 303, 'la suya, la primera vez')
        r = self.abrir(url)
        self.assertEqual(r.status_code, 404, 'la segunda vez ya no')
        self.assertIn('Esta entrada ya no sirve', r.text)

    def test_el_ticket_vence_al_minuto(self):
        antes = fields.Datetime.now()
        url = self.ticket().json()['url']
        ticket = self.env['ferba.permisos.ticket'].search([], order='id desc', limit=1)
        self.assertLessEqual(ticket.vence, antes + timedelta(seconds=61), 'dura un minuto')
        ticket.vence = fields.Datetime.now() - timedelta(seconds=1)
        self.assertEqual(self.abrir(url).status_code, 404, 'vencido')

    def test_solo_se_guarda_la_huella_del_ticket(self):
        url = self.ticket().json()['url']
        texto = url.rsplit('/', 1)[1]
        ticket = self.env['ferba.permisos.ticket'].search([], order='id desc', limit=1)
        self.assertNotEqual(ticket.token_hash, texto)
        self.assertEqual(len(ticket.token_hash), 64)

    # ----------------------------------------------------------- la pagina
    def test_pedir_desde_la_tableta(self):
        # Sin tableta, con la red cerrada, /permisos no abre.
        self.assertEqual(self.get('/permisos').status_code, 403)
        self.entrar_por_tableta()
        inicio = self.get('/permisos')
        self.assertEqual(inicio.status_code, 200)
        self.assertIn('Tomas Tableta Prueba', inicio.text)

        nueva = self.get('/permisos/nueva')
        self.assertNotIn('name="documentos"', nueva.text, 'en la tableta no se suben archivos')
        self.assertIn('entrégaselo a Recursos Humanos', nueva.text)
        datos = {'tipo': self.tipo.id, 'desde': self.dia, 'hasta': self.dia, 'motivo': 'Tramite'}
        calculo = self.post('/permisos/calcular', datos, nueva.text).json()
        self.assertTrue(calculo['ok'], calculo)
        self.assertNotIn('Puedes subir el documento (foto o PDF).', calculo['avisos'])

        # Aunque llegue un archivo (nadie deberia mandarlo), no se adjunta.
        r = self.post('/permisos/nueva', datos, nueva.text,
                      files={'documentos': ('cita.pdf', PDF, 'application/pdf')})
        self.assertEqual(r.status_code, 303)
        leave = self.env['hr.leave'].search([('employee_id', '=', self.emp.id)])
        self.assertEqual(len(leave), 1)
        self.assertEqual((leave.state, leave.ferba_origen, leave.ferba_origen_detalle),
                         ('confirm', 'tableta', 'Tableta pruebas permisos'))
        self.assertEqual(leave.ferba_acceso_id.canal, 'tableta')
        self.assertFalse(self.env['ir.attachment'].search_count(
            [('res_model', '=', 'hr.leave'), ('res_id', '=', leave.id)]))

    def test_salir_regresa_al_checador(self):
        self.entrar_por_tableta()
        inicio = self.get('/permisos')
        r = self.post('/permisos/salir', {}, inicio.text)
        self.assertEqual(r.status_code, 303)
        self.assertTrue(r.headers['Location'].endswith('/permisos/listo'))
        listo = self.get('/permisos/listo')
        self.assertEqual(listo.status_code, 200)
        self.assertIn('Ya puedes volver al checador', listo.text)
        # Ya sin sesion, la tableta no cae en la entrada por nombre: vuelve a "listo".
        r = self.get('/permisos')
        self.assertEqual(r.status_code, 303)
        self.assertTrue(r.headers['Location'].endswith('/permisos/listo'))

    def test_revocar_la_tableta_cierra_su_sesion(self):
        self.entrar_por_tableta()
        self.assertEqual(self.get('/permisos/nueva').status_code, 200)
        self.checador.action_revocar()
        r = self.get('/permisos/nueva')
        self.assertEqual(r.status_code, 303, 'sin sesion')
        r = self.get('/permisos')
        self.assertTrue(r.headers['Location'].endswith('/permisos/listo'))
