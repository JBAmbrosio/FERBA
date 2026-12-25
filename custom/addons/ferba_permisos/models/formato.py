# -*- coding: utf-8 -*-
"""Textos en espanol para el trabajador (fechas, duraciones, horas).

Funciones puras: no dependen del idioma instalado en el servidor.
"""
DIAS_TXT = ('lunes', 'martes', 'miércoles', 'jueves', 'viernes', 'sábado', 'domingo')
MESES = ('enero', 'febrero', 'marzo', 'abril', 'mayo', 'junio', 'julio', 'agosto',
         'septiembre', 'octubre', 'noviembre', 'diciembre')


def fecha_larga(d, con_anio=False):
    texto = '%s %d de %s' % (DIAS_TXT[d.weekday()], d.day, MESES[d.month - 1])
    return '%s de %d' % (texto, d.year) if con_anio else texto


def rango(desde, hasta, hoy=None):
    """"del lunes 18 al viernes 22 de enero" / "el viernes 11 de diciembre"."""
    con_anio = bool(hoy) and (desde.year != hoy.year or hasta.year != hoy.year)
    if desde == hasta:
        return 'el ' + fecha_larga(desde, con_anio)
    if desde.year == hasta.year and desde.month == hasta.month:
        inicio = '%s %d' % (DIAS_TXT[desde.weekday()], desde.day)
    elif desde.year == hasta.year:
        inicio = fecha_larga(desde)
    else:
        inicio = fecha_larga(desde, True)
    return 'del %s al %s' % (inicio, fecha_larga(hasta, con_anio))


def hora(valor):
    """8.5 -> '8:30'."""
    minutos = int(round((valor or 0.0) * 60))
    return '%d:%02d' % (minutos // 60, minutos % 60)


def numero(valor):
    """5.0 -> '5', 0.5 -> '0.5', 2.25 -> '2.25'."""
    redondo = round(valor or 0.0, 2)
    return ('%g' % redondo) if redondo != int(redondo) else str(int(redondo))


def duracion(dias, horas, unidad):
    if unidad == 'hour':
        return '%s h' % hora(horas)
    n = numero(dias)
    return '%s día%s' % (n, '' if n == '1' else 's')


def cantidad(valor, unidad):
    """Saldo: 'días' o 'horas' segun la unidad del tipo."""
    n = numero(valor)
    if unidad == 'hour':
        return '%s hora%s' % (n, '' if n == '1' else 's')
    return '%s día%s' % (n, '' if n == '1' else 's')


def iniciales(nombre):
    partes = [p for p in (nombre or '').split() if p]
    if not partes:
        return '?'
    if len(partes) == 1:
        return partes[0][:2].upper()
    return (partes[0][0] + partes[1][0]).upper()
