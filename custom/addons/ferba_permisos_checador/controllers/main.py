# -*- coding: utf-8 -*-
"""Rutas que unen la tableta del checador con la pagina de permisos.

Dos para la app (con la credencial de la tableta, como el resto de su API) y una
para su vista web, que canjea la entrada de un solo uso por la sesion del
trabajador. Las reglas viven en ferba_permisos; aqui solo se traduce HTTP.
"""
from odoo import http
from odoo.http import request

from odoo.addons.ferba_checador.controllers.main import FerbaChecadorAPI, _cuerpo, _json
from odoo.addons.ferba_permisos.controllers.main import RUTA, FerbaPermisos
from odoo.addons.ferba_permisos.models import config

CANAL = 'tableta'
API = dict(type='http', auth='public', methods=['POST'], csrf=False, save_session=False)


class ChecadorPermisosAPI(FerbaChecadorAPI):

    @http.route('/ferba/checador/v1/permisos/estado', **API)
    def permisos_estado(self, **kw):
        """Si la tableta debe mostrar el boton "Vacaciones y permisos"."""
        checador = self._checador()
        if not checador:
            return _json({'ok': False}, 401)
        return _json({'ok': True,
                      'activo': request.env['ferba.permisos.portal']._disponible_en(checador)})

    @http.route('/ferba/checador/v1/permisos/ticket', **API)
    def permisos_ticket(self, **kw):
        """NIP del trabajador -> entrada de un solo uso a /permisos en esta tableta."""
        checador = self._checador()
        if not checador:
            return _json({'ok': False}, 401)
        datos = _cuerpo()
        try:
            emp_id = int(datos.get('empleado') or 0)
        except (TypeError, ValueError):
            emp_id = 0
        emp = request.env['hr.employee'].sudo().browse(emp_id).exists()
        if emp.company_id != checador.company_id:
            # La tableta solo muestra a los de su empresa: otro numero no es de aqui. La
            # puerta lo registra como nombre no valido.
            emp_id = 0
        r = request.env['ferba.permisos.acceso']._autenticar(
            emp_id, datos.get('nip'), ip=FerbaPermisos._ip(),
            navegador=FerbaPermisos._navegador(), canal=CANAL,
            equipo=checador.name, equipo_verificado=True)
        if not r.ok:
            return _json({
                'ok': False,
                'mensaje': r.mensaje,
                # Solo un NIP equivocado con intentos de sobra deja volver a teclear.
                'reintentar': bool(r.acceso and r.acceso.resultado == 'nip_malo'
                                   and not r.acceso.bloquea),
            })
        ticket = request.env['ferba.permisos.ticket']._emitir(checador, r.acceso)
        return _json({'ok': True, 'url': '/permisos/t/%s' % ticket,
                      'minutos': config.leer(request.env).minutos_sesion})


class PermisosTableta(FerbaPermisos):

    @http.route('/permisos/t/<string:token>', type='http', methods=['GET'], **RUTA)
    def entrada_tableta(self, token, **kw):
        """La vista web de la tableta abre aqui con el ticket y la credencial de la
        tableta en el encabezado; sin los dos, o con un ticket usado o vencido, no hay
        sesion."""
        cfg = self._cfg()
        checador = request.env['ferba.checador'].sudo()._por_token(
            request.httprequest.headers.get('X-Checador-Token', ''))
        ticket = request.env['ferba.permisos.ticket']._canjear(token, checador)
        emp = self._portal()._empleado_vigente(ticket.employee_id.id, cfg) if ticket \
            else request.env['hr.employee']
        if not emp:
            return self._render('ferba_permisos.pagina_mensaje', {
                'titulo': 'Esta entrada ya no sirve',
                'texto': 'Vuelve al checador y escribe tu NIP otra vez.',
            }, cfg, status=404)
        self._sesion().iniciar(emp.id, ticket.acceso_id.id, CANAL, cfg.minutos_sesion,
                               equipo_id=checador.id)
        return self._redirigir('/permisos')
