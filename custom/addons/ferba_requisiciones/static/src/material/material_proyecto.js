/** @odoo-module **/

import { Component, useState, onWillStart } from "@odoo/owl";
import { registry } from "@web/core/registry";
import { useService } from "@web/core/utils/hooks";

const MODEL = "ferba.material.proyecto";
const DOCS = [
    { clave: "requisiciones", titulo: "Requisiciones de ingeniería", modelo: "x_rfq", icono: "fa-pencil-square-o" },
    { clave: "solicitudes", titulo: "Solicitudes en almacén", modelo: "x_solicitudes", icono: "fa-inbox" },
    { clave: "compras", titulo: "Requisiciones de compra", modelo: "x_requisiciones", icono: "fa-shopping-basket" },
    { clave: "ordenes", titulo: "Órdenes de compra", modelo: "purchase.order", icono: "fa-truck" },
    { clave: "entregas", titulo: "Entregas a taller", modelo: "stock.picking", icono: "fa-wrench" },
];

export class MaterialProyecto extends Component {
    static template = "ferba_requisiciones.MaterialProyecto";
    static props = ["*"];

    setup() {
        this.orm = useService("orm");
        this.notification = useService("notification");
        this.action = useService("action");
        this.DOCS = DOCS;
        this.state = useState({
            pantalla: "inicio",
            cargando: true,
            proyectos: [],
            busqueda: "",
            d: null,
            pestana: "maquinas",
            abierta: null,
            modal: null,
            enviando: false,
        });
        this._t = null;
        onWillStart(async () => {
            const ctx = (this.props.action && this.props.action.context) || {};
            let destino = {};
            if (ctx.active_model && ctx.active_id) {
                try {
                    destino = await this.orm.call(MODEL, "resolver", [ctx.active_model, ctx.active_id]);
                } catch (e) { this._err(e); }
            }
            if (destino.proyecto_id || destino.venta_id) {
                await this.abrir(destino.proyecto_id || null, destino.venta_id || null);
            } else {
                await this.cargarProyectos();
            }
        });
    }

    // ------------------------------------------------------------ utilidades
    n(v) {
        const x = Number(v || 0);
        return Number.isInteger(x) ? x.toLocaleString("es-MX") : x.toLocaleString("es-MX", { maximumFractionDigits: 2 });
    }
    pl(cant, uno, varios) {
        return `${this.n(cant)} ${Number(cant) === 1 ? uno : varios}`;
    }
    pct(parte, total) {
        if (!total) return 0;
        return Math.max(0, Math.min(1, parte / total));
    }
    barra(parte, total) {
        return `transform: scaleX(${this.pct(parte, total)})`;
    }
    fecha(s) {
        if (!s) return "";
        const [a, m, d] = s.slice(0, 10).split("-");
        const meses = ["ene", "feb", "mar", "abr", "may", "jun", "jul", "ago", "sep", "oct", "nov", "dic"];
        return `${Number(d)} ${meses[Number(m) - 1]} ${a}`;
    }
    _err(e) {
        const msg = (e && e.data && e.data.message) || (e && e.message) || "Ocurrió un error.";
        this.notification.add(msg, { type: "danger", sticky: false });
    }

    // ---------------------------------------------------------------- inicio
    async cargarProyectos() {
        this.state.cargando = true;
        this.state.pantalla = "inicio";
        try {
            this.state.proyectos = await this.orm.call(MODEL, "proyectos", [this.state.busqueda]);
        } catch (e) { this._err(e); }
        this.state.cargando = false;
    }
    alBuscar(ev) {
        this.state.busqueda = ev.target.value;
        clearTimeout(this._t);
        this._t = setTimeout(async () => {
            try {
                this.state.proyectos = await this.orm.call(MODEL, "proyectos", [this.state.busqueda]);
            } catch (e) { this._err(e); }
        }, 280);
    }

    // -------------------------------------------------------------- proyecto
    async abrir(proyectoId, ventaId) {
        this.state.cargando = true;
        this.state.pantalla = "proyecto";
        this.state.abierta = null;
        try {
            const d = await this.orm.call(MODEL, "datos", [proyectoId || false, ventaId || false]);
            this.state.d = d;
            this.state.pestana = d.hay_maquinas ? "maquinas" : "material";
        } catch (e) {
            this._err(e);
            this.state.pantalla = "inicio";
        }
        this.state.cargando = false;
    }
    async refrescar() {
        const d = this.state.d;
        if (!d) return;
        const abierta = this.state.abierta;
        const pestana = this.state.pestana;
        try {
            this.state.d = await this.orm.call(MODEL, "datos", [d.proyecto ? d.proyecto.id : false, d.venta ? d.venta.id : false]);
            this.state.abierta = abierta;
            this.state.pestana = pestana;
        } catch (e) { this._err(e); }
    }
    irA(pestana) {
        this.state.pestana = pestana;
    }
    alternar(id) {
        this.state.abierta = this.state.abierta === id ? null : id;
    }
    abrirDoc(modelo, id) {
        this.action.doAction({
            type: "ir.actions.act_window", res_model: modelo, res_id: id,
            views: [[false, "form"]], target: "current",
        });
    }
    nuevaRequisicionLibre() {
        const d = this.state.d;
        const ctx = {};
        if (d.venta) {
            ctx.default_x_cotizacin = d.venta.id;
        }
        this.action.doAction({
            type: "ir.actions.act_window", res_model: "x_rfq",
            views: [[false, "form"]], target: "current", context: ctx,
        });
    }

