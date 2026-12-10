# -*- coding: utf-8 -*-
"""La necesidad de material: partida + producto + cantidad real.

Se captura una sola vez. Almacén la ve agrupada por producto (mesa de surtido)
y compras la ve sumada y redondeada a pieza completa. Las requisiciones de
Studio guardan cantidades enteras, así que la cantidad real (30 cm de un tramo,
media lámina) vive aquí y la requisición queda como su espejo.
"""

from odoo import fields, models

# Unidades en las que se puede pedir un pedazo, en metros.
MEDIDAS = {'m': 1.0, 'cm': 0.01, 'mm': 0.001, 'in': 0.0254, 'ft': 0.3048}
MEDIDAS_SEL = [('m', 'm'), ('cm', 'cm'), ('mm', 'mm'), ('in', 'pulgadas'), ('ft', 'pies')]


class MaterialNecesidad(models.Model):
    _name = 'ferba.material.necesidad'
    _description = 'Necesidad de material por partida'
    _order = 'id'

    proyecto_id = fields.Many2one('account.analytic.account', string='Proyecto',
                                  required=True, index=True, ondelete='cascade')
    subpartida_id = fields.Many2one('stock.move', string='Partida', index=True, ondelete='set null')
    # Pedido de venta desde el que se pidió y, en refacciones, la refacción vendida.
    venta_id = fields.Many2one('sale.order', string='Pedido de venta', index=True, ondelete='set null')
    venta_linea_id = fields.Many2one('sale.order.line', string='Refacción', index=True, ondelete='set null')
    product_id = fields.Many2one('product.product', string='Producto', required=True,
                                 index=True, ondelete='restrict')
    cantidad = fields.Float('Cantidad real', digits=(16, 4), required=True,
                            help='En la unidad del producto. Puede ser una fracción de la pieza.')
    medida = fields.Float('Medida pedida', digits=(16, 3))
    medida_unidad = fields.Selection(MEDIDAS_SEL, string='Unidad de la medida')
    nota = fields.Char('Nota')
    fecha_limite = fields.Date('Se necesita para')
    # Renglón de la requisición de Studio que la refleja (id simple: el modelo es de Studio).
    rfq_ref = fields.Integer('Requisición', index=True)
    rfq_line_ref = fields.Integer('Renglón de requisición', index=True)
    # borrador: se guardó sin enviar. en_almacen: se envió con el «Enviar» de la requisición
    # y almacén la atiende en SOLICITUDES; ninguna de las dos entra a la mesa de surtido.
    estado = fields.Selection([
        ('borrador', 'Guardada, sin enviar'),
        ('en_almacen', 'Enviada a almacén (Solicitudes)'),
        ('pendiente', 'Por revisar en almacén'),
        ('surtida', 'Almacén la cubre'),
        ('por_comprar', 'Falta, por pasar a compras'),
        ('en_compras', 'En compras'),
        ('cancelada', 'Requisición archivada o borrada'),
    ], string='Estado', default='pendiente', required=True, index=True)
    cantidad_almacen = fields.Float('Cubre almacén', digits=(16, 4),
                                    help='Lo que el almacenista confirma que tiene, entero o en pedacería.')
    decidio_id = fields.Many2one('res.users', string='Revisó')
    decidio_el = fields.Datetime('Revisado el')

    def falta(self):
        self.ensure_one()
        return max(0.0, self.cantidad - self.cantidad_almacen)


class MaterialEnvio(models.Model):
    _name = 'ferba.material.envio'
    _description = 'Material pasado a compras por proyecto'
    _order = 'id'

    proyecto_id = fields.Many2one('account.analytic.account', string='Proyecto',
                                  required=True, index=True, ondelete='cascade')
    product_id = fields.Many2one('product.product', string='Producto', required=True,
                                 index=True, ondelete='restrict')
    cantidad = fields.Float('Piezas pedidas a compras', digits=(16, 4), required=True)
    solicitud_ref = fields.Integer('Solicitud')
    folio = fields.Char('Folio')


class ProductTemplate(models.Model):
    _inherit = 'product.template'

    ferba_pieza_largo = fields.Float(
        'Largo de la pieza completa', digits=(16, 3),
        help='Largo del tramo como se compra (por ejemplo 20 pies o 6 metros). '
             'Con este dato se puede pedir por medida y el sistema calcula qué '
             'parte de la pieza es.')
    ferba_pieza_unidad = fields.Selection(MEDIDAS_SEL, string='Unidad del largo', default='m')
    ferba_multiplo_compra = fields.Float(
        'Se compra en múltiplos de', digits=(16, 3),
        help='En la unidad del producto. Vacío o cero: se compra por pieza completa (1).')
