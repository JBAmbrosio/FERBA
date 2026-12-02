"""Las notas de las visitas, de vuelta en el telefono.

Pedido de campo (Jose Watanabe, 2-dic-2026): al cerrar una visita escribe una
nota (lo que pidio el cliente, a quien llamar, que cotizar) y despues no la
podia volver a leer en el celular: subia a Odoo y solo regresaba, recortada a
140 letras, si la visita tenia un proximo seguimiento ya vencido.

Decision del usuario (2-dic-2026): TODOS los vendedores ven las notas de todos
(igual que comparten la cartera) y cada quien puede EDITAR las suyas. La nota
anterior no se pierde: queda en el historial de la visita y en la bitacora de
clientes.
"""

from odoo import fields, models
from odoo.exceptions import UserError

NOTA_MAX = 4000
PAGINA_MAX = 200


class FocoVisitaNotas(models.Model):
    _inherit = 'foco.visita'

    nota_editada = fields.Datetime(
        string='Nota editada', readonly=True, copy=False,
        help='Ultima vez que el vendedor corrigio la nota desde el telefono.')


class FocoMobileDeviceNotas(models.Model):
    _inherit = 'foco.mobile.device'

    def _visita_para_telefono(self, v, etiquetas):
        """Una visita como la pinta el telefono. Las horas van en UTC (como
        `ultima_visita` de la cartera): el telefono las pasa a su hora."""
        emp = self.sudo().employee_id
        razon = v.partner_id.commercial_partner_id
        return {
            'id': v.id,
            'partner_id': v.partner_id.id,
            'razon_id': razon.id,
            'cliente': razon.name or v.partner_id.display_name or '',
            # el lugar, si la visita fue a una ubicacion de la empresa
            'lugar': (v.partner_id.name or '') if v.partner_id != razon else '',
            'cliente_activo': bool(razon.active and v.partner_id.active),
            'check_in': fields.Datetime.to_string(v.check_in) if v.check_in else '',
            'resultado': v.resultado or '',
            'resultado_txt': etiquetas.get(v.resultado, ''),
            'nota': v.nota or '',
            'proxima_fecha': str(v.proxima_fecha) if v.proxima_fecha else '',
            'vendedor': v.employee_id.name or v.user_id.name or '',
            'mia': bool(emp and v.employee_id == emp),
            'editada': bool(v.nota_editada),
        }

    def notas_visitas(self, partner_id=None, q='', solo_mias=False,
                      con_nota=False, limit=60, offset=0):
        """Las visitas con su nota, de la mas reciente a la mas vieja.

        Con `partner_id`: el historial de ESE cliente (su razon social y todas
        sus ubicaciones), tengan nota o no. Sin el: las notas de todos, o solo
        las del vendedor (`solo_mias`), con busqueda por cliente o por texto."""
        self.ensure_one()
        Visita = self.env['foco.visita'].sudo()
        Partner = self.env['res.partner'].sudo().with_context(active_test=False)
        dom = []
        if partner_id:
            p = Partner.browse(int(partner_id)).exists()
            if not p:
                return {'ok': True, 'visitas': [], 'total': 0, 'hay_mas': False}
            dom.append(('partner_id', 'child_of', p.commercial_partner_id.id))
        if solo_mias:
            emp = self.sudo().employee_id
            dom.append(('employee_id', '=', emp.id if emp else 0))
        if con_nota:
            dom.append(('nota', '!=', False))
        q = (q or '').strip()
        if q:
            dom += ['|', '|', ('nota', 'ilike', q),
                    ('partner_id.name', 'ilike', q),
                    ('partner_id.commercial_partner_id.name', 'ilike', q)]
        limit = max(1, min(int(limit or 60), PAGINA_MAX))
        offset = max(0, int(offset or 0))
        total = Visita.search_count(dom)
        etiquetas = dict(Visita._fields['resultado'].selection)
        filas = [self._visita_para_telefono(v, etiquetas)
                 for v in Visita.with_context(active_test=False).search(
                     dom, order='check_in desc, id desc', limit=limit, offset=offset)]
        return {'ok': True, 'visitas': filas, 'total': total,
                'hay_mas': offset + len(filas) < total}

    def editar_nota_visita(self, visita_id, nota):
        """El vendedor corrige o amplia la nota de UNA VISITA SUYA. La anterior
        queda en el historial de la visita y en la bitacora de clientes."""
        self.ensure_one()
        emp = self.sudo().employee_id
        v = self.env['foco.visita'].sudo().browse(int(visita_id or 0)).exists()
        if not v:
            raise UserError('Esa visita ya no existe en Odoo.')
        if not emp or v.employee_id != emp:
            raise UserError('Solo puedes editar las notas de tus visitas.')
        nueva = (nota or '').strip()[:NOTA_MAX]
        antes = (v.nota or '').strip()
        etiquetas = dict(v._fields['resultado'].selection)
        if nueva == antes:
            return {'ok': True, 'mensaje': 'No hubo cambios.',
                    'visita': self._visita_para_telefono(v, etiquetas)}
        v.write({'nota': nueva or False, 'nota_editada': fields.Datetime.now()})
        cambio = self._cambio('Nota de la visita del %s'
                              % fields.Date.to_string(v.check_in.date()), antes, nueva)
        try:
            v.message_post(body='Nota editada desde el teléfono por %s. Antes: «%s»'
                                % (emp.name, antes))
        except Exception:  # noqa: BLE001
            pass
        self._bitacora(v.partner_id, 'visita_nota', cambio)
        return {'ok': True, 'mensaje': 'Guardé la nota.',
                'visita': self._visita_para_telefono(v, etiquetas)}
