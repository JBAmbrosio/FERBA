# -*- coding: utf-8 -*-
"""Rutas de la pagina del trabajador (/permisos).

Capa delgada: traduce HTTP (sesion, CSRF, plantillas, archivos) y llama al
servicio `ferba.permisos.portal` y a la puerta `ferba.permisos.acceso`. Aquí no
hay reglas de negocio ni consultas.
"""
import hashlib
import os

from odoo import http
from odoo.http import request

from ..models import config
from ..models.ferba_permisos_portal import (
    AVISO_SIN_DOCUMENTOS, MAX_BYTES_ARCHIVO, PermisoInvalido)
from .sesion import SesionTrabajador


def _huella_estaticos():
    """Version del CSS/JS para la direccion (?v=): huella de su contenido. Odoo deja
    los estaticos en cache una semana; asi un cambio llega en cuanto se actualiza."""
    carpeta = os.path.join(os.path.dirname(os.path.dirname(__file__)), 'static', 'src')
    huella = hashlib.sha1()
    for nombre in ('permisos.css', 'permisos.js'):
        with open(os.path.join(carpeta, nombre), 'rb') as archivo:
            huella.update(archivo.read())
    return huella.hexdigest()[:12]


VERSION_ESTATICOS = _huella_estaticos()
CABECERAS = {
    # Computadoras compartidas: que "Atras" no muestre la pagina de otra persona.
    'Cache-Control': 'no-store, max-age=0',
    'Pragma': 'no-cache',
    # La liga personal lleva un token en la dirección: que no viaje a otros sitios.
    'Referrer-Policy': 'no-referrer',
    'X-Content-Type-Options': 'nosniff',
    'X-Frame-Options': 'SAMEORIGIN',
}
CANAL = 'computadora'
RUTA = dict(auth='public', sitemap=False)


