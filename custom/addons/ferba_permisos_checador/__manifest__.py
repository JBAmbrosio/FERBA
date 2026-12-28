{
    'name': 'FERBA - Vacaciones y permisos desde el checador',
    'version': '19.0.1.0.0',
    'summary': 'Botón "Vacaciones y permisos" en la tableta del checador: el trabajador '
               'toca su nombre, escribe su NIP y pide desde la misma página de /permisos.',
    'description': """
FERBA - Vacaciones y permisos desde el checador
===============================================
Une dos modulos sin que uno conozca al otro: ferba_checador (la tableta) y
ferba_permisos (la pagina de vacaciones y permisos con NIP).

- La tableta, ya dada de alta, pide una ENTRADA de un solo uso con el NIP del
  trabajador (POST /ferba/checador/v1/permisos/ticket, con su credencial). El NIP se
  valida en la MISMA puerta de ferba_permisos: bitácora, bloqueo e intentos iguales.
- La entrada dura 60 segundos, sirve una vez y solo en esa tableta. Abre la pagina
  de siempre (/permisos) dentro de la app; la solicitud queda "desde la tableta".
- La tableta entra con su propia credencial, sin depender de la red de la oficina.
  Si se revoca la tableta, su sesion abierta se cierra en la siguiente peticion.
- En la tableta no se suben documentos: se le pide al trabajador entregarlo a RH.
""",
    'author': 'FERBA',
    'category': 'Human Resources/Time Off',
    'license': 'LGPL-3',
    'depends': ['ferba_permisos', 'ferba_checador'],
    'data': [
        'security/ir.model.access.csv',
    ],
    'auto_install': True,
    'application': False,
    'installable': True,
}
