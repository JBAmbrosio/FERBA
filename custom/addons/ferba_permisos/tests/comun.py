# -*- coding: utf-8 -*-
"""Datos comunes de las pruebas: una empresa, RH, dos trabajadores y tres tipos.

Fecha fija: lunes 11 de enero de 2027 (las pruebas no dependen del dia en que corren).
"""
from odoo.tests.common import TransactionCase, new_test_user

from ..models import config

HOY = '2027-01-11 15:00:00'   # lunes, 09:00 en Ciudad de Mexico
NIP = '4821'
RED = '10.20.30.0/24'
IP_OFICINA = '10.20.30.40'
IP_FUERA = '200.1.2.3'


def calendario_lunes_a_viernes(env, empresa):
    """Horario propio de las pruebas.

    No se usa el de la empresa: el de produccion ("Standard 40 hours/week") trae el sabado,
    y con el las pruebas dependerian de la base en la que corren.
    """
    return env['resource.calendar'].create({
        'name': 'Lunes a viernes 9 a 18 (pruebas)',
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


class ComunPermisos(TransactionCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.empresa = cls.env.company
        cls.rh = new_test_user(
            cls.env, login='rh_permisos', name='RH Permisos',
            groups='base.group_user,hr_holidays.group_hr_holidays_manager')
        cls.oficinista = new_test_user(cls.env, login='oficinista_permisos',
                                       groups='base.group_user,hr.group_hr_user')
        calendario = calendario_lunes_a_viernes(cls.env, cls.empresa)
        cls.calendario = calendario
        Empleado = cls.env['hr.employee']
        cls.emp = Empleado.create({
            'name': 'Rosa Elena Prueba', 'pin': NIP, 'company_id': cls.empresa.id,
            'resource_calendar_id': calendario.id, 'tz': 'America/Mexico_City'})
        # La zona UTC es real en produccion (11 empleados): las horas deben contar igual.
        cls.emp_utc = Empleado.create({
            'name': 'Mario Utc Prueba', 'pin': '7310', 'company_id': cls.empresa.id,
            'resource_calendar_id': calendario.id, 'tz': 'UTC'})
        cls.emp_sin_nip = Empleado.create({
            'name': 'Sin Nip Prueba', 'company_id': cls.empresa.id,
            'resource_calendar_id': calendario.id})

        Tipo = cls.env['hr.leave.type']
        # La base puede traer tipos ya marcados (en produccion, VACACIONES y Permiso con goce,
        # sin empresa): las pruebas cuentan solo los suyos.
        Tipo.search([('ferba_autoservicio', '=', True)]).write({'ferba_autoservicio': False})
        comun = {'company_id': cls.empresa.id, 'leave_validation_type': 'hr',
                 'responsible_ids': [(6, 0, cls.rh.ids)], 'ferba_autoservicio': True}
        cls.tipo_vac = Tipo.create(dict(comun, name='VACACIONES PRUEBA', request_unit='day',
                                        requires_allocation=True,
                                        ferba_nombre_trabajador='Vacaciones'))
        cls.tipo_permiso = Tipo.create(dict(comun, name='Permiso con goce PRUEBA',
                                            request_unit='day', requires_allocation=False,
                                            support_document=True))
        cls.tipo_horas = Tipo.create(dict(comun, name='Horas PRUEBA', request_unit='hour',
                                          requires_allocation=False))
        cls.tipo_medio = Tipo.create(dict(comun, name='Medio dia PRUEBA', request_unit='half_day',
                                          requires_allocation=False))
        cls.tipo_interno = Tipo.create(dict(comun, name='Interno PRUEBA', ferba_autoservicio=False,
                                            requires_allocation=False))

        config.guardar(cls.env, {'redes': RED, 'abierta': False, 'intentos': 5,
                                 'minutos_bloqueo': 15, 'intentos_ip': 20,
                                 'minutos_sesion': 3, 'dias_atras': 31,
                                 'empresa_ids': [], 'avisar_ids': []})
        cls.Acceso = cls.env['ferba.permisos.acceso']
        cls.Portal = cls.env['ferba.permisos.portal']

    @classmethod
    def asignar(cls, emp, tipo, dias):
        asignacion = cls.env['hr.leave.allocation'].create({
            'name': 'Asignacion prueba', 'employee_id': emp.id, 'holiday_status_id': tipo.id,
            'number_of_days': dias, 'date_from': '2027-01-01', 'date_to': '2027-12-31',
        })
        asignacion.action_approve()
        return asignacion
