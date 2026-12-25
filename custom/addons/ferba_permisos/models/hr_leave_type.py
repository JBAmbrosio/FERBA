# -*- coding: utf-8 -*-
from odoo import api, fields, models
from odoo.exceptions import ValidationError


class HrLeaveType(models.Model):
    _inherit = 'hr.leave.type'

    ferba_autoservicio = fields.Boolean(
        string='Se pide con NIP',
        help='El trabajador puede pedir este tipo desde la página de vacaciones y permisos '
             '(computadora o tableta) con su NIP, sin usuario de Odoo. Recursos Humanos lo '
             'aprueba en Ausencias como cualquier otra solicitud.')
    ferba_nombre_trabajador = fields.Char(
        string='Nombre para el trabajador',
        help='Como lo ve el trabajador. Vacío = el nombre del tipo.')
    ferba_ayuda_trabajador = fields.Char(
        string='Ayuda para el trabajador',
        help='Una línea que el trabajador lee al elegirlo. Por ejemplo: '
             '"Sube la foto de tu incapacidad del IMSS".')

    @api.constrains('ferba_autoservicio', 'leave_validation_type')
    def _check_ferba_autoservicio(self):
        for tipo in self:
            if tipo.ferba_autoservicio and tipo.leave_validation_type == 'no_validation':
                raise ValidationError(
                    'El tipo "%s" se aprueba solo (Aprobacion: Ninguna). Si se pidiera con NIP, '
                    'el trabajador se lo aprobaria a si mismo. Cambia la aprobacion o quita '
                    '"Se pide con NIP".' % tipo.name)

    def _ferba_nombre(self):
        self.ensure_one()
        return self.ferba_nombre_trabajador or self.name
