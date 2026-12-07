"""Colores del mapa: el vendedor pinta el pin y le pone una nota al color.

Pedido de campo (7-dic-2026): al agregar empaques que todavia no visita, el
vendedor queria distinguirlos a simple vista ("rojo: no visitado; verde:
visitado y contactado; amarillo: visitado y no contactado").

Decision del usuario (7-dic-2026): no se calcula solo. El vendedor ELIGE el
color de cada pin y le pone una NOTA al color (lo que ese color quiere decir).

Como todos los vendedores comparten la cartera, el color es del cliente y la
nota es del color: los dos son de todos. Si cada quien tuviera su propia
leyenda, el mismo pin rojo diria cosas distintas en cada telefono.

La paleta es FIJA (seis colores que se distinguen sobre el mapa y entre si);
lo que se edita es la nota. El color del pin y cada cambio de nota quedan en
la bitacora de clientes.
"""

from odoo import fields, models
from odoo.exceptions import UserError

NOTA_COLOR_MAX = 60


class FocoMapaColor(models.Model):
    _name = 'foco.mapa.color'
    _description = 'Foco - Color del mapa de clientes'
    _order = 'sequence, id'

    name = fields.Char(string='Color', required=True)
    clave = fields.Char(string='Clave', required=True, readonly=True, index=True,
                        help='Con la que el telefono identifica el color.')
    color = fields.Char(string='Tono', required=True, readonly=True,
                        help='En hexadecimal (#RRGGBB).')
    sequence = fields.Integer(default=10)
    nota = fields.Char(string='Nota (qué significa)', size=NOTA_COLOR_MAX,
                       help='Lo que este color quiere decir en el mapa. La escriben '
                            'los vendedores desde el telefono y la ven todos.')
    nota_user_id = fields.Many2one('res.users', string='Nota escrita por', readonly=True)
    nota_fecha = fields.Datetime(string='Nota escrita el', readonly=True)
    cliente_count = fields.Integer(string='Clientes', compute='_compute_cliente_count')

    _clave_unica = models.Constraint('unique(clave)', 'Ya existe un color con esa clave.')

    def _compute_cliente_count(self):
        datos = {}
        if self.ids:
            for color, n in self.env['res.partner'].sudo()._read_group(
                    [('foco_color_id', 'in', self.ids)], ['foco_color_id'], ['__count']):
                datos[color.id] = n
        for c in self:
            c.cliente_count = datos.get(c.id, 0)

    def _compute_display_name(self):
        for c in self:
            c.display_name = '%s · %s' % (c.name, c.nota) if c.nota else (c.name or '')


class ResPartnerColorMapa(models.Model):
    _inherit = 'res.partner'

    foco_color_id = fields.Many2one(
        'foco.mapa.color', string='Color en el mapa', index=True, ondelete='set null',
        help='El color con el que el vendedor marco este pin en el telefono. '
             'La nota del color dice que significa.')


class FocoMobileDeviceColores(models.Model):
    _inherit = 'foco.mobile.device'

    def colores_mapa(self):
        """La paleta con su nota, en el orden en que se pinta en el telefono."""
        return [{'clave': c.clave, 'nombre': c.name, 'color': c.color, 'nota': c.nota or ''}
                for c in self.env['foco.mapa.color'].sudo().search([])]

    def _color_de(self, clave):
        color = self.env['foco.mapa.color'].sudo().search(
            [('clave', '=', (clave or '').strip())], limit=1)
        if not color:
            raise UserError('Ese color no existe.')
        return color

    def cliente_color(self, partner_id, clave):
        """Pinta el pin de un cliente (o de una de sus ubicaciones) con un color de
        la paleta. `clave` vacia = quitarle el color."""
        self.ensure_one()
        user = self._vendedor_o_error()
        p = self.env['res.partner'].with_user(user).browse(int(partner_id or 0)).exists()
        if not p:
            raise UserError('Ese cliente ya no existe en Odoo.')
        if not p.active:
            raise UserError('Ese cliente ya fue eliminado.')
        if not p.foco_cliente_ventas:
            raise UserError('Ese registro no es un cliente de ventas.')
        nuevo = self._color_de(clave) if (clave or '').strip() else self.env['foco.mapa.color']
        antes = p.sudo().foco_color_id
        if nuevo == antes:
            return {'ok': True, 'id': p.id, 'color': antes.clave or '', 'mensaje': 'No hubo cambios.'}

        def texto(c):
            if not c:
                return 'sin color'
            return '%s (%s)' % (c.name, c.nota) if c.nota else c.name

        p.write({'foco_color_id': nuevo.id or False})
        cambio = self._cambio('Color en el mapa de «%s»' % (p.display_name or ''),
                              texto(antes), texto(nuevo))
        try:
            p.message_post(body='Desde el teléfono. %s' % cambio)
        except Exception:  # noqa: BLE001
            pass
        self._bitacora(p, 'color', cambio)
        if nuevo:
            mensaje = 'Marqué a %s en %s.' % (p.name or 'el cliente', nuevo.name.lower())
        else:
            mensaje = 'Le quité el color a %s.' % (p.name or 'el cliente')
        return {'ok': True, 'id': p.id, 'color': nuevo.clave or '', 'mensaje': mensaje}

    def color_nota(self, clave, nota):
        """La nota de un color: lo que ese color quiere decir. Es de todos."""
        self.ensure_one()
        user = self._vendedor_o_error()
        color = self._color_de(clave)
        nueva = ' '.join((nota or '').split())[:NOTA_COLOR_MAX]
        antes = color.nota or ''
        if nueva == antes:
            return {'ok': True, 'mensaje': 'No hubo cambios.', 'colores': self.colores_mapa()}
        color.write({'nota': nueva or False, 'nota_user_id': user.id,
                     'nota_fecha': fields.Datetime.now()})
        # No es de un cliente: el renglon de la bitacora va sin el.
        try:
            self.env['foco.cliente.bitacora'].sudo().create({
                'user_id': user.id,
                'employee_id': self.sudo().employee_id.id or False,
                'device_id': self.id,
                'accion': 'color_nota',
                'cliente': 'Colores del mapa',
                'detalle': self._cambio('Nota del color %s' % color.name, antes, nueva),
            })
        except Exception:  # noqa: BLE001
            import logging
            logging.getLogger(__name__).exception('foco: no se pudo escribir la bitacora del color')
        mensaje = ('%s ahora es «%s».' % (color.name, nueva)) if nueva \
            else 'Le quité la nota al %s.' % color.name.lower()
        return {'ok': True, 'mensaje': mensaje, 'colores': self.colores_mapa()}
