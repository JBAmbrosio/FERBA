from odoo import models


class SaleOrder(models.Model):
    _inherit = 'sale.order'

    def action_enviar_revision(self):
        res = super().action_enviar_revision()
        for order in self.filtered('opportunity_id'):
            order.opportunity_id._cot_registrar_entrega(order)
        return res

    def _ferba_aprobar(self, nota, chat):
        # Un aprobador que aprueba directo (sin que nadie la mande a revisión)
        # también deja la cotización entregada.
        res = super()._ferba_aprobar(nota, chat)
        for order in self.filtered('opportunity_id'):
            order.opportunity_id._cot_registrar_entrega(order)
        return res
