# -*- coding: utf-8 -*-
"""Material por proyecto (FERBA).

AbstractModel sin tablas: el front OWL lo llama por RPC. Lee y escribe en los
modelos de Studio (x_rfq, x_solicitudes, x_requisiciones) sin heredarlos, y en
el inventario nativo. Un proyecto es una cuenta analítica; sus máquinas
(subpartidas) son los componentes de la orden de fabricación del proyecto.
"""

import logging
import math
from collections import OrderedDict, defaultdict

from odoo import api, fields, models
from odoo.exceptions import AccessError, UserError

from .necesidad import MEDIDAS

_logger = logging.getLogger(__name__)

RFQ = 'x_rfq'
RFQ_LINE = 'x_rfq_line_f0aac'
SOL = 'x_solicitudes'
SOL_LINE = 'x_solicitudes_line_8cdc9'
SOL_CONS = 'x_solicitudes_consolidadas_line'
REQ = 'x_requisiciones'

F_RFQ_ESTADO = 'x_studio_selection_field_sO1tV'      # 0 requisición · 1 enviada · 2 consolidada
F_RFQ_PROD = 'x_studio_many2one_field_BBoFT'
F_SOL_PROD = 'x_studio_many2one_field_Hc2Sw'
F_REQ_SOL = 'x_studio_many2one_field_R5ZUP'
F_PO_REQ = 'x_studio_many2one_field_6NXEy'

NEC = 'ferba.material.necesidad'
ENVIO = 'ferba.material.envio'
DIAS_FECHA_RARA = 30

ESTADO_RFQ = {'0': 'Sin enviar', '1': 'Enviada', '2': 'Consolidada'}
# Necesidades que almacén ya no ve en la mesa de surtido de este módulo.
FUERA_DE_MESA = ('borrador', 'en_almacen', 'en_compras', 'cancelada')
ESTADO_SOL = {'0': 'En almacén', '2': 'Consolidada', '1': 'Enviada a compras'}
ESTADO_PO = {'draft': 'Cotización', 'sent': 'Cotización', 'to approve': 'Por aprobar',
             'purchase': 'Comprada', 'done': 'Comprada', 'cancel': 'Cancelada'}


