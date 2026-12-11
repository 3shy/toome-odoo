"""Uninstall: forget the Toome link.

The connection lives in ir.config_parameter (toome_connector.*), which Odoo keeps
after an uninstall. Without this hook a reinstall would look connected and still
accept the old token, so every key of the module is removed here.
"""


def uninstall_hook(env):
    env['ir.config_parameter'].sudo().search([('key', '=like', 'toome_connector.%')]).unlink()
