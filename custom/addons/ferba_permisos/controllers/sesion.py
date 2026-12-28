# -*- coding: utf-8 -*-
"""Sesion del trabajador.

Vive como una llave dentro de la sesion de Odoo (cookie HttpOnly del servidor y
CSRF estandar de Odoo). No es un inicio de sesion de Odoo: no hay usuario. Vence
sola tras unos minutos sin actividad; cada peticion la renueva.
"""
import time

CLAVE = 'ferba_permisos'
CLAVE_AVISO = 'ferba_permisos_aviso'
# Esta sesion de Odoo es la de un equipo registrado (la tableta). Sobrevive a la salida
# del trabajador: asi, cuando su sesion termina, la pagina manda al equipo a /permisos/listo
# y el equipo cierra la vista (en lugar de mostrar la entrada por nombre).
CLAVE_EQUIPO = 'ferba_permisos_equipo'


class SesionTrabajador:

    def __init__(self, request):
        self._request = request

    @property
    def _sesion(self):
        return self._request.session

    def iniciar(self, employee_id, acceso_id, canal, minutos, token_liga=None, equipo_id=None):
        self._sesion[CLAVE] = {
            'emp': int(employee_id),
            'acceso': int(acceso_id),
            'canal': canal,
            'liga': token_liga or None,
            'equipo': int(equipo_id) if equipo_id else None,
            'vence': time.time() + minutos * 60,
        }
        if equipo_id:
            self._sesion[CLAVE_EQUIPO] = int(equipo_id)
        else:
            self._sesion.pop(CLAVE_EQUIPO, None)
        # Identificador de sesion nuevo al entrar (evita fijar la sesion de otro).
        self._sesion.should_rotate = True

    def de_equipo(self):
        """La sesion de Odoo la abrio un equipo registrado (aunque el trabajador ya salio)."""
        return bool(self._sesion.get(CLAVE_EQUIPO))

    def vigente(self, minutos):
        """Datos de la sesion si sigue viva (y la renueva), o None."""
        datos = self._sesion.get(CLAVE)
        if not isinstance(datos, dict) or not datos.get('emp'):
            return None
        ahora = time.time()
        if ahora >= float(datos.get('vence') or 0):
            self.cerrar()
            return None
        self._sesion[CLAVE] = dict(datos, vence=ahora + minutos * 60)
        return datos

    def cerrar(self, rotar=False):
        """Borra la sesion del trabajador. `rotar` cambia ademas el identificador de la
        sesion: solo cuando la respuesta es una redireccion (si se rota mientras se
        dibuja una pagina, sus formularios llevarian un CSRF que ya no vale)."""
        datos = self._sesion.pop(CLAVE, None)
        if rotar:
            self._sesion.should_rotate = True
        return datos if isinstance(datos, dict) else None

    def avisar(self, tipo, texto):
        """Mensaje para la siguiente pagina (después de redirigir)."""
        self._sesion[CLAVE_AVISO] = {'tipo': tipo, 'texto': texto}

    def tomar_aviso(self):
        aviso = self._sesion.pop(CLAVE_AVISO, None)
        return aviso if isinstance(aviso, dict) else None