class FerbaPermisos(http.Controller):

    # ------------------------------------------------------------------
    # Utilidades
    # ------------------------------------------------------------------
    @staticmethod
    def _cfg():
        return config.leer(request.env)

    @staticmethod
    def _portal():
        return request.env['ferba.permisos.portal']

    @staticmethod
    def _ip():
        return request.httprequest.remote_addr or ''

    @staticmethod
    def _navegador():
        return (request.httprequest.user_agent.string or '')[:200]

    @staticmethod
    def _sesion():
        return SesionTrabajador(request)

    def _empleado(self, cfg):
        """(empleado, datos de sesion) del trabajador con sesion viva, o (vacio, None).

        La sesion se cierra si la persona ya no puede entrar o si la puerta por la que
        entro (su liga, la red de la oficina o un equipo registrado) ya no esta abierta
        para esta peticion.
        """
        datos = self._sesion().vigente(cfg.minutos_sesion)
        if not datos:
            return request.env['hr.employee'], None
        portal = self._portal()
        emp = portal._empleado_vigente(datos['emp'], cfg)
        if emp and not portal._puerta_vigente(emp, datos.get('liga'), self._ip(), cfg,
                                              equipo_id=datos.get('equipo')):
            emp = emp.browse()
        if not emp:
            self._sesion().cerrar()
            return emp, None
        return emp, datos

    def _render(self, plantilla, valores=None, cfg=None, status=200):
        cfg = cfg or self._cfg()
        contexto = {
            'csrf': request.csrf_token(),
            'minutos_sesion': cfg.minutos_sesion,
            'version': VERSION_ESTATICOS,
            'aviso': self._sesion().tomar_aviso(),
            'error': None,
        }
        contexto.update(valores or {})
        respuesta = request.render(plantilla, contexto, status=status)
        respuesta.headers.update(CABECERAS)
        return respuesta

    def _json(self, datos, status=200):
        respuesta = request.make_json_response(datos, status=status)
        respuesta.headers.update(CABECERAS)
        return respuesta

    def _redirigir(self, url='/permisos'):
        respuesta = request.redirect(url, local=True)
        respuesta.headers.update(CABECERAS)
        return respuesta

    def _pagina_inicio(self, emp, cfg):
        portal = self._portal()
        tipos = portal._tipos(emp)
        return self._render('ferba_permisos.pagina_inicio', {
            'empleado': emp,
            'iniciales': portal._iniciales(emp),
            'tipos': tipos,
            'hay_saldos': any(t['requiere_saldo'] for t in tipos),
            'solicitudes': portal._solicitudes(emp),
        }, cfg)

    def _pagina_entrar(self, cfg, emp_liga=None, token=None, error=None, status=200):
        return self._render('ferba_permisos.pagina_entrar', {
            'emp_liga': emp_liga, 'token': token, 'error': error,
        }, cfg, status=status)

    # ------------------------------------------------------------------
    # Entrar y salir
    # ------------------------------------------------------------------
    @http.route('/permisos', type='http', methods=['GET'], **RUTA)
    def inicio(self, **kw):
        cfg = self._cfg()
        emp, _datos = self._empleado(cfg)
        if emp:
            return self._pagina_inicio(emp, cfg)
        if self._sesion().de_equipo():
            # En la tableta, una sesion que termino (salio, vencio o revocaron el equipo)
            # regresa al checador; ahi no se entra por nombre.
            return self._redirigir('/permisos/listo')
        if not self._portal()._red_permitida(self._ip(), cfg):
            return self._render('ferba_permisos.pagina_fuera_de_red', {}, cfg, status=403)
        return self._pagina_entrar(cfg)

    @http.route('/permisos/l/<string:token>', type='http', methods=['GET'], **RUTA)
    def liga(self, token, **kw):
        cfg = self._cfg()
        emp_liga = self._portal()._por_liga(token)
        if not emp_liga:
            return self._render('ferba_permisos.pagina_mensaje', {
                'titulo': 'Esta liga ya no sirve',
                'texto': 'Pide una nueva a Recursos Humanos.',
            }, cfg, status=404)
        emp, _datos = self._empleado(cfg)
        if emp == emp_liga:
            return self._pagina_inicio(emp, cfg)
        return self._pagina_entrar(cfg, emp_liga=emp_liga, token=token)

    @http.route('/permisos/buscar', type='http', methods=['GET'], **RUTA)
    def buscar(self, q='', **kw):
        cfg = self._cfg()
        if not self._portal()._red_permitida(self._ip(), cfg):
            return self._json({'ok': False, 'resultados': []}, status=403)
        return self._json({'ok': True, 'resultados': self._portal()._buscar(q)})

    @http.route('/permisos/entrar', type='http', methods=['POST'], **RUTA)
    def entrar(self, empleado=None, nip=None, liga=None, **kw):
        cfg = self._cfg()
        resultado = request.env['ferba.permisos.acceso']._autenticar(
            empleado, nip, ip=self._ip(), navegador=self._navegador(), canal=CANAL,
            token_liga=liga or None)
        if resultado.ok:
            self._sesion().iniciar(resultado.empleado.id, resultado.acceso.id, CANAL,
                                   cfg.minutos_sesion, token_liga=liga or None)
            return self._redirigir('/permisos')
        if liga:
            emp_liga = self._portal()._por_liga(liga)
            if not emp_liga:
                return self._render('ferba_permisos.pagina_mensaje', {
                    'titulo': 'Esta liga ya no sirve', 'texto': resultado.mensaje,
                }, cfg, status=404)
            return self._pagina_entrar(cfg, emp_liga=emp_liga, token=liga,
                                       error=resultado.mensaje, status=401)
        if not self._portal()._red_permitida(self._ip(), cfg):
            return self._render('ferba_permisos.pagina_fuera_de_red', {}, cfg, status=403)
        return self._pagina_entrar(cfg, error=resultado.mensaje, status=401)

    @http.route('/permisos/salir', type='http', methods=['POST'], **RUTA)
    def salir(self, motivo=None, **kw):
        datos = self._sesion().cerrar(rotar=True)
        if self._sesion().de_equipo():
            return self._redirigir('/permisos/listo')
        if motivo == 'inactividad':
            self._sesion().avisar('info', 'Se cerró tu sesión porque no se usó en un rato.')
        else:
            self._sesion().avisar('info', 'Saliste. Nadie puede ver tus datos en esta computadora.')
        if datos and datos.get('liga'):
            return self._redirigir('/permisos/l/%s' % datos['liga'])
        return self._redirigir('/permisos')

    @http.route('/permisos/listo', type='http', methods=['GET'], **RUTA)
    def listo(self, **kw):
        """Fin de una sesion abierta desde un equipo registrado: el equipo, al ver esta
        direccion, cierra la vista y vuelve a lo suyo (el checador)."""
        return self._render('ferba_permisos.pagina_mensaje', {
            'titulo': 'Listo', 'texto': 'Ya puedes volver al checador.'})

    # ------------------------------------------------------------------
    # Pedir, calcular, cancelar
    # ------------------------------------------------------------------
    @staticmethod
    def _con_documentos(datos):
        """En un equipo registrado (la tableta) no se suben archivos."""
        return not (datos or {}).get('equipo')

    @http.route('/permisos/nueva', type='http', methods=['GET'], **RUTA)
    def nueva(self, **kw):
        cfg = self._cfg()
        emp, datos = self._empleado(cfg)
        if not emp:
            return self._redirigir('/permisos')
        return self._formulario(emp, cfg, {}, datos)

    def _formulario(self, emp, cfg, valores, datos, error=None, status=200):
        portal = self._portal()
        return self._render('ferba_permisos.pagina_nueva', {
            'empleado': emp,
            'iniciales': portal._iniciales(emp),
            'tipos': portal._tipos(emp),
            'valores': valores,
            'tipo_elegido': int(valores['tipo']) if (valores.get('tipo') or '').isdigit() else 0,
            'error': error,
            'max_mb': MAX_BYTES_ARCHIVO // (1024 * 1024),
            'con_documentos': self._con_documentos(datos),
            'aviso_sin_documentos': AVISO_SIN_DOCUMENTOS,
        }, cfg, status=status)

    @http.route('/permisos/calcular', type='http', methods=['POST'], **RUTA)
    def calcular(self, **kw):
        cfg = self._cfg()
        emp, datos = self._empleado(cfg)
        if not emp:
            return self._json({'ok': False, 'sesion': False}, status=401)
        return self._json(dict(
            self._portal()._calcular(emp, kw, con_documentos=self._con_documentos(datos)),
            sesion=True))

    def _detalle_origen(self, datos):
        """Desde donde se pidio: la tableta por su nombre; si no, IP y navegador."""
        if datos.get('equipo'):
            return self._portal()._equipo_vigente(datos['equipo'])
        return 'IP %s · %s' % (self._ip(), self._navegador())

    @http.route('/permisos/nueva', type='http', methods=['POST'], **RUTA)
    def crear(self, **kw):
        cfg = self._cfg()
        emp, datos = self._empleado(cfg)
        if not emp:
            self._sesion().avisar('error', 'Se cerró tu sesión; vuelve a entrar y pídelo otra vez.')
            return self._redirigir('/permisos')
        archivos = [(f.filename, f.read(MAX_BYTES_ARCHIVO + 1))
                    for f in request.httprequest.files.getlist('documentos') if f and f.filename
                    ] if self._con_documentos(datos) else []
        acceso = request.env['ferba.permisos.acceso'].sudo().browse(datos.get('acceso') or []).exists()
        try:
            self._portal()._crear(
                emp, kw, archivos, origen=datos.get('canal') or CANAL,
                detalle=self._detalle_origen(datos), acceso=acceso)
        except PermisoInvalido as e:
            valores = {k: v for k, v in kw.items() if isinstance(v, str)}
            return self._formulario(emp, cfg, valores, datos, error=e.args[0], status=422)
        self._sesion().avisar('ok', 'Listo: tu solicitud se mandó a Recursos Humanos. Aquí '
                                    'mismo verás si la aprueban.')
        return self._redirigir('/permisos')

    @http.route('/permisos/cancelar/<int:leave_id>', type='http', methods=['POST'], **RUTA)
    def cancelar(self, leave_id, **kw):
        cfg = self._cfg()
        emp, _datos = self._empleado(cfg)
        if not emp:
            return self._redirigir('/permisos')
        try:
            self._portal()._cancelar(emp, leave_id)
            self._sesion().avisar('ok', 'Cancelaste la solicitud.')
        except PermisoInvalido as e:
            self._sesion().avisar('error', e.args[0])
        return self._redirigir('/permisos')
