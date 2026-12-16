# -*- coding: utf-8 -*-
"""Marca que empleados deben checar (entran en la lista de asistencia)."""

from odoo import fields, models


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
