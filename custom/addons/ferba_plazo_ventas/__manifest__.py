# -*- coding: utf-8 -*-
{
    'name': 'FERBA - Plazos de pago no permitidos en ventas',
    'version': '19.0.1.0.0',
    'summary': 'Un plazo marcado deja de usarse en cotizaciones: no aparece en la lista y, '
               'si llega del cliente o de una copia, se cambia solo por su reemplazo.',
    'description': """
Plazos de pago no permitidos en ventas
======================================
* En el plazo de pago, «En ventas, cambiar por»: si se llena, ese plazo ya no se usa en
  cotizaciones ni pedidos de venta.
* No aparece en la lista de «Términos de pago» de la cotización.
* Si llega solo (el cliente lo tiene por defecto, se duplica una cotización vieja o lo
  manda otro sistema), se cambia por el reemplazo.
* Compras, facturas y las cotizaciones que ya existen no cambian.
* Al instalar: «30 días» se cambia por «15 Días» (pedido de Francesco, 23-nov-2026).
    """,
    'author': 'FERBA',
    'category': 'Sales/Sales',
    'depends': ['sale'],
    'data': [
        'views/account_payment_term_views.xml',
    ],
    'post_init_hook': 'post_init_hook',
    'installable': True,
    'application': False,
    'license': 'LGPL-3',
}
