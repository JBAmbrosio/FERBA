{
    'name': 'FERBA - Costo puesto en almacén',
    'version': '19.0.1.0.0',
    'category': 'Inventory/Purchase',
    'summary': 'Liga los gastos de una importación (flete, despacho, impuestos, maniobras) '
               'a la orden del material y calcula el costo final por pieza.',
    'description': """
Costo puesto en almacén (FERBA)
===============================
Pedido de Compras (Isaura, 1-dic-2026): cargar la compra internacional con todos
sus gastos y obtener el costo final del material ya puesto en almacén, que hoy se
calcula a mano para dar precios a ventas.

Usa lo que ya existe en la orden de compra (los campos "¿Es orden maestra?" y
"Orden maestra" hechos con Studio) y agrega, en la orden del material:

- El botón "Agregar gasto de importación", que crea la orden del gasto ya ligada.
- La pestaña "Costo puesto en almacén": los gastos ligados, el total en pesos y el
  costo final por pieza, repartiendo los gastos según el valor de cada partida.
- El acceso "Gastos de importación" con las órdenes ligadas.

Es un cálculo informativo: no mueve la contabilidad ni el costo del producto.
""",
    'author': 'FERBA',
    'license': 'LGPL-3',
    'depends': ['purchase_stock'],
    'data': [
        'views/purchase_order_views.xml',
    ],
    'installable': True,
}
