from odoo import fields, models


class StockWarehouse(models.Model):
    _inherit = 'stock.warehouse'

    ferba_cuenta_analitica_id = fields.Many2one(
        'account.analytic.account', string='Centro de costo',
        check_company=True, copy=False,
        help='Centro de costo (cuenta analítica) de este almacén. Al trasladar material a otro '
             'almacén, su costo sale de aquí y entra al centro de costo del almacén de destino.')
    ferba_costo_al_recibir = fields.Boolean(
        string='Registrar el costo al recibir', copy=False,
        help='Al recibir una compra en este almacén, su costo entra al centro de costo del almacén '
             'al precio de la orden de compra (salvo que el renglón de la compra ya traiga su propia '
             'distribución analítica).')
