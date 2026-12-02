"""El costo sigue al material.

Tres casos, todos al quedar HECHO el movimiento:

* proveedor -> almacén con "Registrar el costo al recibir": entra el costo de la
  compra al centro de costo del almacén;
* almacén (con esa marca) -> proveedor: sale;
* almacén A -> almacén B (distintos): sale del centro de costo de A y entra al
  de B. Basta con que uno de los dos lo tenga.

Convención de Odoo en los apuntes analíticos: el costo es NEGATIVO. Entrar a un
centro de costo es un apunte negativo con cantidad positiva; salir, al revés.
"""

import logging

from markupsafe import Markup

from odoo import fields, models
from odoo.tools import float_compare, float_is_zero

_logger = logging.getLogger(__name__)


class StockMove(models.Model):
    _inherit = 'stock.move'

    ferba_costo_line_ids = fields.One2many(
        'account.analytic.line', 'ferba_stock_move_id',
        string='Costo en centros de costo', readonly=True)

    def _action_done(self, cancel_backorder=False):
        moves = super()._action_done(cancel_backorder=cancel_backorder)
        moves.sudo()._ferba_costo_registrar()
        return moves

    # ------------------------------------------------------------------ casos
    def _ferba_costo_caso(self):
        """(caso, almacén origen, almacén destino) o (False, ...) si no aplica."""
        self.ensure_one()
        origen, destino = self.location_id, self.location_dest_id
        wh_o = origen.warehouse_id if origen.usage == 'internal' else self.env['stock.warehouse']
        wh_d = destino.warehouse_id if destino.usage == 'internal' else self.env['stock.warehouse']
        if origen.usage == 'supplier' and wh_d:
            if wh_d.ferba_costo_al_recibir and wh_d.ferba_cuenta_analitica_id:
                return 'recepcion', wh_o, wh_d
        elif destino.usage == 'supplier' and wh_o:
            if wh_o.ferba_costo_al_recibir and wh_o.ferba_cuenta_analitica_id:
                return 'devolucion', wh_o, wh_d
        elif wh_o and wh_d and wh_o != wh_d:
            c_o, c_d = wh_o.ferba_cuenta_analitica_id, wh_d.ferba_cuenta_analitica_id
            if (c_o or c_d) and c_o != c_d:
                return 'traslado', wh_o, wh_d
        return False, wh_o, wh_d

    def _ferba_costo_registrar(self):
        Linea = self.env['account.analytic.line']
        por_picking = {}
        for move in self:
            try:
                if (move.state != 'done' or not move.product_id.is_storable
                        or move.ferba_costo_line_ids):
                    continue
                caso, wh_o, wh_d = move._ferba_costo_caso()
                if not caso:
                    continue
                producto = move.product_id
                qty = move.product_uom._compute_quantity(move.quantity, producto.uom_id)
                redondeo = producto.uom_id.rounding
                if float_compare(qty, 0, precision_rounding=redondeo) <= 0:
                    continue
                moneda = move.company_id.currency_id
                vals = []
                if caso == 'recepcion':
                    pol = move.purchase_line_id
                    if pol and pol.analytic_distribution:
                        continue    # la factura de esa compra ya lleva su analítica
                    if pol:
                        unit = pol.with_context(conversion_date=move.date)._get_stock_move_price_unit()
                        base = 'precio de la compra %s' % pol.order_id.name
                    else:
                        unit, base = producto.standard_price, 'costo del producto'
                    costo = moneda.round(unit * qty)
                    vals.append(move._ferba_costo_vals(wh_d, -costo, qty, base))
                else:
                    costo, base = move._ferba_costo_salida(wh_o, qty)
                    if wh_o.ferba_cuenta_analitica_id:
                        vals.append(move._ferba_costo_vals(wh_o, costo, -qty, base))
                    if caso == 'traslado' and wh_d.ferba_cuenta_analitica_id:
                        vals.append(move._ferba_costo_vals(wh_d, -costo, qty, base))
                if not vals:
                    continue
                with self.env.cr.savepoint():
                    Linea.create(vals)
                if move.picking_id:
                    por_picking.setdefault(move.picking_id, []).append(
                        (move, caso, wh_o, wh_d, costo, qty, base))
            except Exception:  # noqa: BLE001  el costo nunca impide mover el material
                _logger.exception('ferba_almacen_costo: no se pudo registrar el costo del movimiento %s', move.id)
        for picking, filas in por_picking.items():
            try:
                with self.env.cr.savepoint():
                    picking._ferba_costo_nota(filas)
            except Exception:  # noqa: BLE001
                _logger.exception('ferba_almacen_costo: no se pudo dejar la nota en %s', picking.name)

    # ------------------------------------------------------------------ costo
    def _ferba_costo_salida(self, almacen, qty):
        """Costo de `qty` que sale de `almacen`: al promedio de lo que ese almacén
        tiene registrado en su centro de costo para el producto; lo que no tenga
        historia, al costo del producto. Devuelve (costo, explicación)."""
        self.ensure_one()
        producto, moneda = self.product_id, self.company_id.currency_id
        redondeo = producto.uom_id.rounding
        qty_reg = monto_reg = 0.0
        if almacen.ferba_cuenta_analitica_id:
            datos = self.env['account.analytic.line']._read_group(
                [('ferba_almacen_id', '=', almacen.id), ('product_id', '=', producto.id)],
                aggregates=['unit_amount:sum', 'amount:sum'])
            qty_reg, monto_reg = (datos[0][0] or 0.0), (datos[0][1] or 0.0)
        if float_compare(qty_reg, 0, precision_rounding=redondeo) <= 0 or monto_reg >= 0:
            return moneda.round(qty * producto.standard_price), 'costo del producto'
        if float_compare(qty, qty_reg, precision_rounding=redondeo) >= 0:
            # sale todo lo registrado: se lleva el saldo exacto (sin centavos sueltos)
            resto = qty - qty_reg
            costo = -monto_reg
            if float_is_zero(resto, precision_rounding=redondeo):
                return moneda.round(costo), 'costo de compra'
            return (moneda.round(costo + resto * producto.standard_price),
                    'costo de compra (%s) y costo del producto (%s)' % (qty_reg, resto))
        return moneda.round(-monto_reg / qty_reg * qty), 'costo de compra'

    def _ferba_costo_vals(self, almacen, monto, qty, base):
        self.ensure_one()
        cuenta = almacen.ferba_cuenta_analitica_id
        producto = self.product_id
        gasto = producto.with_company(self.company_id)._get_product_accounts().get('expense')
        return {
            'name': '%s - %s' % (self.reference or self.picking_id.name or 'Movimiento', producto.display_name),
            'date': fields.Date.context_today(self, self.date),
            cuenta.plan_id._column_name(): cuenta.id,
            'amount': monto,
            'unit_amount': qty,
            'product_id': producto.id,
            'product_uom_id': producto.uom_id.id,
            'company_id': self.company_id.id,
            'general_account_id': gasto.id if gasto else False,
            'ref': base,
            'category': 'other',
            'ferba_stock_move_id': self.id,
            'ferba_almacen_id': almacen.id,
        }