    // --------------------------------------------------------- pedir material
    abrirPedir(maq) {
        const en15 = new Date(Date.now() + 14 * 864e5).toISOString().slice(0, 10);
        this.state.modal = {
            tipo: "pedir", maq, texto: "", resultados: [], lineas: [],
            fecha: en15, comentario: "", buscando: false,
        };
    }
    alBuscarProducto(ev) {
        const m = this.state.modal;
        m.texto = ev.target.value;
        clearTimeout(this._t);
        if (m.texto.trim().length < 2) { m.resultados = []; return; }
        m.buscando = true;
        this._t = setTimeout(async () => {
            try {
                m.resultados = await this.orm.call(MODEL, "buscar_producto", [m.texto]);
            } catch (e) { this._err(e); }
            m.buscando = false;
        }, 240);
    }
    agregar(p) {
        const m = this.state.modal;
        const ya = m.lineas.find((l) => l.product_id === p.id);
        if (ya) { ya.cantidad += 1; }
        else { m.lineas.push({ product_id: p.id, nombre: p.nombre, clave: p.clave, unidad: p.unidad, cantidad: 1, nota: "" }); }
        m.texto = "";
        m.resultados = [];
    }
    quitar(l) {
        const m = this.state.modal;
        m.lineas = m.lineas.filter((x) => x !== l);
    }
    paso(l, delta, tope) {
        let v = Number(l.cantidad || 0) + delta;
        if (v < 0) v = 0;
        if (tope !== undefined && v > tope) v = tope;
        l.cantidad = v;
    }
    alCantidad(l, ev, tope) {
        let v = parseFloat(ev.target.value);
        if (isNaN(v) || v < 0) v = 0;
        if (tope !== undefined && v > tope) v = tope;
        l.cantidad = v;
    }
    async guardarPedido() {
        const m = this.state.modal;
        const d = this.state.d;
        if (this.state.enviando) return;
        this.state.enviando = true;
        try {
            const r = await this.orm.call(MODEL, "pedir_material", [
                d.proyecto.id, m.maq.id || false, m.fecha, m.comentario,
                m.lineas.map((l) => ({ product_id: l.product_id, cantidad: l.cantidad, nota: l.nota })),
            ]);
            this.state.modal = null;
            this.notification.add(`Requisición guardada con ${this.pl(r.renglones, 'producto', 'productos')}. Queda por enviar a compras.`, { type: "success" });
            await this.refrescar();
        } catch (e) { this._err(e); }
        this.state.enviando = false;
    }

    // ------------------------------------------------------ enviar a compras
    confirmarEnvio() {
        this.state.modal = { tipo: "enviar" };
    }
    async enviarACompras() {
        if (this.state.enviando) return;
        this.state.enviando = true;
        try {
            const r = await this.orm.call(MODEL, "enviar_a_compras", [this.state.d.proyecto.id]);
            this.state.modal = null;
            this.notification.add(`Listo: ${this.pl(r.requisiciones, 'requisición sumada', 'requisiciones sumadas')} en la solicitud ${r.folio}, ${this.pl(r.productos, 'producto', 'productos')}.`, { type: "success" });
            await this.refrescar();
            this.state.pestana = "documentos";
        } catch (e) { this._err(e); }
        this.state.enviando = false;
    }

    // ----------------------------------------------------- entregar a taller
    abrirEntregar(maq) {
        // Solo se entrega lo que se pidió para esta máquina y todavía falta:
        // el tope es lo pendiente, o lo que haya en almacén si es menos.
        const lineas = maq.materiales
            .filter((x) => x.en_almacen > 0 && x.pedido - x.entregado > 0)
            .map((x) => {
                const tope = Math.min(x.en_almacen, x.pedido - x.entregado);
                return {
                    product_id: x.id, nombre: x.nombre, clave: x.clave, unidad: x.unidad,
                    pedido: x.pedido, entregado: x.entregado, hay: x.en_almacen,
                    tope, cantidad: tope,
                };
            });
        this.state.modal = { tipo: "entregar", maq, lineas, recibe: "" };
    }
    get totalEntrega() {
        const m = this.state.modal;
        return m && m.lineas ? m.lineas.reduce((s, l) => s + Number(l.cantidad || 0), 0) : 0;
    }
    async entregar() {
        const m = this.state.modal;
        if (this.state.enviando) return;
        this.state.enviando = true;
        try {
            const r = await this.orm.call(MODEL, "entregar_a_taller", [
                this.state.d.proyecto.id, m.maq.id || false, m.recibe,
                m.lineas.filter((l) => l.cantidad > 0).map((l) => ({ product_id: l.product_id, cantidad: l.cantidad })),
            ]);
            this.state.modal = null;
            this.notification.add(`Entrega ${r.folio} registrada: ${this.pl(r.renglones, 'producto salió', 'productos salieron')} del almacén.`, { type: "success" });
            await this.refrescar();
        } catch (e) { this._err(e); }
        this.state.enviando = false;
    }

    cerrarModal() {
        if (!this.state.enviando) this.state.modal = null;
    }
    alFondo(ev) {
        if (ev.target === ev.currentTarget) this.cerrarModal();
    }
}

registry.category("actions").add("ferba_material_proyecto", MaterialProyecto);
