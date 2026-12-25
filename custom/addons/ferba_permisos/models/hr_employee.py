# -*- coding: utf-8 -*-
import secrets

from odoo import fields, models
from odoo.exceptions import AccessError

GRUPO_RH = 'hr_holidays.group_hr_holidays_manager'


class HrEmployee(models.Model):
    _inherit = 'hr.employee'

    # Liga personal para pedir desde fuera de la oficina. No basta sola: pide el NIP.
    ferba_permisos_token = fields.Char(copy=False, readonly=True, groups=GRUPO_RH)
    ferba_permisos_liga = fields.Char(
        string='Liga personal', compute='_compute_ferba_permisos_liga', groups=GRUPO_RH,
        help='Abre la página de vacaciones y permisos desde cualquier red, ya con el nombre '
             'del trabajador; el NIP se pide igual.')
    ferba_permisos_bloqueado_hasta = fields.Datetime(
        string='Bloqueado por NIP hasta', compute='_compute_ferba_permisos_bloqueo',
        groups=GRUPO_RH)

    _ferba_permisos_token_unico = models.Constraint(
        'unique(ferba_permisos_token)', 'Esa liga personal ya existe.')

    def _compute_ferba_permisos_liga(self):
        base = self.env['ir.config_parameter'].sudo().get_param('web.base.url', '')
        for emp in self:
            token = emp.sudo().ferba_permisos_token
            emp.ferba_permisos_liga = '%s/permisos/l/%s' % (base, token) if token else False

    def _compute_ferba_permisos_bloqueo(self):
        Acceso = self.env['ferba.permisos.acceso']
        for emp in self:
            emp.ferba_permisos_bloqueado_hasta = (emp._origin and Acceso._bloqueado_hasta(emp._origin)) or False

    def _ferba_permisos_solo_rh(self):
        # Los botones son metodos publicos (se pueden llamar por RPC): el grupo se revisa aquí.
        if not self.env.user.has_group(GRUPO_RH):
            raise AccessError('Solo un Administrador de Ausencias puede hacer esto.')

    def action_ferba_permisos_generar_liga(self):
        """Genera (o cambia) la liga personal. La anterior deja de servir."""
        self._ferba_permisos_solo_rh()
        for emp in self:
            emp.sudo().ferba_permisos_token = secrets.token_urlsafe(24)
            emp.message_post(body='Se generó una liga personal para pedir vacaciones y permisos '
                                  '(la anterior, si había, ya no sirve).')
        return True

    def action_ferba_permisos_quitar_liga(self):
        self._ferba_permisos_solo_rh()
        for emp in self:
            emp.sudo().ferba_permisos_token = False
            emp.message_post(body='Se quitó la liga personal de vacaciones y permisos.')
        return True

    def action_ferba_permisos_desbloquear(self):
        self._ferba_permisos_solo_rh()
        Acceso = self.env['ferba.permisos.acceso']
        for emp in self:
            Acceso._desbloquear(emp)
        # Campo calculado sin dependencias: se recalcula ya, no en la siguiente lectura.
        self.invalidate_recordset(['ferba_permisos_bloqueado_hasta'])
        return True
