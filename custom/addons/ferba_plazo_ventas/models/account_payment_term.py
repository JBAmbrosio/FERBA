# -*- coding: utf-8 -*-
from odoo import api, fields, models
from odoo.exceptions import ValidationError


class AccountPaymentTerm(models.Model):
    _inherit = 'account.payment.term'

    ferba_reemplazo_ventas_id = fields.Many2one(
        'account.payment.term', string='En ventas, cambiar por', ondelete='set null',
        domain="[('id', '!=', id), ('ferba_reemplazo_ventas_id', '=', False)]",
        help='Si se llena, este plazo ya no se usa en cotizaciones ni pedidos de venta: no '
             'aparece en la lista y, si llega solo (del cliente o de una copia), se cambia por '
             'este. Compras, facturas y las cotizaciones que ya existen no cambian.')

    @api.constrains('ferba_reemplazo_ventas_id')
    def _check_ferba_reemplazo_ventas(self):
        for term in self:
            reemplazo = term.ferba_reemplazo_ventas_id
            if not reemplazo:
                continue
            if reemplazo == term:
                raise ValidationError(
                    'El plazo «%s» no puede reemplazarse por si mismo.' % term.display_name)
            if reemplazo.ferba_reemplazo_ventas_id:
                raise ValidationError(
                    '«%s» tampoco se usa en ventas (se cambia por «%s»). Elige un plazo que '
                    'si se use.' % (reemplazo.display_name,
                                    reemplazo.ferba_reemplazo_ventas_id.display_name))
            otros = self.search([('ferba_reemplazo_ventas_id', '=', term.id)], limit=1)
            if otros:
                raise ValidationError(
                    '«%s» es el reemplazo de «%s» en ventas, asi que no puede reemplazarse a su '
                    'vez.' % (term.display_name, otros.display_name))
