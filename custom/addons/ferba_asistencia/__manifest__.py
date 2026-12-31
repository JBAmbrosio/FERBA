{
    'name': 'FERBA - Control de Asistencia',
    'version': '19.0.4.5.0',
    'summary': 'Revision de asistencia para RH: lo que hay que arreglar antes del '
               'corte y el corte de la semana, sin Excel.',
    'description': """
FERBA - Control de Asistencia
=============================
El checador alimenta las asistencias de Odoo, pero cuando alguien olvida marcar
entrada o salida las horas salen mal. Este modulo le da a RH UN solo lugar para:

- REVISION (inicio): solo lo que hay que arreglar, cada caso con su boton:
  olvidaron checar la salida; el checador quedo al reves (es un interruptor:
  una salida olvidada invierte las marcas siguientes, "Acomodar" las vuelve a
  emparejar por dia); mas de 14 horas en un dia; no checaron (trabajo, falta o
  justificada); y quien no ha checado en 30 dias se pregunta una sola vez.
- CORTE DE LA SEMANA (de miercoles a martes): horas por persona y dia, aprobar
  (candado), imprimir y descargar en Excel. Las horas cuentan desde la hora de
  entrada del horario: lo que se checa antes no cuenta, salvo lo que RH autorice
  (todo o una parte, dia por dia o la semana de una persona).
- PERMISO SIN GOCE: los tipos de ausencia marcados "Sin goce de sueldo en el
  corte" salen aparte ("SG"): no se pagan y no cuentan como falta.

Cada correccion queda anotada en la ficha del empleado. Los indicadores y la
lista por periodo quedan en "Avanzado" (solo administradores).
""",
    'author': 'FERBA',
    'category': 'Human Resources/Attendances',
    'license': 'LGPL-3',
    'depends': ['hr_attendance', 'hr_holidays', 'mail'],
    'data': [
        'security/ferba_asistencia_security.xml',
        'security/ir.model.access.csv',
        'report/ferba_cierre_report.xml',
        'views/ferba_asistencia_views.xml',
        'views/ferba_asistencia_dia_views.xml',
        'views/ferba_periodo_views.xml',
        'views/hr_employee_views.xml',
        'views/hr_leave_type_views.xml',
        'views/ferba_dashboard_views.xml',
        'data/ferba_asistencia_data.xml',
    ],
    'assets': {
        'web.assets_backend': [
            'ferba_asistencia/static/src/dashboard/dashboard.scss',
            'ferba_asistencia/static/src/dashboard/dashboard.js',
            'ferba_asistencia/static/src/dashboard/dashboard.xml',
            'ferba_asistencia/static/src/revision/revision.scss',
            'ferba_asistencia/static/src/revision/revision.js',
            'ferba_asistencia/static/src/revision/revision.xml',
        ],
    },
    'application': False,
    'installable': True,
}
