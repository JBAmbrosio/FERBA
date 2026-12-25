# -*- coding: utf-8 -*-
"""Ajustes de la pagina del trabajador, guardados en ir.config_parameter.

Un solo lugar sabe los nombres, los valores por defecto y los limites; el resto
del modulo recibe un objeto `Config` ya validado.
"""
from dataclasses import dataclass

from . import redes as redes_mod

PREFIJO = 'ferba_permisos.'

# nombre -> (valor por defecto, minimo, máximo) para los enteros
ENTEROS = {
    'intentos': (5, 1, 20),          # NIP malos seguidos antes de bloquear a la persona
    'minutos_bloqueo': (15, 1, 1440),
    'intentos_ip': (20, 3, 500),     # NIP malos desde una misma IP dentro de minutos_bloqueo
    'minutos_sesion': (3, 1, 60),    # inactividad antes de cerrar la sesion
    'dias_atras': (31, 0, 365),      # cuantos dias hacia atrás se puede pedir
}


@dataclass(frozen=True)
class Config:
    redes_texto: str
    redes: tuple
    abierta: bool
    intentos: int
    minutos_bloqueo: int
    intentos_ip: int
    minutos_sesion: int
    dias_atras: int
    empresa_ids: tuple
    avisar_ids: tuple


def _ids(texto):
    ids = []
    for parte in (texto or '').split(','):
        parte = parte.strip()
        if parte.isdigit():
            ids.append(int(parte))
    return tuple(ids)


def _entero(valor, nombre):
    defecto, minimo, máximo = ENTEROS[nombre]
    try:
        numero = int(str(valor).strip())
    except (TypeError, ValueError):
        return defecto
    return min(max(numero, minimo), máximo)


def leer(env):
    get = env['ir.config_parameter'].sudo().get_param
    texto = get(PREFIJO + 'redes', '') or ''
    redes, _malas = redes_mod.parsear(texto)
    return Config(
        redes_texto=texto,
        redes=tuple(redes),
        abierta=(get(PREFIJO + 'abierta', 'False') or '').strip().lower() in ('1', 'true', 'si'),
        empresa_ids=_ids(get(PREFIJO + 'empresa_ids', '')),
        avisar_ids=_ids(get(PREFIJO + 'avisar_ids', '')),
        **{n: _entero(get(PREFIJO + n, ENTEROS[n][0]), n) for n in ENTEROS},
    )


def guardar(env, valores):
    """Guarda los valores dados (solo las llaves conocidas)."""
    set_param = env['ir.config_parameter'].sudo().set_param
    for nombre, valor in valores.items():
        if nombre in ENTEROS:
            set_param(PREFIJO + nombre, str(_entero(valor, nombre)))
        elif nombre == 'redes':
            set_param(PREFIJO + 'redes', (valor or '').strip())
        elif nombre == 'abierta':
            set_param(PREFIJO + 'abierta', 'True' if valor else 'False')
        elif nombre in ('empresa_ids', 'avisar_ids'):
            set_param(PREFIJO + nombre, ','.join(str(int(i)) for i in (valor or [])))
        else:
            raise KeyError(nombre)
