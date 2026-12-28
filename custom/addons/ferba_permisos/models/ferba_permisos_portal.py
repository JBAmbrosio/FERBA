# -*- coding: utf-8 -*-
"""Servicio de la pagina del trabajador.

Todo lo que la pagina puede hacer pasa por aquí y SIEMPRE recibe el empleado de
la sesion: no hay forma de leer ni tocar lo de otra persona. Devuelve datos
simples (dicts) para las plantillas; el controlador no toca el ORM.

Las solicitudes son ausencias NATIVAS (hr.leave): Odoo cuenta dias y horas con
el horario y la zona del empleado, revisa saldo, empalmes y dias obligatorios, y
avisa al responsable del tipo. Este servicio valida antes para dar mensajes
claros; al crear, Odoo vuelve a validar y su mensaje se muestra tal cual.
"""
import os
import re
from datetime import date, datetime, timedelta

from markupsafe import Markup

from odoo import SUPERUSER_ID, fields, models
from odoo.exceptions import UserError, ValidationError

from . import config
from . import formato
from . import redes as redes_mod

DIAS_ADELANTE = 366
DIAS_MAX_SOLICITUD = 60
MAX_MOTIVO = 500
MAX_ARCHIVOS = 3
MAX_BYTES_ARCHIVO = 8 * 1024 * 1024
ESTADOS = {
    'confirm': 'Por aprobar',
    'validate1': 'Por aprobar',
    'validate': 'Aprobada',
    'refuse': 'Rechazada',
    'cancel': 'Cancelada',
}
CANCELABLES = ('confirm', 'validate1')
ORIGEN_TXT = {'computadora': 'la computadora', 'tableta': 'la tableta'}
# En un equipo registrado (la tableta) no se suben archivos: no hay de donde tomarlos.
AVISO_SIN_DOCUMENTOS = 'Si tienes un comprobante, entrégaselo a Recursos Humanos.'
_HORA = re.compile(r'^([01]?\d|2[0-3]):([0-5]\d)$')


def _fechas(leave):
    """Fechas pedidas (dia local del empleado). Las ausencias muy viejas pueden no traer
    request_date_*: entonces se usa la fecha de date_from/date_to."""
    return (leave.request_date_from or leave.date_from.date(),
            leave.request_date_to or leave.date_to.date())


class PermisoInvalido(UserError):
    """Algo que el trabajador puede corregir. El mensaje se le muestra tal cual."""


def tipo_archivo(contenido):
    """Tipo real del archivo por su contenido (no por la extension), o None."""
    if contenido.startswith(b'%PDF-'):
        return 'application/pdf', 'pdf'
    if contenido.startswith(b'\xff\xd8\xff'):
        return 'image/jpeg', 'jpg'
    if contenido.startswith(b'\x89PNG\r\n\x1a\n'):
        return 'image/png', 'png'
    if contenido[:4] == b'RIFF' and contenido[8:12] == b'WEBP':
        return 'image/webp', 'webp'
    if contenido[4:8] == b'ftyp' and contenido[8:12] in (
            b'heic', b'heix', b'hevc', b'heim', b'heis', b'mif1', b'msf1'):
        return 'image/heic', 'heic'
    return None


