# -*- coding: utf-8 -*-
from odoo import api, models

# Se antepone al dominio del campo «Términos de pago» del formulario, sea el de
# Odoo, el de Studio o el de cualquier vista heredada: se aplica sobre la vista YA
# COMBINADA, asi que no depende del orden de las herencias.
FILTRO_LISTA = "[('ferba_reemplazo_ventas_id', '=', False)]"


class SaleOrder(models.Model):
    _inherit = 'sale.order'

    @api.model
    def _ferba_plazo_permitido(self, term_id):
        """Id del plazo que debe quedar en la cotizacion en lugar de `term_id`."""
        if not term_id:
            return term_id
        term = self.env['account.payment.term'].browse(term_id).exists()
        return term.ferba_reemplazo_ventas_id.id or term_id

    # El cliente lo trae por defecto: Odoo lo copia aqui al elegir el cliente
    # (tambien en pantalla, antes de guardar).
    def _compute_payment_term_id(self):
        super()._compute_payment_term_id()
        for order in self:
            reemplazo = order.payment_term_id.ferba_reemplazo_ventas_id
            if reemplazo:
                order.payment_term_id = reemplazo

    # Duplicar una cotizacion vieja, importar o crear desde otro sistema.
    @api.model_create_multi
    def create(self, vals_list):
        for vals in vals_list:
            if vals.get('payment_term_id'):
                vals['payment_term_id'] = self._ferba_plazo_permitido(vals['payment_term_id'])
        return super().create(vals_list)

    def write(self, vals):
        if vals.get('payment_term_id'):
            permitido = self._ferba_plazo_permitido(vals['payment_term_id'])
            if permitido != vals['payment_term_id']:
                vals = dict(vals, payment_term_id=permitido)
        return super().write(vals)

    @api.model
    def _get_view(self, view_id=None, view_type='form', **options):
        arch, view = super()._get_view(view_id, view_type, **options)
        if view_type == 'form':
            base = self._fields['payment_term_id'].domain
            base = base if isinstance(base, str) else ''
            # Solo el campo de la cotizacion, no los de subvistas (lineas).
            for campo in arch.xpath("//field[@name='payment_term_id'][not(ancestor::field)]"):
                actual = (campo.get('domain') or base).strip()
                if FILTRO_LISTA in actual:
                    continue
                campo.set('domain', '%s + (%s)' % (FILTRO_LISTA, actual) if actual else FILTRO_LISTA)
        return arch, view
