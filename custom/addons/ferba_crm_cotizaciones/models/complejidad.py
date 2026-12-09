from odoo import fields, models


class FerbaCrmCotComplejidad(models.Model):
    _name = 'ferba.crm.cot.complejidad'
    _description = 'Complejidad de una cotización'
    _order = 'sequence, id'

    name = fields.Char(string='Complejidad', required=True)
    dias = fields.Integer(
        string='Días hábiles', required=True, default=5,
        help='Días hábiles que se proponen como plazo al pedir una cotización de esta '
             'complejidad. Quien la pide puede ajustar la fecha.')
    sequence = fields.Integer(default=10)
    active = fields.Boolean(default=True)