class FerbaPermisosPortal(models.AbstractModel):
    _name = 'ferba.permisos.portal'
    _description = 'Vacaciones y permisos con NIP: servicio de la página del trabajador'

    # ------------------------------------------------------------------
    # Entorno y elegibilidad
    # ------------------------------------------------------------------
    def _entorno(self, emp):
        """Entorno de trabajo de la pagina: OdooBot (como los formularios publicos de
        Odoo), en espanol y con la empresa del empleado activa. Es el UNICO lugar donde
        el servicio sube de privilegios."""
        idioma = 'es_MX' if self.env['res.lang'].sudo().search_count(
            [('code', '=', 'es_MX'), ('active', '=', True)]) else self.env.context.get('lang')
        contexto = dict(self.env.context, lang=idioma,
                        allowed_company_ids=[emp.company_id.id])
        return self.env(user=SUPERUSER_ID, context=contexto)

    def _dominio_elegibles(self, cfg):
        dominio = [('active', '=', True), ('pin', '!=', False)]
        if cfg.empresa_ids:
            dominio.append(('company_id', 'in', list(cfg.empresa_ids)))
        return dominio

    def _es_elegible(self, emp, cfg=None):
        cfg = cfg or config.leer(self.env)
        return bool(emp) and bool(emp.sudo().filtered_domain(self._dominio_elegibles(cfg)))

    def _empleado_vigente(self, employee_id, cfg=None):
        """Empleado de una sesion abierta, si sigue pudiendo entrar (pudo quedar
        archivado o sin NIP mientras tanto)."""
        emp = self.env['hr.employee'].sudo().browse(int(employee_id or 0)).exists()
        return emp if self._es_elegible(emp, cfg) else self.env['hr.employee']

    def _red_permitida(self, ip, cfg=None):
        cfg = cfg or config.leer(self.env)
        return cfg.abierta or redes_mod.ip_en_redes(ip, cfg.redes)

    def _por_liga(self, token):
        token = (token or '').strip()
        if len(token) < 20:
            return self.env['hr.employee']
        emp = self.env['hr.employee'].sudo().search(
            [('ferba_permisos_token', '=', token)], limit=1)
        return emp if self._es_elegible(emp) else self.env['hr.employee']

    def _equipo_vigente(self, equipo_id):
        """Nombre del equipo registrado `equipo_id` si sigue autorizado, o ''.

        Un equipo registrado es, por ejemplo, una tableta del checador: el modulo que
        los registra (ferba_permisos_checador) sobrescribe este metodo. Sin el, ningun
        equipo esta autorizado y una sesion abierta desde uno se cierra.
        """
        return ''

    def _puerta_vigente(self, emp, token_liga, ip, cfg=None, equipo_id=None):
        """La puerta por la que entro la sesion sigue abierta en esta peticion.

        Desde un equipo registrado: ese equipo sigue autorizado (no lo revocaron).
        Con liga: la liga sigue siendo la de esa persona (RH no la quito ni la cambio).
        Si no: la peticion sigue viniendo de una red permitida. La regla de la puerta
        rige tambien adentro, no solo al escribir el NIP.
        """
        if equipo_id:
            return bool(self._equipo_vigente(equipo_id))
        if token_liga:
            return self._por_liga(token_liga) == emp
        return self._red_permitida(ip, cfg)

    def _buscar(self, texto, limite=8):
        palabras = [p for p in (texto or '').split() if p]
        if len(''.join(palabras)) < 3:
            return []
        dominio = self._dominio_elegibles(config.leer(self.env))
        dominio += [('name', 'ilike', p) for p in palabras[:4]]
        empleados = self.env['hr.employee'].sudo().search(dominio, order='name', limit=limite)
        return [{'id': e.id, 'nombre': e.name, 'area': e.department_id.name or ''}
                for e in empleados]

    def _iniciales(self, emp):
        return formato.iniciales(emp.name)

    def _responsables(self, emp, cfg=None):
        """A quien se avisa de un bloqueo: los usuarios de Ajustes o, si no hay, los
        responsables de los tipos que se piden con NIP en su empresa."""
        cfg = cfg or config.leer(self.env)
        Usuarios = self.env['res.users'].sudo()
        if cfg.avisar_ids:
            return Usuarios.browse(list(cfg.avisar_ids)).exists().filtered('active')
        return self._tipos_rs(emp).responsible_ids.filtered('active')

    # ------------------------------------------------------------------
    # Lectura
    # ------------------------------------------------------------------
    def _dominio_tipos(self, empresa):
        """Tipos que se piden con NIP en `empresa` (los suyos y los de todas)."""
        return [
            ('ferba_autoservicio', '=', True),
            ('leave_validation_type', '!=', 'no_validation'),
            '|', ('company_id', '=', False), ('company_id', '=', empresa.id),
        ]

    def _tipos_rs(self, emp):
        return self.env['hr.leave.type'].sudo().search(
            self._dominio_tipos(emp.company_id), order='sequence, id')

    def _saldos_por_tipo(self, emp, tipos, fecha=None):
        """{tipo_id: datos de saldo de Odoo} para los tipos que piden asignacion."""
        con_saldo = tipos.filtered('requires_allocation')
        if not con_saldo:
            return {}
        env = self._entorno(emp)
        emp_env = emp.with_env(env)
        datos = con_saldo.with_env(env).get_allocation_data(emp_env, fecha or fields.Date.today())
        return {fila[3]: fila[1] for fila in datos.get(emp_env, [])}

    def _tipos(self, emp):
        tipos = self._tipos_rs(emp)
        saldos = self._saldos_por_tipo(emp, tipos)
        resultado = []
        for t in tipos:
            fila = {
                'id': t.id,
                'nombre': t._ferba_nombre(),
                'ayuda': t.ferba_ayuda_trabajador or '',
                'unidad': t.request_unit,
                'documento': t.support_document,
                'requiere_saldo': t.requires_allocation,
                'saldo': None,
            }
            if t.requires_allocation:
                s = saldos.get(t.id) or {}
                disponible = s.get('virtual_remaining_leaves', 0.0)
                fila['saldo'] = {
                    'disponible': disponible,
                    'disponible_txt': formato.cantidad(disponible, t.request_unit),
                    'total_txt': formato.cantidad(s.get('max_leaves', 0.0), t.request_unit),
                    'usado_txt': formato.cantidad(s.get('leaves_taken', 0.0), t.request_unit),
                    'por_aprobar': s.get('leaves_requested', 0.0),
                    'por_aprobar_txt': formato.cantidad(s.get('leaves_requested', 0.0),
                                                        t.request_unit),
                    'tiene': bool(s.get('max_leaves')),
                }
            resultado.append(fila)
        return resultado

    def _solicitudes(self, emp, limite=40):
        hoy = fields.Date.today()
        leaves = self.env['hr.leave'].sudo().search([
            ('employee_id', '=', emp.id),
            ('date_to', '>=', datetime.combine(hoy - timedelta(days=365), datetime.min.time())),
        ], order='date_from desc, id desc', limit=limite)
        filas = []
        for lv in leaves:
            tipo = lv.holiday_status_id
            unidad = tipo.request_unit
            desde, hasta = _fechas(lv)
            texto = formato.rango(desde, hasta, hoy)
            if unidad == 'hour' and desde == hasta:
                texto += ', de %s a %s' % (formato.hora(lv.request_hour_from),
                                           formato.hora(lv.request_hour_to))
            filas.append({
                'id': lv.id,
                'tipo': tipo._ferba_nombre(),
                'cuando': texto,
                'duracion': formato.duracion(lv.number_of_days, lv.number_of_hours, unidad),
                'estado': lv.state,
                'estado_txt': ESTADOS.get(lv.state, lv.state),
                'mensaje': lv.ferba_mensaje_trabajador or '',
                'puede_cancelar': lv.state in CANCELABLES and bool(lv.ferba_origen),
            })
        return filas

    # ------------------------------------------------------------------
    # Validar y calcular
    # ------------------------------------------------------------------
    def _leer_fecha(self, valor, nombre):
        try:
            return date.fromisoformat((valor or '').strip())
        except ValueError:
            raise PermisoInvalido('Escribe la fecha %s.' % nombre)

    def _leer_hora(self, valor, nombre):
        m = _HORA.match((valor or '').strip())
        if not m:
            raise PermisoInvalido('Escribe la hora %s (por ejemplo 08:30).' % nombre)
        return int(m.group(1)) + int(m.group(2)) / 60.0

    def _validar(self, emp, datos):
        """Lee y valida lo que mando el trabajador. Devuelve los valores para hr.leave
        (sin el origen) y el tipo. Lanza PermisoInvalido con un mensaje claro."""
        cfg = config.leer(self.env)
        try:
            tipo_id = int(datos.get('tipo') or 0)
        except (TypeError, ValueError):
            tipo_id = 0
        tipo = self._tipos_rs(emp).filtered(lambda t: t.id == tipo_id)
        if not tipo:
            raise PermisoInvalido('Elige qué vas a pedir.')

        hoy = fields.Date.today()
        unidad = tipo.request_unit
        desde = self._leer_fecha(datos.get('desde'), 'de inicio')
        hasta = desde if unidad == 'hour' or not datos.get('hasta') else \
            self._leer_fecha(datos.get('hasta'), 'final')
        if hasta < desde:
            raise PermisoInvalido('La fecha final no puede ser antes de la de inicio.')
        if desde < hoy - timedelta(days=cfg.dias_atras):
            raise PermisoInvalido('Solo se puede pedir hasta %d días hacia atrás. Para fechas '
                                  'anteriores habla con Recursos Humanos.' % cfg.dias_atras)
        if hasta > hoy + timedelta(days=DIAS_ADELANTE):
            raise PermisoInvalido('La fecha es demasiado lejana.')
        if (hasta - desde).days + 1 > DIAS_MAX_SOLICITUD:
            raise PermisoInvalido('Una sola solicitud puede ser de hasta %d días.'
                                  % DIAS_MAX_SOLICITUD)

        motivo = (datos.get('motivo') or '').strip()
        if len(motivo) > MAX_MOTIVO:
            raise PermisoInvalido('El motivo es muy largo (máximo %d letras).' % MAX_MOTIVO)

        vals = {
            'employee_id': emp.id,
            'holiday_status_id': tipo.id,
            'request_date_from': desde,
            'request_date_to': hasta,
            'private_name': motivo or False,
        }
        if unidad == 'hour':
            ini = self._leer_hora(datos.get('hora_desde'), 'de inicio')
            fin = self._leer_hora(datos.get('hora_hasta'), 'final')
            if fin <= ini:
                raise PermisoInvalido('La hora final debe ser después de la de inicio.')
            vals.update(request_hour_from=ini, request_hour_to=fin)
        elif unidad == 'half_day':
            periodo = (datos.get('periodo') or 'dia').strip()
            if desde == hasta and periodo in ('am', 'pm'):
                vals.update(request_date_from_period=periodo, request_date_to_period=periodo)
            elif periodo in ('dia', 'am', 'pm'):
                vals.update(request_date_from_period='am', request_date_to_period='pm')
            else:
                raise PermisoInvalido('Elige si es el día completo, la mañana o la tarde.')
        return vals, tipo

    def _empalmes(self, emp, desde_utc, hasta_utc):
        return self.env['hr.leave'].sudo().search([
            ('employee_id', '=', emp.id),
            ('state', 'not in', ('cancel', 'refuse')),
            ('holiday_status_id.allow_request_on_top', '=', False),
            ('date_from', '<', hasta_utc),
            ('date_to', '>', desde_utc),
        ], order='date_from')

    def _evaluar(self, emp, vals, tipo, con_documentos=True):
        """Calcula con una ausencia EN MEMORIA (no se guarda nada) lo que Odoo contaria
        y lo que impediria crearla. `con_documentos` = False cuando se pide desde un
        equipo donde no se pueden subir archivos (la tableta)."""
        env = self._entorno(emp)
        nueva = env['hr.leave'].new(dict(vals))
        dias, horas = nueva.number_of_days, nueva.number_of_hours
        unidad = tipo.request_unit
        pedido = horas if unidad == 'hour' else dias
        errores, avisos = [], []

        if not nueva.date_from or not nueva.date_to or pedido <= 0:
            errores.append('En esas fechas no te toca trabajar (descanso o día festivo), así '
                           'que no hay nada que pedir.')
        else:
            for otra in self._empalmes(emp, nueva.date_from, nueva.date_to):
                errores.append('Ya tienes %s %s (%s).' % (
                    otra.holiday_status_id._ferba_nombre(),
                    formato.rango(*_fechas(otra)),
                    ESTADOS.get(otra.state, otra.state).lower()))
            if nueva.has_mandatory_day:
                errores.append('En esas fechas hay un día obligatorio de trabajo; no se puede '
                               'pedir desde aquí. Habla con Recursos Humanos.')

        saldo_txt = ''
        if tipo.requires_allocation:
            s = self._saldos_por_tipo(emp, tipo, vals['request_date_from']).get(tipo.id) or {}
            disponible = s.get('virtual_remaining_leaves', 0.0)
            if not s.get('max_leaves'):
                errores.append('No tienes %s cargados para esas fechas. Habla con Recursos '
                               'Humanos.' % ('horas' if unidad == 'hour' else 'días'))
            else:
                restante = disponible - pedido
                tope = -tipo.max_allowed_negative if tipo.allows_negative else 0
                if restante < tope - 1e-6:
                    errores.append('Te alcanzan %s y estás pidiendo %s.' % (
                        formato.cantidad(disponible, unidad), formato.cantidad(pedido, unidad)))
                else:
                    saldo_txt = 'Te quedarían %s.' % formato.cantidad(restante, unidad)

        texto = ''
        if pedido > 0:
            cuenta = formato.duracion(dias, horas, unidad)
            texto = 'Cuenta como %s %s.' % (cuenta, formato.rango(
                vals['request_date_from'], vals['request_date_to'], fields.Date.today()))
            if unidad == 'hour':
                texto = 'Cuenta como %s el %s, de %s a %s.' % (
                    cuenta, formato.fecha_larga(vals['request_date_from']),
                    formato.hora(vals['request_hour_from']), formato.hora(vals['request_hour_to']))
        if tipo.support_document:
            avisos.append('Puedes subir el documento (foto o PDF).' if con_documentos
                          else AVISO_SIN_DOCUMENTOS)
        return {'ok': not errores, 'dias': dias, 'horas': horas, 'texto': texto,
                'saldo_txt': saldo_txt, 'errores': errores, 'avisos': avisos}

    def _calcular(self, emp, datos, con_documentos=True):
        try:
            vals, tipo = self._validar(emp, datos)
        except PermisoInvalido as e:
            return {'ok': False, 'texto': '', 'saldo_txt': '', 'errores': [e.args[0]],
                    'avisos': []}
        return self._evaluar(emp, vals, tipo, con_documentos)

    # ------------------------------------------------------------------
    # Escribir
    # ------------------------------------------------------------------
    def _validar_archivos(self, archivos):
        """archivos: [(nombre, bytes)] -> [(nombre_limpio, bytes, mimetype)]."""
        archivos = [(n, c) for n, c in (archivos or []) if c]
        if len(archivos) > MAX_ARCHIVOS:
            raise PermisoInvalido('Sube hasta %d documentos.' % MAX_ARCHIVOS)
        limpios = []
        for nombre, contenido in archivos:
            if len(contenido) > MAX_BYTES_ARCHIVO:
                raise PermisoInvalido('"%s" pesa más de %d MB.' % (
                    nombre, MAX_BYTES_ARCHIVO // (1024 * 1024)))
            tipo = tipo_archivo(contenido)
            if not tipo:
                raise PermisoInvalido('"%s" no es una foto ni un PDF.' % nombre)
            mimetype, extension = tipo
            base = os.path.splitext(os.path.basename((nombre or '').replace('\\', '/')))[0]
            base = re.sub(r'[^\w .()-]+', '', base).strip()[:80] or 'documento'
            limpios.append(('%s.%s' % (base, extension), contenido, mimetype))
        return limpios

    def _crear(self, emp, datos, archivos=None, origen='computadora', detalle='', acceso=None):
        vals, tipo = self._validar(emp, datos)
        evaluacion = self._evaluar(emp, vals, tipo)
        if not evaluacion['ok']:
            raise PermisoInvalido(evaluacion['errores'][0])
        adjuntos = self._validar_archivos(archivos)

        env = self._entorno(emp)
        vals.update({
            'ferba_origen': origen,
            'ferba_origen_detalle': (detalle or '')[:250] or False,
            'ferba_acceso_id': acceso.id if acceso else False,
        })
        try:
            with env.cr.savepoint():
                leave = env['hr.leave'].with_context(mail_create_nosubscribe=True).create(vals)
        except (ValidationError, UserError) as e:
            raise PermisoInvalido(e.args[0] if e.args else 'Odoo no aceptó la solicitud.')

        adjuntos_rs = env['ir.attachment'].create([{
            'name': nombre, 'raw': contenido, 'mimetype': mimetype,
            'res_model': 'hr.leave', 'res_id': leave.id,
        } for nombre, contenido, mimetype in adjuntos])
        leave.message_post(
            body=Markup('La pidió el trabajador con su NIP desde <b>%s</b>.%s') % (
                ORIGEN_TXT.get(origen, origen),
                Markup(' Documentos: %d.') % len(adjuntos_rs) if adjuntos_rs else ''),
            attachment_ids=adjuntos_rs.ids,
            subtype_xmlid='mail.mt_note',
        )
        return leave

    def _cancelar(self, emp, leave_id):
        try:
            leave_id = int(leave_id or 0)
        except (TypeError, ValueError):
            leave_id = 0
        leave = self._entorno(emp)['hr.leave'].browse(leave_id).exists()
        if not leave or leave.employee_id != emp:
            raise PermisoInvalido('No encontramos esa solicitud.')
        if not leave.ferba_origen:
            raise PermisoInvalido('Esa la capturó Recursos Humanos; para cancelarla habla con ellos.')
        if leave.state not in CANCELABLES:
            raise PermisoInvalido('Esa solicitud ya está %s; para cambiarla habla con Recursos '
                                  'Humanos.' % ESTADOS.get(leave.state, leave.state).lower())
        leave._force_cancel(reason='La canceló el trabajador desde su página de vacaciones y '
                                   'permisos.', msg_subtype='mail.mt_note')
        return leave