class MaterialProyecto(models.AbstractModel):
    _name = 'ferba.material.proyecto'
    _description = 'Material por proyecto (datos y acciones)'

    # ------------------------------------------------------------------ util
    @api.model
    def _check(self):
        if not self.env.user._is_internal():
            raise AccessError("No tienes acceso a Material por proyecto.")
        if RFQ not in self.env or SOL not in self.env:
            raise UserError("Esta base no tiene los modelos de requisiciones y solicitudes.")

    @api.model
    def _es_almacen(self):
        u = self.env.user
        return u.has_group('ferba_requisiciones.group_material_almacen') or u.has_group('base.group_system')

    @api.model
    def _check_almacen(self):
        self._check()
        if not self._es_almacen():
            raise AccessError("Esto solo lo hace almacén. Si te toca hacerlo, pide que te agreguen "
                              "al grupo «Material por proyecto: almacén».")

    @api.model
    def _partida(self, n):
        """Nombre de la partida de una necesidad: máquina, refacción o el pedido/proyecto completo."""
        return (n.subpartida_id.product_id.name or n.venta_linea_id.product_id.name
                or ('Pedido completo' if n.venta_id else 'Proyecto completo'))

    @api.model
    def _prod(self, p):
        return {'id': p.id, 'nombre': p.name or '', 'clave': p.default_code or '',
                'categoria': p.categ_id.name or '', 'unidad': p.uom_id.name or '',
                'largo': p.ferba_pieza_largo or 0, 'largo_unidad': p.ferba_pieza_unidad or 'm',
                'multiplo': p.ferba_multiplo_compra or 0}

    @api.model
    def _redondea(self, p, falta):
        """Faltante -> lo que se compra: pieza completa (o el múltiplo del producto).

        Las solicitudes de Studio guardan enteros, así que el resultado es entero.
        """
        if falta <= 1e-9:
            return 0.0
        m = p.ferba_multiplo_compra if p.ferba_multiplo_compra > 0 else 1.0
        total = math.ceil(falta / m - 1e-9) * m
        return float(math.ceil(total - 1e-9))

    @api.model
    def _medida_txt(self, n):
        return ('%s %s' % (self._num(n.medida), n.medida_unidad)) if n.medida and n.medida_unidad else ''

    @api.model
    def _accion_enviar(self):
        """La acción del botón «Enviar» de la requisición (Studio): crea la solicitud para almacén."""
        A = self.env['ir.actions.server'].sudo()
        acc = A.search([('model_id.model', '=', RFQ), ('name', '=', 'action_rfq')], limit=1)
        if not acc:
            acc = A.search([('model_id.model', '=', RFQ), ('state', '=', 'code'),
                            ('code', 'ilike', "env['x_solicitudes'].create")], limit=1)
        return acc

    @api.model
    def _enviar_a_almacen(self, rfq):
        """Hace exactamente lo que el botón «Enviar» de la requisición: la solicitud aparece en
        SOLICITUDES para almacén. Si algo falla se lanza error y no queda nada a medias."""
        acc = self._accion_enviar()
        if not acc:
            raise UserError("No encontré la acción «Enviar RFQ» de las requisiciones. No se envió nada.")
        acc.with_context(active_model=RFQ, active_id=rfq.id, active_ids=[rfq.id]).run()
        rfq.invalidate_recordset()
        Sol = self.env[SOL].sudo()
        sol = Sol.search([('x_studio_requisicin', '=', rfq.id)], order='id desc', limit=1) \
            if 'x_studio_requisicin' in Sol._fields else Sol.browse()
        if rfq[F_RFQ_ESTADO] != '1' or not sol:
            raise UserError("La requisición no se pudo enviar a almacén. Revisa que todas las piezas "
                            "tengan cantidad. No se guardó nada.")
        self.env[NEC].sudo().search([('rfq_ref', '=', rfq.id), ('estado', 'in', ('borrador', 'pendiente'))]) \
            .write({'estado': 'en_almacen'})
        return sol

    @api.model
    def _reconciliar_enviadas(self, necs=None):
        """La mesa de surtido sigue a la requisición:
        - enviada con su «Enviar» (Studio) → sale de la mesa: almacén ya la tiene en SOLICITUDES
          y verla en los dos lados lleva a pedirla doble;
        - archivada o borrada → sale de la mesa (cancelada);
        - desarchivada → regresa: sin enviar queda guardada, enviada queda en Solicitudes."""
        Nec = self.env[NEC].sudo()
        abiertas = ('borrador', 'pendiente', 'cancelada')
        cand = (necs if necs is not None else Nec.search([('estado', 'in', abiertas)])) \
            .filtered(lambda n: n.estado in abiertas and n.rfq_ref)
        if not cand:
            return
        Rfq = self.env[RFQ].sudo()
        con_activo = 'x_active' in Rfq._fields
        estado_de = {r.id: r[F_RFQ_ESTADO] for r in Rfq.browse(list(set(cand.mapped('rfq_ref')))).exists()
                     if not con_activo or r.x_active}
        cambios = {}
        for n in cand:
            st = estado_de.get(n.rfq_ref)
            if st is None:
                nuevo = 'cancelada'
            elif st == '1':
                nuevo = 'en_almacen'
            elif n.estado == 'cancelada':
                nuevo = 'borrador' if st == '0' else n.estado
            else:
                nuevo = n.estado
            if nuevo != n.estado:
                cambios.setdefault(nuevo, Nec.browse())
                cambios[nuevo] |= n
        for nuevo, grupo in cambios.items():
            grupo.write({'estado': nuevo})

    @api.model
    def _sincronizar(self, proyecto):
        """Las requisiciones por máquina hechas fuera de esta pantalla se registran como guardadas
        (sin enviar); al enviarse con su botón «Enviar» pasan a almacén por SOLICITUDES."""
        Nec = self.env[NEC].sudo()
        lineas = self.env[RFQ_LINE].sudo().search([
            ('x_rfq_id.x_studio_proyecto', '=', proyecto.id), ('x_rfq_id.' + F_RFQ_ESTADO, '=', '0')])
        if not lineas:
            return
        ya = set(Nec.search([('rfq_line_ref', 'in', lineas.ids)]).mapped('rfq_line_ref'))
        vals = []
        for l in lineas:
            p = l[F_RFQ_PROD]
            cant = l.x_studio_cantidad or 0
            sub = l.x_componente or l.x_rfq_id.x_componentes
            if l.id in ya or not p or cant <= 0 or not sub:
                continue
            vals.append({
                'proyecto_id': proyecto.id, 'subpartida_id': sub.id, 'product_id': p.id,
                'cantidad': cant, 'nota': '' if (l.x_name or '') == 'nota' else (l.x_name or ''),
                'fecha_limite': l.x_fecha_limite or l.x_rfq_id.x_studio_fecha_limite,
                'rfq_ref': l.x_rfq_id.id, 'rfq_line_ref': l.id, 'estado': 'borrador',
            })
        if vals:
            Nec.create(vals)

    @api.model
    def _mo_de(self, proyecto):
        """Orden de fabricación que representa al proyecto (la que trae las máquinas)."""
        MO = self.env['mrp.production'].sudo()
        dom_ok = [('state', '!=', 'cancel')]
        mos = MO.browse()
        if 'x_centro_de_costo' in MO._fields:
            mos = MO.search(dom_ok + [('x_centro_de_costo', '=', proyecto.id)], order='id')
        if not mos:
            mos = MO.search(dom_ok + [('warehouse_id.name', '=', proyecto.name)], order='id')
        for mo in mos:
            if mo.move_raw_ids:
                return mo
        return mos[:1]

    @api.model
    def _venta_de(self, proyecto, mo):
        SO = self.env['sale.order'].sudo()
        if mo and mo.origin:
            so = SO.search([('name', '=', mo.origin)], limit=1)
            if so:
                return so
        if 'x_studio_n_proyecto' in SO._fields:
            return SO.search([('x_studio_n_proyecto', '=', proyecto.name),
                              ('state', '=', 'sale')], limit=1)
        return SO.browse()

    @api.model
    def _almacen_de(self, proyecto, mo, venta):
        if mo and mo.warehouse_id:
            return mo.warehouse_id
        WH = self.env['stock.warehouse'].sudo()
        wh = WH.search([('name', '=', proyecto.name)], limit=1)
        return wh or (venta.warehouse_id if venta else WH.browse())

    @api.model
    def _presupuesto_de(self, proyecto, venta):
        ult = self.env[RFQ].sudo().search(
            [('x_studio_proyecto', '=', proyecto.id), ('x_studio_proyectos', '!=', False)],
            order='id desc', limit=1)
        if ult:
            return ult.x_studio_proyectos
        if venta and 'x_presupuesto' in venta._fields:
            return venta.x_presupuesto
        return False

    # ------------------------------------------------------------- contexto
    @api.model
    def resolver(self, modelo=None, res_id=None):
        """Desde dónde se abrió la pantalla -> proyecto y/o pedido."""
        self._check()
        if not modelo or not res_id:
            return {}
        res_id = int(res_id)
        if modelo == 'account.analytic.account':
            return {'proyecto_id': res_id}
        if modelo == RFQ:
            r = self.env[RFQ].sudo().browse(res_id)
            return {'proyecto_id': r.x_studio_proyecto.id} if r.exists() else {}
        if modelo == 'sale.order':
            so = self.env['sale.order'].sudo().browse(res_id)
            if not so.exists():
                return {}
            MO = self.env['mrp.production'].sudo()
            mo = MO.search([('origin', '=', so.name), ('state', '!=', 'cancel')], order='id', limit=1)
            proy = False
            if mo and 'x_centro_de_costo' in mo._fields and mo.x_centro_de_costo:
                proy = mo.x_centro_de_costo
            if not proy and 'x_studio_n_proyecto' in so._fields and so.x_studio_n_proyecto:
                proy = self.env['account.analytic.account'].sudo().search(
                    [('name', '=', so.x_studio_n_proyecto)], limit=1)
            if proy:
                return {'proyecto_id': proy.id}
            return {'venta_id': so.id}
        return {}

    @api.model
    def _proyecto_de_venta(self, so):
        """Proyecto (cuenta analítica) de un pedido de venta, o vacío."""
        AA = self.env['account.analytic.account'].sudo()
        MO = self.env['mrp.production'].sudo()
        mo = MO.search([('origin', '=', so.name), ('state', '!=', 'cancel')], order='id', limit=1)
        if mo and 'x_centro_de_costo' in mo._fields and mo.x_centro_de_costo:
            return mo.x_centro_de_costo
        if 'x_studio_n_proyecto' in so._fields and so.x_studio_n_proyecto:
            return AA.search([('name', '=', so.x_studio_n_proyecto)], limit=1)
        return AA.browse()

    @api.model
    def borrador_de_venta(self, venta_id):
        """Para «Pedir material» desde un pedido de venta: sus productos como borrador.

        No crea nada. Devuelve los renglones del pedido (sin servicios ni secciones) para
        que quien pide los revise, y el último proyecto usado en requisiciones de ese pedido.
        """
        self._check()
        so = self.env['sale.order'].sudo().browse(int(venta_id))
        if not so.exists():
            return {}
        lineas, refacciones = OrderedDict(), []
        for l in so.order_line:
            p = l.product_id
            if not p or l.display_type or p.type == 'service' or l.product_uom_qty <= 0:
                continue
            refacciones.append(dict(self._prod(p), linea_id=l.id, cantidad=l.product_uom_qty))
            if p.id in lineas:
                lineas[p.id]['cantidad'] += l.product_uom_qty
            else:
                lineas[p.id] = dict(self._prod(p), cantidad=l.product_uom_qty)
        proy = self._proyecto_de_venta(so)
        Rfq = self.env[RFQ].sudo()
        sugerido = False
        if not proy and 'x_cotizacin' in Rfq._fields:
            proy = Rfq.search(
                [('x_cotizacin', '=', so.id), ('x_studio_proyecto', '!=', False)],
                order='id desc', limit=1).x_studio_proyecto
            tipo = 'x_studio_tipo_de_orden' in so._fields and so.x_studio_tipo_de_orden
            if not proy and tipo and tipo != 'Proyecto':
                # Refacciones y servicios no tienen proyecto propio: se cargan al proyecto que
                # ya usan las requisiciones de pedidos de ese mismo tipo (hoy, VENTAS REFACCIONES).
                cuenta = defaultdict(int)
                for r in Rfq.search([('x_cotizacin.x_studio_tipo_de_orden', '=', tipo),
                                     ('x_studio_proyecto', '!=', False)], order='id desc', limit=200):
                    cuenta[r.x_studio_proyecto] += 1
                if cuenta:
                    proy = max(cuenta, key=cuenta.get)
                    sugerido = True
        return {
            'venta': {'id': so.id, 'folio': so.name, 'cliente': so.partner_id.name or ''},
            'proyecto': {'id': proy.id, 'nombre': proy.name or ''} if proy else False,
            'sugerido': sugerido,
            'lineas': list(lineas.values()),
            'refacciones': refacciones,
        }

    # ------------------------------------------------------------ proyectos
    @api.model
    def proyectos(self, busqueda=''):
        """Proyectos con movimiento reciente, primero los que ya tienen máquinas."""
        self._check()
        Rfq = self.env[RFQ].sudo()
        AA = self.env['account.analytic.account'].sudo()
        MO = self.env['mrp.production'].sudo()
        cuenta, ultimo, por_enviar = defaultdict(int), {}, defaultdict(int)
        dom = [('x_studio_proyecto', '!=', False)]
        if busqueda:
            proys = AA.search(['|', ('name', 'ilike', busqueda),
                               ('partner_id.name', 'ilike', busqueda)], limit=60)
            dom.append(('x_studio_proyecto', 'in', proys.ids))
        for r in Rfq.search(dom, order='id desc', limit=1500):
            pid = r.x_studio_proyecto.id
            cuenta[pid] += 1
            ultimo.setdefault(pid, r.create_date)
            if r[F_RFQ_ESTADO] == '0' and r.x_componentes:
                por_enviar[pid] += 1
        ids = list(cuenta.keys())
        if busqueda:
            ids = list(dict.fromkeys(ids + proys.ids))
        con_mo = {}
        if 'x_centro_de_costo' in MO._fields and ids:
            for mo in MO.search([('x_centro_de_costo', 'in', ids), ('state', '!=', 'cancel')]):
                if mo.move_raw_ids:
                    con_mo.setdefault(mo.x_centro_de_costo.id, len(mo.move_raw_ids))
        out = []
        for p in AA.browse(ids):
            out.append({
                'id': p.id, 'nombre': p.name or '', 'cliente': p.partner_id.name or '',
                'requisiciones': cuenta.get(p.id, 0), 'por_enviar': por_enviar.get(p.id, 0),
                'maquinas': con_mo.get(p.id, 0),
                'ultimo': fields.Datetime.to_string(ultimo[p.id]) if ultimo.get(p.id) else '',
            })
        out.sort(key=lambda x: x['ultimo'], reverse=True)
        out.sort(key=lambda x: 0 if x['maquinas'] else 1)
        return out[:60]

    # ---------------------------------------------------------------- datos
    @api.model
    def datos(self, proyecto_id=None, venta_id=None):
        self._check()
        env = self.env
        AA = env['account.analytic.account'].sudo()
        SO = env['sale.order'].sudo()
        proyecto = AA.browse(int(proyecto_id)) if proyecto_id else AA.browse()
        venta = SO.browse(int(venta_id)).exists() if venta_id else SO.browse()
        por_pedido = bool(venta and not proyecto)      # se abrió un pedido sin proyecto (refacciones)
        if proyecto_id and not proyecto.exists():
            raise UserError("El proyecto ya no existe.")
        mo = self._mo_de(proyecto) if proyecto else env['mrp.production'].browse()
        if proyecto and not venta:
            venta = self._venta_de(proyecto, mo)
        wh = self._almacen_de(proyecto, mo, venta) if proyecto else env['stock.warehouse'].browse()

        # --- máquinas (subpartidas)
        subs = OrderedDict()
        for mv in (mo.move_raw_ids if mo else []):
            subs[mv.id] = {
                'id': mv.id, 'tipo': 'maquina', 'nombre': mv.product_id.name or '', 'clave': mv.product_id.default_code or '',
                'cantidad': mv.product_uom_qty, 'pedido': 0, 'entregado': 0,
                'requisiciones': 0, 'por_enviar': 0, 'mat': OrderedDict(),
            }
        sin = {'id': 0, 'tipo': 'sin', 'nombre': 'Pedido completo' if por_pedido else 'Sin máquina asignada',
               'clave': '', 'cantidad': 0, 'pedido': 0,
               'entregado': 0, 'requisiciones': 0, 'por_enviar': 0, 'mat': OrderedDict()}
        # --- refacciones del pedido: cada renglón vendido hace las veces de máquina
        refs = OrderedDict()
        if por_pedido:
            for l in venta.order_line:
                p = l.product_id
                if not p or l.display_type or p.type == 'service' or l.product_uom_qty <= 0:
                    continue
                refs[l.id] = {
                    'id': l.id, 'tipo': 'refaccion', 'nombre': p.name or '', 'clave': p.default_code or '',
                    'cantidad': l.product_uom_qty, 'entregado_cliente': l.qty_delivered,
                    'pedido': 0, 'entregado': 0, 'requisiciones': 0, 'por_enviar': 0, 'mat': OrderedDict(),
                }

        # --- necesidades (cantidad real por partida)
        Nec = env[NEC].sudo()
        necs = Nec.browse()
        if proyecto:
            self._sincronizar(proyecto)
            necs = Nec.search([('proyecto_id', '=', proyecto.id)])
        elif venta:
            necs = Nec.search([('venta_id', '=', venta.id)])
        self._reconciliar_enviadas(necs)
        real ={n.rfq_line_ref: n.cantidad for n in necs if n.rfq_line_ref}
        linea_de = {n.rfq_line_ref: n.venta_linea_id.id for n in necs if n.rfq_line_ref and n.venta_linea_id}

        # --- requisiciones
        Rfq = env[RFQ].sudo()
        if proyecto:
            rfqs = Rfq.search([('x_studio_proyecto', '=', proyecto.id)], order='id desc')
        elif venta:
            rfqs = Rfq.search([('x_cotizacin', '=', venta.id)], order='id desc')
        else:
            rfqs = Rfq.browse()
        material = OrderedDict()

        def mat(p):
            if p.id not in material:
                d = self._prod(p)
                d.update(pedido=0, comprado=0, recibido=0, en_almacen=0, entregado=0)
                material[p.id] = d
            return material[p.id]

        docs_rfq = []
        for r in rfqs:
            lineas = r.x_studio_rfq
            sub_cab = r.x_componentes.id if 'x_componentes' in r._fields else False
            vistas = {}
            for l in lineas:
                p = l[F_RFQ_PROD]
                if not p:
                    continue
                cant = real.get(l.id, l.x_studio_cantidad or 0)
                mat(p)['pedido'] += cant
                sid = (l.x_componente.id if l.x_componente else False) or sub_cab
                blo = subs.get(sid) or refs.get(linea_de.get(l.id)) or sin
                vistas[id(blo)] = blo
                blo['pedido'] += cant
                m = blo['mat'].setdefault(p.id, dict(self._prod(p), pedido=0, entregado=0, en_almacen=0))
                m['pedido'] += cant
            for blo in vistas.values():
                blo['requisiciones'] += 1
                if r[F_RFQ_ESTADO] == '0':
                    blo['por_enviar'] += 1
            if len(docs_rfq) < 80:
                docs_rfq.append({
                    'id': r.id, 'folio': r.x_name or '', 'detalle': r.x_cometarios or '',
                    'fecha': fields.Date.to_string(r.x_studio_fecha_limite) if r.x_studio_fecha_limite else '',
                    'estado': ESTADO_RFQ.get(r[F_RFQ_ESTADO], ''), 'clave': r[F_RFQ_ESTADO] or '',
                    'maquina': subs[sub_cab]['nombre'] if sub_cab in subs else '',
                    'renglones': len(lineas),
                })

        # --- compras
        PO = env['purchase.order'].sudo()
        pos = PO.browse()
        if proyecto and 'x_cuenta_analitica' in PO._fields:
            pos = PO.search([('x_cuenta_analitica', '=', proyecto.id), ('state', '!=', 'cancel')], order='id desc')
        elif venta and F_PO_REQ in PO._fields:
            sols = env[SOL].sudo().search([('x_cotizacion', '=', venta.id)])
            reqs = env[REQ].sudo().search([(F_REQ_SOL, 'in', sols.ids)])
            pos = PO.search([(F_PO_REQ, 'in', reqs.ids), ('state', '!=', 'cancel')], order='id desc')
        docs_po, cotizaciones = [], 0
        for po in pos:
            if po.state in ('purchase', 'done'):
                for l in po.order_line:
                    if not l.product_id or l.display_type:
                        continue
                    m = mat(l.product_id)
                    m['comprado'] += l.product_qty
                    m['recibido'] += l.qty_received
                docs_po.append({
                    'id': po.id, 'folio': po.name, 'detalle': po.partner_id.name or '',
                    'fecha': fields.Date.to_string(po.date_order) if po.date_order else '',
                    'estado': 'Recibida' if po.receipt_status == 'full' else (
                        'Recibida en parte' if po.receipt_status == 'partial' else 'Por recibir'),
                    'clave': po.receipt_status or 'pending', 'renglones': len(po.order_line),
                })
            else:
                cotizaciones += 1

        # --- almacén del proyecto
        entregas = []
        if wh and wh.lot_stock_id:
            stock_loc = wh.lot_stock_id
            for q in env['stock.quant'].sudo().search([('location_id', 'child_of', stock_loc.id)]):
                if q.quantity:
                    mat(q.product_id)['en_almacen'] += q.quantity
            salidas = env['stock.move'].sudo().search([
                ('state', '=', 'done'), ('location_id', 'child_of', stock_loc.id),
                '!', ('location_dest_id', 'child_of', stock_loc.id)])
            for mv in salidas:
                mat(mv.product_id)['entregado'] += mv.quantity
                blo = subs.get(mv.ferba_subpartida_id.id, sin)
                blo['entregado'] += mv.quantity
                m = blo['mat'].setdefault(mv.product_id.id, dict(self._prod(mv.product_id), pedido=0, entregado=0, en_almacen=0))
                m['entregado'] += mv.quantity
            for pk in salidas.picking_id.sorted('id', reverse=True)[:40]:
                entregas.append({
                    'id': pk.id, 'folio': pk.name, 'detalle': pk.ferba_recibe or '',
                    'fecha': fields.Date.to_string(pk.date_done) if pk.date_done else '',
                    'estado': 'Entregada', 'clave': 'full',
                    'maquina': pk.ferba_subpartida_id.product_id.name or '',
                    'renglones': len(pk.move_ids),
                })

        # --- solicitudes y requisiciones de compra
        docs_sol, docs_req = [], []
        Sol = env[SOL].sudo()
        if proyecto:
            sols = Sol.search([('x_studio_proyectos', '=', proyecto.id)], order='id desc', limit=60)
        elif venta:
            sols = Sol.search([('x_cotizacion', '=', venta.id)], order='id desc', limit=60)
        else:
            sols = Sol.browse()
        for s in sols:
            docs_sol.append({
                'id': s.id, 'folio': s.x_name or '', 'detalle': s.x_consolidation_reference or '',
                'fecha': fields.Date.to_string(s.x_studio_fecha) if s.x_studio_fecha else '',
                'estado': ESTADO_SOL.get(s.x_studio_estado_solicitudes, ''),
                'clave': s.x_studio_estado_solicitudes or '', 'renglones': len(s.x_studio_lineas),
            })
        if sols:
            for q in env[REQ].sudo().search([(F_REQ_SOL, 'in', sols.ids)], order='id desc', limit=60):
                docs_req.append({'id': q.id, 'folio': q.x_name or '', 'detalle': '',
                                 'fecha': fields.Date.to_string(q.x_studio_fecha) if q.x_studio_fecha else '',
                                 'estado': '', 'clave': '', 'renglones': len(q.x_studio_partidas)})

        # --- cierre de números
        for blo in list(subs.values()) + list(refs.values()) + [sin]:
            for pid, m in blo['mat'].items():
                m['en_almacen'] = material.get(pid, {}).get('en_almacen', 0)
                m['por_entregar'] = max(0, m['pedido'] - m['entregado'])
            blo['materiales'] = list(blo.pop('mat').values())
        tot = {'pedido': 0, 'comprado': 0, 'recibido': 0, 'en_almacen': 0, 'entregado': 0}
        prods = {'pedido': 0, 'comprado': 0, 'recibido': 0, 'entregado': 0}
        filas = []
        for m in material.values():
            m['por_comprar'] = max(0, m['pedido'] - m['comprado'])
            m['por_entregar'] = max(0, m['recibido'] - m['entregado'])
            for k in tot:
                tot[k] += m[k]
            for k in prods:
                prods[k] += 1 if m[k] > 0 else 0
            filas.append(m)
        filas.sort(key=lambda m: (m['categoria'], m['nombre']))

        maquinas = list(subs.values()) or list(refs.values())
        if sin['materiales']:
            maquinas.append(sin)
        return {
            'proyecto': {'id': proyecto.id, 'nombre': proyecto.name or '',
                         'cliente': proyecto.partner_id.name or ''} if proyecto else None,
            'venta': {'id': venta.id, 'folio': venta.name, 'cliente': venta.partner_id.name or ''} if venta else None,
            'mo': {'id': mo.id, 'folio': mo.name} if mo else None,
            'almacen': {'id': wh.id, 'nombre': wh.code or wh.name} if wh else None,
            'maquinas': maquinas,
            'hay_maquinas': bool(subs),
            'hay_refacciones': bool(refs),
            'es_almacen': self._es_almacen(),
            'salidas': self._salidas_cliente(venta) if por_pedido else [],
            'material': filas,
            'totales': tot,
            'productos': prods,
            'mesa': self._mesa(necs, subs, wh),
            'compras': self._compras(proyecto, necs, subs, material),
            'por_revisar': len(necs.filtered(lambda n: n.estado == 'pendiente')),
            'por_pasar': len(necs.filtered(lambda n: n.estado == 'por_comprar')),
            'cotizaciones': cotizaciones,
            'docs': {'requisiciones': docs_rfq, 'solicitudes': docs_sol, 'compras': docs_req,
                     'ordenes': docs_po, 'entregas': entregas},
        }

    # ------------------------------------------------------ mesa de surtido
    @api.model
    def _mesa(self, necs, subs, wh):
        """Almacén: cada producto con todas sus partidas juntas."""
        por = OrderedDict()
        for n in necs:
            if n.estado in FUERA_DE_MESA:
                continue
            por.setdefault(n.product_id.id, []).append(n)
        if not por:
            return []
        P = self.env['product.product'].sudo().with_company(self.env.company)
        existencia = {p.id: p.qty_available for p in P.browse(list(por.keys()))}
        en_proy = defaultdict(float)
        if wh and wh.lot_stock_id:
            for q in self.env['stock.quant'].sudo().search([
                    ('product_id', 'in', list(por.keys())), ('location_id', 'child_of', wh.lot_stock_id.id)]):
                en_proy[q.product_id.id] += q.quantity
        out = []
        for pid, lst in por.items():
            p = lst[0].product_id
            d = self._prod(p)
            d.update(existencia=existencia.get(pid, 0), en_proyecto=en_proy.get(pid, 0),
                     pedido=sum(n.cantidad for n in lst),
                     pendientes=len([n for n in lst if n.estado == 'pendiente']),
                     renglones=[{
                         'id': n.id, 'cantidad': n.cantidad, 'medida': self._medida_txt(n),
                         'maquina': subs[n.subpartida_id.id]['nombre'] if n.subpartida_id.id in subs
                                    else self._partida(n),
                         'venta': n.venta_id.name or '',
                         'nota': n.nota or '', 'pide': n.create_uid.name or '',
                         'fecha': fields.Date.to_string(n.fecha_limite) if n.fecha_limite else '',
                         'estado': n.estado, 'almacen': n.cantidad_almacen,
                     } for n in lst])
            out.append(d)
        out.sort(key=lambda d: (0 if d['pendientes'] else 1, d['categoria'], d['nombre']))
        return out

    @api.model
    def resumen(self):
        """Contadores de la pantalla de inicio."""
        self._check()
        Nec = self.env[NEC].sudo()
        self._reconciliar_enviadas()
        return {'por_revisar': Nec.search_count([('estado', '=', 'pendiente')]),
                'por_pasar': Nec.search_count([('estado', '=', 'por_comprar')]),
                'es_almacen': self._es_almacen()}

    @api.model
    def cola_almacen(self, proyecto_id=None):
        """Lo que almacén tiene por revisar, de todos los proyectos o de uno, de lo más urgente a lo menos."""
        self._check_almacen()
        Nec = self.env[NEC].sudo()
        self._reconciliar_enviadas()
        filtro = [('proyecto_id', '=', int(proyecto_id))] if proyecto_id else []
        necs = Nec.search(filtro + [('estado', '=', 'pendiente')], limit=300).sorted(
            lambda n: (n.fecha_limite or fields.Date.to_date('2999-12-31'), n.id))
        P = self.env['product.product'].sudo().with_company(self.env.company)
        existencia = {p.id: p.qty_available for p in P.browse(necs.mapped('product_id').ids)}
        renglones = [{
            'id': n.id, 'proyecto_id': n.proyecto_id.id, 'proyecto': n.proyecto_id.name or '',
            'maquina': self._partida(n),
            'venta': n.venta_id.name or '', 'cliente': n.venta_id.partner_id.name or '',
            'producto': self._prod(n.product_id), 'existencia': existencia.get(n.product_id.id, 0),
            'cantidad': n.cantidad, 'medida': self._medida_txt(n), 'nota': n.nota or '',
            'pide': n.create_uid.name or '',
            'fecha': fields.Date.to_string(n.fecha_limite) if n.fecha_limite else '',
        } for n in necs]
        por = OrderedDict()
        for n in Nec.search(filtro + [('estado', '=', 'por_comprar')]):
            d = por.setdefault(n.proyecto_id.id, {'proyecto_id': n.proyecto_id.id,
                                                  'proyecto': n.proyecto_id.name or '', 'renglones': 0})
            d['renglones'] += 1
        return {'renglones': renglones, 'por_pasar': list(por.values())}

    @api.model
    def decidir(self, proyecto_id, decisiones):
        """El almacenista dice, renglón por renglón, cuánto cubre con lo que tiene.

        almacen = None deshace la revisión; 0 = falta todo; la cantidad pedida = lo tengo.
        """
        self._check_almacen()
        Nec = self.env[NEC].sudo()
        hechas = 0
        for d in (decisiones or []):
            n = Nec.browse(int(d.get('id') or 0))
            if not n.exists() or (proyecto_id and n.proyecto_id.id != int(proyecto_id)):
                continue
            if n.estado == 'en_compras':
                raise UserError("%s ya se pasó a compras; ya no se puede cambiar aquí." % n.product_id.display_name)
            if n.estado in ('borrador', 'en_almacen', 'cancelada'):
                raise UserError("%s no está en la mesa de surtido: %s." % (
                    n.product_id.display_name,
                    {'borrador': 'se guardó sin enviar', 'en_almacen': 'almacén la atiende en Solicitudes',
                     'cancelada': 'su requisición se archivó o se borró'}[n.estado]))
            a = d.get('almacen')
            if a is None or a is False:
                n.write({'estado': 'pendiente', 'cantidad_almacen': 0, 'decidio_id': False, 'decidio_el': False})
            else:
                a = min(max(float(a), 0.0), n.cantidad)
                n.write({'estado': 'surtida' if a >= n.cantidad - 1e-6 else 'por_comprar',
                         'cantidad_almacen': a, 'decidio_id': self.env.user.id,
                         'decidio_el': fields.Datetime.now()})
            hechas += 1
        return {'ok': True, 'renglones': hechas}

    # ------------------------------------------------- requisición de compras
    @api.model
    def _enviado(self, proyecto):
        env_ = defaultdict(float)
        if proyecto:
            for e in self.env[ENVIO].sudo().search([('proyecto_id', '=', proyecto.id)]):
                env_[e.product_id.id] += e.cantidad
        return env_

    @api.model
    def _compras(self, proyecto, necs, subs, material):
        """Compras: un renglón vivo por producto, faltante sumado y en pieza completa."""
        por = OrderedDict()
        for n in necs:
            por.setdefault(n.product_id.id, []).append(n)
        enviado = self._enviado(proyecto)
        out = []
        for pid, lst in por.items():
            p = lst[0].product_id
            falta = sum(n.falta() for n in lst if n.estado in ('por_comprar', 'en_compras'))
            pend = len([n for n in lst if n.estado == 'pendiente'])
            if falta <= 1e-9 and not pend:
                continue        # almacén lo cubrió completo: compras no lo ve
            comprar = self._redondea(p, falta)
            ya = enviado.get(pid, 0)
            m = material.get(pid, {})
            comprado, recibido = m.get('comprado', 0), m.get('recibido', 0)
            if comprar <= 0:
                clave, estado = 'revision', 'En revisión de almacén'
            elif ya < comprar - 1e-6:
                clave, estado = 'por_pasar', 'Por pasar a compras'
            elif recibido >= comprar - 1e-6:
                clave, estado = 'completo', 'Recibido completo'
            elif recibido > 0:
                clave, estado = 'parcial', 'Recibido en parte'
            elif comprado >= comprar - 1e-6:
                clave, estado = 'comprado', 'Comprado, por llegar'
            else:
                clave, estado = 'pedido', 'Pedido a compras'
            d = self._prod(p)
            d['codigo'] = d.pop('clave')     # 'clave' es aquí el estado (color) del renglón
            d.update(falta=falta, comprar=comprar, sobrante=max(0.0, comprar - falta), enviado=ya,
                     comprado=comprado, recibido=recibido, pendientes=pend, clave=clave, estado=estado,
                     partidas=[{
                         'maquina': subs[n.subpartida_id.id]['nombre'] if n.subpartida_id.id in subs
                                    else self._partida(n),
                         'cantidad': n.falta(), 'medida': self._medida_txt(n),
                         'por_revisar': n.estado == 'pendiente', 'pedido': n.cantidad,
                     } for n in lst if n.estado == 'pendiente'
                         or (n.estado in ('por_comprar', 'en_compras') and n.falta() > 1e-9)])
            out.append(d)
        orden = {'por_pasar': 0, 'revision': 1, 'pedido': 2, 'comprado': 3, 'parcial': 4, 'completo': 5}
        out.sort(key=lambda d: (orden[d['clave']], d['categoria'], d['nombre']))
        return out

    @api.model
    def pasar_a_compras(self, proyecto_id):
        """Lo que almacén marcó como faltante llega a compras: sumado y en pieza completa."""
        self._check_almacen()
        env = self.env
        proyecto = env['account.analytic.account'].sudo().browse(int(proyecto_id))
        if not proyecto.exists():
            raise UserError("El proyecto ya no existe.")
        Nec = env[NEC].sudo()
        nuevas = Nec.search([('proyecto_id', '=', proyecto.id), ('estado', '=', 'por_comprar')])
        if not nuevas:
            raise UserError("No hay faltantes por pasar a compras. Primero almacén revisa lo pedido.")
        enviado = self._enviado(proyecto)
        suma, cubiertos = OrderedDict(), 0
        for p in nuevas.mapped('product_id'):
            todas = Nec.search([('proyecto_id', '=', proyecto.id), ('product_id', '=', p.id),
                                ('estado', 'in', ('por_comprar', 'en_compras'))])
            delta = self._redondea(p, sum(n.falta() for n in todas)) - enviado.get(p.id, 0)
            if delta <= 1e-6:
                cubiertos += 1      # el sobrante de la compra anterior alcanza
                continue
            d = {'p': p, 'total': delta, 'partes': OrderedDict(), 'fecha': False}
            for n in nuevas.filtered(lambda n: n.product_id == p):
                d['partes'][n.subpartida_id.id] = d['partes'].get(n.subpartida_id.id, 0) + n.falta()
                if n.fecha_limite and (not d['fecha'] or n.fecha_limite < d['fecha']):
                    d['fecha'] = n.fecha_limite
            suma[p.id] = d
        sol, folio = env[SOL].browse(), False
        if suma:
            sol, folio = self._crear_solicitud(
                proyecto, suma, 'Faltante revisado por almacén: %s productos, en pieza completa.' % len(suma))
            env[ENVIO].sudo().create([{
                'proyecto_id': proyecto.id, 'product_id': pid, 'cantidad': d['total'],
                'solicitud_ref': sol.id, 'folio': folio} for pid, d in suma.items()])
        nuevas.write({'estado': 'en_compras'})
        # La requisición de ingeniería se cierra cuando todos sus renglones ya tienen destino.
        rfq_ids = [r for r in set(Nec.search([('proyecto_id', '=', proyecto.id)]).mapped('rfq_ref')) if r]
        abiertas = set(Nec.search([('rfq_ref', 'in', rfq_ids), ('estado', 'in', ('pendiente', 'por_comprar'))]).mapped('rfq_ref'))
        rfqs = env[RFQ].sudo().browse([r for r in rfq_ids if r not in abiertas]).exists()
        self._cerrar_rfqs(rfqs.filtered(lambda r: r[F_RFQ_ESTADO] == '0'), sol, folio)
        return {'ok': True, 'solicitud_id': sol.id, 'folio': folio or '', 'productos': len(suma),
                'cubiertos': cubiertos, 'piezas': sum(d['total'] for d in suma.values())}

    # ------------------------------------------------------- pedir material
    @api.model
    def buscar_producto(self, texto):
        self._check()
        texto = (texto or '').strip()
        if len(texto) < 2:
            return []
        P = self.env['product.product'].sudo().with_company(self.env.company)
        dom = ['|', ('name', 'ilike', texto), ('default_code', 'ilike', texto),
               ('company_id', 'in', [False, self.env.company.id])]
        return [self._prod(p) for p in P.search(dom, limit=12)]

    @api.model
    def pedir_material(self, proyecto_id, subpartida_id, fecha_limite, comentario, lineas, confirmar_fecha=False,
                       venta_id=False, venta_linea_id=False, enviar=True):
        """Pide material para UNA máquina (o, en refacciones, para UNA refacción vendida), en cantidad real.

        Cada renglón queda como necesidad (cantidad real, puede ser fracción) y la
        requisición de Studio se crea como su espejo en piezas enteras.
        enviar=True: se envía a almacén igual que con el botón «Enviar» de la requisición
        (la solicitud aparece en SOLICITUDES). enviar=False: queda guardada, sin enviar.
        """
        self._check()
        env = self.env
        proyecto = env['account.analytic.account'].sudo().browse(int(proyecto_id))
        if not proyecto.exists():
            raise UserError("El proyecto ya no existe.")
        P = env['product.product'].sudo()
        limpias = []        # (producto, cantidad real, nota, medida, unidad de la medida)
        for l in (lineas or []):
            if not l.get('product_id'):
                continue
            p = P.browse(int(l['product_id']))
            medida, unidad = float(l.get('medida') or 0), l.get('medida_unidad') or ''
            if medida > 0 and unidad in MEDIDAS and p.ferba_pieza_largo > 0:
                cant = medida * MEDIDAS[unidad] / (p.ferba_pieza_largo * MEDIDAS[p.ferba_pieza_unidad or 'm'])
            else:
                cant, medida, unidad = float(l.get('cantidad') or 0), 0, False
            if cant > 0:
                limpias.append((p, round(cant, 4), (l.get('nota') or '').strip(), medida, unidad))
        if not limpias:
            raise UserError("Agrega al menos una pieza con cantidad.")
        if not fecha_limite:
            raise UserError("Indica para cuándo se necesita el material.")
        f, hoy = fields.Date.to_date(fecha_limite), fields.Date.context_today(self)
        if not confirmar_fecha and (f < hoy or (f - hoy).days > DIAS_FECHA_RARA):
            return {'ok': False, 'aviso_fecha': (
                "La fecha %s ya pasó." % f.strftime('%d/%m/%Y') if f < hoy else
                "La fecha %s queda a %s días de hoy." % (f.strftime('%d/%m/%Y'), (f - hoy).days))}
        mo = self._mo_de(proyecto)
        # Si se pidió desde un pedido de venta, la requisición queda ligada a ESE pedido.
        venta = env['sale.order'].sudo().browse(int(venta_id)).exists() if venta_id else env['sale.order'].browse()
        venta_dada = venta
        refaccion = env['sale.order.line'].sudo().browse(int(venta_linea_id)).exists() if venta_linea_id \
            else env['sale.order.line'].browse()
        if refaccion and refaccion.order_id != venta_dada:
            raise UserError("Esa refacción no pertenece a este pedido.")
        venta = venta or self._venta_de(proyecto, mo)
        presupuesto = self._presupuesto_de(proyecto, venta)
        sub = env['stock.move'].sudo().browse(int(subpartida_id)) if subpartida_id else env['stock.move'].browse()
        if sub and sub.raw_material_production_id != mo:
            raise UserError("Esa máquina no pertenece a este proyecto.")
        if mo and 'x_centro_de_costo' in mo._fields and not mo.x_centro_de_costo:
            mo.x_centro_de_costo = proyecto.id
        vals = {
            'x_cometarios': (comentario or '').strip() or (
                sub.product_id.name if sub else (
                    'Refacción: %s' % refaccion.product_id.name if refaccion else 'Material del proyecto')),
            'x_studio_proyecto': proyecto.id,
            'x_studio_proyectos': presupuesto.id if presupuesto else False,
            'x_studio_fecha_limite': fecha_limite,
            'x_orden_production': mo.id if (mo and sub) else False,
            'x_componentes': sub.id if sub else False,
            'x_studio_rfq': [(0, 0, {
                F_RFQ_PROD: p.id, 'x_studio_cantidad': int(math.ceil(cant - 1e-9)),
                'x_name': ' · '.join(t for t in (
                    ('%s %s' % (self._num(medida), unidad)) if medida else
                    ('' if float(cant).is_integer() else '%s %s' % (self._num(cant), p.uom_id.name)),
                    nota) if t) or 'nota',
                'x_componente': sub.id if sub else False, 'x_fecha_limite': fecha_limite,
            }) for p, cant, nota, medida, unidad in limpias],
        }
        if venta and 'x_cotizacin' in env[RFQ]._fields:
            vals['x_cotizacin'] = venta.id
            vals['x_cliente_1'] = venta.partner_id.id
        rfq = env[RFQ].sudo().create(vals)
        rfq.message_post(body="Requisición creada desde Material por proyecto por %s%s." % (
            env.user.name, '' if enviar else ' (guardada, sin enviar)'))
        env[NEC].sudo().create([{
            'proyecto_id': proyecto.id, 'subpartida_id': sub.id if sub else False, 'product_id': p.id,
            'cantidad': cant, 'medida': medida, 'medida_unidad': unidad or False, 'nota': nota,
            'fecha_limite': fecha_limite, 'rfq_ref': rfq.id, 'rfq_line_ref': linea.id,
            'venta_id': venta_dada.id or False, 'venta_linea_id': refaccion.id or False,
            'estado': 'pendiente' if enviar else 'borrador',
        } for linea, (p, cant, nota, medida, unidad) in zip(rfq.x_studio_rfq.sorted('id'), limpias)])
        sol = self._enviar_a_almacen(rfq) if enviar else env[SOL].browse()
        return {'ok': True, 'id': rfq.id, 'renglones': len(limpias), 'enviado': bool(enviar),
                'folio': rfq.x_name or '', 'solicitud': sol.x_name or ''}

    @api.model
    def enviar_requisicion(self, rfq_id):
        """Envía a almacén una requisición guardada (lo mismo que su botón «Enviar»)."""
        self._check()
        rfq = self.env[RFQ].sudo().browse(int(rfq_id)).exists()
        if not rfq:
            raise UserError("La requisición ya no existe.")
        if rfq[F_RFQ_ESTADO] != '0':
            raise UserError("La requisición %s ya se había enviado." % (rfq.x_name or ''))
        sol = self._enviar_a_almacen(rfq)
        return {'ok': True, 'folio': rfq.x_name or '', 'solicitud': sol.x_name or ''}

    # --------------------------------------------- consolidar (botón de Studio)

    @api.model
    def consolidar_registros(self, records):
        """Para el botón «Consolidar» de la lista de requisiciones."""
        self._check()
        res = self._consolidar(records.sudo())
        return {
            'type': 'ir.actions.act_window', 'res_model': SOL, 'res_id': res['solicitud_id'],
            'view_mode': 'form', 'target': 'current',
        }

    @api.model
    def _consolidar(self, rfqs):
        env = self.env
        rfqs = rfqs.filtered(lambda r: r[F_RFQ_ESTADO] == '0' and r.x_studio_rfq)
        if not rfqs:
            raise UserError("No hay requisiciones por enviar. Solo se consolidan las que están en estado Requisición.")
        proyectos = rfqs.mapped('x_studio_proyecto')
        if len(proyectos) != 1:
            raise UserError("Selecciona requisiciones de un solo proyecto.")
        proyecto = proyectos[0]
        mo = self._mo_de(proyecto)
        venta = self._venta_de(proyecto, mo)
        presupuesto = rfqs.mapped('x_studio_proyectos')[:1] or self._presupuesto_de(proyecto, venta)

        # suma por producto, guardando de qué máquina es cada parte
        suma = OrderedDict()
        for r in rfqs:
            for l in r.x_studio_rfq:
                p = l[F_RFQ_PROD]
                if not p:
                    continue
                sub = l.x_componente or r.x_componentes
                d = suma.setdefault(p.id, {'p': p, 'total': 0, 'partes': OrderedDict(), 'fecha': False})
                d['total'] += l.x_studio_cantidad or 0
                d['partes'][sub.id] = d['partes'].get(sub.id, 0) + (l.x_studio_cantidad or 0)
                f = l.x_fecha_limite or r.x_studio_fecha_limite
                if f and (not d['fecha'] or f < d['fecha']):
                    d['fecha'] = f
        if not suma:
            raise UserError("Las requisiciones seleccionadas no tienen piezas.")

        sol, folio = self._crear_solicitud(proyecto, suma, 'Consolidado de %s requisiciones: %s' % (
            len(rfqs), ', '.join(r.x_cometarios or r.x_name or '' for r in rfqs)[:400]), presupuesto)
        self._cerrar_rfqs(rfqs, sol, folio)
        # Lo consolidado por este botón ya no pasa por la mesa de surtido.
        necs = env[NEC].sudo().search([('rfq_ref', 'in', rfqs.ids), ('estado', '!=', 'en_compras')])
        if necs:
            necs.write({'estado': 'en_compras', 'cantidad_almacen': 0})
            env[ENVIO].sudo().create([{
                'proyecto_id': proyecto.id, 'product_id': pid, 'cantidad': d['total'],
                'solicitud_ref': sol.id, 'folio': folio}
                for pid, d in suma.items() if pid in necs.mapped('product_id').ids])
        sol.message_post(body="Consolidado %s: %s requisiciones, %s productos distintos." % (
            folio, len(rfqs), len(suma)))
        return {'ok': True, 'solicitud_id': sol.id, 'folio': folio,
                'requisiciones': len(rfqs), 'productos': len(suma)}

    @api.model
    def _crear_solicitud(self, proyecto, suma, comentario, presupuesto=None):
        """Solicitud de Studio con un renglón por producto y el desglose por máquina.

        suma: {producto_id: {'p', 'total' (piezas enteras), 'partes' {máquina: cantidad}, 'fecha'}}
        """
        env = self.env
        mo = self._mo_de(proyecto)
        venta = self._venta_de(proyecto, mo)
        if presupuesto is None:
            presupuesto = self._presupuesto_de(proyecto, venta)
        Seq = env['ir.sequence'].sudo()
        folio = Seq.next_by_code('x_solicitudes.consolidation') or Seq.next_by_code('x_solicitudes') or 'CONSOLIDADO'
        fechas = [d['fecha'] for d in suma.values() if d['fecha']]
        vals = {
            'x_name': folio, 'x_consolidation_reference': folio,
            'x_studio_fecha': min(fechas) if fechas else fields.Date.context_today(self),
            'x_studio_proyectos': proyecto.id,
            'x_studio_proyecto': presupuesto.id if presupuesto else False,
            'x_studio_estado_solicitudes': '2',
            'x_comentarios': comentario,
        }
        Sol = env[SOL].sudo()
        if mo and 'x_order_production' in Sol._fields:
            vals['x_order_production'] = mo.id
        if venta and 'x_cotizacion' in Sol._fields:
            vals['x_cotizacion'] = venta.id
            vals['x_cliente_1'] = venta.partner_id.id
        sol = Sol.create(vals)

        Mv = env['stock.move'].sudo()
        seq = 10
        for d in suma.values():
            p = d['p']
            desglose = ' · '.join(
                '%s %s' % ((Mv.browse(sid).product_id.default_code or Mv.browse(sid).product_id.name or 'Máquina')
                           if sid else 'Sin máquina', self._num(c))
                for sid, c in d['partes'].items())
            unica = list(d['partes'].keys())[0] if len(d['partes']) == 1 else False
            env[SOL_LINE].sudo().create({
                'x_solicitudes_id': sol.id, 'x_name': p.display_name, F_SOL_PROD: p.id,
                'x_studio_solicitado': int(d['total']), 'x_studio_comentarios': desglose[:250],
                'x_categoria': p.categ_id.id, 'x_fecha_limite': d['fecha'] or False,
                'x_componente': unica or False, 'x_studio_sequence': seq,
                'x_folio_de_envio': folio, 'x_bandera_linea_nueva': True,
            })
            for sid, c in d['partes'].items():
                env[SOL_CONS].sudo().create({
                    'x_solicitudes_id': sol.id, 'x_producto': p.id, 'x_name': p.display_name,
                    'x_solicitado': c, 'x_linea': sid or False, 'x_fecha': d['fecha'] or False,
                    'x_categoria': p.categ_id.id, 'x_sequence': seq, 'x_bandera_linea_nueva': True,
                })
            seq += 10
        return sol, folio

    @api.model
    def _cerrar_rfqs(self, rfqs, sol, folio):
        Seq = self.env['ir.sequence'].sudo()
        for r in rfqs:
            v = {F_RFQ_ESTADO: '2', 'x_studio_estatus_rfq': '1'}
            if sol and 'x_studio_solicitud' in r._fields:
                v['x_studio_solicitud'] = sol.id
            if not r.x_studio_secuencia:
                f = Seq.next_by_code('x_rfq')
                if f:
                    v.update(x_studio_secuencia=f, x_name=f)
            r.write(v)
            r.message_post(body=("Consolidada en la solicitud %s." % folio) if folio
                           else "Revisada en almacén: se cubre con existencia, no requiere compra.")

    # ------------------------------------------------------ entregar a taller
    @api.model
    def entregar_a_taller(self, proyecto_id, subpartida_id, recibe, lineas):
        """Salida de almacén del proyecto hacia taller, por máquina. Parcial permitido."""
        self._check_almacen()
        env = self.env
        proyecto = env['account.analytic.account'].sudo().browse(int(proyecto_id))
        recibe = (recibe or '').strip()
        if not recibe:
            raise UserError("Escribe quién recibe el material en taller.")
        mo = self._mo_de(proyecto)
        venta = self._venta_de(proyecto, mo)
        wh = self._almacen_de(proyecto, mo, venta)
        if not wh or not wh.lot_stock_id:
            raise UserError("Este proyecto no tiene almacén asignado.")
        tipo = wh.pbm_type_id or wh.int_type_id
        destino = wh.pbm_loc_id
        if not tipo or not destino:
            raise UserError("El almacén del proyecto no tiene ubicación de taller (Preproducción).")
        sub = env['stock.move'].sudo().browse(int(subpartida_id)) if subpartida_id else env['stock.move'].browse()
        origen = wh.lot_stock_id
        P = env['product.product'].sudo()
        Q = env['stock.quant'].sudo()
        # Lo pedido y lo ya entregado para esta máquina: no se entrega de más.
        pedido, entregado = defaultdict(float), defaultdict(float)
        if sub:
            real = {n.rfq_line_ref: n.cantidad for n in env[NEC].sudo().search([
                ('proyecto_id', '=', proyecto.id), ('subpartida_id', '=', sub.id)]) if n.rfq_line_ref}
            for rl in env[RFQ_LINE].sudo().search([
                    ('x_rfq_id.x_studio_proyecto', '=', proyecto.id), ('x_componente', '=', sub.id)]):
                pedido[rl[F_RFQ_PROD].id] += real.get(rl.id, rl.x_studio_cantidad or 0)
            for mv in env['stock.move'].sudo().search([
                    ('state', '=', 'done'), ('ferba_subpartida_id', '=', sub.id),
                    ('location_id', 'child_of', origen.id)]):
                entregado[mv.product_id.id] += mv.quantity
        movs, faltan, de_mas = [], [], []
        for l in (lineas or []):
            cant = float(l.get('cantidad') or 0)
            if cant <= 0 or not l.get('product_id'):
                continue
            p = P.browse(int(l['product_id']))
            if sub and cant > pedido[p.id] - entregado[p.id] + 1e-6:
                de_mas.append('%s: pediste entregar %s y solo faltan %s' % (
                    p.display_name, self._num(cant), self._num(max(0, pedido[p.id] - entregado[p.id]))))
                continue
            hay = sum(Q.search([('product_id', '=', p.id), ('location_id', 'child_of', origen.id)]).mapped('quantity'))
            if cant > hay + 1e-6:
                faltan.append('%s: pides %s y hay %s' % (p.display_name, self._num(cant), self._num(hay)))
                continue
            movs.append((0, 0, {
                'product_id': p.id, 'product_uom_qty': cant, 'product_uom': p.uom_id.id,
                'location_id': origen.id, 'location_dest_id': destino.id,
                'ferba_subpartida_id': sub.id if sub else False,
            }))
        if de_mas:
            raise UserError("Eso es más de lo pedido para esta máquina:\n- " + "\n- ".join(de_mas)
                            + "\nSi de verdad se necesita, ingeniería debe pedirlo primero.")
        if faltan:
            raise UserError("No alcanza la existencia en el almacén del proyecto:\n- " + "\n- ".join(faltan))
        if not movs:
            raise UserError("Marca al menos una pieza con cantidad.")
        pk = env['stock.picking'].sudo().create({
            'picking_type_id': tipo.id, 'location_id': origen.id, 'location_dest_id': destino.id,
            'origin': 'Entrega a taller%s' % (': %s' % sub.product_id.name if sub else ''),
            'ferba_recibe': recibe, 'ferba_subpartida_id': sub.id if sub else False,
            'ferba_salida': 'taller',
            'move_ids': movs,
        })
        pk.action_confirm()
        pk.action_assign()
        for m in pk.move_ids:
            m.quantity = m.product_uom_qty
            m.picked = True
        pk.with_context(skip_backorder=True, skip_sms=True).button_validate()
        if pk.state != 'done':
            raise UserError("La entrega no se pudo completar (quedó en %s). No se movió nada." % pk.state)
        pk.message_post(body="Entregado a taller por %s. Recibe: %s.%s" % (
            env.user.name, recibe, (' Máquina: %s.' % sub.product_id.name) if sub else ''))
        return {'ok': True, 'id': pk.id, 'folio': pk.name, 'renglones': len(pk.move_ids)}

    # ------------------------------------------- salida al cliente (refacciones)
    @api.model
    def _hay_en(self, ubicacion, productos):
        hay = defaultdict(float)
        if ubicacion and productos:
            for q in self.env['stock.quant'].sudo().search([
                    ('product_id', 'in', productos.ids), ('location_id', 'child_of', ubicacion.id)]):
                hay[q.product_id.id] += q.quantity
        return hay

    @api.model
    def _salidas_cliente(self, venta):
        """Entregas al cliente del pedido (las que Odoo crea al confirmarlo), hechas y por hacer."""
        out = []
        pks = venta.picking_ids.filtered(
            lambda p: p.picking_type_code == 'outgoing' and p.state != 'cancel').sorted('id')
        for pk in pks:
            movs = pk.move_ids.filtered(lambda m: m.state != 'cancel')
            hecha = pk.state == 'done'
            hay = {} if hecha else self._hay_en(pk.location_id, movs.mapped('product_id'))
            out.append({
                'id': pk.id, 'folio': pk.name, 'hecha': hecha,
                'origen': pk.location_id.display_name or '',
                'salida': pk.ferba_salida or '', 'recibe': pk.ferba_recibe or '',
                'paqueteria': pk.ferba_paqueteria or '', 'guia': pk.ferba_guia or '',
                'fecha': fields.Date.to_string(pk.date_done) if pk.date_done else '',
                'lineas': [{
                    'move_id': m.id, 'product_id': m.product_id.id, 'nombre': m.product_id.name or '',
                    'clave': m.product_id.default_code or '', 'unidad': m.product_uom.name or '',
                    'pedido': m.quantity if hecha else m.product_uom_qty,
                    # Las piezas sin control de existencia no tienen cuánto «hay»: salen sin tope.
                    'controla': bool(m.product_id.is_storable),
                    'hay': 0 if hecha else (hay.get(m.product_id.id, 0) if m.product_id.is_storable
                                            else m.product_uom_qty),
                } for m in movs],
            })
        return out

    @api.model
    def entregar_a_cliente(self, picking_id, modo, recibe, paqueteria, guia, lineas):
        """Refacciones: la salida al cliente, por entrega directa o por paquetería.

        Valida la entrega del pedido de venta (la que Odoo ya creó). Parcial permitido:
        lo que no sale queda en una entrega pendiente del mismo pedido.
        """
        self._check_almacen()
        env = self.env
        pk = env['stock.picking'].sudo().browse(int(picking_id)).exists()
        if not pk or pk.picking_type_code != 'outgoing' or not pk.sale_id:
            raise UserError("Esa entrega no es la de un pedido de venta.")
        if pk.state in ('done', 'cancel'):
            raise UserError("La entrega %s ya está %s." % (pk.name, 'hecha' if pk.state == 'done' else 'cancelada'))
        recibe, paqueteria, guia = (recibe or '').strip(), (paqueteria or '').strip(), (guia or '').strip()
        if modo == 'directa':
            if not recibe:
                raise UserError("Escribe quién recibe la refacción.")
            paqueteria = guia = ''
        elif modo == 'paqueteria':
            if not paqueteria:
                raise UserError("Escribe por qué paquetería se envía.")
        else:
            raise UserError("Indica cómo sale: entrega directa o paquetería.")
        pk = pk.with_company(pk.company_id)
        movs = pk.move_ids.filtered(lambda m: m.state != 'cancel')
        quiere = {}
        for l in (lineas or []):
            cant = float(l.get('cantidad') or 0)
            if cant > 0 and l.get('move_id'):
                quiere[int(l['move_id'])] = cant
        hay = self._hay_en(pk.location_id, movs.mapped('product_id'))
        de_mas, faltan, usado = [], [], defaultdict(float)
        for m in movs:
            cant = quiere.get(m.id, 0)
            if not cant:
                continue
            if cant > m.product_uom_qty + 1e-6:
                de_mas.append('%s: el pedido trae %s' % (m.product_id.display_name, self._num(m.product_uom_qty)))
            usado[m.product_id.id] += cant
        controla = {p.id: p.is_storable for p in movs.mapped('product_id')}
        for pid, cant in usado.items():
            if controla.get(pid) and cant > hay.get(pid, 0) + 1e-6:
                faltan.append('%s: salen %s y hay %s' % (
                    env['product.product'].sudo().browse(pid).display_name, self._num(cant), self._num(hay.get(pid, 0))))
        if de_mas:
            raise UserError("Eso es más de lo vendido en el pedido:\n- " + "\n- ".join(de_mas))
        if faltan:
            raise UserError("No alcanza la existencia en %s:\n- %s\nPrimero hay que recibir o traspasar ese material."
                            % (pk.location_id.display_name, "\n- ".join(faltan)))
        if not usado:
            raise UserError("Marca al menos una pieza con cantidad.")
        if pk.state == 'draft':
            pk.action_confirm()
        pk.action_assign()
        for m in movs:
            cant = quiere.get(m.id, 0)
            m.quantity = cant
            m.picked = cant > 0
        pk.write({'ferba_salida': modo, 'ferba_recibe': recibe, 'ferba_paqueteria': paqueteria, 'ferba_guia': guia})
        pk.with_context(skip_backorder=True, skip_sms=True, skip_immediate=True).button_validate()
        if pk.state != 'done':
            raise UserError("La entrega no se pudo completar (quedó en %s). No se movió nada." % pk.state)
        resto = env['stock.picking'].sudo().search([('backorder_id', '=', pk.id)], limit=1)
        pk.message_post(body=(
            "Entrega directa al cliente registrada por %s. Recibe: %s." % (env.user.name, recibe)
            if modo == 'directa' else
            "Envío por paquetería registrado por %s. Paquetería: %s.%s%s" % (
                env.user.name, paqueteria, (' Guía: %s.' % guia) if guia else ' Guía pendiente.',
                (' Recibe: %s.' % recibe) if recibe else '')))
        return {'ok': True, 'id': pk.id, 'folio': pk.name, 'renglones': len(usado),
                'pendiente': resto.name or ''}

    @api.model
    def _num(self, n):
        return ('%d' % n) if float(n).is_integer() else ('%.2f' % n)

    # ---------------------------------------------------- configuración Studio
    @api.model
    def _aplicar_configuracion(self):
        """Ajustes sobre lo hecho en Studio, idempotentes. Corre al instalar/actualizar."""
        env = self.env
        if RFQ not in env or SOL_LINE not in env:
            _logger.info("ferba_requisiciones: sin modelos de Studio, no se configura nada.")
            return True
        # 1) El tipo de renglón «Sección» estaba escrito line_selection.
        try:
            with env.cr.savepoint():
                sel = env['ir.model.fields.selection'].sudo().search([
                    ('field_id.model', '=', SOL_LINE), ('field_id.name', '=', 'x_display_type'),
                    ('value', '=', 'line_selection')])
                if sel:
                    sel.write({'value': 'line_section'})
        except Exception as e:
            _logger.warning("ferba_requisiciones: no se corrigió line_section: %s", e)
        # 2) El botón «Consolidar» de la lista usa la lógica del módulo.
        try:
            with env.cr.savepoint():
                act = env['ir.actions.server'].sudo().search([
                    ('model_id.model', '=', RFQ), ('name', '=', 'Consolidar solicitudes a inventario')], limit=1)
                codigo = "action = env['ferba.material.proyecto'].consolidar_registros(records)"
                if act and (act.code or '').strip() != codigo:
                    act.write({'code': codigo})
        except Exception as e:
            _logger.warning("ferba_requisiciones: no se redirigió Consolidar: %s", e)
        # 3) Acceso desde la app SOLICITUDES.
        try:
            with env.cr.savepoint():
                accion = env.ref('ferba_requisiciones.ferba_material_proyecto_action', raise_if_not_found=False)
                raiz = env['ir.ui.menu'].sudo().search([('name', '=', 'SOLICITUDES'), ('parent_id', '=', False)], limit=1)
                if accion and raiz:
                    ref = 'ir.actions.client,%s' % accion.id
                    if not env['ir.ui.menu'].sudo().search([('parent_id', '=', raiz.id), ('action', '=', ref)], limit=1):
                        env['ir.ui.menu'].sudo().create({
                            'name': 'Material por proyecto', 'parent_id': raiz.id, 'action': ref, 'sequence': 1})
        except Exception as e:
            _logger.warning("ferba_requisiciones: no se agregó el menú en SOLICITUDES: %s", e)
        # 4) El grupo de almacén arranca con quien está en el departamento de almacén.
        try:
            with env.cr.savepoint():
                grupo = env.ref('ferba_requisiciones.group_material_almacen', raise_if_not_found=False)
                if grupo and 'hr.employee' in env and not grupo.sudo().user_ids:
                    usuarios = env['hr.employee'].sudo().search([
                        ('department_id.name', 'ilike', 'almac'), ('user_id', '!=', False)]).mapped('user_id')
                    if usuarios:
                        grupo.sudo().write({'user_ids': [(4, u.id) for u in usuarios]})
        except Exception as e:
            _logger.warning("ferba_requisiciones: no se llenó el grupo de almacén: %s", e)
        return True
