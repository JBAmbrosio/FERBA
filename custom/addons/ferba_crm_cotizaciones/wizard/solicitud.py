from odoo import api, fields, models
from odoo.exceptions import UserError


class FerbaCrmCotSolicitud(models.TransientModel):
    _name = 'ferba.crm.cot.solicitud'
    _description = 'Pedir cotización / cambiar fecha límite'

    lead_id = fields.Many2one('crm.lead', required=True, readonly=True)
    modo = fields.Selection([('pedir', 'Pedir'), ('cambiar', 'Cambiar fecha')], required=True, default='pedir')
    cotizador_id = fields.Many2one(
        'res.users', string='Quién cotiza', domain="[('share', '=', False)]")
    complejidad_id = fields.Many2one('ferba.crm.cot.complejidad', string='Complejidad')
    dias = fields.Integer(related='complejidad_id.dias', string='Días hábiles propuestos')
    fecha_limite = fields.Date(string='Fecha límite')
    fecha_actual = fields.Date(related='lead_id.cot_fecha_limite', string='Fecha límite actual')
    instrucciones = fields.Text(string='Qué hay que cotizar')
    motivo = fields.Text(string='Motivo del cambio')

    @api.model
    def default_get(self, campos):
        vals = super().default_get(campos)
        Lead = self.env['crm.lead']
        lead = Lead.browse(vals.get('lead_id') or self.env.context.get('default_lead_id'))
        if vals.get('modo', 'pedir') == 'pedir':
            # El cotizador habitual: el de la última cotización pedida.
            ultimo = Lead.sudo().search(
                [('cot_cotizador_id', '!=', False)], order='cot_solicitada_el desc', limit=1)
            if ultimo:
                vals.setdefault('cotizador_id', ultimo.cot_cotizador_id.id)
        elif lead:
            vals.setdefault('fecha_limite', lead.cot_fecha_limite)
        return vals

    @api.onchange('complejidad_id')
    def _onchange_complejidad(self):
        if self.modo == 'pedir' and self.complejidad_id:
            self.fecha_limite = self.env['crm.lead']._cot_fecha_por_dias(
                self.complejidad_id.dias, self.lead_id.company_id)

    def action_confirmar(self):
        self.ensure_one()
        lead = self.lead_id
        if not lead._cot_puede_asignar():
            raise UserError('Solo quien fija los plazos de cotización puede hacer esto.')
        if not self.fecha_limite:
            raise UserError('Pon la fecha límite.')
        if self.modo == 'pedir':
            if not self.cotizador_id or not self.complejidad_id:
                raise UserError('Elige quién cotiza y la complejidad.')
            lead._cot_pedir(self.cotizador_id, self.complejidad_id, self.fecha_limite, self.instrucciones)
        else:
            lead._cot_cambiar_fecha(self.fecha_limite, self.motivo)
        return {'type': 'ir.actions.act_window_close'}
