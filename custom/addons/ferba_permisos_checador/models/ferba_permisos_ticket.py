# -*- coding: utf-8 -*-
"""Entrada de un solo uso de la tableta a la pagina de vacaciones y permisos.

La tableta valida el NIP del trabajador con el servidor (la puerta de
ferba_permisos) y recibe a cambio un ticket. La app abre /permisos/t/<ticket>
dentro de su vista web; ese GET abre la sesion del trabajador. El servidor solo
guarda la huella del ticket, que sirve una vez, en esa tableta y por 60 segundos.
"""
import secrets
from datetime import timedelta

from odoo import api, fields, models
from odoo.addons.ferba_checador.models.ferba_checador import huella

SEGUNDOS_TICKET = 60


class FerbaPermisosTicket(models.Model):
    _name = 'ferba.permisos.ticket'
    _description = 'Entrada de un solo uso de la tableta a vacaciones y permisos'
    _order = 'id desc'

    token_hash = fields.Char(required=True, index=True, readonly=True)
    checador_id = fields.Many2one('ferba.checador', string='Tableta', required=True,
                                  readonly=True, ondelete='cascade')
    employee_id = fields.Many2one('hr.employee', string='Empleado', required=True,
                                  readonly=True, ondelete='cascade')
    acceso_id = fields.Many2one('ferba.permisos.acceso', string='Acceso', required=True,
                                readonly=True, ondelete='cascade')
    vence = fields.Datetime(string='Vence', required=True, readonly=True)
    usado = fields.Datetime(string='Usado', readonly=True)

    @api.model
    def _emitir(self, checador, acceso):
        """Ticket para la entrada `acceso` (ya validada) desde `checador`. Devuelve el
        texto del ticket; solo su huella queda en la base."""
        token = secrets.token_urlsafe(32)
        self.sudo().create({
            'token_hash': huella(token),
            'checador_id': checador.id,
            'employee_id': acceso.employee_id.id,
            'acceso_id': acceso.id,
            'vence': fields.Datetime.now() + timedelta(seconds=SEGUNDOS_TICKET),
        })
        return token

    @api.model
    def _canjear(self, token, checador):
        """El ticket vigente de `checador` para `token`, ya marcado como usado; o vacio.

        Sirve UNA sola vez, aun si llegan dos peticiones a la vez: se marca con un
        UPDATE condicionado y solo la que lo cambia se queda con el.
        """
        if not token or not checador:
            return self.browse()
        ahora = fields.Datetime.now()
        ticket = self.sudo().search([
            ('token_hash', '=', huella(token)),
            ('checador_id', '=', checador.id),
            ('usado', '=', False),
            ('vence', '>=', ahora),
        ], limit=1)
        if not ticket:
            return self.browse()
        self.env.cr.execute(
            'UPDATE ferba_permisos_ticket SET usado = %s WHERE id = %s AND usado IS NULL',
            (ahora, ticket.id))
        if self.env.cr.rowcount != 1:
            return self.browse()
        ticket.invalidate_recordset(['usado'])
        return ticket

    @api.autovacuum
    def _gc_tickets(self):
        """Los tickets no sirven pasado un minuto: se borran al dia siguiente."""
        self.sudo().search([('vence', '<', fields.Datetime.now() - timedelta(days=1))]).unlink()
