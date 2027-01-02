# -*- coding: utf-8 -*-
"""Permiso sin goce de sueldo en la lista de asistencia y en el corte.

Fechas fijas en enero de 2027 (martes 12 y miercoles 13), fuera de cualquier
semana cerrada: las pruebas no dependen del dia en que corren ni de la base.
"""
from datetime import date, datetime

import pytz

from odoo.tests import tagged
from odoo.tests.common import TransactionCase, new_test_user

from ..models.corte_excel import construir_xlsx
from ..models.hr_attendance import tz_operacion

MARTES = date(2027, 1, 12)
MIERCOLES = date(2027, 1, 13)


@tagged('post_install', '-at_install')
class TestSinGoce(TransactionCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        empresa = cls.env.company
        cls.rh = new_test_user(
            cls.env, login='rh_sin_goce', name='RH Sin Goce',
            groups='base.group_user,hr_holidays.group_hr_holidays_manager')
        # Horario propio: el de la empresa en produccion trae el sabado.
        cls.calendario = cls.env['resource.calendar'].create({
            'name': 'Lunes a viernes 9 a 18 (pruebas sin goce)',
            'company_id': empresa.id,
            'tz': 'America/Mexico_City',
            'hours_per_day': 8.0,
            'attendance_ids': [
                (0, 0, {'name': 'd%s %s' % (dia, parte), 'dayofweek': str(dia),
                        'hour_from': desde, 'hour_to': hasta, 'day_period': parte})
                for dia in range(5)
                for desde, hasta, parte in ((9, 13, 'morning'), (14, 18, 'afternoon'))
            ],
        })
        Empleado = cls.env['hr.employee']
        datos = {'company_id': empresa.id, 'resource_calendar_id': cls.calendario.id,
                 'tz': 'America/Mexico_City'}
        cls.emp_goce = Empleado.create(dict(datos, name='Con Goce Prueba'))
        cls.emp_sin_goce = Empleado.create(dict(datos, name='Sin Goce Prueba'))
        cls.emp_vino = Empleado.create(dict(datos, name='Vino Igual Prueba'))

        Tipo = cls.env['hr.leave.type']
        comun = {'company_id': empresa.id, 'leave_validation_type': 'hr', 'request_unit': 'day',
                 'requires_allocation': False, 'responsible_ids': [(6, 0, cls.rh.ids)]}
        cls.tipo_goce = Tipo.create(dict(comun, name='Permiso con goce (prueba)'))
        cls.tipo_sin_goce = Tipo.create(dict(comun, name='Permiso sin goce (prueba)',
                                             ferba_sin_goce=True))
        cls.Dia = cls.env['ferba.asistencia.dia']

    def aprobar(self, emp, tipo, dia):
        leave = self.env['hr.leave'].create({
            'employee_id': emp.id, 'holiday_status_id': tipo.id,
            'request_date_from': dia, 'request_date_to': dia,
        })
        leave.with_user(self.rh).action_approve()
        self.assertEqual(leave.state, 'validate')
        return leave

    def fila(self, emp, dia):
        return self.Dia.search([('employee_id', '=', emp.id), ('fecha', '=', dia)])

    def test_el_tipo_nuevo_no_esta_marcado(self):
        self.assertFalse(self.env['hr.leave.type'].new({'name': 'x'}).ferba_sin_goce,
                         'un tipo nuevo cuenta como pagado mientras RH no diga otra cosa')

    def test_con_goce_paga_las_esperadas(self):
        self.aprobar(self.emp_goce, self.tipo_goce, MARTES)
        self.Dia.generar_periodo(MARTES, MARTES, self.emp_goce.ids)
        r = self.fila(self.emp_goce, MARTES)
        self.assertEqual(r.estado, 'permiso')
        self.assertAlmostEqual(r.horas_permiso, 8.0)
        self.assertAlmostEqual(r.diferencia, 0.0)

    def test_sin_goce_no_paga_y_no_es_falta(self):
        self.aprobar(self.emp_sin_goce, self.tipo_sin_goce, MARTES)
        self.Dia.generar_periodo(MARTES, MARTES, self.emp_sin_goce.ids)
        r = self.fila(self.emp_sin_goce, MARTES)
        self.assertEqual(r.estado, 'sin_goce')
        self.assertAlmostEqual(r.horas_permiso, 0.0)
        self.assertAlmostEqual(r.horas_esperadas, 8.0)
        self.assertAlmostEqual(r.diferencia, -8.0)

    def test_si_vino_con_permiso_sin_goce_cuenta_lo_trabajado(self):
        self.aprobar(self.emp_vino, self.tipo_sin_goce, MIERCOLES)
        tz = tz_operacion(self.env)

        def utc(h):
            return tz.localize(datetime.combine(MIERCOLES, datetime.min.time()).replace(hour=h)) \
                .astimezone(pytz.UTC).replace(tzinfo=None)
        self.env['hr.attendance'].create({'employee_id': self.emp_vino.id,
                                          'check_in': utc(9), 'check_out': utc(18)})
        self.Dia.generar_periodo(MIERCOLES, MIERCOLES, self.emp_vino.ids)
        r = self.fila(self.emp_vino, MIERCOLES)
        self.assertEqual(r.estado, 'presente')
        self.assertAlmostEqual(r.horas_permiso, 0.0)
        self.assertAlmostEqual(r.horas_trabajadas, 9.0)

    def test_el_corte_los_cuenta_aparte(self):
        self.aprobar(self.emp_goce, self.tipo_goce, MARTES)
        self.aprobar(self.emp_sin_goce, self.tipo_sin_goce, MARTES)
        emps = self.emp_goce | self.emp_sin_goce
        self.Dia.generar_periodo(MARTES, MARTES, emps.ids)
        periodo = self.env['ferba.periodo'].create({
            'name': 'Prueba sin goce', 'fecha_inicio': MARTES, 'fecha_fin': MARTES})
        filas = {f['empleado']: f for f in periodo._resumen_empleados()
                 if f['empleado'] in emps}
        goce, sin = filas[self.emp_goce], filas[self.emp_sin_goce]
        self.assertEqual((goce['permisos'], goce['sin_goce'], goce['ausentes']), (1, 0, 0))
        self.assertEqual((sin['permisos'], sin['sin_goce'], sin['ausentes']), (0, 1, 0))
        self.assertEqual(periodo.resumen_ausencias, 0, 'sin goce no es falta')

        # El Excel del cierre se arma con la columna nueva sin tronar.
        datos = {
            'empresa': 'Prueba', 'periodo': periodo.name, 'rango': 'r', 'aprobada': 'a',
            'titulo_semana': 't', 'zona': 'UTC', 'dias': [], 'filas': [], 'marcas': [],
            'resumen': {'laborables': 2, 'ausencias': 0, 'incompletos': 0, 'cumplimiento': 0.0},
            'empleados': [dict(f, empleado=f['empleado'].name) for f in filas.values()],
        }
        self.assertTrue(construir_xlsx(datos).startswith(b'PK'))
