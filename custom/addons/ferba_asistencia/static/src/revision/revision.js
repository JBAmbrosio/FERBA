/** @odoo-module **/

// Revision de asistencia: lo que RH tiene que arreglar antes del corte, y el
// corte de la semana. Sin indicadores: solo casos con su boton.

import { Component, onWillStart, useState } from "@odoo/owl";
import { registry } from "@web/core/registry";
import { useService } from "@web/core/utils/hooks";
import { ConfirmationDialog } from "@web/core/confirmation_dialog/confirmation_dialog";

const M = "ferba.asistencia.revision";

export class FerbaAsistenciaRevision extends Component {
    static template = "ferba_asistencia.Revision";
    static props = ["*"];

    setup() {
        this.orm = useService("orm");
        this.action = useService("action");
        this.dialog = useService("dialog");
        this.notification = useService("notification");
        const ctx = (this.props.action && this.props.action.context) || {};
        this.state = useState({
            tab: ctx.ferba_tab || "revisar",
            cargando: true,
            datos: null,
            semana: null,
            cargandoSemana: false,
            config: null,
            buscar: "",
            ocupado: {},
            abierto: {},
            antes: null,
        });
        // Una tras otra: las dos regeneran los dias de la semana.
        onWillStart(async () => {
            await this.cargar();
            await this.cargarSemana();
            await this.cargarConfig();
        });
    }

    // ------------------------------------------------------------ carga
    async cargar() {
        const d = await this.orm.call(M, "revision_datos", []);
        for (const r of d.sin_salida) {
            r.fueSalida = r.tarde;
            this._ajustaSinSalida(r);
        }
        for (const r of d.largas) {
            r.entrada_in = r.entrada;
            r.salida_in = r.salida;
        }
        for (const r of d.no_checo) {
            r.entrada_in = r.entrada_sug;
            r.salida_in = r.salida_sug;
            r.nota = "";
        }
        this.state.datos = d;
        this.state.cargando = false;
    }

    async cargarSemana(inicio = false) {
        this.state.cargandoSemana = true;
        try {
            this.state.semana = await this.orm.call(M, "revision_semana", [inicio || false]);
        } finally {
            this.state.cargandoSemana = false;
        }
    }

    async cargarConfig() {
        this.state.config = await this.orm.call(M, "revision_config", []);
    }

    async refrescar() {
        await this.cargar();
        await this.cargarSemana(this.state.semana && this.state.semana.inicio);
        await this.cargarConfig();
    }

    irTab(tab) {
        this.state.tab = tab;
    }

    get total() {
        return this.state.datos ? this.state.datos.total : 0;
    }

    // Ejecuta una accion de un renglon: lo marca ocupado, avisa y recarga.
    async _hacer(clave, fn, aviso) {
        if (this.state.ocupado[clave]) {
            return;
        }
        this.state.ocupado[clave] = true;
        try {
            await fn();
            delete this.state.abierto[clave];
            if (aviso) {
                this.notification.add(aviso, { type: "success" });
            }
            await this.refrescar();
        } finally {
            delete this.state.ocupado[clave];
        }
    }

    abrir(clave, que) {
        this.state.abierto[clave] = this.state.abierto[clave] === que ? false : que;
    }

    // ------------------------------------------------------------ sin salida
    _ajustaSinSalida(r) {
        if (r.fueSalida) {
            // La marca que quedo fue la salida: no checo al llegar.
            r.entrada_in = r.entrada_sug;
            r.salida_in = r.entrada;
        } else {
            r.entrada_in = r.entrada;
            r.salida_in = r.salida_sug > r.entrada ? r.salida_sug : "";
        }
    }

    toggleFueSalida(r) {
        r.fueSalida = !r.fueSalida;
        this._ajustaSinSalida(r);
    }

    guardarMarca(r) {
        if (!r.entrada_in || !r.salida_in) {
            this.notification.add("Pon la hora de entrada y la de salida.", { type: "warning" });
            return;
        }
        return this._hacer(r.clave,
            () => this.orm.call(M, "revision_cerrar_marca", [r.id, r.entrada_in, r.salida_in]),
            `${r.empleado}: listo.`);
    }

    estaBien(clave, ids, nombre) {
        return this._hacer(clave, () => this.orm.call(M, "revision_esta_bien", [ids]),
            `${nombre}: queda como está.`);
    }

    // ------------------------------------------------------------ al reves
    async acomodar(c) {
        if (this.state.abierto[c.clave] === "acomodar") {
            this.state.abierto[c.clave] = false;
            return;
        }
        this.state.ocupado[c.clave] = true;
        try {
            const p = await this.orm.call(M, "revision_propuesta_cadena", [c.att_ids]);
            c.propuesta = p;
            this.state.abierto[c.clave] = "acomodar";
        } finally {
            delete this.state.ocupado[c.clave];
        }
    }

    quitarPar(dia, i) {
        dia.pares.splice(i, 1);
    }

