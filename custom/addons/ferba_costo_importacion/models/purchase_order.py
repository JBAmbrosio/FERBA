from markupsafe import Markup, escape

from odoo import api, fields, models
from odoo.exceptions import UserError
from odoo.tools.misc import formatLang

# Campos hechos con Studio en la orden de compra. No se definen aquí: se leen si existen.
CAMPO_MAESTRA = 'x_studio_orden_maestra'
CAMPO_ES_MAESTRA = 'x_es_orden_maestra'

ESTADOS = {
    'draft': ('Cotización', 'text-bg-warning'),
    'sent': ('Cotización', 'text-bg-warning'),
    'to approve': ('Por aprobar', 'text-bg-warning'),
    'purchase': ('Confirmado', 'text-bg-success'),
    'done': ('Confirmado', 'text-bg-success'),
}


class PurchaseOrder(models.Model):
    _inherit = 'purchase.order'

    ferba_gasto_count = fields.Integer(
        string='Gastos de importación', compute='_compute_ferba_costeo')
    ferba_es_gasto = fields.Boolean(compute='_compute_ferba_costeo')
    ferba_costeo_html = fields.Html(
        string='Costo puesto en almacén', compute='_compute_ferba_costeo',
        sanitize=False)

    # ------------------------------------------------------------------ datos

    def _ferba_maestra(self):
        """La orden del material a la que pertenece este gasto (o vacío)."""
        self.ensure_one()
        if CAMPO_MAESTRA not in self._fields:
            return self.browse()
        maestra = self[CAMPO_MAESTRA]
        return maestra if maestra and maestra != self._origin else self.browse()

    def _ferba_gastos(self):
        """Órdenes de gasto ligadas a esta orden de material."""
        self.ensure_one()
        if CAMPO_MAESTRA not in self._fields or not self._origin.id:
            return self.browse()
        return self.search([
            (CAMPO_MAESTRA, '=', self._origin.id),
            ('id', '!=', self._origin.id),
            ('state', '!=', 'cancel'),
        ], order='id')

    def _ferba_a_pesos(self, monto):
        """Convierte un monto de la orden a la moneda de la empresa, al tipo de
        cambio del día de la orden."""
        self.ensure_one()
        fecha = fields.Date.to_date(self.date_order) or fields.Date.context_today(self)
        return self.currency_id._convert(
            monto, self.company_id.currency_id, self.company_id, fecha)

    def _ferba_costeo(self):
        """Calcula el costo puesto en almacén de la orden.

        Material = partidas con producto que no es servicio.
        Gastos   = partidas de servicio de esta misma orden (flete o comisión que
                   cobra el mismo proveedor) + órdenes de gasto ligadas.
        Los gastos se reparten entre las partidas de material según su valor.
        """
        self.ensure_one()
        lineas = self.order_line.filtered(lambda l: not l.display_type and l.product_id)
        material = lineas.filtered(lambda l: l.product_id.type != 'service')
        internos = lineas - material

        gastos = []
        for l in internos:
            gastos.append({
                'concepto': l.product_id.display_name,
                'proveedor': self.partner_id.display_name,
                'orden': False,
                'moneda': self.currency_id,
                'monto': l.price_subtotal,
                'pesos': self._ferba_a_pesos(l.price_subtotal),
                'estado': self.state,
            })
        for g in self._ferba_gastos():
            conceptos = g.order_line.filtered('product_id').mapped('product_id.display_name')
            gastos.append({
                'concepto': ', '.join(conceptos) or g.name,
                'proveedor': g.partner_id.display_name,
                'orden': g,
                'moneda': g.currency_id,
                'monto': g.amount_untaxed,
                'pesos': g._ferba_a_pesos(g.amount_untaxed),
                'estado': g.state,
            })

        total_gastos = sum(g['pesos'] for g in gastos)
        partidas = []
        for l in material:
            partidas.append({
                'linea': l,
                'pesos': self._ferba_a_pesos(l.price_subtotal),
            })
        base = sum(p['pesos'] for p in partidas)
        for p in partidas:
            cantidad = p['linea'].product_qty
            p['gasto'] = total_gastos * p['pesos'] / base if base else 0.0
            p['unit'] = p['pesos'] / cantidad if cantidad else 0.0
            p['unit_puesto'] = (p['pesos'] + p['gasto']) / cantidad if cantidad else 0.0
        return {
            'gastos': gastos,
            'partidas': partidas,
            'material': base,
            'total_gastos': total_gastos,
            'puesto': base + total_gastos,
            'factor': total_gastos / base * 100 if base else 0.0,
            'estimado': any(g['estado'] not in ('purchase', 'done') for g in gastos),
        }

    # ------------------------------------------------------------- pantalla

    @api.depends('order_line.price_subtotal', 'order_line.product_qty', 'currency_id', 'date_order')
    def _compute_ferba_costeo(self):
        for orden in self:
            maestra = orden._ferba_maestra()
            orden.ferba_es_gasto = bool(maestra)
            if maestra:
                orden.ferba_gasto_count = 0
                orden.ferba_costeo_html = orden._ferba_html_gasto(maestra)
                continue
            datos = orden._ferba_costeo()
            orden.ferba_gasto_count = len([g for g in datos['gastos'] if g['orden']])
            orden.ferba_costeo_html = orden._ferba_html_costeo(datos)

    def _ferba_dinero(self, monto, moneda=None, decimales=None):
        moneda = moneda or self.company_id.currency_id
        if decimales is None:
            return formatLang(self.env, monto, currency_obj=moneda)
        return formatLang(self.env, monto, digits=decimales, currency_obj=moneda)

    @staticmethod
    def _ferba_enlace(orden):
        return Markup('<a href="/odoo/action-purchase.purchase_rfq/%s">%s</a>') % (orden.id, orden.name)

    def _ferba_html_gasto(self, maestra):
        return Markup(
            '<div class="alert alert-info mb-0" role="status">'
            '<strong>Esta orden es un gasto de la importación %s</strong> (%s). '
            'Su importe se suma al costo puesto en almacén de esa compra.'
            '</div>'
        ) % (self._ferba_enlace(maestra), maestra.partner_id.display_name)

    def _ferba_html_costeo(self, d):
        self.ensure_one()
        pesos = self.company_id.currency_id
        if not d['partidas']:
            return Markup(
                '<div class="text-muted">Agrega primero las partidas de material '
                'para calcular el costo puesto en almacén.</div>')

        dinero = self._ferba_dinero
        tc = 0.0
        if self.currency_id != pesos:
            fecha = fields.Date.to_date(self.date_order) or fields.Date.context_today(self)
            tc = self.env['res.currency']._get_conversion_rate(
                self.currency_id, pesos, self.company_id, fecha)

        # --- resumen
        tarjeta = Markup(
            '<div class="col"><div class="border rounded p-3 h-100">'
            '<div class="text-muted small text-uppercase">%s</div>'
            '<div class="fs-3 fw-bold">%s</div>'
            '<div class="text-muted small">%s</div></div></div>')
        resumen = Markup('<div class="row row-cols-1 row-cols-md-4 g-2 mb-3">%s%s%s%s</div>') % (
            tarjeta % ('Material', dinero(d['material']),
                       ('%s al tipo de cambio %s' % (
                           dinero(sum(p['linea'].price_subtotal for p in d['partidas']), self.currency_id),
                           formatLang(self.env, tc, digits=4))) if tc else 'Compra en pesos'),
            tarjeta % ('Gastos de importación', dinero(d['total_gastos']),
                       '%s conceptos' % len(d['gastos']) if len(d['gastos']) != 1 else '1 concepto'),
            tarjeta % ('Costo puesto en almacén', dinero(d['puesto']), 'Material más gastos, sin IVA'),
            tarjeta % ('Los gastos encarecen', '%s %%' % formatLang(self.env, d['factor'], digits=1),
                       'sobre el valor del material'),
        )

        aviso = Markup('')
        if not d['gastos']:
            aviso = Markup(
                '<div class="alert alert-warning">Esta compra todavía no tiene gastos ligados. '
                'Usa <strong>Agregar gasto de importación</strong> para cargar el flete, '
                'el despacho aduanal o las maniobras.</div>')
        elif d['estimado']:
            aviso = Markup(
                '<div class="alert alert-warning">Hay gastos que siguen en cotización: '
                'el costo es <strong>estimado</strong> hasta que se confirmen.</div>')

        # --- gastos
        filas = Markup('')
        for g in d['gastos']:
            etiqueta, clase = ESTADOS.get(g['estado'], (g['estado'], 'text-bg-secondary'))
            filas += Markup(
                '<tr><td>%s</td><td>%s</td><td>%s</td>'
                '<td class="text-end text-nowrap">%s</td>'
                '<td class="text-end text-nowrap fw-bold">%s</td>'
                '<td><span class="badge rounded-pill %s">%s</span></td></tr>'
            ) % (
                escape(g['concepto']), escape(g['proveedor']),
                self._ferba_enlace(g['orden']) if g['orden'] else Markup('<span class="text-muted">En esta orden</span>'),
                dinero(g['monto'], g['moneda']), dinero(g['pesos']), clase, etiqueta,
            )
        tabla_gastos = Markup('')
        if d['gastos']:
            tabla_gastos = Markup(
                '<h5 class="mt-2">Gastos de esta importación</h5>'
                '<div class="table-responsive"><table class="table table-sm align-middle">'
                '<thead><tr><th>Concepto</th><th>Proveedor</th><th>Orden</th>'
                '<th class="text-end">Importe</th><th class="text-end">En pesos</th><th>Estado</th></tr></thead>'
                '<tbody>%s</tbody>'
                '<tfoot><tr><th colspan="4" class="text-end">Total de gastos</th>'
                '<th class="text-end text-nowrap">%s</th><th></th></tr></tfoot>'
                '</table></div>'
            ) % (filas, dinero(d['total_gastos']))

        # --- partidas
        filas = Markup('')
        for p in d['partidas']:
            l = p['linea']
            filas += Markup(
                '<tr><td>%s</td>'
                '<td class="text-end text-nowrap">%s %s</td>'
                '<td class="text-end text-nowrap">%s</td>'
                '<td class="text-end text-nowrap">%s</td>'
                '<td class="text-end text-nowrap">%s</td>'
                '<td class="text-end text-nowrap fw-bold fs-5">%s</td></tr>'
            ) % (
                escape(l.product_id.display_name),
                formatLang(self.env, l.product_qty, digits=2), escape(l.product_uom_id.name or ''),
                dinero(l.price_unit, self.currency_id),
                dinero(p['unit']),
                dinero(p['gasto'] / l.product_qty if l.product_qty else 0.0),
                dinero(p['unit_puesto']),
            )
        tabla_partidas = Markup(
            '<h5 class="mt-4">Costo final por pieza</h5>'
            '<div class="table-responsive"><table class="table table-sm align-middle">'
            '<thead><tr><th>Producto</th><th class="text-end">Cantidad</th>'
            '<th class="text-end">Precio de compra</th><th class="text-end">En pesos</th>'
            '<th class="text-end">+ Gastos por pieza</th>'
            '<th class="text-end">Costo puesto en almacén</th></tr></thead>'
            '<tbody>%s</tbody></table></div>'
            '<div class="text-muted small">Los gastos se reparten entre las partidas según su valor. '
            'Importes sin IVA, convertidos a pesos con el tipo de cambio del día de cada orden. '
            'Es un cálculo informativo: no cambia la contabilidad ni el costo del producto.</div>'
        ) % filas

        return resumen + aviso + tabla_gastos + tabla_partidas

    # ------------------------------------------------------------- acciones

    def action_ferba_agregar_gasto(self):
        self.ensure_one()
        if CAMPO_MAESTRA not in self._fields:
            raise UserError('Falta el campo "Orden maestra" en la orden de compra.')
        if self._ferba_maestra():
            raise UserError('Esta orden ya es un gasto de otra compra. Agrega el gasto desde la orden del material.')
        if CAMPO_ES_MAESTRA in self._fields and not self[CAMPO_ES_MAESTRA]:
            self[CAMPO_ES_MAESTRA] = True
        return {
            'type': 'ir.actions.act_window',
            'name': 'Gasto de importación de %s' % self.name,
            'res_model': 'purchase.order',
            'view_mode': 'form',
            'target': 'current',
            'context': {
                'default_%s' % CAMPO_MAESTRA: self.id,
                'default_origin': self.name,
                'default_company_id': self.company_id.id,
            },
        }

    def action_ferba_ver_gastos(self):
        self.ensure_one()
        gastos = self._ferba_gastos()
        return {
            'type': 'ir.actions.act_window',
            'name': 'Gastos de importación de %s' % self.name,
            'res_model': 'purchase.order',
            'view_mode': 'list,form',
            'domain': [('id', 'in', gastos.ids)],
            'context': {
                'default_%s' % CAMPO_MAESTRA: self.id,
                'default_origin': self.name,
                'create': False,
            },
        }
