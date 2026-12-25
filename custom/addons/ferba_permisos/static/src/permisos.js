/* FERBA · Vacaciones y permisos. Sin dependencias: corre en cualquier navegador
 * moderno y, en la fase 2, dentro de la tableta. Las reglas viven en el servidor;
 * aquí solo se ayuda a llenar y se cierra la sesion por inactividad. */
(function () {
    "use strict";

    function $(sel, raiz) { return (raiz || document).querySelector(sel); }
    function $$(sel, raiz) { return Array.prototype.slice.call((raiz || document).querySelectorAll(sel)); }
    function csrf(form) { var c = $('input[name="csrf_token"]', form || document); return c ? c.value : ""; }

    /* ---------- Cierre por inactividad ---------- */
    function inactividad() {
        var minutos = parseInt(document.body.getAttribute("data-minutos") || "0", 10);
        var salir = $("#fp-salir");
        if (!minutos || !salir) { return; }
        var limite = minutos * 60 * 1000, ultimo = Date.now();
        ["click", "keydown", "input", "touchstart", "scroll"].forEach(function (ev) {
            document.addEventListener(ev, function () { ultimo = Date.now(); }, { passive: true, capture: true });
        });
        setInterval(function () {
            if (Date.now() - ultimo >= limite) { salir.submit(); }
        }, 5000);
    }

    /* ---------- Buscar el nombre ---------- */
    function buscador() {
        var campo = $("#fp-nombre"), lista = $("#fp-sugerencias"), oculto = $("#fp-empleado");
        if (!campo || !lista || !oculto) { return; }
        var temporizador = null, ultimaConsulta = "", activo = -1;

        function cerrar() { lista.hidden = true; lista.innerHTML = ""; activo = -1; }
        function elegir(item) {
            oculto.value = item.getAttribute("data-id");
            campo.value = item.getAttribute("data-nombre");
            campo.classList.add("fp-elegido");
            cerrar();
            var nip = $("#fp-nip"); if (nip) { nip.focus(); }
        }
        function marcar(i) {
            var items = $$("li", lista);
            items.forEach(function (li, j) { li.setAttribute("aria-selected", j === i ? "true" : "false"); });
            activo = i;
        }
        function pintar(resultados) {
            lista.innerHTML = "";
            if (!resultados.length) {
                var vacio = document.createElement("li");
                vacio.textContent = "No encontramos ese nombre.";
                vacio.setAttribute("aria-disabled", "true");
                lista.appendChild(vacio);
            }
            resultados.forEach(function (r) {
                var li = document.createElement("li");
                li.setAttribute("role", "option");
                li.setAttribute("data-id", r.id);
                li.setAttribute("data-nombre", r.nombre);
                li.textContent = r.nombre;
                if (r.area) { var s = document.createElement("small"); s.textContent = r.area; li.appendChild(s); }
                li.addEventListener("mousedown", function (e) { e.preventDefault(); elegir(li); });
                lista.appendChild(li);
            });
            lista.hidden = false;
        }
        campo.addEventListener("input", function () {
            oculto.value = "";
            campo.classList.remove("fp-elegido");
            var q = campo.value.trim();
            clearTimeout(temporizador);
            if (q.replace(/\s+/g, "").length < 3) { cerrar(); return; }
            temporizador = setTimeout(function () {
                ultimaConsulta = q;
                fetch("/permisos/buscar?q=" + encodeURIComponent(q), { credentials: "same-origin" })
                    .then(function (r) { return r.json(); })
                    .then(function (d) { if (q === ultimaConsulta) { pintar(d.resultados || []); } })
                    .catch(cerrar);
            }, 250);
        });
        campo.addEventListener("keydown", function (e) {
            var items = $$('li[role="option"]', lista);
            if (e.key === "ArrowDown" && items.length) { e.preventDefault(); marcar(Math.min(activo + 1, items.length - 1)); }
            else if (e.key === "ArrowUp" && items.length) { e.preventDefault(); marcar(Math.max(activo - 1, 0)); }
            else if (e.key === "Enter" && !lista.hidden && items.length) { e.preventDefault(); elegir(items[Math.max(activo, 0)]); }
            else if (e.key === "Escape") { cerrar(); }
        });
        campo.addEventListener("blur", function () { setTimeout(cerrar, 150); });
        var form = $("#fp-form-entrar");
        form.addEventListener("submit", function (e) {
            if (!oculto.value) { e.preventDefault(); campo.focus(); campo.classList.add("fp-campo-falta"); }
        });
    }

    /* ---------- Formulario de solicitud ---------- */
    function formulario() {
        var form = $("#fp-form-nueva");
        if (!form) { return; }
        var caja = $("#fp-calculo"), boton = $("#fp-mandar"), temporizador = null, pidiendo = 0;

        function unidad() { var r = $('input[name="tipo"]:checked', form); return r ? r.getAttribute("data-unidad") : ""; }
        function documento() { var r = $('input[name="tipo"]:checked', form); return r && r.getAttribute("data-documento") === "1"; }

        /* Solo se envian los campos de la unidad del tipo elegido (los ocultos van deshabilitados). */
        function mostrar() {
            var u = unidad();
            $$("[data-ver]", form).forEach(function (bloque) {
                var ver = !!u && bloque.getAttribute("data-ver").split(" ").indexOf(u) >= 0;
                bloque.hidden = !ver;
                $$("input, select", bloque).forEach(function (c) { c.disabled = !ver; });
            });
            $$("[data-ver-documento]", form).forEach(function (b) { b.hidden = !documento(); });
        }
        function parrafo(texto) { var p = document.createElement("p"); p.textContent = texto; return p; }
        function pintar(d) {
            caja.innerHTML = "";
            var mal = !d.ok;
            (d.errores || []).forEach(function (t) { caja.appendChild(parrafo(t)); });
            if (!mal) {
                if (d.texto) { caja.appendChild(parrafo(d.texto)); }
                if (d.saldo_txt) { caja.appendChild(parrafo(d.saldo_txt)); }
                (d.avisos || []).forEach(function (t) { caja.appendChild(parrafo(t)); });
            }
            caja.classList.toggle("fp-mal", mal);
            caja.hidden = !caja.childNodes.length;
            boton.disabled = mal;
        }
        function listo() {
            var u = unidad();
            if (!u) { return false; }
            var desde = $('[data-ver]:not([hidden]) input[name="desde"]', form);
            if (!desde || !desde.value) { return false; }
            if (u === "hour") {
                return !!($('input[name="hora_desde"]', form).value && $('input[name="hora_hasta"]', form).value);
            }
            return true;
        }
        function calcular() {
            clearTimeout(temporizador);
            if (!listo()) { caja.hidden = true; boton.disabled = false; return; }
            temporizador = setTimeout(function () {
                var datos = new FormData(form);
                datos.delete("documentos");
                var n = ++pidiendo;
                fetch("/permisos/calcular", { method: "POST", body: datos, credentials: "same-origin" })
                    .then(function (r) {
                        if (r.status === 401) { window.location.href = "/permisos"; return null; }
                        return r.json();
                    })
                    .then(function (d) { if (d && n === pidiendo) { pintar(d); } })
                    .catch(function () { caja.hidden = true; boton.disabled = false; });
            }, 300);
        }
        $$('input[name="tipo"]', form).forEach(function (r) {
            r.addEventListener("change", function () { mostrar(); calcular(); });
        });
        $$('input[type="date"], input[type="time"], select', form).forEach(function (c) {
            c.addEventListener("change", calcular);
        });
        /* "Hasta" no puede quedar antes de "Desde": se acomoda solo. */
        var desdeDia = $('[data-ver~="day"] input[name="desde"]', form), hasta = $('input[name="hasta"]', form);
        if (desdeDia && hasta) {
            desdeDia.addEventListener("change", function () {
                if (!hasta.value || hasta.value < desdeDia.value) { hasta.value = desdeDia.value; }
                hasta.min = desdeDia.value;
            });
        }
        form.addEventListener("submit", function (e) {
            var archivos = $('input[name="documentos"]', form);
            var max = parseInt(form.getAttribute("data-max-mb") || "8", 10) * 1024 * 1024;
            if (archivos && archivos.files) {
                if (archivos.files.length > 3) { e.preventDefault(); alert("Sube hasta 3 documentos."); return; }
                for (var i = 0; i < archivos.files.length; i++) {
                    if (archivos.files[i].size > max) { e.preventDefault(); alert('"' + archivos.files[i].name + '" pesa demasiado.'); return; }
                }
            }
            if (boton.getAttribute("data-enviando")) { e.preventDefault(); return; }
            boton.setAttribute("data-enviando", "1");
            boton.disabled = true;
            boton.textContent = "Enviando…";
        });
        mostrar();
        calcular();
    }

    /* ---------- Confirmaciones ---------- */
    function confirmaciones() {
        $$("form[data-confirmar]").forEach(function (f) {
            f.addEventListener("submit", function (e) {
                if (!window.confirm(f.getAttribute("data-confirmar"))) { e.preventDefault(); }
            });
        });
    }

    document.addEventListener("DOMContentLoaded", function () {
        inactividad();
        buscador();
        formulario();
        confirmaciones();
    });
})();
