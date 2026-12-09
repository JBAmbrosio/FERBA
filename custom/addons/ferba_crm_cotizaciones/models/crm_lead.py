import logging
from datetime import datetime, time, timedelta

import pytz
from markupsafe import Markup, escape

from odoo import api, fields, models
from odoo.exceptions import UserError

_logger = logging.getLogger(__name__)

GRUPO_ASIGNA = 'ferba_crm_cotizaciones.group_cot_asigna'
RESUMEN_ACTIVIDAD = 'Entregar cotización'
ZONA = 'America/Hermosillo'
# Estos solo se mueven con los asistentes (pedir / cambiar fecha), nunca a mano.
CAMPOS_PROTEGIDOS = {
    'cot_cotizador_id', 'cot_complejidad_id', 'cot_fecha_limite', 'cot_solicitante_id',
    'cot_solicitada_el', 'cot_entregada_el', 'cot_entrega_order_id', 'cot_estado',
    'cot_dias_retraso',
}
ESTADOS = [
    ('sin', 'Sin pedir'),
    ('tiempo', 'En tiempo'),
    ('por_vencer', 'Vence pronto'),
    ('vencida', 'Vencida'),
    ('entregada', 'Entregada a tiempo'),
    ('tarde', 'Entregada tarde'),
]


class CrmLead(models.Model):
    _inherit = 'crm.lead'

    cot_cotizador_id = fields.Many2one(
        'res.users', string='Cotiza', copy=False, tracking=True, index=True,
        domain="[('share', '=', False)]")
    cot_complejidad_id = fields.Many2one(
        'ferba.crm.cot.complejidad', string='Complejidad', copy=False, tracking=True)
    cot_fecha_limite = fields.Date(string='Fecha límite de cotización', copy=False, tracking=True)
    cot_instrucciones = fields.Text(string='Qué hay que cotizar', copy=False)
    cot_solicitante_id = fields.Many2one(
        'res.users', string='La pidió', copy=False, readonly=True)
    cot_solicitada_el = fields.Datetime(string='Pedida el', copy=False, readonly=True)
    cot_entregada_el = fields.Datetime(string='Entregada el', copy=False, readonly=True)
    cot_entrega_order_id = fields.Many2one(
        'sale.order', string='Cotización entregada', copy=False, readonly=True)
    cot_dias_retraso = fields.Integer(
        string='Días de retraso', copy=False, readonly=True,
        help='Días naturales entre la fecha límite y el día en que se entregó. 0 = a tiempo.')
    cot_estado = fields.Selection(
        ESTADOS, string='Estado de la cotización', default='sin', copy=False, index=True,
        readonly=True, group_expand='_group_expand_cot_estado')
    cot_dias_restantes = fields.Integer(
        string='Días que faltan', compute='_compute_cot_dias_restantes')
    cot_cambios = fields.Integer(string='Veces que se movió la fecha', copy=False, readonly=True)
    cot_aviso_por_vencer = fields.Boolean(copy=False)
    cot_aviso_vencida = fields.Boolean(copy=False)
    cot_puede_asignar = fields.Boolean(compute='_compute_cot_puede_asignar')

    @api.model
    def _group_expand_cot_estado(self, values, *args, **kwargs):
        # El tablero de «Cotizaciones pedidas» muestra siempre las cinco columnas,
        # en el orden en que se lee el trabajo: lo urgente primero.
        return ['vencida', 'por_vencer', 'tiempo', 'entregada', 'tarde']

    def _cot_nota_actividad(self):
        self.ensure_one()
        return Markup('<p>La pidió %s. Fecha límite: %s.</p><p>%s</p>') % (
            self.cot_solicitante_id.name or '', self.cot_fecha_limite.strftime('%d/%m/%Y'),
            self.cot_instrucciones or '')

    # ------------------------------------------------------------ fechas
    @api.model
    def _cot_hoy(self):
        return fields.Date.context_today(self.with_context(tz=self.env.context.get('tz') or self.env.user.tz or ZONA))

    @api.model
    def _cot_fecha_local(self, dt):
        """Fecha (día) de un Datetime guardado en UTC, vista desde la zona de trabajo."""
        zona = pytz.timezone(self.env.context.get('tz') or self.env.user.tz or ZONA)
        return pytz.utc.localize(dt).astimezone(zona).date()

    @api.model
    def _cot_fecha_por_dias(self, dias, company=None):
        """Fecha a `dias` días HÁBILES de hoy (hoy no cuenta), con el horario laboral
        de la empresa; si no hay horario, lunes a viernes."""
        dias = max(int(dias or 0), 1)
        hoy = self._cot_hoy()
        cal = (company and company.resource_calendar_id) or self.env.company.resource_calendar_id
        if cal:
            try:
                zona = pytz.timezone(cal.tz or ZONA)
                inicio = zona.localize(datetime.combine(hoy + timedelta(days=1), time.min))
                fin = cal.plan_days(dias, inicio, compute_leaves=True)
                if fin:
                    return fin.astimezone(zona).date()
            except Exception:
                _logger.exception('ferba_crm_cotizaciones: no se pudo usar el horario %s', cal.display_name)
        dia, contados = hoy, 0
        while contados < dias:
            dia += timedelta(days=1)
            if dia.weekday() < 5:
                contados += 1
        return dia

    # ------------------------------------------------------------ computes
    @api.depends('cot_fecha_limite')
    def _compute_cot_dias_restantes(self):
        hoy = self._cot_hoy()
        for lead in self:
            lead.cot_dias_restantes = (lead.cot_fecha_limite - hoy).days if lead.cot_fecha_limite else 0

    @api.depends_context('uid')
    def _compute_cot_puede_asignar(self):
        puede = self._cot_puede_asignar()
        for lead in self:
            lead.cot_puede_asignar = puede

    @api.model
    def _cot_puede_asignar(self):
        u = self.env.user
        return bool(self.env.su or u.has_group(GRUPO_ASIGNA) or u.has_group('base.group_system'))

    def _cot_calcular_estado(self):
        self.ensure_one()
        if not self.cot_solicitada_el or not self.cot_fecha_limite:
            return 'sin'
        if self.cot_entregada_el:
            return 'entregada' if self._cot_fecha_local(self.cot_entregada_el) <= self.cot_fecha_limite else 'tarde'
        faltan = (self.cot_fecha_limite - self._cot_hoy()).days
        if faltan < 0:
            return 'vencida'
        return 'por_vencer' if faltan <= 1 else 'tiempo'

    def _cot_refrescar_estado(self):
        for lead in self:
            estado = lead._cot_calcular_estado()
            if estado != lead.cot_estado:
                lead.with_context(cot_interno=True).write({'cot_estado': estado})

    # ------------------------------------------------------------ guarda
    def write(self, vals):
        tocados = CAMPOS_PROTEGIDOS & set(vals)
        if tocados and not (self.env.context.get('cot_interno') or self.env.su):
            raise UserError(
                'La fecha límite, el cotizador y el estado de la cotización no se editan a mano. '
                'Usa «Pedir cotización» o «Cambiar fecha límite» en la oportunidad.')
        return super().write(vals)

    # ------------------------------------------------------------ avisos
    def _cot_url(self):
        self.ensure_one()
        return '%s/odoo/action-crm.crm_lead_action_pipeline/%d' % (self.get_base_url(), self.id)

    def _cot_nota(self, texto):
        self.message_post(
            body=Markup('<p>%s</p>') % escape(texto),
            message_type='notification', subtype_xmlid='mail.mt_note')

    def _cot_chat(self, usuarios, texto, como=None):
        """Mensaje directo en Conversaciones (lo que FERBA sí lee). Nunca tumba la
        operación. `como`: usuario que aparece escribiendo (el proceso diario usa al
        que pidió la cotización)."""
        self.ensure_one()
        emisor = como or self.env.user
        for usuario in usuarios:
            if not usuario or usuario == emisor:
                continue
            try:
                canal = self.env['discuss.channel'].with_user(emisor).sudo()._get_or_create_chat(
                    partners_to=[usuario.partner_id.id])
                canal.with_user(emisor).sudo().message_post(
                    body=Markup('<p>%s <a href="%s">%s</a></p>') % (texto, self._cot_url(), self.name),
                    author_id=emisor.partner_id.id,
                    message_type='comment', subtype_xmlid='mail.mt_comment')
            except Exception:
                _logger.exception('ferba_crm_cotizaciones: no se pudo mandar el chat a %s por %s',
                                  usuario.name, self.name)

    def _cot_actividades(self):
        return self.sudo().activity_ids.filtered(
            lambda a: a.summary and a.summary.startswith(RESUMEN_ACTIVIDAD))

    # ------------------------------------------------------------ botones
    def _cot_abrir_asistente(self, modo, titulo):
        self.ensure_one()
        if not self._cot_puede_asignar():
            raise UserError('Solo quien fija los plazos de cotización puede hacer esto '
                            '(grupo «CRM / Fija fecha límite de cotización»).')
        return {
            'type': 'ir.actions.act_window',
            'name': titulo,
            'res_model': 'ferba.crm.cot.solicitud',
            'view_mode': 'form',
            'target': 'new',
            'context': {'default_lead_id': self.id, 'default_modo': modo},
        }

    def action_cot_pedir(self):
        self.ensure_one()
        if self.cot_solicitada_el and not self.cot_entregada_el:
            raise UserError('Esta oportunidad ya tiene una cotización pedida. Usa «Cambiar fecha límite».')
        return self._cot_abrir_asistente('pedir', 'Pedir cotización')

    def action_cot_cambiar(self):
        self.ensure_one()
        if not self.cot_solicitada_el or self.cot_entregada_el:
            raise UserError('No hay una cotización pendiente en esta oportunidad.')
        return self._cot_abrir_asistente('cambiar', 'Cambiar fecha límite')

    # ------------------------------------------------------------ operaciones
    def _cot_pedir(self, cotizador, complejidad, fecha, instrucciones):
        self.ensure_one()
        if fecha < self._cot_hoy():
            raise UserError('La fecha límite no puede ser un día que ya pasó.')
        self.with_context(cot_interno=True).write({
            'cot_cotizador_id': cotizador.id,
            'cot_complejidad_id': complejidad.id,
            'cot_fecha_limite': fecha,
            'cot_instrucciones': instrucciones or False,
            'cot_solicitante_id': self.env.user.id,
            'cot_solicitada_el': fields.Datetime.now(),
            'cot_entregada_el': False,
            'cot_entrega_order_id': False,
            'cot_dias_retraso': 0,
            'cot_cambios': 0,
            'cot_aviso_por_vencer': False,
            'cot_aviso_vencida': False,
        })
        self._cot_refrescar_estado()
        self._cot_actividades().unlink()
        self.sudo().activity_schedule(
            'mail.mail_activity_data_todo', user_id=cotizador.id, date_deadline=fecha,
            summary='%s: %s' % (RESUMEN_ACTIVIDAD, self.name),
            note=self._cot_nota_actividad())
        self._cot_nota('%s pidió la cotización a %s (%s). Fecha límite: %s.' % (
            self.env.user.name, cotizador.name, complejidad.name, fecha.strftime('%d/%m/%Y')))
        self._cot_chat(cotizador, 'Te pedí una cotización (%s) para %s. Fecha límite: %s.' % (
            complejidad.name, self.partner_id.display_name or self.name, fecha.strftime('%d/%m/%Y')))

    def _cot_cambiar_fecha(self, fecha, motivo):
        self.ensure_one()
        motivo = (motivo or '').strip()
        if not motivo:
            raise UserError('Escribe el motivo del cambio de fecha.')
        if fecha < self._cot_hoy():
            raise UserError('La fecha límite no puede ser un día que ya pasó.')
        anterior = self.cot_fecha_limite
        if fecha == anterior:
            raise UserError('Es la misma fecha que ya tenía.')
        self.with_context(cot_interno=True).write({
            'cot_fecha_limite': fecha,
            'cot_cambios': self.cot_cambios + 1,
            'cot_aviso_por_vencer': False,
            'cot_aviso_vencida': False,
        })
        self._cot_refrescar_estado()
        self._cot_actividades().write({'date_deadline': fecha, 'note': self._cot_nota_actividad()})
        self._cot_nota('%s movió la fecha límite del %s al %s. Motivo: %s' % (
            self.env.user.name, anterior.strftime('%d/%m/%Y'), fecha.strftime('%d/%m/%Y'), motivo))
        self._cot_chat(self.cot_cotizador_id, 'Moví la fecha límite de la cotización al %s. Motivo: %s' % (
            fecha.strftime('%d/%m/%Y'), motivo))

    def _cot_registrar_entrega(self, order):
        """La llama la cotización al mandarse a revisión (o aprobarse directo).
        Detiene el reloj de la oportunidad, una sola vez."""
        for lead in self.sudo():
            if not lead.cot_solicitada_el or lead.cot_entregada_el:
                continue
            ahora = fields.Datetime.now()
            retraso = max((lead._cot_fecha_local(ahora) - lead.cot_fecha_limite).days, 0)
            lead.with_context(cot_interno=True).write({
                'cot_entregada_el': ahora,
                'cot_entrega_order_id': order.id,
                'cot_dias_retraso': retraso,
            })
            lead._cot_refrescar_estado()
            acts = lead._cot_actividades()
            if acts:
                acts.action_feedback(feedback='Entregada con %s' % order.name)
            if retraso:
                texto = '%s entregó la cotización %s con %d día(s) de retraso.' % (
                    self.env.user.name, order.name, retraso)
            else:
                texto = '%s entregó la cotización %s a tiempo.' % (self.env.user.name, order.name)
            lead._cot_nota(texto)
            lead._cot_chat(lead.cot_solicitante_id, texto)

    # ------------------------------------------------------------ proceso diario
    @api.model
    def _cron_cot_vigilar(self):
        pendientes = self.sudo().search([
            ('cot_solicitada_el', '!=', False), ('cot_entregada_el', '=', False)])
        for lead in pendientes:
            try:
                lead._cot_refrescar_estado()
                # Los avisos automáticos los firma OdooBot: nadie aparece diciendo
                # algo que no escribió.
                emisor = self.env.ref('base.user_root')
                if lead.cot_estado == 'por_vencer' and not lead.cot_aviso_por_vencer:
                    lead._cot_chat(
                        lead.cot_cotizador_id,
                        'Recordatorio: la cotización vence el %s.' % lead.cot_fecha_limite.strftime('%d/%m/%Y'),
                        como=emisor)
                    lead.with_context(cot_interno=True).write({'cot_aviso_por_vencer': True})
                elif lead.cot_estado == 'vencida' and not lead.cot_aviso_vencida:
                    lead._cot_chat(
                        lead.cot_cotizador_id,
                        'La cotización venció el %s y no se ha entregado.' % lead.cot_fecha_limite.strftime('%d/%m/%Y'),
                        como=emisor)
                    lead._cot_chat(
                        lead.cot_solicitante_id,
                        'La cotización que pediste a %s venció el %s y no se ha entregado.' % (
                            lead.cot_cotizador_id.name, lead.cot_fecha_limite.strftime('%d/%m/%Y')),
                        como=emisor)
                    lead._cot_nota('La cotización venció el %s sin entregarse.' % lead.cot_fecha_limite.strftime('%d/%m/%Y'))
                    lead.with_context(cot_interno=True).write({'cot_aviso_vencida': True})
            except Exception:
                _logger.exception('ferba_crm_cotizaciones: fallo al vigilar la oportunidad %s', lead.id)
        return True
