# -*- coding: utf-8 -*-
"""19.0.4.2.x: "pasa de un dia a otro" se mide con el dia del checador (arranca a
las 4:00), y existe la salida olvidada. Odoo no recalcula solo un campo almacenado
cuando cambia su codigo: se hace aqui una vez."""

from odoo import SUPERUSER_ID, api


def migrate(cr, version):
    env = api.Environment(cr, SUPERUSER_ID, {})
    asistencias = env['hr.attendance'].search([])
    for nombre in ('tipo_revision', 'motivo_revision', 'necesita_revision'):
        env.add_to_compute(asistencias._fields[nombre], asistencias)
    env.flush_all()
