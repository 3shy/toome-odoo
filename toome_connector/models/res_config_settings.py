from odoo import api, fields, models


class ResConfigSettings(models.TransientModel):
    _inherit = 'res.config.settings'

    toome_url = fields.Char(
        string='Toome address',
        config_parameter='toome_connector.toome_url',
        default='https://toome.cloud',
    )
    toome_assistant_disabled = fields.Boolean(
        string='Pause the Toome assistant',
        config_parameter='toome_connector.assistant_disabled',
    )
    # Read-only status. Filled in get_values() (called by default_get when the
    # settings page opens), so the page always shows the stored link state.
    toome_connected = fields.Boolean(readonly=True)
    toome_account_name = fields.Char(readonly=True)
    toome_connected_at = fields.Char(readonly=True)

    @api.model
    def get_values(self):
        res = super().get_values()
        link = self.env['toome.link']
        res.update(
            toome_connected=link.is_connected(),
            toome_account_name=link._get('account_name') or '',
            toome_connected_at=link._get('connected_at') or '',
        )
        return res

    def action_toome_connect(self):
        self.ensure_one()
        # The button is pressed before "Save", so keep the typed address.
        if self.toome_url:
            self.env['toome.link']._set('toome_url', self.toome_url.strip())
        return self.env['toome.link'].start_connect()

    def action_toome_disconnect(self):
        self.env['toome.link'].disconnect()
        return {'type': 'ir.actions.client', 'tag': 'reload'}
