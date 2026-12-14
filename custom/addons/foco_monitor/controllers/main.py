import base64
import csv
import io
import json
import logging
from datetime import datetime, time as _time, timedelta

import time

import psycopg2
import pytz
from markupsafe import escape
from psycopg2 import errorcodes

from odoo import SUPERUSER_ID, api, fields, http
from odoo.exceptions import AccessError, UserError
from odoo.http import content_disposition, request
from odoo.modules.registry import Registry

_logger = logging.getLogger(__name__)

# Lo mismo que Odoo reintenta en las llamadas RPC (service/model.py). Los
# controladores `type='http'` NO lo traen de serie, y aqui dos procesos del
# mismo equipo escriben la misma fila de foco_computer casi a la vez: el
# agente en /foco/ingest (presencia, ultima senal) y el servicio en
# /foco/policy (latido de verificacion). Medido el 8-oct-2026 en FbC208LGV:
# "could not serialize access due to concurrent update" dos envios seguidos,
# a la misma hora exacta que su /foco/policy; el tercero paso.
_PG_REINTENTAR = (errorcodes.LOCK_NOT_AVAILABLE, errorcodes.SERIALIZATION_FAILURE,
                  errorcodes.DEADLOCK_DETECTED)
# Ademas de los que se reintentan: la transaccion ya abortada por uno de ellos.
_PG_NO_SE_TRAGA = _PG_REINTENTAR + (errorcodes.IN_FAILED_SQL_TRANSACTION,)


def _reintentando(fn, intentos=3):
    """Corre `fn`; si la base rechaza la transaccion por concurrencia, la
    deshace entera y la vuelve a correr desde cero. Las rutas que lo usan son
    idempotentes (upsert del uso, eventos deduplicados, latidos)."""
    for intento in range(intentos):
        try:
            return fn()
        except psycopg2.OperationalError as e:
            if e.pgcode not in _PG_REINTENTAR or intento == intentos - 1:
                raise
            request.env.cr.rollback()
            if hasattr(request.env, 'reset'):
                request.env.reset()
            _logger.info('Foco: reintento %d por concurrencia (%s)', intento + 1, e.pgcode)
            time.sleep(0.2 * (intento + 1))


def _no_se_traga(e):
    """True si `e` NO se puede atrapar dentro del envio y seguir como si nada.

    Un choque de concurrencia salta al vaciar lo pendiente ANTES del SAVEPOINT
    (el envio del agente y el reporte del servicio escriben la misma fila del
    equipo en el mismo segundo) y aborta la transaccion ENTERA. Tragarselo
    dejaba la transaccion muerta: todo lo que seguia fallaba con «current
    transaction is aborted» y el envio acababa en 500 sin reintento, porque el
    error que llegaba a `_reintentando` ya no era el de concurrencia
    (FbT218LIM, 15-oct-2026: 4 de 10 envios). Hay que dejarlo subir para que
    `_reintentando` deshaga todo y repita desde cero."""
    while e is not None:
        if isinstance(e, psycopg2.Error) and e.pgcode in _PG_NO_SE_TRAGA:
            return True
        e = e.__cause__ or e.__context__
    return False


def _tomy_texto_a_html(texto):
    """El texto plano de Tomy (parrafos, guiones, **negritas**) como HTML
    escapado. Misma regla que el panel, para que impreso se vea igual."""
    import re
    html, parrafo, en_lista = [], [], False

    def inline(s):
        return re.sub(r'\*\*(.+?)\*\*', r'<b>\1</b>', str(escape(s)))

    def cerrar_p():
        if parrafo:
            html.append('<p>%s</p>' % '<br/>'.join(parrafo))
            parrafo.clear()

    def cerrar_l():
        nonlocal en_lista
        if en_lista:
            html.append('</ul>')
            en_lista = False

    for linea in (texto or '').splitlines():
        t = linea.strip()
        if not t:
            cerrar_p()
            cerrar_l()
            continue
        m = re.match(r'^(?:[-*•]|\d+[.)])\s+(.*)$', t)
        if m:
            cerrar_p()
            if not en_lista:
                html.append('<ul>')
                en_lista = True
            html.append('<li>%s</li>' % inline(m.group(1)))
            continue
        h = re.match(r'^#{1,4}\s+(.*)$', t)
        if h:
            cerrar_p()
            cerrar_l()
            html.append('<h3>%s</h3>' % inline(h.group(1)))
            continue
        cerrar_l()
        parrafo.append(inline(t))
    cerrar_p()
    cerrar_l()
    return ''.join(html)


def _sec_to_h(v):
    try:
        return float(v) / 3600.0
    except (TypeError, ValueError):
        return 0.0


def _int(v):
    try:
        return int(v)
    except (TypeError, ValueError):
        return 0


def _sin_nul(v):
    """Quita el caracter NUL (0x00) de todo texto del envio.

    PostgreSQL no admite 0x00 en un texto y psycopg2 rechaza la consulta
    completa: un solo binario con NUL en su descripcion de version (paso con
    el primer envio del equipo de Isaura) tumbaba el envio entero con 500, y
    como el agente reintenta el mismo lote, ese equipo no volvia a reportar.
    Se limpia aqui, al leer, para cubrir apps, sitios, documentos, huecos y
    eventos de una vez y sin reinstalar agentes.
    """
    if isinstance(v, str):
        return v.replace('\x00', '')
    if isinstance(v, dict):
        return {_sin_nul(k): _sin_nul(x) for k, x in v.items()}
    if isinstance(v, list):
        return [_sin_nul(x) for x in v]
    return v


