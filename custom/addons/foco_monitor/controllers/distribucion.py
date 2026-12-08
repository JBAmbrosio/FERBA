import base64

from odoo import http
from odoo.http import request


class FocoDistribucion(http.Controller):
    """Reparto del APK por QR con enlace efimero. /foco/instalar muestra una
    pagina donde, al completar el codigo de teclas, aparece un QR; ese QR lleva
    un token de un solo uso y corta vida a /foco/app/apk. La Play Store no admite
    apps de monitoreo, asi que esta es la via de sideload."""

    @http.route('/foco/instalar', type='http', auth='public', website=False)
    def instalar(self, **kw):
        s = request.env['foco.settings'].sudo().get_settings_global()
        return request.render('foco_monitor.instalar_page', {
            'hay_app': s.mobile_apk_ready(),
            'version': s.mobile_apk_version_name or '',
        })

    @http.route('/foco/app/token', type='http', auth='public',
                methods=['POST'], csrf=False)
    def app_token(self, **kw):
        """Acuña un token efimero y devuelve el QR (PNG en data URL) que apunta a
        la descarga. Lo llama el codigo de teclas de /foco/instalar."""
        s = request.env['foco.settings'].sudo().get_settings_global()
        if not s.mobile_apk_ready():
            return request.make_json_response({'ok': False})
        tok = request.env['foco.app.token'].sudo().emitir(s.mobile_apk_token_minutes)
        base = request.httprequest.host_url.rstrip('/')
        url = '%s/foco/app/apk?t=%s' % (base, tok.token)
        return request.make_json_response({
            'ok': True,
            'qr': 'data:image/png;base64,%s' % self._qr_png(url),
            'version': s.mobile_apk_version_name or '',
        })

    @http.route('/foco/app/apk', type='http', auth='public', methods=['GET'])
    def app_apk(self, t=None, **kw):
        """Sirve el APK publicado si el token es valido. Cuenta la descarga."""
        tok = request.env['foco.app.token'].sudo().consumir(t)
        if not tok:
            return request.render('foco_monitor.instalar_caducado', {})
        s = request.env['foco.settings'].sudo().get_settings_global()
        if not s.mobile_apk:
            return request.not_found()
        content = base64.b64decode(s.mobile_apk)
        fn = s.mobile_apk_name or 'foco.apk'
        return request.make_response(content, headers=[
            ('Content-Type', 'application/vnd.android.package-archive'),
            ('Content-Disposition', 'attachment; filename="%s"' % fn),
        ])

    @http.route('/foco/app/stub', type='http', auth='public', methods=['GET'])
    def app_stub(self, t=None, **kw):
        """Sirve el APK MINIMO de alta (stub) si el token es valido. Es lo que el
        QR instala primero para esquivar Play Protect; ya de dueño del equipo, el
        stub baja el Foco completo de /foco/app/full."""
        tok = request.env['foco.app.token'].sudo().consumir(t)
        if not tok:
            return request.render('foco_monitor.instalar_caducado', {})
        s = request.env['foco.settings'].sudo().get_settings_global()
        if not s.mobile_stub_apk:
            return request.not_found()
        content = base64.b64decode(s.mobile_stub_apk)
        fn = s.mobile_stub_apk_name or 'foco-alta.apk'
        return request.make_response(content, headers=[
            ('Content-Type', 'application/vnd.android.package-archive'),
            ('Content-Length', str(len(content))),
            ('Content-Disposition', 'attachment; filename="%s"' % fn),
        ])

    @http.route('/foco/app/full', type='http', auth='public', methods=['GET'])
    def app_full(self, t=None, **kw):
        """Sirve el Foco COMPLETO al stub durante el aprovisionamiento. El stub
        aun no tiene llave de equipo (no se ha enrolado), por eso se autentica
        con el token efimero que viaja en el bundle del QR (full_url)."""
        tok = request.env['foco.app.token'].sudo().consumir(t)
        if not tok:
            return request.not_found()
        s = request.env['foco.settings'].sudo().get_settings_global()
        if not s.mobile_apk:
            return request.not_found()
        content = base64.b64decode(s.mobile_apk)
        fn = s.mobile_apk_name or 'foco.apk'
        return request.make_response(content, headers=[
            ('Content-Type', 'application/vnd.android.package-archive'),
            ('Content-Length', str(len(content))),
            ('Content-Disposition', 'attachment; filename="%s"' % fn),
        ])

    def _qr_png(self, value):
        """QR como PNG en base64, con reportlab (dependencia de Odoo), el mismo
        motor del widget de codigo de barras."""
        from reportlab.graphics.barcode import createBarcodeDrawing
        drawing = createBarcodeDrawing(
            'QR', value=value, format='png', width=300, height=300)
        return base64.b64encode(drawing.asString('png')).decode()

    # ---- auto-update: el propio telefono (ya enrolado) revisa y se actualiza --
    # Aqui NO hay token efimero: el equipo se autentica con su X-Foco-Key, la
    # misma llave del envio. El token/QR es para humanos en la web; esto es para
    # los telefonos de la flota, que ya tienen llave.

    def _auth_movil(self):
        key = request.httprequest.headers.get('X-Foco-Key')
        return request.env['foco.mobile.device']._authenticate(key)

    @http.route('/foco/app/latest', type='http', auth='public',
                methods=['GET', 'POST'], csrf=False)
    def app_latest(self, **kw):
        """Le dice al telefono cual es la ultima version publicada. El equipo
        compara con su versionCode y decide si se actualiza."""
        dev = self._auth_movil()
        if not dev:
            return request.make_json_response({'error': 'unauthorized'}, status=401)
        s = request.env['foco.settings'].sudo().get_settings_global()
        # Cada app pregunta por SU archivo: la de clientes nunca ve el de la flota.
        if dev.solo_clientes:
            if not s.clientes_apk:
                return request.make_json_response({'ok': True, 'version_code': 0})
            return request.make_json_response({
                'ok': True,
                'version_code': s.clientes_apk_version_code or 0,
                'version_name': s.clientes_apk_version_name or '',
            })
        if not s.mobile_apk:
            return request.make_json_response({'ok': True, 'version_code': 0})
        return request.make_json_response({
            'ok': True,
            'version_code': s.mobile_apk_version_code or 0,
            'version_name': s.mobile_apk_version_name or '',
        })

    @http.route('/foco/app/binario', type='http', auth='public', methods=['GET'])
    def app_binario(self, **kw):
        """Sirve el APK al propio telefono para el auto-update (sin token: se
        autentica con su llave)."""
        dev = self._auth_movil()
        if not dev:
            return request.make_json_response({'error': 'unauthorized'}, status=401)
        s = request.env['foco.settings'].sudo().get_settings_global()
        if dev.solo_clientes:
            apk, fn = s.clientes_apk, s.clientes_apk_name or 'ferba-clientes.apk'
        else:
            apk, fn = s.mobile_apk, s.mobile_apk_name or 'foco.apk'
        if not apk:
            return request.not_found()
        content = base64.b64decode(apk)
        return request.make_response(content, headers=[
            ('Content-Type', 'application/vnd.android.package-archive'),
            ('Content-Disposition', 'attachment; filename="%s"' % fn),
        ])

    @http.route('/foco/mobile/app_binario', type='http', auth='public', methods=['GET'])
    def mobile_app_binario(self, pkg=None, **kw):
        """Sirve el APK de una app PROPIA del catalogo (foco.mobile.app) para que
        Foco la instale/actualice en silencio como dueño del equipo. El telefono
        se autentica con su X-Foco-Key. Solo apps con APK cargado."""
        if not self._auth_movil():
            return request.make_json_response({'error': 'unauthorized'}, status=401)
        app = request.env['foco.mobile.app'].sudo().search(
            [('package', '=', (pkg or '').strip())], limit=1)
        if not app or not app.apk:
            return request.not_found()
        content = base64.b64decode(app.apk)
        return request.make_response(content, headers=[
            ('Content-Type', 'application/vnd.android.package-archive'),
            ('Content-Length', str(len(content))),
            ('X-Foco-Sha256', app.apk_sha256 or ''),
            ('Content-Disposition', 'attachment; filename="%s"' % (app.apk_name or (app.package + '.apk'))),
        ])
