# -*- coding: utf-8 -*-
"""Bitácora de accesos con NIP y la ÚNICA puerta de entrada (`_autenticar`).

La bitácora es la evidencia: nadie la edita (solo lectura para RH; la escribe el
servidor). El bloqueo NO se guarda en contadores: se calcula de la bitácora, así
no hay nada que se desincronice.
"""
import hmac
import math
from dataclasses import dataclass
from datetime import timedelta

from markupsafe import Markup

from odoo import api, fields, models

from . import config

RESULTADOS = [
    ('entrada', 'Entró'),
    ('nip_malo', 'NIP incorrecto'),
    ('bloqueado', 'Persona bloqueada'),
    ('bloqueado_ip', 'Computadora bloqueada'),
    ('sin_nip', 'Sin NIP'),
    ('fuera_de_red', 'Fuera de la red de la oficina'),
    ('empleado_invalido', 'Nombre no válido'),
    ('liga_invalida', 'Liga no válida'),
    ('desbloqueo', 'Desbloqueado por RH'),
]
CANALES = [('computadora', 'Computadora'), ('tableta', 'Tableta')]

# Lo que cuenta como intento fallido desde una IP (alguien probando).
FALLOS_IP = ('nip_malo', 'empleado_invalido', 'liga_invalida')

MSG_GENERICO = 'Revisa tu nombre y tu NIP.'


@dataclass
class Resultado:
    ok: bool
    mensaje: str = ''
    empleado: object = None
    acceso: object = None


