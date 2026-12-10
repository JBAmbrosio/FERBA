{
    'name': 'FERBA - Material por proyecto',
    'version': '19.0.2.5.2',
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
- Pedir en cantidad real (una fracción de la pieza o una medida del tramo).
- Mesa de surtido: almacén revisa cada producto con todas sus partidas juntas y
  marca qué cubre con existencia y qué falta.
- Compras recibe el faltante sumado y redondeado a pieza completa, con el estado
  de cada producto por color.
- Entregar a taller por máquina, con entregas parciales y quién recibe.
- En refacciones: pedir por refacción vendida y registrar la salida al cliente,
  por entrega directa o por paquetería.
- Surtir, enviar a compras y entregar quedan reservados al grupo de almacén.
- Avance del proyecto: pedido, comprado, recibido, en almacén y entregado.
- Acceso desde el pedido de venta.

Los modelos de requisiciones y solicitudes son los de Studio y no se tocan: el
módulo los lee y escribe en ellos. La lógica vive aquí, versionada.
""",
    'author': 'FERBA',
    'license': 'LGPL-3',
    'depends': ['stock', 'mrp', 'purchase_stock', 'sale', 'web'],
    'data': [
        'security/grupos.xml',
        'security/ir.model.access.csv',
        'views/product_views.xml',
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