    aplicarCadena(c) {
        const p = c.propuesta;
        for (const dia of p.dias) {
            for (const par of dia.pares) {
                if (!par.entrada || (!par.salida && !dia.hoy)) {
                    this.notification.add(`Falta una hora el ${dia.dia_txt}.`, { type: "warning" });
                    return;
                }
            }
        }
        const dias = p.dias.map((d) => ({
            fecha: d.fecha,
            pares: d.pares.map((x) => ({ entrada: x.entrada, salida: x.salida || "" })),
        }));
        return this._hacer(c.clave,
            () => this.orm.call(M, "revision_aplicar_cadena", [p.att_ids, p.juego_ids, dias]),
            `${c.empleado}: marcas acomodadas.`);
    }

    // ------------------------------------------------------------ no checo
    registrarDia(r) {
        if (!r.entrada_in || !r.salida_in) {
            this.notification.add("Pon la hora de entrada y la de salida.", { type: "warning" });
            return;
        }
        return this._hacer(r.clave,
            () => this.orm.call(M, "revision_registrar_dia", [r.id, r.entrada_in, r.salida_in]),
            `${r.empleado}: horas registradas.`);
    }

    falta(r) {
        return this._hacer(r.clave,
            () => this.orm.call(M, "revision_marcar_dia", [r.id, "falta", ""]),
            `${r.empleado}: falta el ${r.dia_txt}.`);
    }

    justificar(r) {
        if (!(r.nota || "").trim()) {
            this.notification.add("Escribe el motivo.", { type: "warning" });
            return;
        }
        return this._hacer(r.clave,
            () => this.orm.call(M, "revision_marcar_dia", [r.id, "justificada", r.nota]),
            `${r.empleado}: día justificado.`);
    }

    // ------------------------------------------------------------ quien checa
    quienCheca(q, checa) {
        return this._hacer(q.clave,
            () => this.orm.call(M, "revision_quien_checa", [q.id, checa]),
            checa ? `${q.empleado} debe checar.` : `${q.empleado} pasa a «No usan el checador» (Configuración).`);
    }

    // ------------------------------------------------------------ configuracion
    // Sin acentos ni mayusculas: "jose" encuentra "José".
    _norm(t) {
        return (t || "").normalize("NFD").replace(/[̀-ͯ]/g, "").toLowerCase().trim();
    }

    get candidatos() {
        const c = this.state.config;
        const q = this._norm(this.state.buscar);
        if (!c || !q) {
            return [];
        }
        const partes = q.split(/\s+/);
        const porNombre = (e) => partes.every((p) => this._norm(e.nombre).includes(p));
        // Tambien encuentra por puesto o area ("ventas"), pero el nombre va primero.
        return c.checan
            .filter((e) => {
                const n = this._norm(`${e.nombre} ${e.puesto} ${e.depto}`);
                return partes.every((p) => n.includes(p));
            })
            .sort((a, b) => Number(porNombre(b)) - Number(porNombre(a)))
            .slice(0, 8);
    }

    noUsaChecador(e) {
        return this._hacer(`cfg${e.id}`,
            async () => {
                await this.orm.call(M, "revision_no_usa_checador", [[e.id], true]);
                this.state.buscar = "";
            },
            `${e.nombre} ya no sale en la revisión.`);
    }

    vuelveAChecar(e) {
        return this._hacer(`cfg${e.id}`,
            () => this.orm.call(M, "revision_no_usa_checador", [[e.id], false]),
            `${e.nombre} vuelve a salir en la revisión.`);
    }

    // ------------------------------------------------------------ semana
    irSemana(inicio) {
        this.state.antes = null;
        return this.cargarSemana(inicio);
    }

    clicCelda(fila, c) {
        if (c.cls === "pend") {
            this.irTab("revisar");
            return;
        }
        if (c.antes) {
            return this.abrirAntes(fila, c);
        }
        const s = this.state.semana;
        if (!c.dia_id || (s && (s.aprobada || s.consulta))) {
            return;
        }
        const que = c.txt === "F" ? "la falta" : "la justificación";
        this.dialog.add(ConfirmationDialog, {
            title: "Quitar",
            body: `¿Quitar ${que} de ${fila.empleado}? El día vuelve a «Por revisar».`,
            confirmLabel: "Quitar",
            confirm: () => this._hacer(`d${c.dia_id}`,
                () => this.orm.call(M, "revision_deshacer_dia", [c.dia_id])),
            cancel: () => {},
        });
    }

    // ------------------------------------------------------------ llego antes de su hora
    // Las horas cuentan desde la entrada de su horario; lo de antes solo si RH lo autoriza.
    _fmtHoras(h) {
        const m = Math.round((h || 0) * 60);
        return `${Math.floor(m / 60)}:${String(m % 60).padStart(2, "0")}`;
    }

    // "1:10" o "1.5" -> horas; lo que no se entienda -> null.
    _leeHoras(t) {
        t = (t || "").trim();
        let m = t.match(/^(\d{1,2}):(\d{1,2})$/);
        if (m && Number(m[2]) < 60) {
            return Number(m[1]) + Number(m[2]) / 60;
        }
        m = t.match(/^\d+(?:[.,]\d+)?$/);
        return m ? parseFloat(t.replace(",", ".")) : null;
    }

