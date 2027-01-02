# -*- coding: utf-8 -*-
from odoo import fields, models


class HrLeaveType(models.Model):
    _inherit = 'hr.leave.type'

    # No se toma el "No pagado" (unpaid) de Odoo a proposito: en produccion lo
    # traen marcado tipos que hoy cuentan como permiso pagado en el corte (el 61,
    # que en espanol se llama "Vacaciones" y en ingles es la incapacidad del IMSS).
    # Usarlo cambiaria en silencio el pago de esos dias. RH decide tipo por tipo.
    ferba_sin_goce = fields.Boolean(
        string='Sin goce de sueldo en el corte',
        help='Los dias aprobados de este tipo salen en el corte de asistencia como '
             '"Sin goce": no suman horas y tampoco cuentan como falta. Sin marcar, '
             'cuentan como permiso pagado.')
