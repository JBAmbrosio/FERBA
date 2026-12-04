# -*- coding: utf-8 -*-
from odoo import fields, models


class SaleOrder(models.Model):
    _inherit = 'sale.order'

    ferba_proyecto_clave = fields.Char(
        "Proyecto (clave)", compute='_compute_ferba_material',
        help="Clave corta del proyecto de fabricación ligado a este pedido.")
    ferba_requisiciones = fields.Integer(
        "Requisiciones de material", compute='_compute_ferba_material')

    def _compute_ferba_material(self):
        MP = self.env['ferba.material.proyecto']
        hay_rfq = 'x_rfq' in self.env
        Rfq = self.env['x_rfq'].sudo() if hay_rfq else None
        for so in self:
            clave, n = False, 0
            if hay_rfq and isinstance(so.id, int) and so.name:
                proy = MP._proyecto_de_venta(so.sudo())
                if proy:
                    clave = (proy.name or '').split('/')[0].strip()[:14]
                    n = Rfq.search_count([('x_studio_proyecto', '=', proy.id)])
                elif 'x_cotizacin' in Rfq._fields:
                    n = Rfq.search_count([('x_cotizacin', '=', so.id)])
            so.ferba_proyecto_clave = clave
            so.ferba_requisiciones = n

    def _ferba_accion(self, nombre, **ctx):
        self.ensure_one()
        return {
            'type': 'ir.actions.client',
            'tag': 'ferba_material_proyecto',
            'name': nombre,
            'context': dict({'active_model': 'sale.order', 'active_id': self.id}, **ctx),
        }

    def action_ferba_material(self):
        """Abre «Material por proyecto» en el proyecto de este pedido, con todo lo ligado."""
        return self._ferba_accion('Material del pedido %s' % self.name)

    def action_ferba_pedir(self):
        """Abre directo «Pedir material» para este pedido (borrador con sus productos)."""
        return self._ferba_accion('Pedir material · %s' % self.name, ferba_pedir=True)