class StockPicking(models.Model):
    _inherit = 'stock.picking'

    def _ferba_costo_nota(self, filas):
        """Deja en el traslado qué costo movió y entre qué centros de costo."""
        self.ensure_one()
        moneda = self.company_id.currency_id
        titulos = {'recepcion': 'Costo registrado al recibir',
                   'devolucion': 'Costo retirado por devolución',
                   'traslado': 'Costo trasladado'}
        renglones = Markup()
        total = 0.0
        for move, caso, wh_o, wh_d, costo, qty, base in filas:
            total += costo
            c_o = wh_o.ferba_cuenta_analitica_id.display_name if wh_o else ''
            c_d = wh_d.ferba_cuenta_analitica_id.display_name if wh_d else ''
            if caso == 'recepcion':
                ruta = 'entra a %s' % c_d
            elif caso == 'devolucion':
                ruta = 'sale de %s' % c_o
            else:
                ruta = ' → '.join(x for x in (c_o and 'sale de %s' % c_o, c_d and 'entra a %s' % c_d) if x)
            renglones += Markup('<li>%s × %s: <b>%s</b> (%s; %s)</li>') % (
                qty, move.product_id.display_name, '%s %s' % (moneda.symbol, '{:,.2f}'.format(costo)),
                ruta, base)
        titulo = titulos[filas[0][1]]
        self.message_post(body=Markup('<p>%s: <b>%s %s</b></p><ul>%s</ul>') % (
            titulo, moneda.symbol, '{:,.2f}'.format(total), renglones))
