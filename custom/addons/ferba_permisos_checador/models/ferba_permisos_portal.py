# -*- coding: utf-8 -*-
"""La tableta del checador como equipo registrado de la pagina de permisos."""
from odoo import models

from odoo.addons.ferba_permisos.models import config


class FerbaPermisosPortal(models.AbstractModel):
    _inherit = 'ferba.permisos.portal'

    def _equipo_vigente(self, equipo_id):
        """El equipo registrado de una sesion es una tableta del checador: sigue
        autorizada mientras este activa (revocarla cierra su sesion abierta)."""
        try:
            checador = self.env['ferba.checador'].sudo().browse(int(equipo_id or 0)).exists()
        except (TypeError, ValueError):
            return ''
        return checador.name if checador.estado == 'activo' else ''

    def _disponible_en(self, checador):
        """Hay algo que pedir con NIP desde esta tableta: su empresa esta permitida y
        tiene al menos un tipo marcado. La app muestra el boton solo entonces."""
        cfg = config.leer(self.env)
        empresa = checador.company_id
        if cfg.empresa_ids and empresa.id not in cfg.empresa_ids:
            return False
        return bool(self.env['hr.leave.type'].sudo().search_count(
            self._dominio_tipos(empresa), limit=1))