    async abrirAntes(fila, c) {
        const id = c.antes.dia_id;
        if (this.state.antes && this.state.antes.dia_id === id) {
            this.state.antes = null;
            return;
        }
        const d = await this.orm.call(M, "revision_antes", [id]);
        d.emp_id = fila.emp_id;
        d.horas_in = this._fmtHoras(d.aut_h || d.antes_h);
        d.nota_in = d.nota || "";
        this.state.antes = d;
    }

    cerrarAntes() {
        this.state.antes = null;
    }

    get antesEditable() {
        const s = this.state.semana;
        const a = this.state.antes;
        return Boolean(a && !a.bloqueada && s && !s.aprobada && !s.consulta);
    }

    get antesOtrosDias() {
        const a = this.state.antes;
        return Boolean(a && a.semana_pend_ids.some((id) => id !== a.dia_id));
    }

    _autorizarAntes(ids, horas, aviso) {
        const a = this.state.antes;
        return this._hacer(`antes${a.dia_id}`, async () => {
            await this.orm.call(M, "revision_antes_autorizar", [ids, horas, a.nota_in || ""]);
            this.state.antes = null;
        }, aviso);
    }

    antesTodo() {
        const a = this.state.antes;
        return this._autorizarAntes([a.dia_id], false,
            `${a.empleado}: cuentan las ${a.antes_txt} antes de su hora.`);
    }

    antesNada() {
        const a = this.state.antes;
        return this._autorizarAntes([a.dia_id], 0,
            `${a.empleado}: lo de antes de su hora no cuenta.`);
    }

    antesGuardar() {
        const a = this.state.antes;
        const h = this._leeHoras(a.horas_in);
        if (h === null) {
            this.notification.add("Escribe las horas como 1:10.", { type: "warning" });
            return;
        }
        if (h > a.antes_h + 1 / 120) {
            this.notification.add(`Llegó ${a.antes_txt} antes: no se puede autorizar más que eso.`,
                { type: "warning" });
            return;
        }
        return this._autorizarAntes([a.dia_id], h,
            `${a.empleado}: cuentan ${this._fmtHoras(h)} de las ${a.antes_txt} antes de su hora.`);
    }

    antesSemana() {
        const a = this.state.antes;
        return this._autorizarAntes(a.semana_pend_ids, false,
            `${a.empleado}: cuenta todo lo de antes de su hora en la semana (${a.semana_pend_txt}).`);
    }

    aprobar() {
        const s = this.state.semana;
        this.dialog.add(ConfirmationDialog, {
            title: "Aprobar semana",
            body: `${s.titulo}: las marcas de esos días quedan cerradas con candado y la semana lista para imprimir. ¿Aprobar?`,
            confirmLabel: "Aprobar",
            confirm: () => this._hacer("semana",
                () => this.orm.call(M, "revision_aprobar_semana", [s.inicio]),
                "Semana aprobada."),
            cancel: () => {},
        });
    }

    reabrir() {
        const s = this.state.semana;
        this.dialog.add(ConfirmationDialog, {
            title: "Reabrir semana",
            body: `${s.titulo}: se quita el candado para poder corregir. ¿Reabrir?`,
            confirmLabel: "Reabrir",
            confirm: () => this._hacer("semana",
                () => this.orm.call(M, "revision_reabrir_semana", [s.inicio]),
                "Semana reabierta."),
            cancel: () => {},
        });
    }

    async imprimir() {
        const act = await this.orm.call(M, "revision_imprimir_semana", [this.state.semana.inicio]);
        await this.action.doAction(act);
    }

    // El mismo cierre en Excel: el servidor arma el archivo y aqui se descarga.
    async excel() {
        if (this.state.ocupado.excel) {
            return;
        }
        this.state.ocupado.excel = true;
        try {
            const r = await this.orm.call(M, "revision_excel_semana", [this.state.semana.inicio]);
            const bin = atob(r.datos);
            const bytes = new Uint8Array(bin.length);
            for (let i = 0; i < bin.length; i++) {
                bytes[i] = bin.charCodeAt(i);
            }
            const url = URL.createObjectURL(new Blob([bytes], {
                type: "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            }));
            const a = document.createElement("a");
            a.href = url;
            a.download = r.nombre;
            document.body.appendChild(a);
            a.click();
            a.remove();
            setTimeout(() => URL.revokeObjectURL(url), 1000);
        } finally {
            delete this.state.ocupado.excel;
        }
    }

    get bloqueoAprobar() {
        const s = this.state.semana;
        if (!s || s.aprobada || s.consulta) {
            return "";
        }
        if (!s.terminada) {
            return "La semana todavía no termina.";
        }
        if (s.pendientes) {
            return `Faltan ${s.pendientes} casos de esta semana en «Por revisar».`;
        }
        if (s.dudosos) {
            return `Falta decidir si ${s.dudosos} personas deben checar.`;
        }
        return "";
    }
}

registry.category("actions").add("ferba_asistencia_revision", FerbaAsistenciaRevision);
