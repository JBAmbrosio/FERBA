# -*- coding: utf-8 -*-
from odoo import fields, models


class StockPicking(models.Model):
    _inherit = 'stock.picking'

    ferba_recibe = fields.Char(
        string='Recibe',
        help='Persona que recibió el material: en taller o, en refacciones, del lado del cliente.')
    ferba_subpartida_id = fields.Many2one(
        'stock.move', string='Máquina (subpartida)', index=True, copy=False,
        help='Renglón de la orden de fabricación del proyecto para el que se '
             'entregó este material.')
    ferba_salida = fields.Selection([
        ('taller', 'Entrega a taller'),
        ('directa', 'Entrega directa al cliente'),
        ('paqueteria', 'Envío por paquetería'),
    ], string='Cómo salió', copy=False)
    ferba_paqueteria = fields.Char('Paquetería', copy=False)
    ferba_guia = fields.Char('Número de guía', copy=False)


class StockMove(models.Model):
    _inherit = 'stock.move'

    ferba_subpartida_id = fields.Many2one(
        'stock.move', string='Máquina (subpartida)', index=True, copy=False)
