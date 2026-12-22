# -*- coding: utf-8 -*-
"""19.0.4.4.0: llegar antes de su hora ya no cuenta (salvo que RH lo autorice).

Las filas que ya existen guardaban en horas_trabajadas TODO lo checado. Se copia
eso a horas_checadas (el campo nuevo) para que no queden en cero. No se recalcula
nada aqui: los dias de semanas abiertas se recalculan solos con la regla nueva la
proxima vez que se abren en la pantalla (o con el cron de la noche); los de
semanas APROBADAS se quedan como se aprobaron.
"""


def migrate(cr, version):
    cr.execute("""
        UPDATE ferba_asistencia_dia
           SET horas_checadas = horas_trabajadas
         WHERE horas_checadas IS NULL
    """)
