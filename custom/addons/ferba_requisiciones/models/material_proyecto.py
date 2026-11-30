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

ESTADO_RFQ = {'0': 'Por enviar', '1': 'Enviada', '2': 'Consolidada'}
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
    def _prod(self, p):
        return {'id': p.id, 'nombre': p.name or '', 'clave': p.default_code or '',
                'categoria': p.categ_id.name or '', 'unidad': p.uom_id.name or ''}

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
        venta = SO.browse(int(venta_id)) if venta_id else SO.browse()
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
                'id': mv.id, 'nombre': mv.product_id.name or '', 'clave': mv.product_id.default_code or '',
                'cantidad': mv.product_uom_qty, 'pedido': 0, 'entregado': 0,
                'requisiciones': 0, 'por_enviar': 0, 'mat': OrderedDict(),
            }
        sin = {'id': 0, 'nombre': 'Sin máquina asignada', 'clave': '', 'cantidad': 0, 'pedido': 0,
               'entregado': 0, 'requisiciones': 0, 'por_enviar': 0, 'mat': OrderedDict()}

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

        docs_rfq, por_enviar_ids = [], []
        for r in rfqs:
            lineas = r.x_studio_rfq
            sub_cab = r.x_componentes.id if 'x_componentes' in r._fields else False
            vistas = set()
            for l in lineas:
                p = l[F_RFQ_PROD]
                if not p:
                    continue
                cant = l.x_studio_cantidad or 0
                mat(p)['pedido'] += cant
                sid = (l.x_componente.id if l.x_componente else False) or sub_cab
                blo = subs.get(sid, sin)
                vistas.add(blo['id'])
                blo['pedido'] += cant
                m = blo['mat'].setdefault(p.id, dict(self._prod(p), pedido=0, entregado=0, en_almacen=0))
                m['pedido'] += cant
            for bid in vistas:
                blo = subs.get(bid, sin)
                blo['requisiciones'] += 1
                if r[F_RFQ_ESTADO] == '0':
                    blo['por_enviar'] += 1
            if r[F_RFQ_ESTADO] == '0' and lineas and (vistas - {0}):
                por_enviar_ids.append(r.id)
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
        for blo in list(subs.values()) + [sin]:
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

        maquinas = list(subs.values())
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
            'material': filas,
            'totales': tot,
            'productos': prods,
            'por_enviar': len(por_enviar_ids),
            'cotizaciones': cotizaciones,
            'docs': {'requisiciones': docs_rfq, 'solicitudes': docs_sol, 'compras': docs_req,
                     'ordenes': docs_po, 'entregas': entregas},
        }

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
    def pedir_material(self, proyecto_id, subpartida_id, fecha_limite, comentario, lineas):
        """Crea una requisición para UNA máquina, con sus renglones ya marcados."""
        self._check()
        env = self.env
        proyecto = env['account.analytic.account'].sudo().browse(int(proyecto_id))
        if not proyecto.exists():
            raise UserError("El proyecto ya no existe.")
        limpias = []
        for l in (lineas or []):
            cant = int(math.ceil(float(l.get('cantidad') or 0)))
            if l.get('product_id') and cant > 0:
                limpias.append((int(l['product_id']), cant, (l.get('nota') or '').strip()))
        if not limpias:
            raise UserError("Agrega al menos una pieza con cantidad.")
        if not fecha_limite:
            raise UserError("Indica para cuándo se necesita el material.")
        mo = self._mo_de(proyecto)
        venta = self._venta_de(proyecto, mo)
        presupuesto = self._presupuesto_de(proyecto, venta)
        sub = env['stock.move'].sudo().browse(int(subpartida_id)) if subpartida_id else env['stock.move'].browse()
        if sub and sub.raw_material_production_id != mo:
            raise UserError("Esa máquina no pertenece a este proyecto.")
        if mo and 'x_centro_de_costo' in mo._fields and not mo.x_centro_de_costo:
            mo.x_centro_de_costo = proyecto.id
        vals = {
            'x_cometarios': (comentario or '').strip() or (sub.product_id.name if sub else 'Material del proyecto'),
            'x_studio_proyecto': proyecto.id,
            'x_studio_proyectos': presupuesto.id if presupuesto else False,
            'x_studio_fecha_limite': fecha_limite,
            'x_orden_production': mo.id if (mo and sub) else False,
            'x_componentes': sub.id if sub else False,
            'x_studio_rfq': [(0, 0, {
                F_RFQ_PROD: pid, 'x_studio_cantidad': cant, 'x_name': nota or 'nota',
                'x_componente': sub.id if sub else False, 'x_fecha_limite': fecha_limite,
            }) for pid, cant, nota in limpias],
        }
        if venta and 'x_cotizacin' in env[RFQ]._fields:
            vals['x_cotizacin'] = venta.id
            vals['x_cliente_1'] = venta.partner_id.id
        rfq = env[RFQ].sudo().create(vals)
        rfq.message_post(body="Requisición creada desde Material por proyecto por %s." % env.user.name)
        return {'ok': True, 'id': rfq.id, 'renglones': len(limpias)}

    # ------------------------------------------------------ enviar a compras
    @api.model
    def enviar_a_compras(self, proyecto_id):
        self._check()
        rfqs = self.env[RFQ].sudo().search([
            ('x_studio_proyecto', '=', int(proyecto_id)), (F_RFQ_ESTADO, '=', '0')])
        # Solo lo pedido para una máquina; lo demás sigue su camino de siempre.
        rfqs = rfqs.filtered(lambda r: r.x_componentes or any(l.x_componente for l in r.x_studio_rfq))
        return self._consolidar(rfqs)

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

        Seq = env['ir.sequence'].sudo()
        folio = Seq.next_by_code('x_solicitudes.consolidation') or Seq.next_by_code('x_solicitudes') or 'CONSOLIDADO'
        fechas = [d['fecha'] for d in suma.values() if d['fecha']]
        vals = {
            'x_name': folio, 'x_consolidation_reference': folio,
            'x_studio_fecha': min(fechas) if fechas else fields.Date.context_today(self),
            'x_studio_proyectos': proyecto.id,
            'x_studio_proyecto': presupuesto.id if presupuesto else False,
            'x_studio_estado_solicitudes': '2',
            'x_comentarios': 'Consolidado de %s requisiciones: %s' % (
                len(rfqs), ', '.join(r.x_cometarios or r.x_name or '' for r in rfqs)[:400]),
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
                           if sid else 'Sin máquina', int(c))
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

        for r in rfqs:
            v = {F_RFQ_ESTADO: '2', 'x_studio_estatus_rfq': '1'}
            if 'x_studio_solicitud' in r._fields:
                v['x_studio_solicitud'] = sol.id
            if not r.x_studio_secuencia:
                f = Seq.next_by_code('x_rfq')
                if f:
                    v.update(x_studio_secuencia=f, x_name=f)
            r.write(v)
            r.message_post(body="Consolidada en la solicitud %s." % folio)
        sol.message_post(body="Consolidado %s: %s requisiciones, %s productos distintos." % (
            folio, len(rfqs), len(suma)))
        return {'ok': True, 'solicitud_id': sol.id, 'folio': folio,
                'requisiciones': len(rfqs), 'productos': len(suma)}

    # ------------------------------------------------------ entregar a taller
    @api.model
    def entregar_a_taller(self, proyecto_id, subpartida_id, recibe, lineas):
        """Salida de almacén del proyecto hacia taller, por máquina. Parcial permitido."""
        self._check()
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
            for rl in env[RFQ_LINE].sudo().search([
                    ('x_rfq_id.x_studio_proyecto', '=', proyecto.id), ('x_componente', '=', sub.id)]):
                pedido[rl[F_RFQ_PROD].id] += rl.x_studio_cantidad or 0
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
        return True
