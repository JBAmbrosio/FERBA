# -*- coding: utf-8 -*-
from unittest.mock import patch

from freezegun import freeze_time

from odoo.exceptions import ValidationError
from odoo.tests import tagged

from ..models.ferba_permisos_portal import AVISO_SIN_DOCUMENTOS, PermisoInvalido, tipo_archivo
from .comun import HOY, ComunPermisos

PDF = b'%PDF-1.4\n%\xe2\xe3\xcf\xd3\n1 0 obj<<>>endobj\ntrailer<<>>\n%%EOF'
PNG = b'\x89PNG\r\n\x1a\n' + b'\x00' * 32
JPG = b'\xff\xd8\xff\xe0' + b'\x00' * 32
WEBP = b'RIFF\x24\x00\x00\x00WEBPVP8 ' + b'\x00' * 16
HEIC = b'\x00\x00\x00\x18ftypheic' + b'\x00' * 16
EXE = b'MZ\x90\x00' + b'\x00' * 32


@tagged('post_install', '-at_install')
@freeze_time(HOY)
class TestPortal(ComunPermisos):

    def vac(self, desde='2027-01-18', hasta='2027-01-22', **extra):
        return dict({'tipo': str(self.tipo_vac.id), 'desde': desde, 'hasta': hasta}, **extra)

    # ----------------------------------------------------------- tipos
    def test_tipos_solo_los_marcados_y_de_su_empresa(self):
        otra = self.env['res.company'].create({'name': 'Otra empresa pruebas'})
        self.env['hr.leave.type'].create({
            'name': 'De otra empresa', 'company_id': otra.id, 'ferba_autoservicio': True,
            'leave_validation_type': 'hr', 'requires_allocation': False})
        ids = [t['id'] for t in self.Portal._tipos(self.emp)]
        self.assertEqual(set(ids), {self.tipo_vac.id, self.tipo_permiso.id, self.tipo_horas.id,
                                    self.tipo_medio.id})
        nombre = next(t['nombre'] for t in self.Portal._tipos(self.emp) if t['id'] == self.tipo_vac.id)
        self.assertEqual(nombre, 'Vacaciones')

    def test_un_tipo_que_se_aprueba_solo_no_se_puede_marcar(self):
        with self.assertRaises(ValidationError):
            self.env['hr.leave.type'].create({
                'name': 'Auto', 'leave_validation_type': 'no_validation',
                'requires_allocation': False, 'ferba_autoservicio': True})
        with self.assertRaises(ValidationError):
            self.tipo_permiso.leave_validation_type = 'no_validation'

    def test_saldo(self):
        self.asignar(self.emp, self.tipo_vac, 12)
        vac = next(t for t in self.Portal._tipos(self.emp) if t['id'] == self.tipo_vac.id)
        self.assertEqual(vac['saldo']['disponible'], 12)
        self.assertEqual(vac['saldo']['disponible_txt'], '12 días')

    # ---------------------------------------------------------- calcular
    def test_cuenta_dias_habiles_con_el_horario(self):
        self.asignar(self.emp, self.tipo_vac, 12)
        r = self.Portal._calcular(self.emp, self.vac('2027-01-15', '2027-01-19'))   # vie a mar
        self.assertTrue(r['ok'], r['errores'])
        self.assertEqual(r['dias'], 3)
        self.assertEqual(r['saldo_txt'], 'Te quedarían 9 días.')

    def test_fin_de_semana_no_hay_nada_que_pedir(self):
        self.asignar(self.emp, self.tipo_vac, 12)
        r = self.Portal._calcular(self.emp, self.vac('2027-01-16', '2027-01-17'))
        self.assertFalse(r['ok'])
        self.assertIn('no te toca trabajar', r['errores'][0])

    def test_sin_saldo_suficiente(self):
        self.asignar(self.emp, self.tipo_vac, 3)
        r = self.Portal._calcular(self.emp, self.vac())
        self.assertFalse(r['ok'])
        self.assertEqual(r['errores'], ['Te alcanzan 3 días y estás pidiendo 5 días.'])
        with self.assertRaises(PermisoInvalido):
            self.Portal._crear(self.emp, self.vac())

    def test_sin_asignacion(self):
        r = self.Portal._calcular(self.emp, self.vac())
        self.assertFalse(r['ok'])
        self.assertIn('No tienes días cargados', r['errores'][0])

    def test_horas_cuentan_igual_en_zona_utc(self):
        datos = {'tipo': str(self.tipo_horas.id), 'desde': '2027-01-19',
                 'hora_desde': '09:00', 'hora_hasta': '11:30'}
        for emp in (self.emp, self.emp_utc):
            r = self.Portal._calcular(emp, datos)
            self.assertTrue(r['ok'], (emp.name, r['errores']))
            self.assertAlmostEqual(r['horas'], 2.5, msg=emp.name)
            self.assertIn('2:30 h', r['texto'])
            leave = self.Portal._crear(emp, datos)
            self.assertAlmostEqual(leave.number_of_hours, 2.5, msg=emp.name)
            self.assertEqual(leave.request_date_from.isoformat(), '2027-01-19')

    def test_medio_dia(self):
        base = {'tipo': str(self.tipo_medio.id), 'desde': '2027-01-19', 'hasta': '2027-01-19'}
        r = self.Portal._calcular(self.emp, dict(base, periodo='am'))
        self.assertTrue(r['ok'], r['errores'])
        self.assertEqual(r['dias'], 0.5)
        r = self.Portal._calcular(self.emp, dict(base, periodo='dia'))
        self.assertEqual(r['dias'], 1)

    def test_validaciones_de_entrada(self):
        casos = [
            ({'tipo': str(self.tipo_interno.id), 'desde': '2027-01-18'}, 'Elige qué vas a pedir'),
            ({'tipo': 'x', 'desde': '2027-01-18'}, 'Elige qué vas a pedir'),
            (self.vac(desde='18/01/2027'), 'Escribe la fecha de inicio'),
            (self.vac('2027-01-22', '2027-01-18'), 'no puede ser antes'),
            (self.vac('2026-12-01', '2026-12-02'), 'hasta 31 días hacia atrás'),
            (self.vac('2028-03-01', '2028-03-02'), 'demasiado lejana'),
            (self.vac('2027-02-01', '2027-04-30'), 'hasta 60 días'),
            (self.vac(motivo='x' * 501), 'muy largo'),
            ({'tipo': str(self.tipo_horas.id), 'desde': '2027-01-19', 'hora_desde': '11:00',
              'hora_hasta': '09:00'}, 'después de la de inicio'),
            ({'tipo': str(self.tipo_horas.id), 'desde': '2027-01-19', 'hora_desde': '9',
              'hora_hasta': '10:00'}, 'Escribe la hora de inicio'),
        ]
        for datos, esperado in casos:
            with self.assertRaises(PermisoInvalido, msg=esperado) as error:
                self.Portal._validar(self.emp, datos)
            self.assertIn(esperado, error.exception.args[0])

    def test_empalme(self):
        self.asignar(self.emp, self.tipo_vac, 12)
        self.Portal._crear(self.emp, self.vac('2027-01-18', '2027-01-19'))
        r = self.Portal._calcular(self.emp, self.vac('2027-01-19', '2027-01-20'))
        self.assertFalse(r['ok'])
        self.assertIn('Ya tienes Vacaciones del lunes 18 al martes 19 de enero (por aprobar)',
                      r['errores'][0])

    # ------------------------------------------------------------ crear
    def test_crear_llega_a_rh_para_aprobar(self):
        self.asignar(self.emp, self.tipo_vac, 12)
        acceso = self.Acceso._autenticar(self.emp.id, '4821', ip='10.20.30.40')
        leave = self.Portal._crear(self.emp, self.vac(motivo='Viaje familiar'),
                                   origen='computadora', detalle='IP 10.20.30.40',
                                   acceso=acceso.acceso)
        self.assertEqual(leave.state, 'confirm')
        self.assertEqual(leave.employee_id, self.emp)
        self.assertEqual(leave.number_of_days, 5)
        self.assertEqual(leave.ferba_origen, 'computadora')
        self.assertEqual(leave.ferba_acceso_id, acceso.acceso)
        self.assertEqual(leave.private_name, 'Viaje familiar')
        self.assertIn(self.rh, leave.activity_ids.user_id, 'RH tiene la actividad de aprobar')
        self.assertEqual(leave.create_uid.id, 1, 'lo crea OdooBot, no un usuario')
        # RH aprueba en Ausencias y el trabajador lo ve.
        leave.with_user(self.rh).action_approve()
        fila = next(s for s in self.Portal._solicitudes(self.emp) if s['id'] == leave.id)
        self.assertEqual((fila['estado_txt'], fila['puede_cancelar']), ('Aprobada', False))

    def test_documentos_se_adjuntan_con_su_tipo_real(self):
        datos = {'tipo': str(self.tipo_permiso.id), 'desde': '2027-01-19', 'hasta': '2027-01-19'}
        leave = self.Portal._crear(self.emp, datos,
                                   archivos=[('receta.exe.pdf', PDF), ('C:\\fotos\\foto.png', JPG)])
        adjuntos = self.env['ir.attachment'].search(
            [('res_model', '=', 'hr.leave'), ('res_id', '=', leave.id)], order='id')
        self.assertEqual(adjuntos.mapped('name'), ['receta.exe.pdf', 'foto.jpg'])
        self.assertEqual(adjuntos.mapped('mimetype'), ['application/pdf', 'image/jpeg'])
        self.assertTrue(leave.message_ids.filtered(lambda m: m.attachment_ids == adjuntos))

    def test_documentos_rechazados(self):
        datos = {'tipo': str(self.tipo_permiso.id), 'desde': '2027-01-19', 'hasta': '2027-01-19'}
        for archivos, esperado in (
                ([('virus.pdf', EXE)], 'no es una foto ni un PDF'),
                ([('a.pdf', PDF)] * 4, 'hasta 3'),
                ([('grande.pdf', PDF + b'0' * (8 * 1024 * 1024))], 'pesa más de 8 MB')):
            with self.assertRaises(PermisoInvalido) as error:
                self.Portal._crear(self.emp, datos, archivos=archivos)
            self.assertIn(esperado, error.exception.args[0])
        self.assertFalse(self.env['hr.leave'].search([('employee_id', '=', self.emp.id)]),
                         'si un documento no sirve, no se crea la solicitud')

    def test_tipo_archivo(self):
        self.assertEqual(tipo_archivo(PDF), ('application/pdf', 'pdf'))
        self.assertEqual(tipo_archivo(PNG), ('image/png', 'png'))
        self.assertEqual(tipo_archivo(JPG), ('image/jpeg', 'jpg'))
        self.assertEqual(tipo_archivo(WEBP), ('image/webp', 'webp'))
        self.assertEqual(tipo_archivo(HEIC), ('image/heic', 'heic'))
        self.assertIsNone(tipo_archivo(EXE))
        self.assertIsNone(tipo_archivo(b''))

    # ---------------------------------------------------------- cancelar
    def test_cancelar(self):
        datos = {'tipo': str(self.tipo_permiso.id), 'desde': '2027-01-19', 'hasta': '2027-01-19'}
        propia = self.Portal._crear(self.emp, datos)
        ajena = self.Portal._crear(self.emp_utc, datos)
        de_rh = self.env['hr.leave'].create({
            'employee_id': self.emp.id, 'holiday_status_id': self.tipo_permiso.id,
            'request_date_from': '2027-01-20', 'request_date_to': '2027-01-20'})
        with self.assertRaises(PermisoInvalido):
            self.Portal._cancelar(self.emp, ajena.id)
        with self.assertRaises(PermisoInvalido):
            self.Portal._cancelar(self.emp, de_rh.id)
        with self.assertRaises(PermisoInvalido):
            self.Portal._cancelar(self.emp, 'x')
        self.Portal._cancelar(self.emp, propia.id)
        self.assertEqual(propia.state, 'cancel')
        self.assertEqual(ajena.state, 'confirm')
        aprobada = self.Portal._crear(self.emp, dict(datos, desde='2027-01-21', hasta='2027-01-21'))
        aprobada.with_user(self.rh).action_approve()
        with self.assertRaises(PermisoInvalido):
            self.Portal._cancelar(self.emp, aprobada.id)

    def test_solicitudes_solo_las_suyas(self):
        datos = {'tipo': str(self.tipo_permiso.id), 'desde': '2027-01-19', 'hasta': '2027-01-19'}
        propia = self.Portal._crear(self.emp, datos)
        self.Portal._crear(self.emp_utc, datos)
        filas = self.Portal._solicitudes(self.emp)
        self.assertEqual([f['id'] for f in filas], [propia.id])
        self.assertEqual(filas[0]['estado_txt'], 'Por aprobar')
        self.assertEqual(filas[0]['cuando'], 'el martes 19 de enero')
        self.assertTrue(filas[0]['puede_cancelar'])

    # ------------------------------------------------------------ puerta
    def test_puerta_vigente(self):
        dentro, fuera = '10.20.30.40', '200.1.1.1'
        self.assertTrue(self.Portal._puerta_vigente(self.emp, None, dentro))
        self.assertFalse(self.Portal._puerta_vigente(self.emp, None, fuera))
        token = 'liga-puerta-0123456789abcdef'
        self.emp.ferba_permisos_token = token
        self.assertTrue(self.Portal._puerta_vigente(self.emp, token, fuera), 'la liga entra desde fuera')
        self.assertFalse(self.Portal._puerta_vigente(self.emp_utc, token, fuera), 'liga ajena')
        self.emp.ferba_permisos_token = 'liga-nueva-0123456789abcdefgh'
        self.assertFalse(self.Portal._puerta_vigente(self.emp, token, fuera), 'RH cambio la liga')
        self.emp.ferba_permisos_token = False
        self.assertFalse(self.Portal._puerta_vigente(self.emp, token, dentro), 'RH quito la liga')

    def test_puerta_de_un_equipo_registrado(self):
        dentro, fuera = '10.20.30.40', '200.1.1.1'
        # Un equipo que nadie reconoce cierra la sesion, aunque la peticion venga de la oficina.
        self.assertFalse(self.Portal._puerta_vigente(self.emp, None, dentro, equipo_id=999999))
        with patch.object(type(self.Portal), '_equipo_vigente', return_value='Tableta entrada'):
            self.assertTrue(self.Portal._puerta_vigente(self.emp, None, fuera, equipo_id=7),
                            'el equipo autorizado no depende de la red')
        with patch.object(type(self.Portal), '_equipo_vigente', return_value=''):
            self.assertFalse(self.Portal._puerta_vigente(self.emp, None, dentro, equipo_id=7),
                             'equipo revocado')

    def test_en_la_tableta_no_se_ofrece_subir_documentos(self):
        datos = {'tipo': str(self.tipo_permiso.id), 'desde': '2027-01-19', 'hasta': '2027-01-19'}
        self.assertIn('Puedes subir el documento (foto o PDF).',
                      self.Portal._calcular(self.emp, datos)['avisos'])
        avisos = self.Portal._calcular(self.emp, datos, con_documentos=False)['avisos']
        self.assertIn(AVISO_SIN_DOCUMENTOS, avisos)
        self.assertNotIn('Puedes subir el documento (foto o PDF).', avisos)

    # ------------------------------------------------------------ buscar
    def test_buscar(self):
        nombres = [r['nombre'] for r in self.Portal._buscar('rosa prue')]
        self.assertEqual(nombres, ['Rosa Elena Prueba'])
        self.assertEqual(self.Portal._buscar('ro'), [], 'minimo 3 letras')
        self.assertEqual(self.Portal._buscar('sin nip'), [], 'sin NIP no aparece')