class FocoController(http.Controller):

    def _con_empresa(self, rec, empleado=None):
        """Foco es por empresa (15-oct-2026): lo que pida un equipo o un
        telefono se atiende con la configuracion de la EMPRESA DE SU EMPLEADO.
        Se fija en el entorno de toda la peticion (contexto `foco_company_id`),
        asi cualquier `get_settings()` que corra despues -aunque viva lejos de
        aqui- lee la de esa empresa y no la del usuario publico."""
        try:
            emp = empleado if empleado is not None else (rec.sudo().employee_id if rec else False)
            cid = emp.sudo().company_id.id if emp else False
        except Exception:
            cid = False
        if not cid:
            return rec
        request.update_env(context=dict(request.env.context, foco_company_id=cid))
        return rec.with_context(foco_company_id=cid) if rec else rec

    def _auth(self):
        key = request.httprequest.headers.get('X-Foco-Key')
        return self._con_empresa(request.env['foco.computer']._authenticate(key))

    def _body(self):
        try:
            return _sin_nul(json.loads(request.httprequest.get_data() or b'{}'))
        except ValueError:
            return None

    def _check_day_totals(self, computer, fechas):
        """Un dia no puede tener mas primer plano que tiempo transcurrido.

        Devuelve los avisos en vez de escribirlos: en un mismo envio pueden
        saltar varias anomalias y `integrity_alert` es un solo campo. Quien
        llama las junta y las guarda de una vez.
        """
        avisos = []
        if not fechas:
            return avisos
        Usage = request.env['foco.usage'].sudo()
        Settings = request.env['foco.settings'].sudo()
        tz = Settings._tzinfo_for(computer.employee_id, computer)
        ahora = pytz.UTC.localize(datetime.utcnow()).astimezone(tz)
        for fecha in fechas:
            d = fields.Date.to_date(fecha)
            if not d:
                continue
            if d > ahora.date():
                avisos.append("Datos fechados en el FUTURO (%s)" % d)
                continue
            # Para hoy, el tope es lo transcurrido desde medianoche.
            tope = (ahora - tz.localize(datetime.combine(d, _time(0, 0)))
                    ).total_seconds() / 3600.0 if d == ahora.date() else 24.0
            filas = Usage.search([('computer_id', '=', computer.id),
                                  ('date', '=', d)])
            total = sum((r.fg_active or 0) + (r.fg_idle or 0) for r in filas)
            # 10% de holgura: relojes, DST y redondeos no son manipulacion.
            if total > tope * 1.10 + 0.25:
                avisos.append("Totales imposibles el %s: %.1f h de primer plano "
                              "contra %.1f h transcurridas" % (d, total, tope))
        return avisos

    @http.route('/foco/ingest', type='http', auth='public',
                methods=['POST'], csrf=False)
    def ingest(self, **kw):
        return _reintentando(lambda: self._ingest(**kw))

    def _ingest(self, **kw):
        computer = self._auth()
        if not computer:
            return request.make_json_response({'error': 'unauthorized'}, status=401)
        data = self._body()
        if data is None:
            return request.make_json_response({'error': 'bad_json'}, status=400)

        App = request.env['foco.app'].sudo()
        Site = request.env['foco.site'].sudo()
        WaGroup = request.env['foco.whatsapp.group'].sudo()
        Usage = request.env['foco.usage'].sudo()

        info = data.get('computer') or {}
        # Este envio ENTRO: se acaba la racha de fallos que el equipo venia
        # contando en el sondeo (ver `_estado_envio`).
        vals = {'last_seen': fields.Datetime.now(), 'push_ok_at': fields.Datetime.now()}
        if computer.push_fails or computer.push_error:
            vals.update({'push_fails': 0, 'push_error': False, 'push_error_since': False})
        Comp = request.env['foco.computer'].sudo()
        Review = request.env['foco.call.review'].sudo()

        # Todas las anomalias de ESTE envio, en orden de CAUSA a consecuencia.
        # Escribirlas una por una hacia que la ultima pisara a las anteriores, y
        # el caso mas probable es el peor: borrar la base local hace que los
        # totales bajen, asi que el admin veia "totales que bajaron" -la
        # consecuencia- en lugar de "la base se borro", que explica todo lo demas.
        anomalias = []

        # --- INTEGRIDAD 4: la clave, usada desde otro equipo ----------------
        # La api_key vive en claro dentro de la base local del agente, en una
        # carpeta donde el usuario escribe. Quien la saque puede fabricar
        # envios desde cualquier maquina. Atarla al equipo con el que se
        # enrolo no impide el robo -nada en el lado del cliente puede- pero lo
        # vuelve VISIBLE, que hoy no pasaba.
        #
        # Se marca, no se rechaza: un equipo renombrado o un empleado que
        # cambia de sesion de Windows son casos legitimos, y perder su dato
        # seria peor que revisarlo.
        for campo, clave, etiqueta in (('name', 'name', 'el nombre del equipo'),
                                       ('windows_user', 'user', 'el usuario de Windows')):
            actual = computer[campo]
            llega = (info.get(clave) or '').strip()
            if actual and llega and llega != actual:
                anomalias.append("La api_key llego desde otro equipo: %s paso "
                                 "de '%s' a '%s'" % (etiqueta, actual, llega))
        if info.get('name') and not computer.name:
            vals['name'] = info['name']
        if info.get('user') and not computer.windows_user:
            vals['windows_user'] = info['user']

        # --- INTEGRIDAD 5: la base local, recreada -------------------------
        huella = (info.get('db_id') or '').strip()[:64]
        if huella:
            if computer.agent_db_id and huella != computer.agent_db_id:
                anomalias.append("La base local del agente se borro o se "
                                 "reemplazo (huella %s -> %s)"
                                 % (computer.agent_db_id, huella))
            if huella != computer.agent_db_id:
                vals['agent_db_id'] = huella
        if info.get('utc_offset_min') is not None:
            try:
                vals['utc_offset_min'] = int(info['utc_offset_min'])
            except (TypeError, ValueError):
                pass
        # Version instalada, si el agente la reporta (desde 2026.09.25).
        if info.get('version'):
            vals['agent_version'] = str(info['version'])[:32]
        if info.get('version_code') is not None:
            try:
                vals['agent_version_code'] = int(info['version_code'])
            except (TypeError, ValueError):
                pass
        # Si el usuario de la sesion es administrador local (desde 2026.09.28).
        # Es la condicion de la que depende todo lo demas: puede parar el
        # servicio y quitar la politica. Se muestra por equipo, no se actua.
        if info.get('is_admin') is not None:
            vals['user_is_admin'] = bool(info['is_admin'])
        # Estado del SERVICIO del equipo, que el agente lee de su archivo. Solo
        # diagnostico: no toca policy_version ni policy_verified_at (ver el
        # comentario de `service_state` en foco.computer).
        servicio = data.get('servicio')
        if isinstance(servicio, dict):
            vals.update({
                'service_state': str(servicio.get('fase') or '')[:40] or False,
                'service_detail': str(servicio.get('detalle') or '')[:240] or False,
                'service_at': request.env['foco.event']._parse_utc(servicio.get('at')) or False,
                'service_same_folder': bool(servicio.get('misma_carpeta')),
                'service_reported_at': fields.Datetime.now(),
            })
        computer.sudo().write(vals)

        # --- INTEGRIDAD 1: reloj del equipo ---------------------------------
        # Si el agente dice una hora muy distinta a la del servidor, TODOS sus
        # timestamps (ausencias incluidas) dejan de ser confiables.
        if info.get('client_utc'):
            try:
                ct = datetime.fromisoformat(str(info['client_utc']))
                desfase = abs((datetime.utcnow() - ct).total_seconds())
                if desfase > 600:
                    anomalias.append("Reloj del equipo desfasado %d min "
                                     "respecto al servidor" % (desfase / 60))
            except (TypeError, ValueError):
                pass

        estados = dict(Usage._fields['host_status'].selection)
        fechas = set()
        stored = 0
        # Dentro de un mismo dia los contadores solo SUBEN: son totales
        # acumulados. Una bajada significa que alguien edito la base local o
        # restauro un respaldo. Se recoge aqui y se avisa UNA vez por envio,
        # no una por renglon, para que veinte apps no generen veinte alertas.
        bajadas = []
        ACUMULADOS = ('fg_active', 'fg_idle', 'background', 'call_hours',
                      'injected_hours', 'call_noinput_hours', 'injected_tool_hours',
                      'nokey_hours', 'keys_count', 'mouse_events', 'positions_count',
                      'static_hours')

        def _entero(v):
            try:
                return max(0, int(v or 0))
            except (TypeError, ValueError):
                return 0

        for s in (data.get('samples') or []):
            app = App._get_or_create(s.get('exe'), s.get('name'), s.get('product'),
                                     s.get('company'))
            if not app:
                continue
            date = s.get('date') or fields.Date.context_today(Usage)
            # El sitio va EN LA LLAVE: sin el, varias pestanas del mismo
            # navegador se escribirian sobre el mismo renglon y ganaria la
            # ultima, perdiendo el desglose.
            host = (s.get('host') or '')[:255]
            # Dentro o fuera de la jornada. Va EN LA LLAVE: si fuera una columna
            # mas, el mismo renglon se reescribiria con el ultimo valor y se
            # perderia justo la particion que se quiere poder reconocer.
            turno = 'off' if s.get('shift') == 'off' else 'in'
            # El ARCHIVO abierto, tambien en la llave y por la misma razon que
            # el sitio: si fuera una columna, todo Excel caeria en un renglon y
            # solo se sabria el ultimo archivo del dia. Solo llega con algo si
            # el admin habilito esa app; para las demas el agente ni lo extrae.
            documento = (s.get('document') or '')[:200]
            # El rato de una llamada de WhatsApp analizada, tambien en la llave:
            # el veredicto de esa llamada pesa sobre ESE rato, no sobre el dia.
            call_ref = (s.get('call_ref') or '')[:64]
            status = s.get('host_status')
            if status not in estados:
                status = 'not_browser'
            fga, fgi, bg = (_sec_to_h(s.get('fg_active')),
                            _sec_to_h(s.get('fg_idle')),
                            _sec_to_h(s.get('background')))
            # INTEGRIDAD 2: los subconjuntos no pueden exceder al total del que
            # forman parte. Se acotan aqui: un foco.db manipulado no va a meter
            # numeros imposibles a la base.
            call_h = min(_sec_to_h(s.get('call_secs')), fga)
            iny_h = min(_sec_to_h(s.get('injected_secs')), fga)
            cni_h = min(_sec_to_h(s.get('call_noinput_secs')), call_h)
            # Nivel de actividad (agente 2026.09.28): tambien subconjuntos del
            # tiempo activo, y tambien acotados.
            tool_h = min(_sec_to_h(s.get('injected_tool_secs')), fga)
            nokey_h = min(_sec_to_h(s.get('nokey_secs')), fga)
            static_h = min(_sec_to_h(s.get('static_secs')), fga)
            # El sitio se cataloga como entidad propia: es lo que permite
            # clasificarlo y que pese distinto que la app que lo muestra.
            site = Site._get_or_create(host) if host else Site.browse()
            # El grupo/chat de WhatsApp abierto, cuando el renglon es WhatsApp
            # (Web: host web.whatsapp.com; escritorio: la app ES WhatsApp). El
            # nombre viaja en `document`. Su categoria mandara sobre la de la app,
            # como el sitio sobre el navegador (requisito Francesco 9-oct-2026).
            wa = WaGroup.resolver_desde_uso(app, host, documento)
            usage = Usage.search([
                ('computer_id', '=', computer.id),
                ('app_id', '=', app.id),
                ('date', '=', date),
                ('host', '=', host),
                ('shift', '=', turno),
                ('document', '=', documento),
                ('call_ref', '=', call_ref)], limit=1)
            campos = {'fg_active': fga, 'fg_idle': fgi, 'background': bg,
                      'host_status': status, 'call_hours': call_h,
                      'injected_hours': iny_h, 'call_noinput_hours': cni_h,
                      'injected_tool_hours': tool_h, 'nokey_hours': nokey_h,
                      'static_hours': static_h,
                      # Con que version se midio: el significado de las columnas
                      # nuevas depende de ella (ver foco.usage.agent_code).
                      'agent_code': _entero(info.get('version_code')),
                      'keys_count': _entero(s.get('keys')),
                      'mouse_events': _entero(s.get('mouse_events')),
                      'positions_count': _entero(s.get('positions')),
                      'site_id': site.id or False,
                      'wa_group_id': wa.id or False}
            if call_ref:
                llamada = Review._buscar(computer, call_ref)
                if llamada:
                    campos['call_id'] = llamada.id
            if usage:
                # Se conserva el valor MAYOR. El agente manda totales absolutos
                # del dia, asi que el mas alto es el que de verdad se midio;
                # aceptar la bajada seria dejar que el equipo borre lo que ya
                # habia reportado.
                for campo in ACUMULADOS:
                    previo = usage[campo] or 0.0
                    if campos.get(campo, 0.0) + 0.0001 < previo:
                        bajadas.append((app.display_name, campo,
                                        previo, campos[campo]))
                        campos[campo] = previo
                usage.write(campos)
            else:
                campos.update({'computer_id': computer.id, 'app_id': app.id,
                               'date': date, 'host': host, 'shift': turno,
                               'document': documento, 'call_ref': call_ref})
                Usage.create(campos)
            fechas.add(date)
            stored += 1

        if bajadas:
            peor = max(bajadas, key=lambda b: b[2] - b[3])
            anomalias.append("Totales que BAJARON en %d renglon(es); se "
                             "conservo el mayor. El peor: %s %s de %.4f h a "
                             "%.4f h" % (len(bajadas), peor[0], peor[1],
                                         peor[2], peor[3]))

        # --- INTEGRIDAD 3: totales imposibles -------------------------------
        # Solo UNA app esta en primer plano a la vez, asi que la suma de
        # (fg_active + fg_idle) de un dia no puede exceder el tiempo
        # transcurrido. Si lo excede, el foco.db fue manipulado.
        anomalias += self._check_day_totals(computer, fechas)
        if anomalias:
            Comp.note_integrity(computer, " | ".join(anomalias))

        Absence = request.env['foco.absence'].sudo()
        gaps_stored = Absence.record_gaps(computer, data.get('gaps') or [])

        # --- pausas cortas y actividad del dia (agente 2026.10.14) -----------
        # Lo que el tablero llamaba "sin actividad" sin poder decir cuando. Cada
        # uno en su savepoint: un renglon raro no puede tumbar el envio del uso.
        # Sin `pausas_stored` el agente las reintenta, que es lo correcto.
        pausas_stored = actividad_stored = None
        try:
            with request.env.cr.savepoint():
                pausas_stored = request.env['foco.pausa'].sudo().record_pausas(
                    computer, data.get('pausas') or [])
        except Exception as e:
            if _no_se_traga(e):
                raise
            _logger.exception('Foco: pausas de %s', computer.id)
        try:
            with request.env.cr.savepoint():
                actividad_stored = request.env['foco.actividad'].sudo().record_actividad(
                    computer, data.get('actividad') or [])
        except Exception as e:
            if _no_se_traga(e):
                raise
            _logger.exception('Foco: actividad de %s', computer.id)

        # --- que le paso al EQUIPO ------------------------------------------
        # Es lo que le pone causa a los huecos: sin esto, "apago y se fue" y
        # "el agente murio a media tarde" son el mismo renglon vacio.
        Event = request.env['foco.event'].sudo()
        # Mismo cuidado que en /foco/policy: un evento repetido dentro del lote
        # no puede tumbar el envio del uso. Sin `events_stored` en la respuesta
        # el agente reintenta los eventos mas tarde, que es lo correcto.
        try:
            with request.env.cr.savepoint():
                events_stored = Event.record_events(computer, data.get('events') or [])
        except Exception as e:
            if _no_se_traga(e):
                raise
            _logger.exception('Foco: eventos de %s', computer.id)
            events_stored = None

        # --- pestañas abiertas (camino 1) -----------------------------------
        # Los TITULOS de todas las pestañas del navegador. Se guardan como filas
        # por clasificar; la IA corre en un cron, no aqui. Nunca tumba el ingest:
        # un fallo aqui haria que el agente reintentara el lote sin fin.
        try:
            with request.env.cr.savepoint():
                tabs_stored = request.env['foco.tab.review'].sudo().ingest_tabs(
                    computer, data.get('tabs') or [], data.get('tab_hosts') or {})
        except Exception as e:
            if _no_se_traga(e):
                raise
            _logger.exception('Foco: pestañas de %s', computer.id)
            tabs_stored = 0

        # --- encabezados de WhatsApp de escritorio (vision) -----------------
        # La app UWP no expone su chat a UIA; el agente manda un recorte del
        # encabezado con su huella. Aqui NO se corre vision (eso es un cron): se
        # guardan los nuevos y se devuelven los que ya tienen nombre, para que el
        # agente los use como el chat abierto. Nunca tumba el ingest.
        wa_header_names = {}
        try:
            with request.env.cr.savepoint():
                wa_header_names = WaGroup.resolver_headers(data.get('wa_headers') or [])
        except Exception as e:
            if _no_se_traga(e):
                raise
            _logger.exception('Foco: encabezados de WhatsApp de %s', computer.id)
            wa_header_names = {}

        # --- donde esta la persona AHORA ------------------------------------
        presencia = data.get('presence') or {}
        estados = dict(Comp._fields['presence_state'].selection)
        if presencia.get('state') in estados:
            # since_utc, no since: el agente manda los huecos en hora local y
            # los eventos en UTC, asi que el nombre tiene que decir cual es.
            desde = Event._parse_utc(presencia.get('since_utc'))
            computer.write({
                'presence_state': presencia['state'],
                'presence_since': desde or fields.Datetime.now(),
                'presence_idle_secs': int(presencia.get('idle_secs') or 0),
            })

        # --- la jornada del dia ---------------------------------------------
        # Se rehace aqui y no solo de noche para que la cinta se vea al momento:
        # es barato, una persona y los dias que toco este envio.
        if computer.employee_id:
            dias = {fields.Date.to_date(f) for f in fechas}
            for g in (data.get('gaps') or []):
                d = Event._parse_utc(g.get('start'))
                if d:
                    dias.add(d.date())
            if not dias:
                dias = {fields.Date.context_today(Usage)}
            # La jornada es una VISTA derivada del dato ya guardado: si su
            # calculo falla, el envio tiene que responder ok igual. Un 500
            # aqui haria que el agente reintentara el mismo lote sin fin y el
            # equipo dejara de reportar (paso con el NUL del 24-sep).
            # Con SAVEPOINT cada uno: atrapar la excepcion sin deshacer hasta
            # el savepoint dejaba la transaccion abortada y TODO lo que seguia
            # (comandos, respuesta) moria con "current transaction is aborted",
            # asi que el 500 llegaba igual y el agente reenviaba el lote
            # (FbC208LGV, 8-oct-2026: una jornada rehecha a la vez por otro
            # proceso tumbo dos envios seguidos).
            try:
                with request.env.cr.savepoint():
                    request.env['foco.workday'].sudo().rebuild(
                        computer.employee_id, sorted(d for d in dias if d))
            except Exception as e:
                if _no_se_traga(e):
                    raise
                _logger.exception('Foco: jornada de %s', computer.id)
            # Y los hechos de integridad de esos mismos dias: barato (una
            # persona, uno o dos dias) y asi se ven al momento, no de noche.
            try:
                with request.env.cr.savepoint():
                    request.env['foco.integrity.fact'].sudo().rebuild(
                        computer.employee_id, sorted(d for d in dias if d))
            except Exception as e:
                if _no_se_traga(e):
                    raise
                _logger.exception('Foco: hechos de integridad de %s', computer.id)

        Command = request.env['foco.command'].sudo()
        cmds = Command.search([('computer_id', '=', computer.id),
                               ('state', '=', 'pending')])
        out = [{'id': c.id, 'type': c.command_type, 'payload': c.payload or ''}
               for c in cmds]
        if cmds:
            cmds.write({'state': 'sent', 'sent_at': fields.Datetime.now()})

        settings = request.env['foco.settings'].sudo().get_settings()
        config = settings.schedule_for(computer.employee_id)
        pendientes = Absence.pending_for_employee(computer.employee_id)
        return request.make_json_response({
            'ok': True,
            'stored': stored,
            'gaps_stored': gaps_stored,
            'pausas_stored': pausas_stored,
            'actividad_stored': actividad_stored,
            'events_stored': events_stored,
            'tabs_stored': tabs_stored,
            # {huella: nombre} de los encabezados de WhatsApp ya resueltos por
            # vision. El agente los cachea y los usa como el chat abierto.
            'wa_header_names': wa_header_names,
            'commands': out,
            'config': config,
            # El CHECADOR, en vivo: si esta persona lo usa y si ahora mismo
            # esta checada. Con eso el agente etiqueta "en jornada" por lo
            # checado y no por el calendario. Viaja tambien en el sondeo de
            # 25 s (/foco/commands), que es donde importa la puntualidad.
            'asistencia': settings.asistencia_para(computer.employee_id, computer),
            # COMO se mide, por perfil: umbral de inactividad, medir fuera de
            # turno, integridad, llamadas, ventana, navegadores gestionados y
            # las reglas de bloqueo vigentes (para contar intentos). En CADA
            # respuesta, por la misma razon que las capturas: cambiarlo en Odoo
            # tiene que surtir efecto en el siguiente envio.
            'conducta': request.env['foco.policy'].sudo().conducta_para(computer),
            # Que apps pueden reportar el archivo abierto. Va en CADA respuesta
            # porque apagarlo tiene que surtir efecto igual de rapido que
            # encenderlo: si viajara solo al cambiar, revocar el permiso
            # dependeria de que el agente no se hubiera perdido ese envio.
            'doc_apps': App.doc_apps(),
            # Apps cuyo microfono NO cuenta como llamada (grabadores,
            # asistentes de voz). Tambien en cada respuesta: quitar la marca
            # tiene que surtir efecto igual de rapido que ponerla.
            'no_call_apps': App.no_call_apps(),
            # Capturas de pantalla. Viaja TODO en cada respuesta -incluido el
            # interruptor- para que apagarlo surta efecto en el siguiente envio
            # sin depender de que el equipo se reinicie.
            'screenshot': {
                'enabled': settings.screenshot_enabled,
                'minutos_sin_clasificar': settings.screenshot_unclassified_minutes,
                'nunca': App.no_screenshot_apps(),
                'clasificadas': App.clasificadas(),
                'ya_capturadas': request.env['foco.capture'].sudo()
                                 .apps_ya_capturadas(computer),
                # Monitoreo periodico de ESTA persona: que apps y cada cuanto,
                # y aparte que sitios (lista propia: un agente anterior al
                # 24-sep solo lee `monitor` y no debe tropezar con hosts).
                'monitor': request.env['foco.watch'].sudo()
                           .monitor_para(computer.employee_id),
                'monitor_sitios': request.env['foco.watch'].sudo()
                                  .monitor_sitios_para(computer.employee_id),
            },
            'absences': pendientes.payload(),
            # Analisis de llamadas de WhatsApp de ESTE equipo. Viaja en cada
            # respuesta, interruptor incluido, por la misma razon que las
            # capturas: apagarlo tiene que surtir efecto en el siguiente envio.
            'call_review': settings.call_review_config(computer),
            # Veredicto por IA ante actividad sospechosa: umbral, cuantas
            # capturas y cada cuanto. Tambien en cada respuesta.
            'vision': settings.vision_config(computer),
        })

    # ------------------------------------- actividad sospechosa: veredicto por IA
    #
    # El agente mide el patron (pantalla sin cambio con input, solo mouse,
    # clics ritmicos, input inyectado); pasado el umbral abre un episodio con
    # una `ref` y manda capturas en uno o varios envios; el ultimo trae
    # `cerrar`. Odoo arma el contexto y le pide el veredicto al modelo de
    # vision. La llave de OpenAI no sale de aqui.
    @http.route('/foco/agent/sospecha', type='http', auth='public',
                methods=['POST'], csrf=False)
    def agent_sospecha(self, **kw):
        computer = self._auth()
        if not computer:
            return request.make_json_response({'error': 'unauthorized'}, status=401)
        settings = request.env['foco.settings'].sudo().get_settings()
        if not settings.vision_allowed(computer):
            return request.make_json_response({'ok': False, 'error': 'disabled'})
        if len(request.httprequest.get_data() or b'') > 25 * 1024 * 1024:
            return request.make_json_response({'ok': False, 'error': 'demasiado_grande'}, status=413)
        data = self._body()
        if data is None:
            return request.make_json_response({'ok': False, 'error': 'json_invalido'}, status=400)
        ref = (data.get('ref') or '').strip()[:64]
        if not ref:
            return request.make_json_response({'ok': False, 'error': 'sin_ref'}, status=400)
        try:
            rec, nuevas = request.env['foco.integrity.verdict'].sudo()._registrar(computer, ref, data)
        except Exception as e:
            _logger.warning('foco: episodio %s de %s sin registrar: %s', ref, computer.name, e)
            request.env.cr.rollback()
            return request.make_json_response(
                {'ok': False, 'error': 'registro', 'detail': str(e)[:200]}, status=503)
        if data.get('cerrar') and rec.state == 'pendiente':
            # El veredicto se intenta aqui mismo; si la API falla, el proceso
            # de cada 5 min lo reintenta. El agente no espera por el resultado
            # ni lo recibe: es para quien administra.
            try:
                rec._analizar()
            except Exception as e:
                _logger.warning('foco: episodio %s sin veredicto por ahora: %s', ref, e)
        return request.make_json_response({
            'ok': True, 'id': rec.id, 'state': rec.state,
            'capturas': len(rec.capture_ids), 'nuevas': nuevas,
            'max_capturas': min(settings.vision_max_capturas or 4, 12)})

    # ------------------------------------------------ llamadas de WhatsApp
    #
    # Tres pasos por llamada, todos con la llave del equipo: inicio (crea el
    # registro), trozos (el agente transcribe cada uno EN EL EQUIPO con Whisper
    # y manda solo el texto; el audio nunca sale de la laptop) y fin (se
    # clasifica y la transcripcion se borra). Si el analisis esta apagado -en
    # general o para ese equipo- se contesta `disabled` y el agente tira lo que
    # tenga.

    def _call_review_ok(self, computer):
        settings = request.env['foco.settings'].sudo().get_settings()
        return settings.call_review_allowed(computer)

    @http.route('/foco/call/start', type='http', auth='public',
                methods=['POST'], csrf=False)
    def call_start(self, **kw):
        computer = self._auth()
        if not computer:
            return request.make_json_response({'error': 'unauthorized'}, status=401)
        if not self._call_review_ok(computer):
            return request.make_json_response({'ok': False, 'error': 'disabled'})
        data = self._body() or {}
        ref = (data.get('ref') or '').strip()[:64]
        if not ref:
            return request.make_json_response({'ok': False, 'error': 'sin_ref'}, status=400)
        Event = request.env['foco.event'].sudo()
        rec = request.env['foco.call.review'].sudo()._start(
            computer, ref, data.get('app') or '',
            Event._parse_utc(data.get('started_at')) or fields.Datetime.now())
        return request.make_json_response({'ok': True, 'id': rec.id})

    @http.route('/foco/call/chunk', type='http', auth='public',
                methods=['POST'], csrf=False)
    def call_chunk(self, **kw):
        computer = self._auth()
        if not computer:
            return request.make_json_response({'error': 'unauthorized'}, status=401)
        if not self._call_review_ok(computer):
            return request.make_json_response({'ok': False, 'error': 'disabled'})
        h = request.httprequest.headers
        ref = (h.get('X-Foco-Call') or '').strip()[:64]
        track = 'otro' if (h.get('X-Foco-Track') or '') == 'otro' else 'empleado'
        try:
            seq = int(h.get('X-Foco-Seq') or 0)
            secs = int(h.get('X-Foco-Secs') or 0)
        except ValueError:
            seq, secs = 0, 0
        cuerpo = request.httprequest.get_data()
        # Desde el 14-dic-2026 el agente transcribe en el equipo (Whisper local)
        # y manda el TEXTO del trozo con `X-Foco-Texto: 1`. Un trozo en silencio
        # llega vacio y es valido. Sin esa cabecera es audio de un agente viejo.
        es_texto = (h.get('X-Foco-Texto') or '').strip() == '1'
        if not ref or (not cuerpo and not es_texto):
            return request.make_json_response({'ok': False, 'error': 'sin_datos'}, status=400)
        tope = 1024 * 1024 if es_texto else 40 * 1024 * 1024
        if len(cuerpo) > tope:
            return request.make_json_response({'ok': False, 'error': 'demasiado_grande'}, status=413)
        texto = cuerpo.decode('utf-8', 'replace').replace('\x00', '') if es_texto else None
        try:
            rec, chars = request.env['foco.call.review'].sudo()._chunk(
                computer, ref, track, seq, secs, None if es_texto else cuerpo, texto=texto)
        except Exception as e:
            # El trozo NO se guarda en ningun lado: el agente lo conserva y lo
            # reintenta mas tarde. 503 = "vuelve luego", no "mal pedido".
            _logger.warning('foco: trozo %s/%s/%s sin transcribir: %s', ref, track, seq, e)
            request.env.cr.rollback()
            return request.make_json_response(
                {'ok': False, 'error': 'transcripcion', 'detail': str(e)[:200]}, status=503)
        return request.make_json_response({'ok': True, 'id': rec.id, 'chars': chars})

    @http.route('/foco/call/end', type='http', auth='public',
                methods=['POST'], csrf=False)
    def call_end(self, **kw):
        computer = self._auth()
        if not computer:
            return request.make_json_response({'error': 'unauthorized'}, status=401)
        if not self._call_review_ok(computer):
            return request.make_json_response({'ok': False, 'error': 'disabled'})
        data = self._body() or {}
        ref = (data.get('ref') or '').strip()[:64]
        if not ref:
            return request.make_json_response({'ok': False, 'error': 'sin_ref'}, status=400)
        Event = request.env['foco.event'].sudo()
        rec = request.env['foco.call.review'].sudo()._finish(
            computer, ref, Event._parse_utc(data.get('ended_at')) or fields.Datetime.now(),
            data.get('duration') or 0, data.get('chunks'))
        return request.make_json_response({
            'ok': True, 'id': rec.id, 'state': rec.state,
            'clasificacion': rec.clasificacion or '', 'motivo': rec.motivo or ''})

    # ------------------------------------------------------------- Tomy
    @http.route('/foco/tomy/version', type='http', auth='public', methods=['GET'])
    def tomy_version(self, **kw):
        """Version del modulo. Publica y diminuta: sirve para saber que un
        despliegue ya esta en vivo sin sesion."""
        mod = request.env['ir.module.module'].sudo().search([('name', '=', 'foco_monitor')], limit=1)
        return request.make_json_response({'ok': True, 'modulo': mod.installed_version or ''})

    @http.route('/foco/tomy/imprimir/<int:message_id>', type='http', auth='user', methods=['GET'])
    def tomy_imprimir(self, message_id, **kw):
        """Una respuesta de Tomy como pagina limpia para imprimir o guardar en
        PDF desde el navegador. Corre con el usuario: las reglas de registro
        deciden si puede ver ese mensaje."""
        msg = request.env['foco.tomy.message'].browse(message_id).exists()
        if not msg or msg.role != 'assistant':
            return request.not_found()
        datos = msg._para_panel()
        cuerpo = _tomy_texto_a_html(datos['content'])
        for a in datos['artefactos']:
            if a.get('tipo') != 'tabla':
                continue
            cuerpo += '<h3>%s</h3><table><thead><tr>%s</tr></thead><tbody>%s</tbody></table>' % (
                escape(a.get('titulo') or ''),
                ''.join('<th>%s</th>' % escape(str(c)) for c in a.get('columnas') or []),
                ''.join('<tr>%s</tr>' % ''.join('<td>%s</td>' % escape(str(v)) for v in f)
                        for f in a.get('filas') or []))
        pregunta = request.env['foco.tomy.message'].search(
            [('thread_id', '=', msg.thread_id.id), ('role', '=', 'user'), ('id', '<', msg.id)],
            order='id desc', limit=1)
        html = (
            '<!doctype html><html lang="es"><head><meta charset="utf-8"><title>Tomy - Foco</title>'
            '<style>body{font:14px/1.5 system-ui,Segoe UI,sans-serif;color:#0f1520;margin:40px auto;max-width:820px;padding:0 24px}'
            'h1{font-size:20px;margin:0 0 4px}h3{font-size:14px;margin:18px 0 6px}.meta{color:#5a6577;font-size:12px;margin-bottom:18px}'
            '.pregunta{background:#f3f5f9;border-left:3px solid #2f6fed;padding:10px 14px;margin:0 0 18px;border-radius:6px}'
            'table{border-collapse:collapse;width:100%%;font-size:13px}th,td{border:1px solid #e7eaf0;padding:6px 8px;text-align:left}'
            'th{background:#f3f5f9}ul{padding-left:20px}.btn{position:fixed;top:14px;right:14px;padding:8px 14px;border:1px solid #cfd6e2;'
            'border-radius:8px;background:#fff;cursor:pointer;font:inherit}@media print{.btn{display:none}body{margin:0}}</style></head><body>'
            '<button class="btn" onclick="window.print()">Imprimir / guardar PDF</button>'
            '<h1>Tomy · asistente de Foco</h1><div class="meta">%s · %s</div>%s%s</body></html>'
        ) % (escape(request.env.user.name), escape(fields.Datetime.context_timestamp(
                msg, msg.create_date).strftime('%d/%m/%Y %H:%M') if msg.create_date else ''),
             ('<div class="pregunta">%s</div>' % escape(pregunta.content or '')) if pregunta else '', cuerpo)
        return request.make_response(html, headers=[('Content-Type', 'text/html; charset=utf-8')])

    # --------------------------------------------------------- Tommy GPT
    def _gpt_mensaje(self, message_id):
        """El mensaje del asistente, si el usuario puede verlo (las reglas de
        registro de foco.gpt.message deciden: suyo o administrador)."""
        msg = request.env['foco.gpt.message'].browse(message_id).exists()
        if not msg or msg.role != 'assistant':
            return None
        return msg

    @http.route('/foco/gpt/imprimir/<int:message_id>', type='http', auth='user', methods=['GET'])
    def gpt_imprimir(self, message_id, **kw):
        """La respuesta de Tommy GPT como pagina limpia para imprimir o guardar
        en PDF (con sus graficas dibujadas y sus tablas)."""
        msg = self._gpt_mensaje(message_id)
        if not msg:
            return request.not_found()
        cuerpo = msg._cuerpo_html()
        graficas = json.dumps(msg._graficas(), ensure_ascii=False)
        pregunta = request.env['foco.gpt.message'].search(
            [('thread_id', '=', msg.thread_id.id), ('role', '=', 'user'), ('id', '<', msg.id)],
            order='id desc', limit=1)
        cuando = (fields.Datetime.context_timestamp(msg, msg.create_date).strftime('%d/%m/%Y %H:%M')
                  if msg.create_date else '')
        html = (
            '<!doctype html><html lang="es"><head><meta charset="utf-8"><title>Tommy GPT</title>'
            '<script src="https://cdnjs.cloudflare.com/ajax/libs/Chart.js/4.4.1/chart.umd.min.js"></script>'
            '<style>body{font:14px/1.55 "Segoe UI",system-ui,Arial,sans-serif;color:#1a1a1a;margin:40px auto;max-width:820px;padding:0 24px}'
            'h1{font-size:19px;margin:0 0 4px}h3{font-size:15px;margin:16px 0 6px}h4.tt{font-size:13px;margin:14px 0 4px;color:#333}'
            '.meta{color:#5a6577;font-size:12px;margin-bottom:16px}p{margin:0 0 9px}ul{padding-left:22px}li{margin:3px 0}'
            'code{font-family:Consolas,monospace;background:#f0f0f0;padding:1px 4px;border-radius:4px}'
            '.pregunta{background:#f3f5f9;border-left:3px solid #2f6fed;padding:10px 14px;margin:0 0 16px;border-radius:6px}'
            'table{border-collapse:collapse;width:100%%;font-size:12.5px;margin:8px 0}th,td{border:1px solid #c8c8c8;padding:5px 8px;text-align:left}'
            'th{background:#2b2b2b;color:#fff}.gwrap{max-width:620px;height:300px;margin:6px 0 16px}'
            '.btn{position:fixed;top:14px;right:14px;padding:8px 14px;border:1px solid #cfd6e2;border-radius:8px;background:#fff;cursor:pointer;font:inherit}'
            '@media print{.btn{display:none}body{margin:0}}</style></head><body>'
            '<button class="btn" onclick="window.print()">Imprimir / guardar PDF</button>'
            '<h1>Tommy GPT &middot; FERBA</h1><div class="meta">%s &middot; %s</div>%s'
            '<div class="cuerpo">%s</div><div id="gs"></div>'
            '<script>const G=%s,P=["#2f6fed","#10b981","#f59e0b","#ef4444","#8b5cf6","#0ea5e9"],c=document.getElementById("gs");'
            'G.forEach(function(g){var h=document.createElement("h4");h.className="tt";h.textContent=g.titulo||"";c.appendChild(h);'
            'var w=document.createElement("div");w.className="gwrap";var cv=document.createElement("canvas");w.appendChild(cv);c.appendChild(w);'
            'var tp=g.grafica==="lineas"?"line":g.grafica==="dona"?"doughnut":"bar";'
            'var ds=(g.series||[]).map(function(s,j){return{label:s.nombre,data:s.valores,'
            'backgroundColor:tp==="doughnut"?(g.etiquetas||[]).map(function(_,k){return P[k%%P.length]}):P[j%%P.length],'
            'borderColor:P[j%%P.length],borderWidth:2,tension:0.3,borderRadius:4}});'
            'new Chart(cv,{type:tp,data:{labels:g.etiquetas||[],datasets:ds},options:{responsive:true,maintainAspectRatio:false,animation:false,'
            'plugins:{legend:{display:(g.series||[]).length>1||tp==="doughnut"},title:{display:false}},'
            'scales:tp==="doughnut"?{}:{y:{beginAtZero:true,ticks:{callback:function(v){return v+(g.unidad||"")}}}}}})});</script>'
            '</body></html>'
        ) % (escape(request.env.user.name), escape(cuando),
             ('<div class="pregunta">%s</div>' % escape(pregunta.content or '')) if pregunta else '',
             cuerpo, graficas)
        return request.make_response(html, headers=[('Content-Type', 'text/html; charset=utf-8')])

    @http.route('/foco/gpt/word/<int:message_id>', type='http', auth='user', methods=['GET'])
    def gpt_word(self, message_id, **kw):
        """La respuesta como documento de Word (.doc). Lleva el texto y las
        tablas; las graficas van en el PDF."""
        msg = self._gpt_mensaje(message_id)
        if not msg:
            return request.not_found()
        nota = ('<p style="color:#888;font-size:11px">[Las graficas se pueden guardar desde la '
                'version PDF.]</p>') if msg._graficas() else ''
        html = ('<!doctype html><html><head><meta charset="utf-8"><style>'
                'body{font-family:Arial,sans-serif;font-size:13px;color:#1a1a1a;line-height:1.5}'
                'h3,h4{margin:12px 0 5px}table{border-collapse:collapse;width:100%%}'
                'th,td{border:1px solid #c8c8c8;padding:5px 8px;text-align:left}th{background:#2b2b2b;color:#fff}'
                '</style></head><body>%s%s</body></html>') % (msg._cuerpo_html(), nota)
        nombre = ((msg.thread_id.name or 'respuesta')[:40].strip() or 'respuesta') + '.doc'
        return request.make_response(html.encode('utf-8'), headers=[
            ('Content-Type', 'application/msword'),
            ('Content-Disposition', content_disposition(nombre))])

    @http.route('/foco/gpt/excel/<int:message_id>/<int:idx>', type='http', auth='user', methods=['GET'])
    def gpt_excel(self, message_id, idx, **kw):
        """Una tabla de la respuesta como archivo .xlsx."""
        msg = self._gpt_mensaje(message_id)
        if not msg:
            return request.not_found()
        try:
            data, titulo = msg._excel_de_tabla(int(idx))
        except UserError as e:
            return request.make_response(str(e), status=400,
                                         headers=[('Content-Type', 'text/plain; charset=utf-8')])
        nombre = ((titulo or 'tabla')[:40].strip() or 'tabla') + '.xlsx'
        return request.make_response(data, headers=[
            ('Content-Type', 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet'),
            ('Content-Disposition', content_disposition(nombre))])

    @http.route('/foco/gpt/imagen/<int:att_id>', type='http', auth='user', methods=['GET'])
    def gpt_imagen(self, att_id, dl=None, **kw):
        """Una imagen que Tommy GPT genero. Se sirve inline para pintarla en el
        panel; con ?dl=1 se descarga. El permiso es el del mensaje que la lleva:
        la imagen esta ligada a un foco.gpt.message y sus reglas deciden quien lo ve."""
        att = request.env['ir.attachment'].sudo().browse(att_id).exists()
        if not att or att.res_model != 'foco.gpt.message' or not att.res_id:
            return request.not_found()
        # browse con los permisos del usuario: si no puede ver el mensaje, exists() es vacio.
        msg = request.env['foco.gpt.message'].browse(att.res_id).exists()
        if not msg or msg.role != 'assistant':
            return request.not_found()
        headers = [('Content-Type', att.mimetype or 'image/png')]
        if dl:
            headers.append(('Content-Disposition', content_disposition(att.name or 'imagen.png')))
        else:
            headers.append(('Content-Disposition', 'inline'))
        return request.make_response(att.raw, headers=headers)

    @http.route('/foco/gpt/archivo/<int:att_id>', type='http', auth='user', methods=['GET'])
    def gpt_archivo(self, att_id, **kw):
        """Un archivo que Tommy GPT genero (HTML, md, csv, svg...). SIEMPRE se sirve
        como DESCARGA (nunca inline): un HTML generado podria traer scripts y
        abrirlo en nuestra misma origin seria un riesgo. El permiso es el del
        mensaje que lo lleva."""
        att = request.env['ir.attachment'].sudo().browse(att_id).exists()
        if not att or att.res_model != 'foco.gpt.message' or not att.res_id:
            return request.not_found()
        msg = request.env['foco.gpt.message'].browse(att.res_id).exists()
        if not msg or msg.role != 'assistant':
            return request.not_found()
        # text/html -> octet-stream para que el navegador NO lo ejecute, solo lo baje.
        ct = att.mimetype or 'application/octet-stream'
        if ct.startswith('text/html') or ct == 'image/svg+xml':
            ct = 'application/octet-stream'
        return request.make_response(att.raw, headers=[
            ('Content-Type', ct),
            ('Content-Disposition', content_disposition(att.name or 'archivo.txt')),
            ('X-Content-Type-Options', 'nosniff')])

    @http.route('/foco/enroll', type='http', auth='public',
                methods=['POST'], csrf=False)
    def enroll(self, **kw):
        data = self._body()
        if data is None:
            return request.make_json_response({'error': 'bad_json'}, status=400)
        inv = request.env['foco.invitation']._resolve(data.get('token'))
        if not inv:
            return request.make_json_response({'error': 'invalid_or_expired'}, status=403)

        info = data.get('computer') or {}
        Computer = request.env['foco.computer'].sudo()
        comp = inv.computer_id
        if not comp and info.get('name'):
            comp = Computer.search([('name', '=', info.get('name')),
                                    ('windows_user', '=', info.get('user'))], limit=1)
        vals = {'employee_id': inv.employee_id.id, 'last_seen': fields.Datetime.now()}
        if info.get('name'):
            vals['name'] = info['name']
        if info.get('user'):
            vals['windows_user'] = info['user']
        if comp:
            comp.write(vals)
        else:
            comp = Computer.create(vals)
        inv.sudo().write({'state': 'enrolled', 'computer_id': comp.id,
                          'enrolled_at': fields.Datetime.now()})
        return request.make_json_response(
            {'ok': True, 'api_key': comp.api_key, 'employee': inv.employee_id.name})

    # ================================================================ MOVIL
    #
    # Mismo patron que el lado Windows: enrolar por codigo -> api_key por
    # dispositivo -> envios con `X-Foco-Key`. La diferencia es lo que trae
    # (ubicacion, uso de apps, llamadas) y que el interruptor general vive en el
    # servidor: apagado, no se guarda NADA aunque el telefono lo mande.
    def _auth_mobile(self):
        key = request.httprequest.headers.get('X-Foco-Key')
        return self._con_empresa(request.env['foco.mobile.device']._authenticate(key))

    @http.route('/foco/mobile/avatar', type='http', auth='public',
                methods=['GET', 'POST'], csrf=False)
    def mobile_avatar(self, **kw):
        """La foto del empleado para el saludo de la pantalla de Inicio. Devuelve
        la imagen tal cual (PNG/JPEG); 204 si el empleado no tiene foto, y ahi el
        telefono muestra su inicial en un circulo coral. Autentica con la llave
        del equipo, como el resto de los endpoints moviles."""
        dev = self._auth_mobile()
        if not dev:
            return request.make_json_response({'error': 'unauthorized'}, status=401)
        emp = dev.sudo().employee_id
        img = None
        if emp:
            img = emp.image_256 or emp.image_512 or emp.image_128
            if not img and emp.user_id:
                img = emp.user_id.image_256
        if not img:
            return request.make_response(b'', status=204)
        try:
            raw = base64.b64decode(img)
        except Exception:
            return request.make_response(b'', status=204)
        return request.make_response(raw, headers=[
            ('Content-Type', 'image/png'),
            ('Content-Length', str(len(raw))),
            ('Cache-Control', 'no-store')])

    @http.route('/foco/mobile/enroll', type='http', auth='public',
                methods=['POST'], csrf=False)
    def mobile_enroll(self, **kw):
        data = self._body()
        if data is None:
            return request.make_json_response({'error': 'bad_json'}, status=400)
        inv = request.env['foco.invitation']._resolve(data.get('token'))
        if not inv:
            return request.make_json_response({'error': 'invalid_or_expired'}, status=403)
        # La configuracion que se le entrega es la de la empresa del empleado.
        self._con_empresa(None, empleado=inv.sudo().employee_id)
        info = data.get('device') or {}
        Dev = request.env['foco.mobile.device'].sudo()
        dev = inv.mobile_id
        if not dev and info.get('android_id'):
            dev = Dev.search([('android_id', '=', info['android_id'])], limit=1)
        vals = {'employee_id': inv.employee_id.id, 'last_seen': fields.Datetime.now(),
                'removed': False, 'removed_at': False, 'removed_reason': False,
                # La app de clientes (sin monitoreo) se declara al darse de alta.
                'solo_clientes': info.get('variante') == 'clientes'}
        for k_in, k_field in (('name', 'name'), ('android_id', 'android_id'),
                              ('phone', 'phone_number'), ('os', 'os_version'),
                              ('app_version', 'app_version')):
            if info.get(k_in):
                vals[k_field] = info[k_in]
        if dev:
            dev.write(vals)
        else:
            vals.setdefault('name', info.get('model') or 'Android')
            dev = Dev.create(vals)
        inv.sudo().write({'state': 'enrolled', 'mobile_id': dev.id,
                          'enrolled_at': fields.Datetime.now()})
        s = request.env['foco.settings'].sudo().get_settings()
        return request.make_json_response({
            'ok': True, 'api_key': dev.api_key,
            'employee': inv.employee_id.name, 'config': s.mobile_config(),
            'solo_clientes': dev.sudo().solo_clientes,
            'politica': {} if dev.sudo().solo_clientes else dev.sudo()._politica_agente()})

    @http.route('/foco/mobile/clientes', type='http', auth='public',
                methods=['POST'], csrf=False)
    def mobile_clientes(self, **kw):
        """Cartera de clientes de ventas para la pantalla de Visita del telefono
        (la del boton 'Llegue'). El telefono la cachea y la ordena por cercania
        al GPS actual. Autentica con la llave del equipo."""
        dev = self._auth_mobile()
        if not dev:
            return request.make_json_response({'error': 'unauthorized'}, status=401)
        return request.make_json_response(
            {'ok': True, 'clientes': dev.sudo().clientes_para(),
             # la paleta del mapa con la nota de cada color (29.66.0)
             'colores': dev.sudo().colores_mapa()})

    # ---- ventas en el celular: buscar y enviar cotizaciones (15-oct-2026) ----
    # Todo corre con el usuario de Odoo del vendedor (ver foco.mobile.device):
    # sus permisos y la aprobacion de cotizaciones aplican tal cual. Un error de
    # Odoo (sin aprobar, sin correo, sin permiso) vuelve como 422 con su mensaje.
    #
    # En una transaccion PROPIA abierta como el vendedor, no en la del request:
    # estas rutas son auth='public' y Odoo revisa los contactos que se agregan a
    # un mensaje (la actividad del aprobador, el correo al cliente) con el usuario
    # que ABRIO la transaccion (`_check_sudo_commands`), que ahi es el publico;
    # con `with_user` no basta. Si la accion falla, esa transaccion se deshace.
    def _ventas(self, accion):
        dev = self._auth_mobile()
        if not dev:
            return None, request.make_json_response({'error': 'unauthorized'}, status=401)
        data = self._body() or {}
        uid = dev.sudo()._vendedor().id or request.env.uid
        ctx = {k: v for k, v in dev.env.context.items() if k != 'guest'}
        # Y el request tambien queda como el vendedor: las plantillas del PDF de
        # FERBA (reportes_custom) leen el membrete con `request.env['x_reporte']`,
        # que aqui era el usuario publico -> "You are not allowed to access
        # 'Reporte'" al mandar una cotizacion desde el telefono (16-oct-2026).
        if uid != request.env.uid:
            request.update_env(user=uid)
        try:
            with Registry(request.db).cursor() as cr:
                env = api.Environment(cr, uid, ctx)
                return accion(env['foco.mobile.device'].sudo().browse(dev.id), data), None
        except (UserError, AccessError) as e:
            _logger.info('foco ventas movil (%s): %s', dev.name, e,
                         exc_info=isinstance(e, AccessError))
            return None, request.make_json_response(
                {'ok': False, 'error': 'odoo', 'mensaje': str(e)}, status=422)

    @http.route('/foco/mobile/cotizaciones', type='http', auth='public',
                methods=['POST'], csrf=False)
    def mobile_cotizaciones(self, **kw):
        res, error = self._ventas(lambda dev, data: dev.cotizaciones_para(
            partner_id=data.get('partner_id'), q=data.get('q') or '',
            por_aprobar=bool(data.get('por_aprobar'))))
        return error or request.make_json_response(res)

    @http.route('/foco/mobile/cotizacion_pdf', type='http', auth='public',
                methods=['POST'], csrf=False)
    def mobile_cotizacion_pdf(self, **kw):
        res, error = self._ventas(lambda dev, data: dev.cotizacion_pdf(data.get('id')))
        if error:
            return error
        nombre, pdf = res
        return request.make_response(pdf, headers=[
            ('Content-Type', 'application/pdf'),
            ('Content-Disposition', content_disposition(nombre)),
        ])

    @http.route('/foco/mobile/cotizacion_correo', type='http', auth='public',
                methods=['POST'], csrf=False)
    def mobile_cotizacion_correo(self, **kw):
        res, error = self._ventas(lambda dev, data: dev.cotizacion_correo(
            data.get('id'), correo=data.get('correo'), guardar=data.get('guardar', True)))
        if error:
            return error
        motivo = self._correo_fallido(res.pop('verificar', None))
        if motivo:
            return request.make_json_response({'ok': False, 'error': 'correo', 'mensaje': motivo}, status=422)
        return request.make_json_response(res)

    @staticmethod
    def _correo_fallido(verificar):
        """El motivo si el correo que acaba de mandar `cotizacion_correo` quedo en
        "excepcion"; None si salio o sigue en cola. Se lee en una transaccion
        NUEVA: Odoo lo intenta al confirmar la de la accion (postcommit), y la
        del request ya tiene su foto de antes."""
        if not verificar:
            return None
        with Registry(request.db).cursor() as cr:
            env = api.Environment(cr, SUPERUSER_ID, {})
            orden = env['sale.order'].browse(verificar['orden'])
            # Solo el correo AL CLIENTE (o al contacto al que se mando esta vez): un
            # aviso a un seguidor interno que falle por su lado no quiere decir que
            # la cotizacion no llego.
            cliente = env['res.partner'].browse(verificar.get('partner') or orden.partner_id.id)
            fallido = env['mail.mail'].search([
                ('model', '=', 'sale.order'), ('res_id', '=', orden.id),
                ('id', 'not in', verificar.get('antes') or []), ('state', '=', 'exception'),
                ('recipient_ids', 'in', cliente.ids)], limit=1)
            if fallido:
                return 'El correo de %s no salió: %s' % (
                    orden.name, (fallido.failure_reason or 'Odoo no pudo enviarlo').strip()[:200])
        return None

    @http.route('/foco/mobile/cotizacion_revision', type='http', auth='public',
                methods=['POST'], csrf=False)
    def mobile_cotizacion_revision(self, **kw):
        res, error = self._ventas(lambda dev, data: dev.cotizacion_revision(data.get('id')))
        return error or request.make_json_response(res)

    @http.route('/foco/mobile/cotizacion_aprobar', type='http', auth='public',
                methods=['POST'], csrf=False)
    def mobile_cotizacion_aprobar(self, **kw):
        res, error = self._ventas(lambda dev, data: dev.cotizacion_aprobar(data.get('id')))
        return error or request.make_json_response(res)

    @http.route('/foco/mobile/cotizacion_rechazar', type='http', auth='public',
                methods=['POST'], csrf=False)
    def mobile_cotizacion_rechazar(self, **kw):
        res, error = self._ventas(lambda dev, data: dev.cotizacion_rechazar(
            data.get('id'), data.get('motivo')))
        return error or request.make_json_response(res)

    @http.route('/foco/mobile/cliente_telefono', type='http', auth='public',
                methods=['POST'], csrf=False)
    def mobile_cliente_telefono(self, **kw):
        """El numero que el vendedor escribio para mandar por WhatsApp, guardado en
        el cliente (16-oct-2026)."""
        res, error = self._ventas(lambda dev, data: dev.cliente_telefono(
            data.get('partner_id'), data.get('numero')))
        return error or request.make_json_response(res)

    @http.route('/foco/mobile/cliente_ubicacion', type='http', auth='public',
                methods=['POST'], csrf=False)
    def mobile_cliente_ubicacion(self, **kw):
        """Corrige el pin de un cliente con el GPS actual del vendedor (cuando la
        direccion esta mal). Corre como el vendedor, con sus permisos."""
        res, error = self._ventas(lambda dev, data: dev.cliente_ubicacion(
            data.get('partner_id'), data.get('lat'), data.get('lon'),
            data.get('accuracy') or 0.0))
        return error or request.make_json_response(res)

    @http.route('/foco/mobile/crear_cliente', type='http', auth='public',
                methods=['POST'], csrf=False)
    def mobile_crear_cliente(self, **kw):
        """Registra un cliente NUEVO con su pin (ubicacion compartida por
        WhatsApp/Maps, un toque en el mapa, o el GPS), sin que el vendedor este en
        el sitio. Corre como el vendedor, con sus permisos."""
        res, error = self._ventas(lambda dev, data: dev.crear_cliente(
            data.get('nombre'), data.get('lat'), data.get('lon'),
            data.get('telefono') or '', data.get('accuracy') or 0.0,
            parent_id=data.get('parent_id') or None,
            tipo_ubicacion=data.get('tipo_ubicacion') or None,
            nota=data.get('nota'), foto=data.get('foto'),
            contacto_nombre=data.get('contacto_nombre') or '',
            contacto_puesto=data.get('contacto_puesto') or ''))
        return error or request.make_json_response(res)

    # ---- clientes desde el telefono: editar, contactos y eliminar (29.64.0) ----
    # Todos los vendedores pueden; cada cambio queda en foco.cliente.bitacora.
    @http.route('/foco/mobile/editar_cliente', type='http', auth='public',
                methods=['POST'], csrf=False)
    def mobile_editar_cliente(self, **kw):
        """Corrige el nombre de la empresa."""
        res, error = self._ventas(lambda dev, data: dev.editar_cliente(
            data.get('partner_id'), data.get('nombre')))
        return error or request.make_json_response(res)

    @http.route('/foco/mobile/guardar_contacto', type='http', auth='public',
                methods=['POST'], csrf=False)
    def mobile_guardar_contacto(self, **kw):
        """Agrega un contacto a la empresa o edita uno (con `contacto_id`)."""
        res, error = self._ventas(lambda dev, data: dev.guardar_contacto(
            data.get('partner_id'), contacto_id=data.get('contacto_id') or None,
            nombre=data.get('nombre') or '', puesto=data.get('puesto') or '',
            numero=data.get('numero') or ''))
        return error or request.make_json_response(res)

    @http.route('/foco/mobile/borrar_contacto', type='http', auth='public',
                methods=['POST'], csrf=False)
    def mobile_borrar_contacto(self, **kw):
        """Quita (archiva) un contacto de la empresa."""
        res, error = self._ventas(lambda dev, data: dev.borrar_contacto(
            data.get('partner_id'), data.get('contacto_id')))
        return error or request.make_json_response(res)

    @http.route('/foco/mobile/borrar_cliente', type='http', auth='public',
                methods=['POST'], csrf=False)
    def mobile_borrar_cliente(self, **kw):
        """Elimina (archiva, reversible) un cliente con sus ubicaciones y contactos."""
        res, error = self._ventas(lambda dev, data: dev.borrar_cliente(
            data.get('partner_id')))
        return error or request.make_json_response(res)

    # ---- notas de las visitas de vuelta en el telefono (29.65.0) ----
    # Todos ven las de todos; cada quien edita las suyas (queda en bitacora).
    @http.route('/foco/mobile/notas_visitas', type='http', auth='public',
                methods=['POST'], csrf=False)
    def mobile_notas_visitas(self, **kw):
        """Historial de visitas de un cliente (`partner_id`) o las notas de
        todos / del vendedor, con busqueda y paginas."""
        res, error = self._ventas(lambda dev, data: dev.notas_visitas(
            partner_id=data.get('partner_id') or None, q=data.get('q') or '',
            solo_mias=bool(data.get('solo_mias')), con_nota=bool(data.get('con_nota')),
            limit=data.get('limit') or 60, offset=data.get('offset') or 0))
        return error or request.make_json_response(res)

    @http.route('/foco/mobile/editar_nota_visita', type='http', auth='public',
                methods=['POST'], csrf=False)
    def mobile_editar_nota_visita(self, **kw):
        """El vendedor corrige la nota de una visita suya."""
        res, error = self._ventas(lambda dev, data: dev.editar_nota_visita(
            data.get('visita_id'), data.get('nota')))
        return error or request.make_json_response(res)

    # ---- colores del mapa (29.66.0): el vendedor pinta el pin y anota el color ----
    @http.route('/foco/mobile/cliente_color', type='http', auth='public',
                methods=['POST'], csrf=False)
    def mobile_cliente_color(self, **kw):
        """Pinta el pin de un cliente con un color de la paleta (`color` vacio =
        quitarselo)."""
        res, error = self._ventas(lambda dev, data: dev.cliente_color(
            data.get('partner_id'), data.get('color') or ''))
        return error or request.make_json_response(res)

    @http.route('/foco/mobile/color_nota', type='http', auth='public',
                methods=['POST'], csrf=False)
    def mobile_color_nota(self, **kw):
        """La nota de un color: lo que quiere decir en el mapa. Es de todos."""
        res, error = self._ventas(lambda dev, data: dev.color_nota(
            data.get('color'), data.get('nota') or ''))
        return error or request.make_json_response(res)

    @http.route('/foco/mobile/editar_ubicacion', type='http', auth='public',
                methods=['POST'], csrf=False)
    def mobile_editar_ubicacion(self, **kw):
        """Reemplaza/edita una ubicacion existente (tipo, pin y/o nombre). Corre como
        el vendedor, con sus permisos."""
        res, error = self._ventas(lambda dev, data: dev.editar_ubicacion(
            data.get('partner_id'), tipo_ubicacion=data.get('tipo_ubicacion') or None,
            lat=data.get('lat'), lon=data.get('lon'),
            nombre=data.get('nombre') or None, precision=data.get('accuracy') or 0.0,
            nota=data.get('nota'), foto=data.get('foto')))
        return error or request.make_json_response(res)

    @http.route('/foco/mobile/ubicacion_foto', type='http', auth='public',
                methods=['POST'], csrf=False)
    def mobile_ubicacion_foto(self, **kw):
        """Baja la foto de una ubicacion/cliente para mostrarla en la ficha del
        telefono. Corre como el vendedor, con sus permisos."""
        res, error = self._ventas(lambda dev, data: dev.foto_ubicacion(
            data.get('partner_id')))
        return error or request.make_json_response(res)

    @http.route('/foco/mobile/borrar_ubicacion', type='http', auth='public',
                methods=['POST'], csrf=False)
    def mobile_borrar_ubicacion(self, **kw):
        """Borra (archiva) una ubicacion hija de una razon social. Corre como el
        vendedor, con sus permisos."""
        res, error = self._ventas(lambda dev, data: dev.borrar_ubicacion(
            data.get('partner_id')))
        return error or request.make_json_response(res)

    # ----------------------------------------------- viaticos / gastos (campo)
    @http.route('/foco/mobile/viatico_ocr', type='http', auth='public',
                methods=['POST'], csrf=False)
    def mobile_viatico_ocr(self, **kw):
        """Lee la(s) foto(s) de un ticket con la IA y devuelve los datos para que
        el vendedor los confirme. No crea nada."""
        res, error = self._ventas(lambda dev, data: dev.ocr_ticket(
            data.get('fotos'), data.get('tipo') or 'gasolina'))
        return error or request.make_json_response(res)

    @http.route('/foco/mobile/viatico', type='http', auth='public',
                methods=['POST'], csrf=False)
    def mobile_viatico(self, **kw):
        """Registra un gasto (viatico) con su foto, desde el apartado Gastos."""
        res, error = self._ventas(lambda dev, data: dev.crear_viatico(data))
        return error or request.make_json_response(res)

    @http.route('/foco/mobile/viaticos', type='http', auth='public',
                methods=['POST'], csrf=False)
    def mobile_viaticos(self, **kw):
        """Los gastos recientes del vendedor + su presupuesto de la semana."""
        res, error = self._ventas(lambda dev, data: dev.mis_viaticos())
        return error or request.make_json_response(res)

    @http.route('/foco/mobile/mi_dia', type='http', auth='public',
                methods=['POST'], csrf=False)
    def mobile_mi_dia(self, **kw):
        """El dia de trabajo del vendedor: seguimientos pendientes, visitas de hoy,
        presupuesto y coaching nuevo (tarjeta "Mi dia" del Inicio)."""
        res, error = self._ventas(lambda dev, data: dev.mi_dia())
        return error or request.make_json_response(res)

    @http.route('/foco/mobile/vehiculos', type='http', auth='public',
                methods=['POST'], csrf=False)
    def mobile_vehiculos(self, **kw):
        """Los vehiculos de la empresa del vendedor (para elegir en una carga)."""
        res, error = self._ventas(lambda dev, data: dev.mis_vehiculos())
        return error or request.make_json_response(res)

    @http.route('/foco/mobile/vehiculo_detalle', type='http', auth='public',
                methods=['POST'], csrf=False)
    def mobile_vehiculo_detalle(self, **kw):
        """Ficha del vehiculo del vendedor: odometro, rendimiento vs esperado,
        proximo cambio de aceite y ultima carga (pantalla Mi vehiculo)."""
        res, error = self._ventas(lambda dev, data: dev.vehiculo_detalle(data.get('vehiculo_id')))
        return error or request.make_json_response(res)

    @http.route('/foco/mobile/vehiculo_devolver', type='http', auth='public',
                methods=['POST'], csrf=False)
    def mobile_vehiculo_devolver(self, **kw):
        """El vendedor devuelve su vehiculo desde el telefono (cierra su asignacion)."""
        res, error = self._ventas(lambda dev, data: dev.devolver_vehiculo(data.get('vehiculo_id')))
        return error or request.make_json_response(res)

    @http.route('/foco/mobile/vehiculo_revision', type='http', auth='public',
                methods=['POST'], csrf=False)
    def mobile_vehiculo_revision(self, **kw):
        """Registra la revision (del lunes) de un vehiculo con su foto."""
        res, error = self._ventas(lambda dev, data: dev.crear_revision(data))
        return error or request.make_json_response(res)

    @http.route('/foco/mobile/vehiculo_revisiones', type='http', auth='public',
                methods=['POST'], csrf=False)
    def mobile_vehiculo_revisiones(self, **kw):
        """Registra varias sub-revisiones a la vez (lo marcado en el esquema del coche)."""
        res, error = self._ventas(lambda dev, data: dev.crear_revisiones(data))
        return error or request.make_json_response(res)

    @http.route('/foco/mobile/responsiva_firmar', type='http', auth='public',
                methods=['POST'], csrf=False)
    def mobile_responsiva_firmar(self, **kw):
        """Firma la carta responsiva de recepcion del vehiculo (desde el telefono)."""
        res, error = self._ventas(lambda dev, data: dev.firmar_responsiva(
            data.get('firma'), data.get('asignacion_id')))
        return error or request.make_json_response(res)

    @http.route('/foco/mobile/odoo_acceso', type='http', auth='public',
                methods=['POST'], csrf=False)
    def mobile_odoo_acceso(self, **kw):
        """Servidor, usuario y codigo de un solo uso para que el robot de Foco
        entre a la app oficial de Odoo como el vendedor (16-oct-2026)."""
        res, error = self._ventas(lambda dev, data: dev.odoo_acceso())
        return error or request.make_json_response(res)

    @http.route('/foco/mobile/odoo_ir_a', type='http', auth='public',
                methods=['POST'], csrf=False)
    def mobile_odoo_ir_a(self, **kw):
        """El vendedor quiere ver esta cotizacion en la app de Odoo: se deja el
        aviso para que la pantalla de Odoo salte ahi al abrir (16-oct-2026)."""
        res, error = self._ventas(lambda dev, data: dev.odoo_ir_a(
            data.get('res_model'), data.get('res_id')))
        return error or request.make_json_response(res)

    @http.route('/foco/ir_a/listo', type='jsonrpc', auth='user')
    def foco_ir_a_listo(self, **kw):
        """La pantalla de Odoo ya uso el aviso de "ir a": se borra para que un
        recargar no vuelva a saltar."""
        request.env.user.sudo().write({'foco_ir_a': False, 'foco_ir_a_at': False})
        return True

    @http.route('/foco/ir_a/tomar', type='jsonrpc', auth='user')
    def foco_ir_a_tomar(self, **kw):
        """La app de Odoo volvio al frente sin recargar (estaba viva en segundo
        plano): si hay un aviso fresco de "ir a", se entrega y se borra en el acto.
        Solo dentro de la app (su navegador dice "OdooMobile/")."""
        from ..models.foco_ir_http import UA_APP_ODOO, VIGENCIA_IR_A_S
        if UA_APP_ODOO not in (request.httprequest.user_agent.string or ''):
            return False
        u = request.env.user.sudo()
        if not (u.foco_ir_a and u.foco_ir_a_at
                and u.foco_ir_a_at >= fields.Datetime.now() - timedelta(seconds=VIGENCIA_IR_A_S)):
            return False
        url = u.foco_ir_a
        u.write({'foco_ir_a': False, 'foco_ir_a_at': False})
        return url

    @http.route('/foco/mobile/visita', type='http', auth='public',
                methods=['POST'], csrf=False)
    def mobile_visita(self, **kw):
        """Check-in de visita desde el telefono. Acepta una o varias (la cola
        offline reenvia en lote). Deduplica por `uuid`. Devuelve los uuid
        guardados para que el telefono los saque de su cola."""
        dev = self._auth_mobile()
        if not dev:
            return request.make_json_response({'error': 'unauthorized'}, status=401)
        data = self._body()
        if data is None:
            return request.make_json_response({'error': 'bad_json'}, status=400)
        visitas = data.get('visitas')
        if visitas is None:
            visitas = [data] if data.get('uuid') else []
        saved = dev.sudo().registrar_visitas(visitas)
        return request.make_json_response({'ok': True, 'stored': True, 'saved': saved})

    @http.route('/foco/mobile/visita_audio', type='http', auth='public',
                methods=['POST'], csrf=False)
    def mobile_visita_audio(self, **kw):
        """Sube el audio de una visita (cuerpo binario crudo). La visita se ubica
        por su uuid en la cabecera. Queda pendiente para que la IA lo analice."""
        dev = self._auth_mobile()
        if not dev:
            return request.make_json_response({'error': 'unauthorized'}, status=401)
        if dev.sudo().solo_clientes:   # la app de clientes no graba
            return request.make_json_response({'error': 'solo_clientes'}, status=403)
        h = request.httprequest.headers
        uuid = h.get('X-Visita-Uuid') or ''
        name = h.get('X-Audio-Name') or 'visita.m4a'
        try:
            dur = int(h.get('X-Duracion') or '0')
        except (TypeError, ValueError):
            dur = 0
        data = request.httprequest.get_data(cache=False, as_text=False) or b''
        texto = self._texto_transcrito(h, data)
        if not uuid or (not data and texto is None):
            return request.make_json_response({'error': 'bad_request'}, status=400)
        res = dev.sudo().guardar_audio_visita(uuid, None if texto is not None else data, dur,
                                              name, texto=texto)
        return request.make_json_response(res)

    @http.route('/foco/mobile/llamada_audio', type='http', auth='public',
                methods=['POST'], csrf=False)
    def mobile_llamada_audio(self, **kw):
        """Sube el WAV de una llamada de WhatsApp (cuerpo binario crudo). La
        llamada se identifica por su uuid en la cabecera. Queda pendiente para el
        coaching de la IA (misma rubrica que las visitas)."""
        dev = self._auth_mobile()
        if not dev:
            return request.make_json_response({'error': 'unauthorized'}, status=401)
        if dev.sudo().solo_clientes:   # la app de clientes no graba
            return request.make_json_response({'error': 'solo_clientes'}, status=403)
        h = request.httprequest.headers
        uuid = h.get('X-Llamada-Uuid') or ''
        name = h.get('X-Audio-Name') or 'llamada.wav'
        try:
            dur = int(h.get('X-Duracion') or '0')
        except (TypeError, ValueError):
            dur = 0
        # El telefono manda el inicio en milisegundos (System.currentTimeMillis).
        started = None
        try:
            ms = int(h.get('X-Started') or '0')
            if ms > 0:
                started = fields.Datetime.to_string(
                    datetime.utcfromtimestamp(ms / 1000.0))
        except (TypeError, ValueError):
            started = None
        consent = (h.get('X-Consent') or '').strip() in ('1', 'true', 'si', 'yes')
        origen = (h.get('X-Origen') or 'whatsapp').strip().lower()
        # Con quien fue la llamada (nombre/numero) segun el telefono. Viaja en
        # Base64 porque las cabeceras HTTP solo aceptan ASCII y el nombre puede
        # traer acentos/ñ.
        contacto = ''
        try:
            raw = h.get('X-Contacto') or ''
            if raw:
                contacto = base64.b64decode(raw).decode('utf-8', 'ignore')[:120]
        except Exception:
            contacto = ''
        data = request.httprequest.get_data(cache=False, as_text=False) or b''
        texto = self._texto_transcrito(h, data)
        if not uuid or (not data and texto is None):
            return request.make_json_response({'error': 'bad_request'}, status=400)
        res = dev.sudo().guardar_audio_llamada(uuid, None if texto is not None else data, dur,
                                               name, started, consent, origen, contacto,
                                               texto=texto)
        return request.make_json_response(res)

    @staticmethod
    def _texto_transcrito(h, data):
        """Desde el 14-dic-2026 el telefono transcribe en el aparato (Whisper
        local) y sube el TEXTO con `X-Transcrito: 1` en vez del audio. Devuelve
        ese texto (puede ser '' si la grabacion era silencio) o None si lo que
        llego es audio de una app vieja."""
        if (h.get('X-Transcrito') or '').strip() != '1':
            return None
        return (data or b'')[:1024 * 1024].decode('utf-8', 'replace').replace('\x00', '').strip()

    @http.route('/foco/mobile/llamada_coaching', type='http', auth='public',
                methods=['POST'], csrf=False)
    def mobile_llamada_coaching(self, **kw):
        """Le regresa al telefono el coaching de sus llamadas ya analizadas, para
        que el vendedor lo lea en la app."""
        dev = self._auth_mobile()
        if not dev:
            return request.make_json_response({'error': 'unauthorized'}, status=401)
        data = self._body() or {}
        try:
            limite = int(data.get('limite') or 20)
        except (TypeError, ValueError):
            limite = 20
        return request.make_json_response(
            {'ok': True, 'llamadas': dev.sudo().mis_llamadas_coaching(limite)})

    @http.route('/foco/mobile/beacon', type='http', auth='public',
                methods=['POST'], csrf=False)
    def mobile_beacon(self, **kw):
        """Ultimo aliento del telefono: avisa que lo estan retirando (al
        desactivar el administrador para poder desinstalarlo). Marca el equipo
        como RETIRADO al instante; el proximo reporte -si volviera- lo limpia."""
        dev = self._auth_mobile()
        if not dev:
            return request.make_json_response({'error': 'unauthorized'}, status=401)
        data = self._body() or {}
        reason = (data.get('reason') or 'removed')[:120]
        dev.sudo().write({
            'removed': True,
            'removed_at': fields.Datetime.now(),
            'removed_reason': reason,
        })
        try:
            dev.sudo().message_post(
                body="El equipo avisó que lo están retirando (%s)." % reason)
        except Exception:
            pass
        return request.make_json_response({'ok': True})

    def _mobile_screenshot_block(self, dev, settings):
        """Lo que el telefono necesita para las capturas: interruptor, minutos,
        paquetes que NUNCA se capturan, los YA capturados (para no repetir el
        disparador de descubrimiento) y las solicitudes on-demand pendientes.
        Marca las pendientes como 'enviadas' aqui: viajan una vez."""
        Cmd = request.env['foco.mobile.command'].sudo()
        Cap = request.env['foco.mobile.capture'].sudo()
        App = request.env['foco.mobile.app'].sudo()
        enabled = bool(settings.mobile_enabled and settings.mobile_screenshot_enabled)
        block = {
            'enabled': enabled,
            'minutos': settings.screenshot_unclassified_minutes or 0,
            # NUNCA se captura: la propia Foco + las apps marcadas como garantia
            # de privacidad en el catalogo (banca, gestor de contrasenas...).
            'nunca': ['net.ferba.campo', 'net.ferba.foco'] + (App.no_captura_apps() if enabled else []),
            'capturadas': Cap.paquetes_capturados(dev) if enabled else [],
            # Apps a fotografiar PERIODICAMENTE mientras esten al frente (WhatsApp
            # y las que sume el admin). Su cadencia propia; 0 = usar `minutos`.
            'monitoreo': settings.mobile_screenshot_monitor_list() if enabled else [],
            'minutos_monitoreo': settings.mobile_screenshot_monitor_minutes or 0,
            # Apps de trabajo reconocidas: a estas NO se les toma captura
            # periodica. A las que NO esten aqui, si (si el interruptor de abajo
            # esta encendido), cada N min mientras esten al frente.
            'registradas': App.registradas() if enabled else [],
            'capturar_no_registradas': bool(
                enabled and settings.mobile_screenshot_capture_unregistered),
            'solicitar': [],
        }
        if enabled:
            pend = Cmd.search([('device_id', '=', dev.id),
                               ('kind', '=', 'screenshot'),
                               ('state', '=', 'pending')])
            block['solicitar'] = [{'id': c.id, 'reason': c.payload or ''} for c in pend]
            if pend:
                pend.write({'state': 'sent', 'sent_at': fields.Datetime.now()})
        return block

    @http.route('/foco/mobile/capture', type='http', auth='public',
                methods=['POST'], csrf=False)
    def mobile_capture(self, **kw):
        """Recibe UN pantallazo del telefono (imagen en base64 + metadatos). El
        interruptor se re-verifica dentro de `registrar`: apagado no guarda."""
        dev = self._auth_mobile()
        if not dev:
            return request.make_json_response({'error': 'unauthorized'}, status=401)
        data = self._body()
        if data is None:
            return request.make_json_response({'error': 'bad_json'}, status=400)
        if dev.sudo().solo_clientes:
            return request.make_json_response({'error': 'solo_clientes'}, status=403)
        cid = request.env['foco.mobile.capture'].sudo().registrar(dev, data)
        return request.make_json_response({'ok': True, 'id': cid})

    @http.route('/foco/mobile/ingest', type='http', auth='public',
                methods=['POST'], csrf=False)
    def mobile_ingest(self, **kw):
        dev = self._auth_mobile()
        if not dev:
            return request.make_json_response({'error': 'unauthorized'}, status=401)
        data = self._body()
        if data is None:
            return request.make_json_response({'error': 'bad_json'}, status=400)
        # App de clientes: solo se anota que sigue viva y su version. Lo demas
        # -ubicacion, uso, llamadas, salud- NO se guarda aunque llegara, y no se
        # le manda politica, ordenes ni capturas.
        if dev.sudo().solo_clientes:
            meta = data.get('device') or {}
            dvals = {'last_seen': fields.Datetime.now(),
                     'removed': False, 'removed_at': False, 'removed_reason': False}
            for k_in, k_field in (('os', 'os_version'), ('app_version', 'app_version')):
                if meta.get(k_in):
                    dvals[k_field] = meta[k_in]
            dev.sudo().write(dvals)
            return request.make_json_response(
                {'ok': True, 'stored': False, 'solo_clientes': True})

        s = request.env['foco.settings'].sudo().get_settings()

        # Metadatos del equipo: se guardan aunque el monitoreo este apagado
        # -saber que un telefono sigue vivo y con cuanta bateria no es vigilancia-.
        meta = data.get('device') or {}
        # Reporto: sigue vivo. Si estaba marcado retirado, se limpia (volvio).
        dvals = {'last_seen': fields.Datetime.now(),
                 'removed': False, 'removed_at': False, 'removed_reason': False}
        if meta.get('battery') not in (None, ''):
            dvals['battery'] = _int(meta.get('battery'))
        for k_in, k_field in (('os', 'os_version'), ('app_version', 'app_version'),
                              ('phone', 'phone_number')):
            if meta.get(k_in):
                dvals[k_field] = meta[k_in]

        # Salud del agente (P0-3): va SIEMPRE, aunque el monitoreo este apagado
        # -es telemetria del equipo, no del empleado-. Se mezcla en dvals para
        # escribirse en una sola operacion en cualquiera de las dos ramas.
        dvals.update(dev._health_vals(data.get('health')))
        # Ultimo resultado de la ventana nocturna de actualizacion de apps (solo
        # se escribe cuando cambia; el telefono lo repite en cada envio).
        dvals.update(dev.sudo()._play_update_vals(data.get('play_update')))
        # Lo que el telefono necesita saber para comportarse, mas la hora local
        # de su ventana de actualizacion de apps (viene del perfil del equipo).
        config = dict(s.mobile_config())
        config['update_hour'] = dev.sudo()._update_hour()

        # Resultados de las instalaciones por Play que reporta el agente
        # (instalada / fallo / sin_cuenta / sin_accesibilidad). Se aplican ANTES
        # de armar solicitudes y politica, para que una recien instalada se cierre
        # y deje de pedirse en este mismo ciclo.
        request.env['foco.mobile.app.request'].sudo().aplicar_play_hechos(
            data.get('play_hechos') or [])

        # Resultados de las instalaciones SILENCIOSAS por APK (Instalador): la
        # versión que de verdad quedó instalada (WhatsApp y demás apps empujadas
        # por APK). Actualiza el inventario del teléfono para ver la flota al día.
        dev.sudo()._aplicar_instalar_hechos(data.get('instalar_hechos') or [])

        # Las solicitudes de apps y su respuesta viajan en CADA envio, con o
        # sin monitoreo: pedir una app no es un dato medido de la persona, es
        # un tramite suyo, y la respuesta le tiene que llegar.
        solicitudes = request.env['foco.mobile.app.request'].sudo().para_telefono(dev)

        # La politica del equipo gestionado (Foco como administrador del
        # telefono): que se bloquea, que apps se ocultan, que sitios. Viaja
        # SIEMPRE, con o sin monitoreo: restringir el equipo no es medir a la
        # persona. El telefono solo la aplica si es Device Owner.
        politica = dev.sudo()._politica_agente()

        # Ordenes a distancia (bloquear pantalla, reiniciar, restablecer de
        # fabrica, dar de baja) que Foco ejecuta como DUEÑO del equipo, sin
        # Google. Viajan SIEMPRE, con o sin monitoreo: mandar un equipo de la
        # empresa no es medir a la persona. El telefono confirma las ejecutadas
        # con `comandos_hechos` en su siguiente envio; aqui se cierran.
        Cmd = request.env['foco.mobile.command'].sudo()
        Cmd.marcar_hechas(data.get('comandos_hechos') or [])
        comandos = Cmd.para_telefono(dev)

        # El interruptor general MANDA del lado del servidor.
        if not s.mobile_enabled:
            dev.sudo().write(dvals)
            return request.make_json_response(
                {'ok': True, 'stored': False, 'config': config,
                 'screenshot': self._mobile_screenshot_block(dev, s),
                 'solicitudes': solicitudes, 'politica': politica,
                 'comandos': comandos})

        Ev = request.env['foco.event']
        Loc = request.env['foco.location'].sudo()
        Usage = request.env['foco.mobile.usage'].sudo()
        Call = request.env['foco.call'].sudo()
        n_loc = n_usg = n_call = 0

        # --- ubicaciones ---
        # Se DEDUPLICAN por (dispositivo, momento): en una red movil un lote que
        # se subio pero cuya respuesta se perdio se reintenta, y sin esto cada
        # reintento duplicaria el recorrido. Dos puntos con el mismo segundo son,
        # para el intervalo que se maneja, el mismo punto.
        locs = data.get('locations') or []
        ats = [a for a in (Ev._parse_utc(l.get('at')) for l in locs) if a]
        vistos = set()
        if ats:
            for r in Loc.search([('device_id', '=', dev.id), ('at', 'in', ats)]):
                vistos.add(fields.Datetime.to_string(r.at))
        ult = None
        for l in locs:
            at = Ev._parse_utc(l.get('at'))
            if not at:
                continue
            clave = fields.Datetime.to_string(at)
            if clave in vistos:
                continue
            vistos.add(clave)
            Loc.create({
                'device_id': dev.id, 'at': at,
                'lat': l.get('lat') or 0.0, 'lon': l.get('lon') or 0.0,
                'accuracy': l.get('accuracy') or 0.0,
                'speed': l.get('speed') or 0.0,
                'battery': _int(l.get('battery')),
                'source': l.get('source') or '',
            })
            n_loc += 1
            if not ult or at > ult['at']:
                ult = {'at': at, 'lat': l.get('lat') or 0.0, 'lon': l.get('lon') or 0.0}
        if ult:
            dvals.update({'last_lat': ult['lat'], 'last_lon': ult['lon'],
                          'last_fix_at': ult['at']})

        # --- uso de apps (upsert idempotente por dia + paquete) ---
        pares_app = []
        for u in (data.get('usage') or []):
            pkg = (u.get('package') or '').strip()
            d = fields.Date.to_date(u.get('date'))
            if not pkg or not d:
                continue
            vals = {'foreground_seconds': _int(u.get('seconds'))}
            if u.get('label'):
                vals['app_label'] = u['label']
            row = Usage.search([('device_id', '=', dev.id), ('date', '=', d),
                                ('package', '=', pkg)], limit=1)
            if row:
                row.write(vals)
            else:
                vals.update({'device_id': dev.id, 'date': d, 'package': pkg})
                Usage.create(vals)
            pares_app.append((pkg, u.get('label')))
            n_usg += 1
        # El catalogo de apps moviles se auto-descubre del mismo uso: cada
        # paquete nuevo entra SIN registrar y decide si se le toma captura.
        request.env['foco.mobile.app'].sudo().descubrir(pares_app)

        # --- llamadas (dedup por el _ID del propio Android) ---
        _DIR = {'in': 'in', 'incoming': 'in', 'out': 'out', 'outgoing': 'out',
                'missed': 'missed', 'rejected': 'rejected', 'blocked': 'blocked'}
        for c in (data.get('calls') or []):
            at = Ev._parse_utc(c.get('at'))
            if not at:
                continue
            ext = str(c.get('id') or '').strip()
            if ext and Call.search_count([('device_id', '=', dev.id),
                                          ('external_id', '=', ext)]):
                continue
            Call.create({
                'device_id': dev.id, 'at': at,
                'number': c.get('number') or '',
                'contact': c.get('contact') or '',
                'direction': _DIR.get((c.get('direction') or '').lower(), 'other'),
                'duration_seconds': _int(c.get('duration')),
                'external_id': ext or False,
            })
            n_call += 1

        dev.sudo().write(dvals)
        return request.make_json_response({
            'ok': True, 'stored': True,
            'counts': {'locations': n_loc, 'usage': n_usg, 'calls': n_call},
            'config': config,
            'screenshot': self._mobile_screenshot_block(dev, s),
            'solicitudes': solicitudes, 'politica': politica,
            'comandos': comandos})

    # ------------------------------------------------ solicitudes de apps
    #
    # La persona pide una app desde Foco en su telefono. En un telefono
    # gestionado con Android Enterprise la Play Store solo muestra lo aprobado,
    # asi que pedir es la unica via de tener algo mas.
    @http.route('/foco/mobile/app_request', type='http', auth='public',
                methods=['POST'], csrf=False)
    def mobile_app_request(self, **kw):
        dev = self._auth_mobile()
        if not dev:
            return request.make_json_response({'error': 'unauthorized'}, status=401)
        data = self._body()
        if data is None:
            return request.make_json_response({'error': 'bad_json'}, status=400)
        Req = request.env['foco.mobile.app.request'].sudo()
        rec, error = Req.desde_telefono(dev, data)
        if error:
            return request.make_json_response({'ok': False, 'error': error}, status=400)
        return request.make_json_response({
            'ok': True, 'id': rec.id, 'solicitudes': Req.para_telefono(dev)})

    # ------------------------------------------------ cerebro del agente de Play
    #
    # El agente que instala desde la Play (el "robot") consulta aqui cuando no
    # reconoce la pantalla con sus textos de siempre: manda los nodos clickeables
    # y el servidor (IA) decide que tocar. Asi, si la Play cambia la interfaz, se
    # ajusta en Odoo sin recompilar el APK. Respuesta: {action, x?, y?}.
    @http.route('/foco/mobile/play_action', type='http', auth='public',
                methods=['POST'], csrf=False)
    def mobile_play_action(self, **kw):
        dev = self._auth_mobile()
        if not dev:
            return request.make_json_response({'error': 'unauthorized'}, status=401)
        data = self._body()
        if data is None:
            return request.make_json_response({'error': 'bad_json'}, status=400)
        accion = request.env['foco.mobile.app.request'].sudo().play_accion_ia(
            data.get('package') or '', data.get('nodos') or [])
        return request.make_json_response(accion)

    # ------------------------------------------------ Android Enterprise
    #
    # Google vuelve aqui al terminar el alta de la empresa, con el token de la
    # empresa en la URL. Solo un administrador de Foco con sesion lo completa.
    @http.route('/foco/amapi/callback', type='http', auth='user')
    def amapi_callback(self, enterpriseToken=None, **kw):
        if not request.env.user.has_group('foco_monitor.group_foco_manager'):
            return request.not_found()
        s = request.env['foco.settings'].sudo().get_settings_global()
        destino = '/odoo/action-foco_monitor.foco_settings_movil_action'
        if not enterpriseToken or not s.amapi_signup_name:
            return request.redirect(destino)
        try:
            res = request.env['foco.amapi'].sudo().registrar(
                s.amapi_signup_name, enterpriseToken, s.amapi_enterprise_display)
            s.write({'amapi_enterprise': res.get('name'), 'amapi_signup_name': False,
                     'amapi_ultimo_error': False})
        except UserError as e:
            s.write({'amapi_ultimo_error': str(e)[:500]})
        return request.redirect(destino)

    @http.route('/foco/download', type='http', auth='public', methods=['GET'])
    def download(self, **kw):
        s = request.env['foco.settings'].sudo().get_settings_global()
        if not s.installer:
            return request.not_found()
        content = base64.b64decode(s.installer)
        fn = s.installer_name or 'FERBA-Foco-Setup.exe'
        return request.make_response(content, headers=[
            ('Content-Type', 'application/octet-stream'),
            ('Content-Disposition', 'attachment; filename="%s"' % fn)])

    # ------------------------------------------- actualizacion del agente
    #
    # Mismo patron que /foco/app/latest para el movil. Lo consulta el servicio
    # de cada equipo (con su api_key), compara el codigo con el suyo y, si el
    # publicado es mayor, baja el binario y lo verifica con la huella antes
    # de instalarlo.
    @http.route('/foco/agent/latest', type='http', auth='public',
                methods=['POST'], csrf=False)
    def agent_latest(self, **kw):
        computer = self._auth()
        if not computer:
            return request.make_json_response({'error': 'unauthorized'}, status=401)
        s = request.env['foco.settings'].sudo().get_settings_global()
        return request.make_json_response(s.agent_latest())

    @http.route('/foco/agent/binario', type='http', auth='public', methods=['GET'])
    def agent_binario(self, **kw):
        computer = self._auth()
        if not computer:
            return request.make_json_response({'error': 'unauthorized'}, status=401)
        s = request.env['foco.settings'].sudo().get_settings_global()
        if not (s.installer and s.agent_autoupdate and s.installer_sha256):
            return request.not_found()
        content = base64.b64decode(s.installer)
        fn = s.installer_name or 'FERBA-Foco-Setup.exe'
        return request.make_response(content, headers=[
            ('Content-Type', 'application/octet-stream'),
            ('Content-Length', str(len(content))),
            ('X-Foco-Sha256', s.installer_sha256),
            ('Content-Disposition', 'attachment; filename="%s"' % fn)])

    # ------------------------------------------------ «mi dia» para la persona
    #
    # Lo que Foco midio HOY de la persona de este equipo, para que lo vea ELLA
    # (foco-agent.exe --mi-dia). Solo lo suyo: el equipo autenticado decide de
    # quien es la pregunta, no hay parametro de empleado.
    @http.route('/foco/agent/mi_dia', type='http', auth='public',
                methods=['POST'], csrf=False)
    def agent_mi_dia(self, **kw):
        computer = self._auth()
        if not computer:
            return request.make_json_response({'error': 'unauthorized'}, status=401)
        try:
            datos = request.env['foco.usage'].sudo().mi_dia(computer.sudo())
        except Exception:
            _logger.exception('Foco: no se pudo armar "mi dia" del equipo %s', computer.id)
            return request.make_json_response({'ok': False, 'error': 'server'}, status=500)
        return request.make_json_response(datos)

    @http.route('/foco/absence_answer', type='http', auth='public',
                methods=['POST'], csrf=False)
    def absence_answer(self, **kw):
        """Respuesta desde la VENTANA DEL AGENTE."""
        computer = self._auth()
        if not computer:
            return request.make_json_response({'error': 'unauthorized'}, status=401)
        data = self._body()
        if data is None:
            return request.make_json_response({'error': 'bad_json'}, status=400)
        try:
            absence_id = int(data.get('absence_id') or 0)
        except (TypeError, ValueError):
            absence_id = 0
        rec = request.env['foco.absence'].sudo().search([
            ('id', '=', absence_id),
            ('employee_id', '=', computer.employee_id.id)], limit=1)
        if not rec:
            return request.make_json_response({'error': 'not_found'}, status=404)
        return request.make_json_response(
            rec.answer(data.get('reason'), data.get('note'), via='agente'))

    @http.route('/foco/justificar/<string:token>', type='http', auth='public',
                methods=['GET', 'POST'], csrf=False, website=False)
    def justify(self, token, **post):
        """Pagina publica: el empleado justifica sin usuario de Odoo."""
        employee = request.env['hr.employee']._foco_by_token(token)
        if not employee:
            return request.render('foco_monitor.justify_invalid', {})
        # Las reglas de justificacion son las de la empresa de esa persona.
        self._con_empresa(None, empleado=employee)

        Absence = request.env['foco.absence'].sudo()
        if request.httprequest.method == 'POST':
            guardadas = 0
            sin_nota = 0
            for key, reason in post.items():
                if not key.startswith('reason_') or not reason:
                    continue
                try:
                    rid = int(key[len('reason_'):])
                except ValueError:
                    continue
                rec = Absence.search([('id', '=', rid),
                                      ('employee_id', '=', employee.id)], limit=1)
                if not rec:
                    continue
                res = rec.answer(reason, post.get('note_%s' % rid), via='web')
                if res.get('ok'):
                    guardadas += 1
                elif res.get('error') == 'nota_requerida':
                    # «Otro» sin texto: el periodo sigue pendiente y hay que
                    # decirlo, no dejar que la pagina parezca que guardo.
                    sin_nota += 1
            # POST-Redirect-GET. Sin esto, recargar REENVIA el formulario y el
            # navegador pregunta "reenviar?". Paso de verdad durante las pruebas.
            return request.redirect('/foco/justificar/%s?guardados=%d&sin_nota=%d'
                                    % (token, guardadas, sin_nota))

        try:
            saved = int(post.get('guardados') or 0)
        except (TypeError, ValueError):
            saved = 0
        try:
            sin_nota = int(post.get('sin_nota') or 0)
        except (TypeError, ValueError):
            sin_nota = 0
        pendientes = Absence.pending_for_employee(employee)
        return request.render('foco_monitor.justify_page', {
            'employee': employee,
            'items': pendientes.payload(),
            'reasons': request.env['foco.absence']._fields['reason'].selection,
            'saved': saved,
            'sin_nota': sin_nota,
        })

    @http.route('/foco/command_result', type='http', auth='public',
                methods=['POST'], csrf=False)
    def command_result(self, **kw):
        computer = self._auth()
        if not computer:
            return request.make_json_response({'error': 'unauthorized'}, status=401)
        data = self._body()
        if data is None:
            return request.make_json_response({'error': 'bad_json'}, status=400)
        Command = request.env['foco.command'].sudo()
        cmd = Command.search([
            ('id', '=', int(data.get('command_id') or 0)),
            ('computer_id', '=', computer.id)], limit=1)
        if not cmd:
            return request.make_json_response({'error': 'not_found'}, status=404)
        cmd.write({
            'state': 'error' if data.get('state') == 'error' else 'done',
            'result': data.get('result') or '',
            'done_at': fields.Datetime.now()})
        # Avisar a quien la pidio, con la campanita de Odoo. Se hace DESPUES del
        # write -sobre el estado ya guardado- y sin dejar que un fallo del aviso
        # tumbe la confirmacion: el agente necesita su 200 para dar la orden por
        # cerrada, aunque la notificacion no saliera.
        try:
            cmd.notificar_resultado()
        except Exception:
            _logger.exception('Foco: no se pudo notificar el resultado de la orden %s', cmd.id)
        return request.make_json_response({'ok': True})

    # --------------------------------------------------------------- ordenes
    @http.route('/foco/commands', type='http', auth='public',
                methods=['POST'], csrf=False)
    def commands(self, **kw):
        """«Hay ordenes para mi?» y nada mas.

        POR QUE UN ENDPOINT APARTE
            El envio de datos (`/foco/ingest`) es pesado y corre cada 5
            minutos. Colgar de el las ordenes de control remoto significaba que
            un boton pulsado en Odoo tardaba hasta cinco minutos en llegar, y
            ese retraso hacia inutil justamente lo que tiene que ser inmediato:
            bloquear un equipo, o pedir una captura de lo que esta pasando
            AHORA -que en cinco minutos ya no esta pasando-.

            Este responde unos cientos de bytes y lo llama el agente cada ~25 s.
            Con treinta equipos son 1.2 peticiones por segundo; el envio pesado
            sigue siendo cada 5 minutos.

        POR QUE NO UN WEBSOCKET
            Odoo 19 trae bus y seria empuje de verdad, pero mete una conexion
            persistente y una maquina de reconexion a un agente que hoy no
            guarda estado entre envios. Su modo de falla es peor que el de un
            sondeo: se desconecta en silencio y nadie se entera hasta que una
            orden no llega. Queda como camino de mejora si 25 s no alcanzan.
        """
        computer = self._auth()
        if not computer:
            return request.make_json_response({'error': 'unauthorized'}, status=401)
        Command = request.env['foco.command'].sudo()
        cmds = Command.search([('computer_id', '=', computer.id),
                               ('state', '=', 'pending')])
        salida = [{'id': c.id, 'type': c.command_type, 'payload': c.payload or ''}
                  for c in cmds]
        if cmds:
            cmds.write({'state': 'sent', 'sent_at': fields.Datetime.now()})
        # El latido va aqui tambien: si el agente pregunta cada 25 s, el equipo
        # deja de verse «sin senal» por esperar al envio pesado.
        vals = {'last_seen': fields.Datetime.now()}
        vals.update(self._estado_envio(computer, self._body() or {}))
        computer.write(vals)

        # LO QUE HACE FALTA PARA OBEDECER VIAJA CON LA ORDEN.
        #
        # Esto nace de un defecto medido: la orden de captura llegaba por aqui
        # en 19 segundos y el agente la rechazaba con «las capturas estan
        # apagadas en Odoo» cuando estaban encendidas. La razon es que el
        # interruptor solo viajaba en el envio pesado de 5 minutos, asi que un
        # agente recien arrancado obedecia una configuracion que nunca habia
        # recibido.
        #
        # Se manda lo que GOBIERNA o PROTEGE, no todo: el interruptor, el umbral
        # y la lista de apps que nunca se fotografian -que es una garantia y no
        # puede ir con retraso-. Las listas grandes (las clasificadas, las ya
        # capturadas) se quedan en el envio de 5 minutos: solo alimentan el
        # disparador automatico, que por definicion necesita media hora de
        # permanencia, asi que un retraso de cinco minutos ahi no cambia nada.
        ajustes = request.env['foco.settings'].sudo().get_settings()
        return request.make_json_response({
            'ok': True,
            'commands': salida,
            # Estado del soporte TI en el sondeo ligero: si infra lo apago (o el
            # respaldo al cierre), el agente restituye la ventana en <=25 s en
            # vez de esperar el envio pesado de 5 min.
            'soporte': {'activo': bool(computer.soporte_activo)},
            # El estado del checador va en el sondeo ligero a proposito: una
            # entrada o salida checada tiene que cambiar la etiqueta "en
            # jornada" en segundos, no en cinco minutos.
            'asistencia': ajustes.asistencia_para(computer.employee_id, computer),
            'screenshot': {
                'enabled': ajustes.screenshot_enabled,
                'minutos_sin_clasificar': ajustes.screenshot_unclassified_minutes,
                'nunca': request.env['foco.app'].sudo().no_screenshot_apps(),
                # El monitoreo periodico tambien viaja en el sondeo ligero: su
                # intervalo puede ser corto (5-15 min), asi que un agente recien
                # arrancado no debe esperar al envio pesado para empezar.
                'monitor': request.env['foco.watch'].sudo()
                           .monitor_para(computer.employee_id),
                'monitor_sitios': request.env['foco.watch'].sudo()
                                  .monitor_sitios_para(computer.employee_id),
            },
        })

    @http.route('/foco/soporte', type='http', auth='public',
                methods=['POST'], csrf=False)
    def soporte(self, **kw):
        """Soporte TI (TeamViewer): el agente ACTIVA/DESACTIVA el modo
        mantenimiento en su equipo. Activar exige la contrasena de infra, que se
        valida AQUI (no viaja al equipo). Desactivar es libre: solo restituye la
        proteccion. Con el modo activo, /foco/policy responde 'off' (sin bloqueo)
        y la conducta va sin ventana de inactividad."""
        return _reintentando(lambda: self._soporte(**kw))

    def _soporte(self, **kw):
        computer = self._auth()
        if not computer:
            return request.make_json_response({'error': 'unauthorized'}, status=401)
        data = self._body()
        if data is None:
            return request.make_json_response({'error': 'bad_json'}, status=400)
        accion = (data.get('accion') or 'on').strip()
        if accion == 'off':
            computer.sudo().cerrar_soporte(motivo='infra')
            return request.make_json_response({'ok': True, 'activo': False})
        # Activar exige la contrasena de infra (validada contra el hash, no viaja).
        ajustes = request.env['foco.settings'].sudo().de_equipo(computer.sudo())
        if not ajustes.verificar_soporte_pin(data.get('pin') or ''):
            _logger.warning('Foco soporte TI: contrasena incorrecta, equipo %s (%s)',
                            computer.id, computer.name)
            return request.make_json_response({'ok': False, 'error': 'pin'}, status=403)
        computer.sudo().abrir_soporte(
            activada_por='Infra (contrasena)',
            windows_user=(data.get('windows_user') or ''))
        return request.make_json_response({'ok': True, 'activo': True})

    @staticmethod
    def _estado_envio(computer, data):
        """Lo que el agente (desde 2026.10.15.1) cuenta en el sondeo sobre su
        envio de datos y su version. Solo lo que CAMBIO: este sondeo llega cada
        25 s y no debe reescribir la fila del equipo de mas.

        La version va aqui tambien porque la del envio de datos solo se
        actualiza cuando un envio ENTRA: un equipo cuyos envios fallan se veia
        en Odoo con la version vieja aunque ya tuviera la nueva (15-oct-2026)."""
        vals = {}
        version = str(data.get('version') or '')[:32]
        if version and version != (computer.agent_version or ''):
            vals['agent_version'] = version
            try:
                vals['agent_version_code'] = int(data.get('version_code') or 0)
            except (TypeError, ValueError):
                pass
        envio = data.get('envio')
        if not isinstance(envio, dict):
            return vals
        Event = request.env['foco.event']
        try:
            fallos = max(0, int(envio.get('fallos') or 0))
        except (TypeError, ValueError):
            fallos = 0
        nuevo = {
            'push_fails': fallos,
            'push_error': (str(envio.get('error') or '')[:240] or False) if fallos else False,
            'push_error_since': (Event._parse_utc(envio.get('desde')) or False) if fallos else False,
        }
        # El ultimo envio que entro lo pone el SERVIDOR al recibirlo (_ingest);
        # la hora del equipo solo llena el hueco de un equipo que no ha logrado
        # entrar desde que existe este campo.
        ok_at = Event._parse_utc(envio.get('ultimo_ok'))
        if ok_at and not computer.push_ok_at:
            nuevo['push_ok_at'] = ok_at
        for campo, valor in nuevo.items():
            if computer[campo] != valor:
                vals[campo] = valor
        return vals

    # ------------------------------------------------------------- capturas
    @http.route('/foco/capture', type='http', auth='public',
                methods=['POST'], csrf=False)
    def capture(self, **kw):
        """Recibe una captura de pantalla del equipo.

        La comprobacion del interruptor general vive en el modelo, no aqui: un
        agente viejo -o alguien llamando a mano- no puede saltarsela. «Apagado
        significa que no se guarda nada» tiene que sostenerlo el servidor, que
        es la unica pieza que no se puede reemplazar por una version parcheada.
        """
        computer = self._auth()
        if not computer:
            return request.make_json_response({'error': 'unauthorized'}, status=401)
        data = self._body()
        if data is None:
            return request.make_json_response({'error': 'bad_json'}, status=400)
        cid = request.env['foco.capture'].sudo().registrar(computer, data)
        if not cid:
            return request.make_json_response({'ok': False, 'stored': 0,
                                               'reason': 'apagado'})
        return request.make_json_response({'ok': True, 'stored': 1, 'id': cid})

    # ------------------------------------------------------------- reportes
    @http.route('/foco/reporte.csv', type='http', auth='user', methods=['GET'])
    def reporte_csv(self, desde=None, hasta=None, empleado=None, grano='dia', **kw):
        """El detalle medido, para analizarlo fuera.

        Va por una ruta de descarga y no por un boton que arme el archivo en el
        navegador por dos razones que se notan al usarlo: el archivo sale con
        NOMBRE propio -«foco-Desarrollo-2026-09-14_2026-09-20.csv»-, y el
        periodo no lo limita la memoria del navegador.

        `grano` agrupa por dia, semana o mes. Un mes de detalle diario por
        aplicacion son miles de renglones; quien quiere la tendencia no los
        quiere, y quien quiere auditar un dia si.

        Permisos: `auth='user'` deja pasar a cualquier usuario con sesion, asi
        que el grupo se comprueba aqui. Esto expone actividad de PERSONAS: que
        el filtro dependiera solo de que nadie adivine la URL no seria un
        permiso.
        """
        env = request.env
        if not env.user.has_group('foco_monitor.group_foco_user'):
            return request.not_found()

        hoy = fields.Date.context_today(env['foco.usage'])
        d1 = fields.Date.to_date(desde) or hoy
        d2 = fields.Date.to_date(hasta) or hoy
        if d2 < d1:
            d1, d2 = d2, d1

        dominio = [('date', '>=', d1), ('date', '<=', d2)]
        emp_ids = [int(x) for x in (empleado or '').split(',') if x.strip().isdigit()]
        if emp_ids:
            dominio.append(('employee_id', 'in', emp_ids))
        # Las reglas de registro del modelo siguen aplicando: quien solo ve su
        # departamento exporta su departamento, no la empresa.
        filas = env['foco.usage'].search(dominio, order='date, employee_id')

        def cubeta(fecha):
            if grano == 'mes':
                return fecha.strftime('%Y-%m')
            if grano == 'semana':
                ini = fecha - timedelta(days=fecha.weekday())
                return '%s (sem)' % ini.isoformat()
            return fecha.isoformat()

        # Se agrega por periodo + persona + app + sitio/archivo. Mas fino que
        # esto seria volcar la tabla; mas grueso perderia el "en que".
        acumulado = {}
        for f in filas:
            llave = (cubeta(f.date), f.employee_id.id, f.app_id.id,
                     f.document or f.host or '')
            a = acumulado.setdefault(llave, {
                'periodo': cubeta(f.date),
                'empleado': f.employee_id.display_name or '',
                'departamento': f.department_id.display_name or '',
                'aplicacion': f.app_id.display_name or '',
                'ejecutable': f.app_id.exe or '',
                'sitio_o_archivo': f.document or f.host or '',
                'categoria': f.category_id.name or 'Sin clasificar',
                'activo_h': 0.0, 'sin_input_h': 0.0, 'segundo_plano_h': 0.0,
                'llamada_h': 0.0, 'productivas_h': 0.0,
            })
            a['activo_h'] += f.fg_active
            a['sin_input_h'] += f.fg_idle
            a['segundo_plano_h'] += f.background
            a['llamada_h'] += f.call_hours
            a['productivas_h'] += f.productive_hours

        cols = ['periodo', 'empleado', 'departamento', 'aplicacion', 'ejecutable',
                'sitio_o_archivo', 'categoria', 'activo_h', 'sin_input_h',
                'segundo_plano_h', 'llamada_h', 'productivas_h']
        buf = io.StringIO()
        w = csv.DictWriter(buf, fieldnames=cols, extrasaction='ignore',
                           lineterminator='\n')
        w.writeheader()
        for a in sorted(acumulado.values(),
                        key=lambda x: (x['periodo'], x['empleado'], -x['activo_h'])):
            for k in ('activo_h', 'sin_input_h', 'segundo_plano_h',
                      'llamada_h', 'productivas_h'):
                a[k] = round(a[k], 4)
            w.writerow(a)

        quien = 'equipo'
        if len(emp_ids) == 1:
            quien = (env['hr.employee'].browse(emp_ids[0]).name or 'empleado')
        # Sin espacios ni acentos en el nombre: viaja por una cabecera HTTP y
        # acaba en el explorador de archivos de alguien mas.
        quien = ''.join(c if c.isalnum() else '-' for c in quien).strip('-')[:40]
        nombre = 'foco-%s-%s_%s.csv' % (quien, d1.isoformat(), d2.isoformat())

        # BOM: sin el, Excel en Windows abre el UTF-8 con los acentos rotos y
        # el usuario concluye que el sistema exporta basura.
        datos = ('﻿' + buf.getvalue()).encode('utf-8')
        return request.make_response(datos, headers=[
            ('Content-Type', 'text/csv; charset=utf-8'),
            ('Content-Length', len(datos)),
            ('Content-Disposition', content_disposition(nombre)),
        ])

    @http.route('/foco/policy', type='http', auth='public',
                methods=['POST'], csrf=False)
    def policy(self, **kw):
        return _reintentando(lambda: self._policy(**kw))

    def _policy(self, **kw):
        """Que sitios puede abrir este equipo, y que dice el equipo tener puesto.

        Endpoint APARTE de /foco/ingest a proposito. Quien lo llama no es el
        agente sino el servicio del equipo, que corre como SYSTEM: es el unico
        que puede escribir la politica del navegador. Si la lista viajara dentro
        de la respuesta del agente habria que dejarla en un archivo intermedio
        que el propio usuario vigilado puede editar, y el bloqueo se desactivaria
        solo. Aqui el componente privilegiado habla directo con el servidor.

        La misma llamada REPORTA lo aplicado y RECOGE lo vigente. Que las dos
        cosas vayan juntas es lo que permite distinguir "lo bloquee en Odoo" de
        "esta bloqueado en la maquina", que sin esto se ven igual.
        """
        computer = self._auth()
        if not computer:
            return request.make_json_response({'error': 'unauthorized'}, status=401)
        data = self._body()
        if data is None:
            return request.make_json_response({'error': 'bad_json'}, status=400)

        # Version del servicio, si la reporta (desde 2026.09.25). Solo cuando
        # cambia: este reporte llega cada ciclo y cada escritura de mas a la
        # fila del equipo es otra oportunidad de chocar con el envio del agente.
        version_servicio = str(data.get('version_agente') or '')[:32]
        if version_servicio and version_servicio != (computer.service_version or ''):
            computer.sudo().write({'service_version': version_servicio})

        # Navegadores no permitidos que el servicio cerro desde su ultimo
        # reporte (desde 2026.09.26). Van a Actividad como eventos con la hora
        # del cierre y el programa; el servicio reintenta si esto falla, y
        # record_events no duplica.
        cerrados = data.get('cerrados')
        if isinstance(cerrados, list) and cerrados:
            eventos = []
            for c in cerrados[:200]:
                if not isinstance(c, dict) or not c.get('exe'):
                    continue
                eventos.append({
                    'kind': 'navegador_cerrado', 'at': c.get('at'), 'source': 'servicio',
                    'detail': json.dumps({'process': str(c['exe'])[:120]}),
                })
            if eventos:
                # Con SAVEPOINT: un error de base aqui (una llave repetida)
                # abortaba la transaccion entera y, aunque se atrapara, todo lo
                # que seguia -el latido, la politica- moria con "current
                # transaction is aborted" y el servicio recibia 500 en cada
                # ciclo (FBT308DDF, 7/8-oct-2026). Guardar los cierres nunca
                # puede costar la verificacion del bloqueo.
                try:
                    with request.env.cr.savepoint():
                        request.env['foco.event'].sudo().record_events(computer.sudo(), eventos)
                except Exception as e:
                    if _no_se_traga(e):
                        raise
                    _logger.exception('Foco: no se pudieron guardar los cierres de %s', computer.id)

        aplicada = (data.get('applied') or '').strip()[:64]
        if aplicada:
            detalle = (data.get('detail') or '').strip()[:250]
            # La notificacion se decide ANTES del write: compara la version que
            # llega contra la que el equipo tenia, y eso solo se puede leer
            # mientras `policy_version` aun es la anterior. El aviso no puede
            # tumbar el reporte del equipo, asi que va en su propio try.
            try:
                computer.sudo().notificar_politica(aplicada, detalle)
            except Exception as e:
                if _no_se_traga(e):
                    raise
                _logger.exception('Foco: no se pudo notificar la politica de %s',
                                  computer.id)
            vals = {'policy_version': aplicada}
            # `policy_applied_at` SOLO cuando la version cambia: el servicio ahora
            # late en cada ciclo, y sin esto "aplicada" se moveria cada pocos
            # minutos aunque no hubiera cambiado nada.
            if aplicada != (computer.policy_version or ''):
                vals['policy_applied_at'] = fields.Datetime.now()
            # El detalle solo se pisa si viene: el servicio reporta en cada
            # ciclo, y un reporte de rutina sin detalle borraria el mensaje del
            # error que hay que leer.
            if detalle:
                vals['policy_detail'] = detalle
            computer.sudo().write(vals)

        # Latido de verificacion: el equipo confirma (o no) que lo PUESTO en su
        # registro coincide con lo vigente. Es lo que permite ALERTAR cuando un
        # equipo deja de confirmarlo -watchdog caido, tarea desactivada, red
        # cortada- en vez de suponer que sigue bloqueado.
        verificado = data.get('verified')
        if verificado is not None:
            if verificado:
                computer.sudo().write({'policy_verified_at': fields.Datetime.now(),
                                       'policy_drift': False})
            else:
                computer.sudo().write({'policy_drift': True})

        # Retiro: el servicio confirma que libero TODOS los bloqueos y se va a
        # desinstalar (lo pidio Odoo con el boton "Retirar Foco"). Se marca aqui,
        # cuando el equipo lo confirma, no cuando se pidio: asi el estado refleja
        # lo que paso en la maquina. No puede tumbar la respuesta del endpoint.
        if data.get('retired'):
            try:
                computer.sudo().marcar_retirado((data.get('detail') or '').strip())
            except Exception as e:
                if _no_se_traga(e):
                    raise
                _logger.exception('Foco: no se pudo marcar retirado %s', computer.id)

        return request.make_json_response(
            request.env['foco.policy'].sudo().payload_for(computer.sudo()))
