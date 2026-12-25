# -*- coding: utf-8 -*-
from odoo import fields, models

ORIGENES = [('computadora', 'Computadora'), ('tableta', 'Tableta')]


class HrLeave(models.Model):
    _inherit = 'hr.leave'

    # Vacío = la capturó alguien en Odoo, como siempre.
    ferba_origen = fields.Selection(
        ORIGENES, string='Pedida desde', readonly=True, copy=False, index=True,
        help='La pidió el propio trabajador con su NIP desde la página de vacaciones y permisos.')
    ferba_origen_detalle = fields.Char(
        string='Detalle del origen', readonly=True, copy=False,
        groups='hr_holidays.group_hr_holidays_manager',
        help='Dirección IP y navegador (computadora) o nombre de la tableta.')
    ferba_acceso_id = fields.Many2one(
        'ferba.permisos.acceso', string='Acceso con NIP', readonly=True, copy=False,
        ondelete='set null', groups='hr_holidays.group_hr_holidays_manager')
    ferba_mensaje_trabajador = fields.Text(
        string='Mensaje para el trabajador', copy=False, tracking=True,
        help='Lo lee el trabajador en su página de vacaciones y permisos (por ejemplo, por '
             'que se rechazo o que documento falta).')
