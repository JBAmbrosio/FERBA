# -*- coding: utf-8 -*-
import logging

_logger = logging.getLogger(__name__)


def post_init_hook(env):
    """Al instalar: «30 días» deja de usarse en ventas y se cambia por «15 Días».

    Lo pidio Francesco el 23-nov-2026 (maximo 15 dias en cotizaciones). «30 días»
    no se archiva porque compras lo usa. Se buscan por su id externo de Odoo, no
    por nombre: en FERBA «30 días» vence a 31 dias y hay nombres enganosos."""
    treinta = env.ref('account.account_payment_term_30days', raise_if_not_found=False)
    quince = env.ref('account.account_payment_term_15days', raise_if_not_found=False)
    if not treinta or not quince or treinta == quince:
        _logger.warning('ferba_plazo_ventas: no se encontraron los plazos de 30 y 15 dias; '
                        'no se marco ninguno.')
        return
    if treinta.ferba_reemplazo_ventas_id:
        return
    treinta.ferba_reemplazo_ventas_id = quince
    _logger.info('ferba_plazo_ventas: «%s» (%s) se cambia por «%s» (%s) en ventas.',
                 treinta.name, treinta.id, quince.name, quince.id)
