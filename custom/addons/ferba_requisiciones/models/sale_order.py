# -*- coding: utf-8 -*-
from odoo import models


class SaleOrder(models.Model):
    _inherit = 'sale.order'

    def action_ferba_material(self):
        """Abre «Material por proyecto» en el proyecto de este pedido."""
        self.ensure_one()
        return {
            'type': 'ir.actions.client',
            'tag': 'ferba_material_proyecto',
            'name': 'Material del pedido %s' % self.name,
            'context': {'active_model': 'sale.order', 'active_id': self.id},
        }
