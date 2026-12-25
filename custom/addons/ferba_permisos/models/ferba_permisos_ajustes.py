# -*- coding: utf-8 -*-
"""Pantalla de Ajustes de "Pedir con NIP" (Ausencias > Configuración).

Es un asistente y no res.config.settings a proposito: Ajustes generales solo lo
abre un administrador del sistema, y esto lo debe poder cambiar Recursos Humanos
(Administrador de Ausencias).
"""
from odoo import api, fields, models
from odoo.exceptions import UserError
from odoo.http import request

from . import config
from . import redes as redes_mod


class FerbaPermisosAjustes(models.TransientModel):
    _name = 'ferba.permisos.ajustes'
    _description = 'Ajustes de vacaciones y permisos con NIP'

    url_pagina = fields.Char(string='Dirección de la página', readonly=True)
    ip_actual = fields.Char(string='IP de esta computadora', readonly=True,
                            help='Cómo ve Odoo a la computadora desde la que abriste esta pantalla.')
    redes = fields.Text(
        string='Redes de la oficina',
        help='Direcciones IP (o redes, como 10.0.0.0/24) desde las que se puede entrar buscando '
             'el nombre. Separadas por coma o en renglones. La liga personal no depende de esto.')
    redes_no_entendidas = fields.Char(string='No se entendio', readonly=True)
    abierta = fields.Boolean(
        string='Abrir la entrada a cualquier red',
        help='Cualquiera en internet podría ver la página y buscar nombres. Solo si Recursos '
             'Humanos lo decide; lo recomendado es la red de la oficina + liga personal.')
    intentos = fields.Integer(string='NIP incorrectos antes de bloquear')
    minutos_bloqueo = fields.Integer(string='Minutos de bloqueo')
    intentos_ip = fields.Integer(
        string='NIP incorrectos por computadora',
        help='Si desde una misma dirección IP se equivocan esta cantidad de veces (con '
             'cualquier nombre) dentro de los minutos de bloqueo, esa computadora espera.')
    minutos_sesion = fields.Integer(string='Minutos sin uso para cerrar la sesión')
    dias_atras = fields.Integer(string='Días hacia atrás que se pueden pedir')
    empresa_ids = fields.Many2many(
        'res.company', string='Empresas',
        help='Trabajadores de estas empresas pueden entrar. Vacío = todas.')
    avisar_ids = fields.Many2many(
        'res.users', string='Avisar de bloqueos a',
        domain=[('share', '=', False)],
        help='Vacío = a los responsables de los tipos que se piden con NIP.')
    tipo_ids = fields.Many2many(
        'hr.leave.type', string='Tipos que se piden con NIP', readonly=True)

    def _compute_display_name(self):
        # Es un asistente: sin esto el título y la ruta muestran "ferba.permisos.ajustes,1".
        for rec in self:
            rec.display_name = 'Pedir con NIP'

    @api.model
    def default_get(self, fields_list):
        vals = super().default_get(fields_list)
        cfg = config.leer(self.env)
        _redes, malas = redes_mod.parsear(cfg.redes_texto)
        base = self.env['ir.config_parameter'].sudo().get_param('web.base.url', '')
        vals.update({
            'url_pagina': '%s/permisos' % base,
            'ip_actual': self._ip_peticion(),
            'redes': cfg.redes_texto,
            'redes_no_entendidas': ', '.join(malas) or False,
            'abierta': cfg.abierta,
            'intentos': cfg.intentos,
            'minutos_bloqueo': cfg.minutos_bloqueo,
            'intentos_ip': cfg.intentos_ip,
            'minutos_sesion': cfg.minutos_sesion,
            'dias_atras': cfg.dias_atras,
            'empresa_ids': [(6, 0, list(cfg.empresa_ids))],
            'avisar_ids': [(6, 0, list(cfg.avisar_ids))],
            'tipo_ids': [(6, 0, self.env['hr.leave.type'].sudo().search(
                [('ferba_autoservicio', '=', True)]).ids)],
        })
        return vals

    @staticmethod
    def _ip_peticion():
        try:
            return request.httprequest.remote_addr if request else False
        except RuntimeError:
            return False

    def _revisar(self):
        self.ensure_one()
        if not self.env.user.has_group('hr_holidays.group_hr_holidays_manager'):
            raise UserError('Solo un Administrador de Ausencias puede cambiar estos ajustes.')
        _redes, malas = redes_mod.parsear(self.redes)
        if malas:
            raise UserError('No se entienden estas direcciones: %s' % ', '.join(malas))

    def action_guardar(self):
        self._revisar()
        config.guardar(self.env, {
            'redes': self.redes,
            'abierta': self.abierta,
            'intentos': self.intentos,
            'minutos_bloqueo': self.minutos_bloqueo,
            'intentos_ip': self.intentos_ip,
            'minutos_sesion': self.minutos_sesion,
            'dias_atras': self.dias_atras,
            'empresa_ids': self.empresa_ids.ids,
            'avisar_ids': self.avisar_ids.ids,
        })
        return self._reabrir()

    def action_usar_ip_actual(self):
        """Agrega la IP de esta computadora a las redes de la oficina (no guarda: hay
        que revisar y pulsar Guardar)."""
        self.ensure_one()
        ip = self._ip_peticion()
        if not ip or redes_mod.normalizar(ip) is None:
            raise UserError('No se pudo leer la IP de esta computadora.')
        redes, _malas = redes_mod.parsear(self.redes)
        if not redes_mod.ip_en_redes(ip, redes):
            self.redes = ('%s\n%s' % ((self.redes or '').strip(), ip)).strip()
        return self._reabrir(guardar=False)

    def _reabrir(self, guardar=True):
        """Vuelve a abrir la pantalla en el mismo lugar. Guardado: con los valores recién
        leídos. Sin guardar: el mismo asistente, con lo que se lleva escrito.
        target 'main' reemplaza la ruta en lugar de apilar otra pantalla igual cada vez."""
        accion = self.env['ir.actions.actions']._for_xml_id(
            'ferba_permisos.action_ferba_permisos_ajustes')
        accion['target'] = 'main'
        if not guardar:
            accion['res_id'] = self.id
        return accion
