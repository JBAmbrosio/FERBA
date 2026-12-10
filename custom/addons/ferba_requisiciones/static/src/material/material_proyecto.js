/** @odoo-module **/

import { Component, useState, onWillStart } from "@odoo/owl";
import { registry } from "@web/core/registry";
import { useService } from "@web/core/utils/hooks";

const MODEL = "ferba.material.proyecto";
const METROS = { m: 1, cm: 0.01, mm: 0.001, in: 0.0254, ft: 0.3048 };
const UNIDADES = [["cm", "cm"], ["m", "m"], ["mm", "mm"], ["in", "pulg"], ["ft", "pies"]];
const PASOS = ["Proyecto", "Máquina", "Material", "Fecha"];
const FECHAS = [[0, "Hoy"], [1, "Mañana"], [7, "En una semana"], [15, "En 15 días"]];
const DOCS = [
    { clave: "requisiciones", titulo: "Requisiciones de ingeniería", modelo: "x_rfq", icono: "fa-pencil-square-o" },
    { clave: "solicitudes", titulo: "Solicitudes en almacén", modelo: "x_solicitudes", icono: "fa-inbox" },
    { clave: "compras", titulo: "Requisiciones de compra", modelo: "x_requisiciones", icono: "fa-shopping-basket" },
    { clave: "ordenes", titulo: "Órdenes de compra", modelo: "purchase.order", icono: "fa-truck" },
    { clave: "entregas", titulo: "Entregas a taller", modelo: "stock.picking", icono: "fa-wrench" },
];
const linea = (p) => ({
    product_id: p.id, nombre: p.nombre, clave: p.clave, unidad: p.unidad, cantidad: p.cantidad, nota: "",
    largo: p.largo, largo_unidad: p.largo_unidad, porMedida: false, medida: 0, medida_unidad: "cm",
});

export class MaterialProyecto extends Component {
    static template = "ferba_requisiciones.MaterialProyecto";
    static props = ["*"];

    setup() {
        this.orm = useService("orm");
        this.notification = useService("notification");
        this.action = useService("action");
        this.DOCS = DOCS;
        this.UNIDADES = UNIDADES;
        this.PASOS = PASOS;
        this.FECHAS = FECHAS;
        this.state = useState({
            pantalla: "inicio",
            cargando: true,
            proyectos: [],
            busqueda: "",
            d: null,
            resumen: { por_revisar: 0, por_pasar: 0, es_almacen: false },
            w: null,
            s: null,
            pestana: "maquinas",
            abierta: null,
            modal: null,
            enviando: false,
        });
        this._t = null;
        onWillStart(async () => {
            const ctx = this._origen((this.props.action && this.props.action.context) || {});
            // Si se abrió desde un pedido de venta, «atrás» regresa a ese pedido.
            this.state.origenVenta = ctx.active_model === "sale.order" ? ctx.active_id : null;
            let destino = {};
            if (ctx.active_model && ctx.active_id) {
                try {
                    destino = await this.orm.call(MODEL, "resolver", [ctx.active_model, ctx.active_id]);
                } catch (e) { this._err(e); }
            }
            if (ctx.ferba_pedir && ctx.active_model === "sale.order" && ctx.active_id) {
                await this.pedirDesdeVenta(ctx.active_id);
            } else if (destino.proyecto_id || destino.venta_id) {
                await this.abrir(destino.proyecto_id || null, destino.venta_id || null);
            } else {
                await this.cargarProyectos();
            }
        });
    }

    // Desde dónde se abrió (pedido de venta, requisición...). Al recargar la página Odoo ya no
    // manda ese contexto, así que se guarda por dirección y, si no, se lee de la dirección misma.
    _origen(ctx) {
        const ruta = window.location.pathname;
        const llave = "ferba_mp:" + ruta;
        if (ctx.active_model && ctx.active_id) {
            const o = { active_model: ctx.active_model, active_id: ctx.active_id, ferba_pedir: Boolean(ctx.ferba_pedir) };
            // La dirección cambia justo después de abrir: se guarda también con la nueva.
            setTimeout(() => {
                try { sessionStorage.setItem("ferba_mp:" + window.location.pathname, JSON.stringify(o)); } catch (e) { /* sin almacenamiento */ }
            }, 1500);
            return o;
        }
        try {
            const g = JSON.parse(sessionStorage.getItem(llave) || "null");
            if (g && g.active_id) return g;
        } catch (e) { /* sin almacenamiento */ }
        const m = ruta.match(/\/odoo\/sales\/(\d+)\/ferba_material_proyecto/);
        if (m) return { active_model: "sale.order", active_id: Number(m[1]), ferba_pedir: false };
        return ctx;
    }

