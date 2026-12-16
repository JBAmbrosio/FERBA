# -*- coding: utf-8 -*-
"""19.0.4.0.x: la regla de revision cambio (marca que pasa de un dia a otro, con
la zona del checador y no la de cada ficha; jornada larga de 12 a 14 h). Odoo no
recalcula solo un campo almacenado cuando cambia su codigo: se hace aqui una vez."""

from odoo import SUPERUSER_ID, api


def migrate(cr, version):
    env = api.Environment(cr, SUPERUSER_ID, {})
    asistencias = env['hr.attendance'].search([])
    for nombre in ('tipo_revision', 'motivo_revision', 'necesita_revision'):
        env.add_to_compute(asistencias._fields[nombre], asistencias)
    env.flush_all()
