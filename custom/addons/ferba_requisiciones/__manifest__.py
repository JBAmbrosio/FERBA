{
    'name': 'FERBA - Material por proyecto',
    'version': '19.0.1.0.3',
    'category': 'Inventory',
    'summary': 'Pedir, comprar, recibir y entregar el material de cada proyecto '
               'por máquina (subpartida), en una sola pantalla.',
    'description': """
Material por proyecto (FERBA)
=============================
Pantalla única sobre el flujo que ya existe (Requisición -> Solicitud ->
Requisición de compra -> Orden de compra -> Recepción), que agrega:

- El material de cada proyecto desglosado por máquina vendida (subpartida).
- Pedir material para una máquina en un solo paso.
- Enviar a compras lo pedido, sumado por producto y con el desglose por máquina.
- Entregar a taller por máquina, con entregas parciales y quién recibe.
- Avance del proyecto: pedido, comprado, recibido, en almacén y entregado.
- Acceso desde el pedido de venta.

Los modelos de requisiciones y solicitudes son los de Studio y no se tocan: el
módulo los lee y escribe en ellos. La lógica vive aquí, versionada.
""",
    'author': 'FERBA',
    'license': 'LGPL-3',
    'depends': ['stock', 'mrp', 'purchase_stock', 'sale', 'web'],
    'data': [
        'views/material_proyecto_menu.xml',
        'views/sale_order_views.xml',
        'data/configuracion.xml',
    ],
    'assets': {
        'web.assets_backend': [
            'ferba_requisiciones/static/src/material/material_proyecto.js',
            'ferba_requisiciones/static/src/material/material_proyecto.xml',
            'ferba_requisiciones/static/src/material/material_proyecto.scss',
        ],
    },
    'installable': True,
    'application': True,
}
