# -*- coding: utf-8 -*-
{
    'name': 'FERBA - Cotizaciones con fecha límite (CRM)',
    'version': '19.0.1.0.2',
    'summary': 'Pedir una cotización desde la oportunidad con cotizador y fecha límite; '
               'el reloj lo cierra el sistema cuando la cotización se manda a revisión.',
    'description': """
Cotizaciones con fecha límite
=============================
* Desde la oportunidad, «Pedir cotización»: quién cotiza, qué tan compleja es y la
  fecha límite. La complejidad propone los días hábiles (configurable).
* Al cotizador le llega un chat y una actividad con esa fecha.
* El reloj se detiene solo: cuando una cotización ligada a la oportunidad se manda a
  revisión (o un aprobador la aprueba directo). Nadie «marca como terminada».
* La fecha límite solo se mueve con «Cambiar fecha límite», con motivo, y queda en
  el historial.
* Un proceso diario avisa un día antes y al vencerse (al cotizador y a quien la pidió).
* CRM > Ventas > Cotizaciones pedidas: tablero por estado y lista con cumplimiento.
    """,
    'author': 'FERBA',
    'category': 'Sales/CRM',
    'depends': ['crm', 'sale_crm', 'mail', 'resource', 'ferba_aprobacion_cotizaciones'],
    'data': [
        'security/security.xml',
        'security/ir.model.access.csv',
        'data/complejidad.xml',
        'data/cron.xml',
        'wizard/solicitud_views.xml',
        'views/crm_lead_views.xml',
        'views/complejidad_views.xml',
        'views/menus.xml',
    ],
    'installable': True,
    'application': False,
    'license': 'LGPL-3',
}
