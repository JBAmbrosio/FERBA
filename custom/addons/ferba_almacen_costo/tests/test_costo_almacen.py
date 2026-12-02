from odoo import Command, fields
from odoo.tests import TransactionCase, tagged


@tagged('post_install', '-at_install', 'ferba_almacen_costo')
class TestCostoAlmacen(TransactionCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        env = cls.env
        cls.company = env.company
        plan = env['account.analytic.plan'].create({'name': 'Proyectos prueba'})
        cls.col = plan._column_name()
        Cuenta = env['account.analytic.account']
        cls.c_pruebas = Cuenta.create({'name': 'P-001 Pruebas', 'plan_id': plan.id})
        cls.c_proy = Cuenta.create({'name': 'P2026-999 Proyecto', 'plan_id': plan.id})
        Wh = env['stock.warehouse']
        cls.wh_pruebas = Wh.create({
            'name': 'Pruebas', 'code': 'PRUEB',
            'ferba_cuenta_analitica_id': cls.c_pruebas.id, 'ferba_costo_al_recibir': True})
        cls.wh_proy = Wh.create({
            'name': 'P2026-999', 'code': 'P999', 'ferba_cuenta_analitica_id': cls.c_proy.id})
        cls.wh_sin = Wh.create({'name': 'Sin centro', 'code': 'SINC'})
        cls.prod = env['product.product'].create({
            'name': 'Sensor de prueba', 'is_storable': True, 'standard_price': 100.0})
        cls.prov = env['res.partner'].create({'name': 'Proveedor de prueba'})

    # ---------------------------------------------------------------- ayudas
    def _lineas(self, cuenta, prod=None):
        return self.env['account.analytic.line'].search(
            [(self.col, '=', cuenta.id), ('product_id', '=', (prod or self.prod).id)])

    def _saldo(self, cuenta, prod=None):
        lineas = self._lineas(cuenta, prod)
        return round(sum(lineas.mapped('amount')), 2), round(sum(lineas.mapped('unit_amount')), 2)

    def _compra(self, wh, qty, precio, prod=None, moneda=None, analitica=None, recibir=None):
        prod = prod or self.prod
        linea = {'product_id': prod.id, 'product_qty': qty, 'price_unit': precio}
        if analitica:
            linea['analytic_distribution'] = analitica
        vals = {'partner_id': self.prov.id, 'picking_type_id': wh.in_type_id.id,
                'order_line': [Command.create(linea)]}
        if moneda:
            vals['currency_id'] = moneda.id
        po = self.env['purchase.order'].create(vals)
        po.button_confirm()
        pick = po.picking_ids
        for m in pick.move_ids:
            m.quantity = recibir if recibir is not None else qty
            m.picked = True
        pick.with_context(skip_backorder=True, picking_ids_not_to_backorder=[]).button_validate()
        return po, pick

    def _traslado(self, wh_o, wh_d, qty, prod=None):
        prod = prod or self.prod
        pick = self.env['stock.picking'].create({
            'picking_type_id': wh_o.int_type_id.id,
            'location_id': wh_o.lot_stock_id.id,
            'location_dest_id': wh_d.lot_stock_id.id,
            'move_ids': [Command.create({
                'product_id': prod.id, 'product_uom_qty': qty,
                'product_uom': prod.uom_id.id,
                'location_id': wh_o.lot_stock_id.id,
                'location_dest_id': wh_d.lot_stock_id.id})],
        })
        pick.action_confirm()
        for m in pick.move_ids:
            m.quantity = qty
            m.picked = True
        pick.button_validate()
        self.assertEqual(pick.state, 'done')
        return pick

    # ---------------------------------------------------------------- pruebas
    def test_01_recepcion_al_precio_de_compra(self):
        po, pick = self._compra(self.wh_pruebas, 10, 80.0)
        self.assertEqual(pick.state, 'done')
        self.assertEqual(self._saldo(self.c_pruebas), (-800.0, 10.0))
        linea = self._lineas(self.c_pruebas)
        self.assertEqual(linea.ferba_stock_move_id, pick.move_ids)
        self.assertEqual(linea.ferba_almacen_id, self.wh_pruebas)
        self.assertIn(po.name, linea.ref)
        self.assertTrue(any('Costo registrado al recibir' in (m.body or '') for m in pick.message_ids))

    def test_02_traslado_mueve_el_costo_de_compra(self):
        self._compra(self.wh_pruebas, 10, 80.0)
        pick = self._traslado(self.wh_pruebas, self.wh_proy, 4)
        self.assertEqual(self._saldo(self.c_pruebas), (-480.0, 6.0))
        self.assertEqual(self._saldo(self.c_proy), (-320.0, 4.0))
        self.assertEqual(len(pick.move_ids.ferba_costo_line_ids), 2)
        self.assertTrue(any('Costo trasladado' in (m.body or '') for m in pick.message_ids))
        # el resto: el centro de costo de Pruebas queda en cero exacto
        self._traslado(self.wh_pruebas, self.wh_proy, 6)
        self.assertEqual(self._saldo(self.c_pruebas), (0.0, 0.0))
        self.assertEqual(self._saldo(self.c_proy), (-800.0, 10.0))

    def test_03_promedio_de_dos_compras_y_centavos(self):
        self._compra(self.wh_pruebas, 3, 10.0)
        self._compra(self.wh_pruebas, 4, 17.33)     # 30 + 69.32 = 99.32 entre 7
        self._traslado(self.wh_pruebas, self.wh_proy, 2)
        self.assertEqual(self._saldo(self.c_proy), (-28.38, 2.0))
        self._traslado(self.wh_pruebas, self.wh_proy, 5)
        self.assertEqual(self._saldo(self.c_pruebas), (0.0, 0.0))
        self.assertEqual(self._saldo(self.c_proy), (-99.32, 7.0))

    def test_04_regreso_del_proyecto_a_pruebas(self):
        self._compra(self.wh_pruebas, 10, 80.0)
        self._traslado(self.wh_pruebas, self.wh_proy, 4)
        self._traslado(self.wh_proy, self.wh_pruebas, 1)
        self.assertEqual(self._saldo(self.c_proy), (-240.0, 3.0))
        self.assertEqual(self._saldo(self.c_pruebas), (-560.0, 7.0))

    def test_05_origen_sin_centro_usa_costo_del_producto(self):
        self.env['stock.quant']._update_available_quantity(self.prod, self.wh_sin.lot_stock_id, 5)
        pick = self._traslado(self.wh_sin, self.wh_proy, 2)
        self.assertEqual(self._saldo(self.c_proy), (-200.0, 2.0))
        self.assertEqual(len(pick.move_ids.ferba_costo_line_ids), 1)

    def test_06_destino_sin_centro_solo_saca(self):
        self._compra(self.wh_pruebas, 10, 80.0)
        self._traslado(self.wh_pruebas, self.wh_sin, 5)
        self.assertEqual(self._saldo(self.c_pruebas), (-400.0, 5.0))

    def test_07_existencia_anterior_mezcla_costos(self):
        # 2 piezas ya estaban en Pruebas antes del modulo (sin historia) + 2 compradas a 80
        self.env['stock.quant']._update_available_quantity(self.prod, self.wh_pruebas.lot_stock_id, 2)
        self._compra(self.wh_pruebas, 2, 80.0)
        self._traslado(self.wh_pruebas, self.wh_proy, 4)     # 160 de compra + 2 x 100
        self.assertEqual(self._saldo(self.c_proy), (-360.0, 4.0))

    def test_08_renglon_con_analitica_no_se_duplica(self):
        self._compra(self.wh_pruebas, 10, 80.0, analitica={str(self.c_proy.id): 100})
        self.assertFalse(self._lineas(self.c_pruebas))
        self.assertFalse(self.env['account.analytic.line'].search(
            [('ferba_almacen_id', '=', self.wh_pruebas.id)]))

    def test_09_almacen_sin_marca_no_registra_recepcion(self):
        self._compra(self.wh_proy, 10, 80.0)
        self.assertFalse(self._lineas(self.c_proy))

    def test_10_recepcion_parcial(self):
        po, pick = self._compra(self.wh_pruebas, 10, 80.0, recibir=6)
        self.assertEqual(self._saldo(self.c_pruebas), (-480.0, 6.0))

    def test_11_compra_en_dolares(self):
        usd = self.env.ref('base.USD')
        mxn = self.env.ref('base.MXN')
        otra = usd if self.company.currency_id != usd else mxn
        otra.active = True
        self.env['res.currency.rate'].create({
            'name': fields.Date.today(), 'currency_id': otra.id,
            'company_id': self.company.id, 'rate': 0.05})     # 1 otra = 20 de la empresa
        self._compra(self.wh_pruebas, 2, 10.0, moneda=otra)
        self.assertEqual(self._saldo(self.c_pruebas), (-400.0, 2.0))

    def test_12_movimiento_dentro_del_almacen_no_registra(self):
        self._compra(self.wh_pruebas, 10, 80.0)
        sub = self.env['stock.location'].create({
            'name': 'Anaquel', 'usage': 'internal', 'location_id': self.wh_pruebas.lot_stock_id.id})
        antes = len(self._lineas(self.c_pruebas))
        move = self.env['stock.move'].create({
            'product_id': self.prod.id, 'product_uom_qty': 3, 'product_uom': self.prod.uom_id.id,
            'location_id': self.wh_pruebas.lot_stock_id.id, 'location_dest_id': sub.id})
        move._action_confirm()
        move.quantity = 3
        move.picked = True
        move._action_done()
        self.assertEqual(move.state, 'done')
        self.assertEqual(len(self._lineas(self.c_pruebas)), antes)

    def test_13_no_duplica_si_se_vuelve_a_llamar(self):
        self._compra(self.wh_pruebas, 10, 80.0)
        pick = self._traslado(self.wh_pruebas, self.wh_proy, 4)
        pick.move_ids._ferba_costo_registrar()
        self.assertEqual(len(pick.move_ids.ferba_costo_line_ids), 2)
        self.assertEqual(self._saldo(self.c_proy), (-320.0, 4.0))

    def test_14_devolucion_al_proveedor(self):
        self._compra(self.wh_pruebas, 10, 80.0)
        prov_loc = self.env.ref('stock.stock_location_suppliers')
        move = self.env['stock.move'].create({
            'product_id': self.prod.id, 'product_uom_qty': 3, 'product_uom': self.prod.uom_id.id,
            'location_id': self.wh_pruebas.lot_stock_id.id, 'location_dest_id': prov_loc.id})
        move._action_confirm()
        move.quantity = 3
        move.picked = True
        move._action_done()
        self.assertEqual(self._saldo(self.c_pruebas), (-560.0, 7.0))

    def test_15_entrega_a_cliente_sigue_igual(self):
        self._compra(self.wh_pruebas, 10, 80.0)
        cli = self.env.ref('stock.stock_location_customers')
        move = self.env['stock.move'].create({
            'product_id': self.prod.id, 'product_uom_qty': 1, 'product_uom': self.prod.uom_id.id,
            'location_id': self.wh_pruebas.lot_stock_id.id, 'location_dest_id': cli.id})
        move._action_confirm()
        move.quantity = 1
        move.picked = True
        move._action_done()
        self.assertEqual(move.state, 'done')
        self.assertFalse(move.ferba_costo_line_ids)
        self.assertEqual(self._saldo(self.c_pruebas), (-800.0, 10.0))
