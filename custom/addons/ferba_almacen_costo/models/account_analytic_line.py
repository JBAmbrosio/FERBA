from odoo import fields, models


class AccountAnalyticLine(models.Model):
    _inherit = 'account.analytic.line'

    # El movimiento de almacén que originó el apunte y el almacén de cuyo centro
    # de costo entra o sale. Con estos dos se calcula el costo promedio por
    # producto de cada almacén.
    ferba_stock_move_id = fields.Many2one(
        'stock.move', string='Movimiento de almacén', readonly=True, index=True,
        ondelete='restrict', copy=False)
    ferba_almacen_id = fields.Many2one(
        'stock.warehouse', string='Almacén', readonly=True, index=True,
        ondelete='restrict', copy=False)
