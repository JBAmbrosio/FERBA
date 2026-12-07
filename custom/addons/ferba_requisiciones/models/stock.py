# -*- coding: utf-8 -*-
from odoo import fields, models


class StockPicking(models.Model):
    _inherit = 'stock.picking'

    ferba_recibe = fields.Char(
        string='Recibe en taller',
        help='Persona de taller que recibió el material de esta entrega.')
    ferba_subpartida_id = fields.Many2one(
        'stock.move', string='Máquina (subpartida)', index=True, copy=False,
        help='Renglón de la orden de fabricación del proyecto para el que se '
             'entregó este material.')


class StockMove(models.Model):
    _inherit = 'stock.move'

    ferba_subpartida_id = fields.Many2one(
        'stock.move', string='Máquina (subpartida)', index=True, copy=False)
