# -*- coding: utf-8 -*-
"""Marca que empleados deben checar (entran en la lista de asistencia), y la regla
del checador para una salida olvidada."""

import logging

import pytz
from markupsafe import Markup

from odoo import fields, models

from .hr_attendance import dia_operacion, tz_operacion

_logger = logging.getLogger(__name__)


class HrEmployee(models.Model):
    _inherit = 'hr.employee'

    ferba_controla_asistencia = fields.Boolean(
        string='Controla asistencia (checador)', default=True, index=True,
        help='Si esta activo, el empleado debe marcar entrada/salida y entra en '
             'la lista de asistencia del periodo (un dia laborable sin marca = '
             'ausente). Apagalo para quien no checa: direccion, sistemas, etc.')
    # Quien no ha checado en 30 dias aparece UNA vez en la revision como
    # "¿debe checar?" en lugar de llenar la lista con un "no checo" por dia.
    # RH contesta una sola vez: si debe checar se marca esto; si no, se apaga
    # ferba_controla_asistencia.
    ferba_checa_confirmado = fields.Boolean(
        string='Debe checar (confirmado por RH)', default=False,
        help='RH confirmo que esta persona debe checar aunque lleve dias sin '
             'hacerlo: sus dias sin marca salen en la revision como "no checo".')

    # ------------------------------------------------------------------
    # El checador es un interruptor: entrada, salida, entrada... Si alguien no
    # checa su salida, su siguiente marca (la entrada del otro dia) cerraba la
    # entrada vieja con 24 h y desde ahi todo quedaba al reves: entraba en la
    # tarde y salia en la manana, hasta que checaba dos veces seguidas.
    # Medido jun-dic 2026: 256 marcas al reves en 174 cadenas. Ahora una marca de
    # OTRO dia con una entrada abierta es una entrada nueva, y la vieja queda como
    # "salida olvidada" para RH. Vale para el quiosco, el boton de arriba y la
    # tableta del checador (todos pasan por aqui).
    # ------------------------------------------------------------------
    def _attendance_action_change(self, geo_information=None):
        self.ensure_one()
        self._ferba_cerrar_salida_olvidada(fields.Datetime.now())
        return super()._attendance_action_change(geo_information)

    def _ferba_cerrar_salida_olvidada(self, cuando):
        """Si la entrada abierta es de un dia anterior a `cuando` (UTC naive), la
        cierra en su misma hora (0 h), la deja como salida olvidada y devuelve True:
        la marca de `cuando` debe registrarse como entrada."""
        self.ensure_one()
        abierta = self.env['hr.attendance'].sudo().search(
            [('employee_id', '=', self.id), ('check_out', '=', False)],
            order='check_in desc', limit=1)
        if not abierta or abierta.check_in > cuando:
            return False
        tz = tz_operacion(self.env)
        if dia_operacion(self.env, abierta.check_in, tz) >= dia_operacion(self.env, cuando, tz):
            return False
        abierta.write({'check_out': abierta.check_in, 'ferba_salida_olvidada': True})
        # Aparte: Odoo pasa 'technical' a 'manual' en el mismo write que trae check_out.
        # 'technical' la pinta en rojo en la lista nativa de Marcas.
        abierta.write({'out_mode': 'technical'})
        self.invalidate_recordset(['last_attendance_id', 'attendance_state'])
        entrada = pytz.UTC.localize(abierta.check_in).astimezone(tz)
        try:
            with self.env.cr.savepoint():
                self.sudo().message_post(body=Markup(
                    '<b>No checó su salida del %s</b> (entró a las %s). Su siguiente marca '
                    'contó como entrada; la salida queda en «Por revisar» para poner la '
                    'hora real.') % (entrada.strftime('%d/%m/%Y'), entrada.strftime('%H:%M')))
        except Exception:  # pragma: no cover - el aviso nunca frena una marca
            _logger.warning('No se pudo anotar la salida olvidada de %s', self.display_name,
                            exc_info=True)
        return True
