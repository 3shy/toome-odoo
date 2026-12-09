from odoo import fields, models


class ResConfigSettings(models.TransientModel):
    _inherit = 'res.config.settings'

    toome_url = fields.Char(
        string='Toome address',
        config_parameter='toome_connector.toome_url',
        default='https://toome.cloud',
    )
    toome_connected = fields.Boolean(compute='_compute_toome_status')
    toome_account_name = fields.Char(compute='_compute_toome_status')
    toome_connected_at = fields.Char(compute='_compute_toome_status')

    def _compute_toome_status(self):
        link = self.env['toome.link']
        for rec in self:
            rec.toome_connected = link.is_connected()
            rec.toome_account_name = link._get('account_name') or ''
            rec.toome_connected_at = link._get('connected_at') or ''

    def action_toome_connect(self):
        self.ensure_one()
        # The button is pressed before "Save", so keep the typed address.
        if self.toome_url:
            self.env['toome.link']._set('toome_url', self.toome_url.strip())
        return self.env['toome.link'].start_connect()

    def action_toome_disconnect(self):
        self.env['toome.link'].disconnect()
        return {'type': 'ir.actions.client', 'tag': 'reload'}
