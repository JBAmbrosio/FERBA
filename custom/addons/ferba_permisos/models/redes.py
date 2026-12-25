# -*- coding: utf-8 -*-
"""Redes de la oficina: funciones puras, sin Odoo, para poder probarlas solas."""
import ipaddress
import re

_SEPARADORES = re.compile(r'[\s,;]+')


def parsear(texto):
    """Lee el texto de Ajustes ("187.1.2.3, 10.0.0.0/24 ...").

    Devuelve (redes, no_entendidas): las redes validas y lo que no se pudo leer,
    para mostrarselo a quien configura en vez de ignorarlo en silencio.
    """
    redes, malas = [], []
    for parte in _SEPARADORES.split(texto or ''):
        if not parte:
            continue
        try:
            redes.append(ipaddress.ip_network(parte, strict=False))
        except ValueError:
            malas.append(parte)
    return redes, malas


def normalizar(ip):
    """Dirección IP como objeto, o None si no es una IP. Una IPv4 escrita como
    IPv6 (::ffff:1.2.3.4) se trata como la IPv4 que es."""
    try:
        direccion = ipaddress.ip_address((ip or '').strip())
    except ValueError:
        return None
    if direccion.version == 6 and direccion.ipv4_mapped:
        return direccion.ipv4_mapped
    return direccion


def ip_en_redes(ip, redes):
    direccion = normalizar(ip)
    if direccion is None:
        return False
    return any(direccion.version == red.version and direccion in red for red in redes)