class FerbaPermisosAcceso(models.Model):
    _name = 'ferba.permisos.acceso'
    _description = 'Acceso con NIP a vacaciones y permisos'
    _order = 'id desc'
    _rec_name = 'employee_id'

    fecha = fields.Datetime(string='Fecha', required=True, readonly=True, index=True,
                            default=fields.Datetime.now)
    employee_id = fields.Many2one('hr.employee', string='Empleado', readonly=True, index=True,
                                  ondelete='set null')
    company_id = fields.Many2one('res.company', string='Empresa', readonly=True, index=True)
    resultado = fields.Selection(RESULTADOS, string='Resultado', required=True, readonly=True,
                                 index=True)
    canal = fields.Selection(CANALES, string='Desde', required=True, readonly=True,
                             default='computadora')
    liga_personal = fields.Boolean(string='Con liga personal', readonly=True)
    ip = fields.Char(string='Dirección IP', readonly=True, index=True)
    navegador = fields.Char(string='Navegador', readonly=True)
    equipo = fields.Char(string='Equipo', readonly=True,
                         help='Nombre de la tableta, cuando se entra desde una.')
    bloquea = fields.Boolean(string='Bloqueo', readonly=True,
                             help='Este intento fallido fue el que bloqueó a la persona.')
    bloqueado_hasta = fields.Datetime(string='Bloqueado hasta', readonly=True)
    usuario_id = fields.Many2one('res.users', string='Desbloqueo hecho por', readonly=True)
    leave_ids = fields.One2many('hr.leave', 'ferba_acceso_id', string='Solicitudes',
                                readonly=True)

    # ------------------------------------------------------------------
    # Bloqueo calculado
    # ------------------------------------------------------------------
    def _ultimo_reinicio(self, emp):
        """Ultima fila que reinicia la cuenta de NIP malos de `emp`: una entrada buena,
        un desbloqueo o el propio bloqueo (tras un bloqueo la cuenta empieza de cero)."""
        return self.sudo().search([
            ('employee_id', '=', emp.id),
            '|', ('resultado', 'in', ('entrada', 'desbloqueo')), ('bloquea', '=', True),
        ], order='id desc', limit=1)

    @api.model
    def _bloqueado_hasta(self, emp, ahora=None):
        """Hasta cuando esta bloqueado `emp`, o None."""
        if not emp:
            return None
        ahora = ahora or fields.Datetime.now()
        reinicio = self._ultimo_reinicio(emp)
        if reinicio.bloquea and reinicio.bloqueado_hasta and reinicio.bloqueado_hasta > ahora:
            return reinicio.bloqueado_hasta
        return None

    def _fallos_seguidos(self, emp):
        reinicio = self._ultimo_reinicio(emp)
        return self.sudo().search_count([
            ('employee_id', '=', emp.id), ('resultado', '=', 'nip_malo'),
            ('id', '>', reinicio.id or 0)])

    def _ip_bloqueada(self, ip, cfg, ahora):
        if not ip:
            return False
        desde = ahora - timedelta(minutes=cfg.minutos_bloqueo)
        return self.sudo().search_count([
            ('ip', '=', ip), ('resultado', 'in', FALLOS_IP), ('fecha', '>=', desde),
        ]) >= cfg.intentos_ip

    # ------------------------------------------------------------------
    # La puerta
    # ------------------------------------------------------------------
    @api.model
    def _autenticar(self, employee_id, nip, ip, navegador='', canal='computadora',
                    token_liga=None, equipo=''):
        """Valida una entrada con NIP. Devuelve un `Resultado`.

        - Sin `token_liga`: entrada general, solo desde las redes de la oficina
          (o desde cualquiera si IT la abrio).
        - Con `token_liga`: liga personal; entra desde cualquier red y el empleado
          es el de la liga (se ignora `employee_id`).
        """
        cfg = config.leer(self.env)
        Portal = self.env['ferba.permisos.portal']
        ahora = fields.Datetime.now()
        base = {
            'fecha': ahora, 'canal': canal, 'ip': (ip or '')[:64],
            'navegador': (navegador or '')[:200], 'equipo': (equipo or '')[:64],
            'liga_personal': bool(token_liga),
        }

        def registrar(resultado, emp=None, **extra):
            vals = dict(base, resultado=resultado, **extra)
            if emp:
                vals.update(employee_id=emp.id, company_id=emp.company_id.id)
            return self.sudo().create(vals)

        # 1. Quien entra y por donde
        if token_liga:
            emp = Portal._por_liga(token_liga)
            if not emp:
                registrar('liga_invalida')
                return Resultado(False, 'Esta liga ya no sirve. Pide una nueva a Recursos Humanos.')
        else:
            try:
                emp = self.env['hr.employee'].sudo().browse(int(employee_id or 0)).exists()
            except (TypeError, ValueError):
                emp = self.env['hr.employee']
            if not Portal._red_permitida(ip, cfg):
                registrar('fuera_de_red', emp if emp and Portal._es_elegible(emp, cfg) else None)
                return Resultado(False, 'Esta página solo abre desde la red de la oficina.')
            if not emp or not Portal._es_elegible(emp, cfg):
                registrar('empleado_invalido')
                return Resultado(False, MSG_GENERICO)

        # 2. Alguien probando desde esta computadora
        if self._ip_bloqueada(ip, cfg, ahora):
            registrar('bloqueado_ip', emp)
            return Resultado(False, 'Demasiados intentos desde esta computadora. Espera %d minutos.'
                             % cfg.minutos_bloqueo)

        # 3. La persona
        hasta = self._bloqueado_hasta(emp, ahora)
        if hasta:
            registrar('bloqueado', emp)
            return Resultado(False, self._msg_bloqueado(hasta, ahora), emp)
        if not emp.pin:
            registrar('sin_nip', emp)
            return Resultado(False, 'No tienes NIP. Pídelo a Recursos Humanos.', emp)

        # 4. El NIP
        if not hmac.compare_digest(str(emp.pin), str(nip or '').strip()):
            fallos = self._fallos_seguidos(emp) + 1
            if fallos >= cfg.intentos:
                hasta = ahora + timedelta(minutes=cfg.minutos_bloqueo)
                acceso = registrar('nip_malo', emp, bloquea=True, bloqueado_hasta=hasta)
                self._avisar_bloqueo(emp, acceso, fallos, cfg)
                return Resultado(False, 'NIP incorrecto. ' + self._msg_bloqueado(hasta, ahora), emp)
            registrar('nip_malo', emp)
            quedan = cfg.intentos - fallos
            return Resultado(False, 'NIP incorrecto. Te queda%s %d intento%s.' % (
                '' if quedan == 1 else 'n', quedan, '' if quedan == 1 else 's'), emp)

        return Resultado(True, '', emp, registrar('entrada', emp))

    @staticmethod
    def _msg_bloqueado(hasta, ahora):
        # Minutos que faltan redondeados hacia arriba: 15:00 son 15, 14:01 tambien 15.
        minutos = max(1, math.ceil((hasta - ahora).total_seconds() / 60))
        return ('Por seguridad se bloqueó la entrada con tu nombre. Intenta en %d minuto%s o '
                'avisa a Recursos Humanos.' % (minutos, '' if minutos == 1 else 's'))

    def _avisar_bloqueo(self, emp, acceso, fallos, cfg):
        portal = self.env['ferba.permisos.portal']
        usuarios = portal._responsables(emp, cfg)
        cuerpo = Markup(
            'Vacaciones y permisos: <b>%s NIP incorrectos seguidos</b> con el nombre de este '
            'trabajador (desde %s, IP %s). Queda bloqueado %s minutos. Si no fue él, revisa la '
            'bitácora de accesos; para desbloquearlo antes usa "Desbloquear" en la pestaña Ajustes.'
        ) % (fallos, dict(CANALES).get(acceso.canal), acceso.ip or '?', cfg.minutos_bloqueo)
        # Lo firma OdooBot, como la nota de la solicitud: la pagina no tiene usuario.
        emp.with_env(portal._entorno(emp)).message_post(
            body=cuerpo, partner_ids=usuarios.partner_id.ids, subtype_xmlid='mail.mt_note')

    @api.model
    def _desbloquear(self, emp):
        acceso = self.sudo().create({
            'employee_id': emp.id, 'company_id': emp.company_id.id, 'resultado': 'desbloqueo',
            'usuario_id': self.env.user.id, 'canal': 'computadora',
        })
        emp.sudo().message_post(
            body='Vacaciones y permisos: entrada con NIP desbloqueada por %s.' % self.env.user.name,
            subtype_xmlid='mail.mt_note')
        return acceso
