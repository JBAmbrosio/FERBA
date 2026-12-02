{
    'name': 'FERBA - El costo sigue al material entre almacenes',
    'version': '19.0.1.0.0',
    'category': 'Inventory/Inventory',
    'summary': 'Al trasladar material entre almacenes, su costo pasa del centro de costo de origen al de destino',
    'description': """
Pedido de Compras (Isaura, 2-dic-2026): un almacén para el material que se recibe para pruebas
en máquinas y, cuando ese material se asigne a algo en específico, poder enviarlo a otro almacén
llevándose también su costo.

En FERBA cada proyecto tiene su almacén y su centro de costo (cuenta analítica), pero nada los
ligaba: un traslado interno movía la existencia y el costo se quedaba donde se compró.

Qué hace
========

* Cada almacén puede tener su **centro de costo** (Inventario > Configuración > Almacenes).
* **Traslado entre almacenes**: al validarlo, el costo del material sale del centro de costo del
  almacén de origen y entra al del almacén de destino. Si solo uno de los dos tiene centro de
  costo, se registra solo ese lado.
* **Recepción de compra** (solo en los almacenes marcados "Registrar el costo al recibir"): el costo
  de lo recibido entra al centro de costo del almacén, al precio de la orden de compra. Si el renglón
  de la compra ya trae distribución analítica no se registra aquí: lo hará la factura.
* **Devolución al proveedor** desde uno de esos almacenes: saca el costo.

Qué costo
=========

El precio real de compra, no el costo estándar del producto: el almacén lleva, por producto, lo que
ha entrado y salido de su centro de costo, y lo que sale lo hace a ese costo promedio. Lo que no tenga
historia en el almacén (existencia anterior a este módulo) sale al costo del producto.

Los movimientos son apuntes analíticos (no asientos contables): un traslado entre almacenes de la
misma empresa no cambia el valor del inventario. Cada apunte queda ligado a su movimiento de almacén
y el traslado deja una nota con lo que movió.
""",
    'author': 'FERBA',
    'depends': ['stock_account', 'purchase_stock'],
    'data': [
        'views/stock_warehouse_views.xml',
        'views/account_analytic_line_views.xml',
    ],
    'installable': True,
    'license': 'LGPL-3',
}