    volverAlPedido() {
        const id = this.state.origenVenta;
        const bc = (this.env.config && this.env.config.breadcrumbs) || [];
        if (bc.length > 1 && this.env.config.historyBack) return this.env.config.historyBack();
        return this.action.doAction({
            type: "ir.actions.act_window", res_model: "sale.order", res_id: id,
            views: [[false, "form"]], target: "current",
        });
    }
    volverDeProyecto() {
        return this.state.origenVenta ? this.volverAlPedido() : this.cargarProyectos();
    }

    // ------------------------------------------------------------ utilidades
    n(v) {
        const x = Number(v || 0);
        return Number.isInteger(x) ? x.toLocaleString("es-MX") : x.toLocaleString("es-MX", { maximumFractionDigits: 2 });
    }
    // Cantidades de material: hasta 3 decimales (0.049 de un tramo).
    q(v) {
        return Number(v || 0).toLocaleString("es-MX", { maximumFractionDigits: 3 });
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
            const [proyectos, resumen] = await Promise.all([
                this.orm.call(MODEL, "proyectos", [this.state.busqueda]),
                this.orm.call(MODEL, "resumen", []),
            ]);
            this.state.proyectos = proyectos;
            this.state.resumen = resumen;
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
            this.state.pestana = d.proyecto && d.por_revisar && d.es_almacen ? "almacen"
                : (d.hay_maquinas || d.hay_refacciones ? "maquinas" : "material");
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
    async enviarRequisicion(doc) {
        if (this.state.enviando) return;
        this.state.enviando = true;
        try {
            const r = await this.orm.call(MODEL, "enviar_requisicion", [doc.id]);
            this.notification.add(`Requisición ${r.folio} enviada a almacén: ya aparece en Solicitudes.`, { type: "success" });
            await this.refrescar();
        } catch (e) { this._err(e); }
        this.state.enviando = false;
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

    // ------------------------------------------------- pedir material (guiado)
    // Una pregunta por pantalla: proyecto, máquina, material y fecha.
    enDias(n) {
        const f = new Date(Date.now() + n * 864e5);
        const dos = (x) => String(x).padStart(2, "0");
        return `${f.getFullYear()}-${dos(f.getMonth() + 1)}-${dos(f.getDate())}`;
    }
    // Desde el pedido de venta: mismo asistente, ligado al pedido. Si el pedido no es de un
    // proyecto con máquinas (refacciones), sus productos entran como borrador para revisar.
    // Primero se elige para qué es (la máquina o la refacción vendida) y después el material.
    async pedirDesdeVenta(ventaId, lineaId) {
        let b = {};
        try {
            b = await this.orm.call(MODEL, "borrador_de_venta", [ventaId]);
        } catch (e) { this._err(e); }
        this.state.cargando = false;
        await this.empezarPedir(b.proyecto || null, null, b.venta || null,
            { refacciones: b.refacciones || [], todas: b.lineas || [] });
        const w = this.state.w;
        w.sugerido = Boolean(b.sugerido);
        if (b.proyecto) w.min = w.paso;   // con proyecto ya resuelto, «atrás» regresa al pedido
        const r = lineaId && w.refacciones.find((x) => x.linea_id === lineaId);
        if (r && w.paso === 2) this.elegirRefaccion(r);
        if (!b.proyecto) await this.cargarListaProyectos();
    }
    get pasos() {
        const w = this.state.w;
        return w && w.venta && !w.maquinas.length && w.refacciones.length
            ? ["Proyecto", "Refacción", "Material", "Fecha"] : PASOS;
    }
    elegirRefaccion(r) {
        const w = this.state.w;
        w.maq = { id: 0, linea: r.linea_id, nombre: r.nombre };
        w.lineas = [linea(r)];
        w.borrador = 1;
        w.paso = 3;
    }
    elegirTodoElPedido() {
        const w = this.state.w;
        w.maq = { id: 0, linea: false, nombre: "Pedido completo" };
        w.lineas = w.todas.map(linea);
        w.borrador = w.lineas.length;
        w.paso = 3;
    }
    async cargarListaProyectos() {
        try {
            this.state.proyectos = await this.orm.call(MODEL, "proyectos", [this.state.busqueda]);
        } catch (e) { this._err(e); }
    }
    async empezarPedir(proyecto, maq, venta, extra) {
        this.state.w = {
            venta: venta || null, borrador: 0,
            refacciones: (extra && extra.refacciones) || [], todas: (extra && extra.todas) || [],
            paso: 1, min: 1, proyecto: null, maquinas: [], maq: null, cargando: false,
            texto: "", resultados: [], lineas: [], buscando: false,
            chip: 7, fecha: this.enDias(7), comentario: "", avisoFecha: "", hecho: null,
        };
        this.state.pantalla = "pedir";
        if (proyecto) await this.elegirProyecto(proyecto, maq);
    }
    async elegirProyecto(p, maq) {
        const w = this.state.w;
        w.proyecto = { id: p.id, nombre: p.nombre };
        w.cargando = true;
        try {
            const d = this.state.d && this.state.d.proyecto && this.state.d.proyecto.id === p.id
                ? this.state.d : await this.orm.call(MODEL, "datos", [p.id, false]);
            w.maquinas = d.maquinas.filter((m) => m.id).map((m) => ({ id: m.id, nombre: m.nombre, clave: m.clave }));
        } catch (e) { this._err(e); }
        w.cargando = false;
        if (maq) {
            w.maq = { id: maq.id, nombre: maq.nombre };
            w.paso = 3;
            w.min = 3;
        } else if (w.maquinas.length) {
            w.paso = 2;
        } else if (w.venta && w.refacciones.length) {
            w.maq = null;       // refacciones: se elige cuál antes de pedir el material
            w.paso = 2;
        } else {
            w.maq = { id: 0, nombre: "Proyecto completo" };
            w.paso = 3;
        }
    }
    async cambiarProyecto() {
        const w = this.state.w;
        w.sugerido = false;
        w.proyecto = null;
        w.paso = 1;
        w.min = 1;
        await this.cargarListaProyectos();
    }
    elegirMaquina(m) {
        this.state.w.maq = { id: m.id, nombre: m.nombre };
        this.state.w.paso = 3;
    }
    siguientePedir() {
        this.state.w.paso += 1;
    }
    atrasPedir() {
        const w = this.state.w;
        if (w.paso <= w.min && w.venta && this.state.origenVenta) return this.volverAlPedido();
        if (w.paso <= w.min || w.paso === 5) return this.salirPedir();
        if (w.paso === 3 && !w.maquinas.length && !w.refacciones.length) w.paso = 1;
        else w.paso -= 1;
    }
    async salirPedir() {
        const w = this.state.w;
        this.state.w = null;
        if (this.state.d && w.proyecto && this.state.d.proyecto && this.state.d.proyecto.id === w.proyecto.id) {
            this.state.pantalla = "proyecto";
            await this.refrescar();
        } else if (w.venta && w.refacciones.length && !w.maquinas.length) {
            await this.abrir(null, w.venta.id);     // refacciones: se regresa al pedido, no al proyecto común
        } else if (w.hecho && w.proyecto) {
            await this.abrir(w.proyecto.id, null);
        } else {
            await this.cargarProyectos();
        }
    }
    otraMaquina() {
        const w = this.state.w;
        const hayLista = w.maquinas.length || w.refacciones.length;
        Object.assign(w, { borrador: 0, paso: hayLista ? 2 : 3, min: Math.min(w.min, 2), lineas: [], texto: "", resultados: [], comentario: "", avisoFecha: "", hecho: null });
    }
    elegirFecha(dias) {
        const w = this.state.w;
        w.chip = dias;
        w.avisoFecha = "";
        if (dias !== "otra") w.fecha = this.enDias(dias);
    }
    alBuscarProducto(ev) {
        const m = this.state.w;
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
        const m = this.state.w;
        const ya = m.lineas.find((l) => l.product_id === p.id);
        if (ya) { ya.cantidad += 1; }
        else {
            m.lineas.push({
                product_id: p.id, nombre: p.nombre, clave: p.clave, unidad: p.unidad, cantidad: 1, nota: "",
                largo: p.largo, largo_unidad: p.largo_unidad, porMedida: false, medida: 0, medida_unidad: "cm",
            });
        }
        m.texto = "";
        m.resultados = [];
    }
    quitar(l) {
        const m = this.state.w;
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
    // Pedir un pedazo por su medida: el sistema calcula qué parte de la pieza es.
    alternarMedida(l) {
        l.porMedida = !l.porMedida;
        if (l.porMedida && !l.medida) l.medida = 30;
    }
    alMedida(l, ev) {
        const v = parseFloat(ev.target.value);
        l.medida = isNaN(v) || v < 0 ? 0 : v;
    }
    fraccion(l) {
        if (!l.porMedida || !l.largo) return Number(l.cantidad || 0);
        return (Number(l.medida || 0) * METROS[l.medida_unidad]) / (l.largo * METROS[l.largo_unidad]);
    }
    get pedidoValido() {
        const m = this.state.w;
        return m && m.lineas.length && m.lineas.every((l) => this.fraccion(l) > 0);
    }
    alFechaPedido(ev) {
        const m = this.state.w;
        m.fecha = ev.target.value;
        m.avisoFecha = "";
    }
    // enviar=true: va a almacén (aparece en SOLICITUDES). enviar=false: queda guardada, sin enviar.
    async guardarPedido(enviar) {
        const m = this.state.w;
        if (this.state.enviando) return;
        this.state.enviando = true;
        m.accion = enviar ? "enviar" : "guardar";
        try {
            const r = await this.orm.call(MODEL, "pedir_material", [
                m.proyecto.id, m.maq.id || false, m.fecha, m.comentario,
                m.lineas.map((l) => ({
                    product_id: l.product_id, cantidad: l.cantidad, nota: l.nota,
                    medida: l.porMedida ? l.medida : 0, medida_unidad: l.porMedida ? l.medida_unidad : "",
                })),
                Boolean(m.avisoFecha),
                m.venta ? m.venta.id : false,
                m.maq.linea || false,
                Boolean(enviar),
            ]);
            if (!r.ok && r.aviso_fecha) {
                // Fecha fuera de lo normal: se pide confirmarla antes de guardar.
                m.avisoFecha = r.aviso_fecha;
            } else {
                m.hecho = r;
                m.paso = 5;
            }
        } catch (e) { this._err(e); }
        this.state.enviando = false;
    }

    // ----------------------------------------------- surtir (almacén, guiado)
    // Un renglón a la vez, de todos los proyectos o de uno. Cada respuesta se guarda al tocar.
    async empezarSurtir(proyectoId) {
        this.state.cargando = true;
        this.state.pantalla = "surtir";
        this.state.s = {
            proyectoId: proyectoId || false, cola: [], i: 0, tengo: 0, parte: 0, falta: 0,
            parcial: false, cantidad: 0, porPasar: [],
        };
        try {
            const r = await this.orm.call(MODEL, "cola_almacen", [this.state.s.proyectoId]);
            this.state.s.cola = r.renglones;
            this.state.s.porPasar = r.por_pasar;
        } catch (e) { this._err(e); }
        this.state.cargando = false;
    }
    get actual() {
        const s = this.state.s;
        return s && s.cola[s.i];
    }
    abrirParte() {
        this.state.s.parcial = true;
        this.state.s.cantidad = 0;
    }
    cancelarParte() {
        this.state.s.parcial = false;
    }
    alParte(ev) {
        const s = this.state.s;
        let v = parseFloat(ev.target.value);
        if (isNaN(v) || v < 0) v = 0;
        if (v > this.actual.cantidad) v = this.actual.cantidad;
        s.cantidad = v;
    }
    async responder(tipo) {
        const s = this.state.s;
        const r = this.actual;
        if (!r || this.state.enviando) return;
        this.state.enviando = true;
        const almacen = tipo === "tengo" ? r.cantidad : (tipo === "falta" ? 0 : s.cantidad);
        try {
            await this.orm.call(MODEL, "decidir", [false, [{ id: r.id, almacen }]]);
            r.respuesta = tipo;
            s[tipo] += 1;
            s.parcial = false;
            s.i += 1;
            if (s.i >= s.cola.length) {
                s.porPasar = (await this.orm.call(MODEL, "cola_almacen", [s.proyectoId])).por_pasar;
            }
        } catch (e) { this._err(e); }
        this.state.enviando = false;
    }
    async regresarSurtir() {
        const s = this.state.s;
        if (!s.i || this.state.enviando) return;
        this.state.enviando = true;
        const r = s.cola[s.i - 1];
        try {
            await this.orm.call(MODEL, "decidir", [false, [{ id: r.id, almacen: null }]]);
            s[r.respuesta] -= 1;
            s.parcial = false;
            s.i -= 1;
        } catch (e) { this._err(e); }
        this.state.enviando = false;
    }
    async pasarDesdeSurtir(pp) {
        if (this.state.enviando) return;
        this.state.enviando = true;
        try {
            const r = await this.orm.call(MODEL, "pasar_a_compras", [pp.proyecto_id]);
            pp.enviado = r.folio
                ? `Solicitud ${r.folio}: ${this.pl(r.piezas, 'pieza completa', 'piezas completas')}`
                : "Alcanza con el sobrante de lo ya pedido";
        } catch (e) { this._err(e); }
        this.state.enviando = false;
    }
    async salirSurtir() {
        const s = this.state.s;
        this.state.s = null;
        if (s.proyectoId && this.state.d) {
            this.state.pantalla = "proyecto";
            await this.refrescar();
        } else {
            await this.cargarProyectos();
        }
    }

    // ------------------------------------------------------ mesa de surtido
    // Cada toque guarda de inmediato: en tableta no hay botón de «guardar».
    async decidir(renglones, almacen) {
        if (this.state.enviando) return;
        this.state.enviando = true;
        try {
            await this.orm.call(MODEL, "decidir", [
                this.state.d.proyecto.id,
                renglones.map((r) => ({ id: r.id, almacen: almacen === "todo" ? r.cantidad : almacen })),
            ]);
            await this.refrescar();
        } catch (e) { this._err(e); }
        this.state.enviando = false;
    }
    abiertos(p) {
        return p.renglones.filter((r) => r.estado === "pendiente");
    }
    abrirParcial(p, r) {
        this.state.modal = { tipo: "parcial", p, r, cantidad: r.estado === "pendiente" ? 0 : r.almacen };
    }
    alParcial(ev) {
        const m = this.state.modal;
        let v = parseFloat(ev.target.value);
        if (isNaN(v) || v < 0) v = 0;
        if (v > m.r.cantidad) v = m.r.cantidad;
        m.cantidad = v;
    }
    async guardarParcial() {
        const m = this.state.modal;
        this.state.modal = null;
        await this.decidir([m.r], m.cantidad);
    }

    // ------------------------------------------------------ pasar a compras
    confirmarEnvio() {
        this.state.modal = { tipo: "enviar" };
    }
    get porPasar() {
        return this.state.d.compras.filter((c) => c.clave === "por_pasar");
    }
    async pasarACompras() {
        if (this.state.enviando) return;
        this.state.enviando = true;
        try {
            const r = await this.orm.call(MODEL, "pasar_a_compras", [this.state.d.proyecto.id]);
            this.state.modal = null;
            const msg = r.folio
                ? `Solicitud ${r.folio} para compras: ${this.pl(r.productos, 'producto', 'productos')}, ${this.pl(r.piezas, 'pieza completa', 'piezas completas')}.`
                : "No hizo falta comprar más: alcanza con el sobrante de lo ya pedido.";
            this.notification.add(msg, { type: "success" });
            await this.refrescar();
            this.state.pestana = "compras";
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

    // ------------------------------------------ salida al cliente (refacciones)
    abrirSalida(sal) {
        const lineas = sal.lineas.map((l) => {
            const tope = Math.max(0, Math.min(l.pedido, l.hay));
            return { ...l, tope, cantidad: tope };
        });
        this.state.modal = { tipo: "cliente", sal, lineas, modo: "directa", recibe: "", paqueteria: "", guia: "" };
    }
    modoSalida(modo) {
        this.state.modal.modo = modo;
    }
    get salidaLista() {
        const m = this.state.modal;
        return this.totalEntrega > 0 && (m.modo === "directa" ? m.recibe.trim() : m.paqueteria.trim());
    }
    async entregarCliente() {
        const m = this.state.modal;
        if (this.state.enviando) return;
        this.state.enviando = true;
        try {
            const r = await this.orm.call(MODEL, "entregar_a_cliente", [
                m.sal.id, m.modo, m.recibe, m.paqueteria, m.guia,
                m.lineas.filter((l) => l.cantidad > 0).map((l) => ({ move_id: l.move_id, cantidad: l.cantidad })),
            ]);
            this.state.modal = null;
            this.notification.add(`Salida ${r.folio} registrada.` + (r.pendiente ? ` Lo que no salió quedó en ${r.pendiente}.` : ""), { type: "success" });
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
