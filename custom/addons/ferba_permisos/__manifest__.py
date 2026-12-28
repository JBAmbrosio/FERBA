{
    'name': 'FERBA - Vacaciones y permisos con NIP',
    'version': '19.0.1.1.0',
    'summary': 'El trabajador pide vacaciones y permisos con su NIP desde una liga de '
               'Odoo, sin usuario; Recursos Humanos aprueba en Ausencias.',
    'description': """
FERBA - Vacaciones y permisos con NIP
=====================================
Una pagina de Odoo (/permisos) donde el trabajador escribe su nombre y su NIP (el
mismo del checador) y pide vacaciones, permisos o incapacidades. Ve sus dias
disponibles, sus solicitudes y la respuesta de Recursos Humanos.

- Cada solicitud es una ausencia NATIVA de Odoo (hr.leave): Odoo cuenta los dias,
  revisa el saldo, los empalmes y los dias obligatorios, y avisa al responsable.
  Recursos Humanos aprueba o rechaza en Ausencias, como siempre.
- Recursos Humanos decide que tipos se piden así (casilla en el tipo de ausencia).
- Entrada general solo desde la red de la oficina; liga personal por trabajador
  para pedir desde fuera (lleva también el NIP). Un equipo registrado (la tableta
  del checador, con ferba_permisos_checador) entra con su propia credencial.
- NIP equivocado varias veces: se bloquea ese trabajador unos minutos y se avisa.
- La sesion se cierra sola sin actividad. Cada intento queda en una bitácora.
""",
    'author': 'FERBA',
    'category': 'Human Resources/Time Off',
    'license': 'LGPL-3',
    'depends': ['hr_holidays'],
    'data': [
        'security/ferba_permisos_security.xml',
        'security/ir.model.access.csv',
        'views/hr_leave_type_views.xml',
        'views/hr_leave_views.xml',
        'views/hr_employee_views.xml',
        'views/ferba_permisos_acceso_views.xml',
        'views/ferba_permisos_ajustes_views.xml',
        'views/menus.xml',
        'templates/portal_templates.xml',
    ],
    'application': False,
    'installable': True,
}
