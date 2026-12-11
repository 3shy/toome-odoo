{
    'name': 'Toome for Odoo: WhatsApp Daily Reports',
    'summary': 'Daily WhatsApp reports for every employee and manager (attendance, tasks, approved time off) via Toome. One-click connect, no API keys.',
    'description': """
Toome for Odoo
==============
One-click connection between Odoo and Toome (toome.cloud).

* Every employee gets a daily WhatsApp card: check-in, check-out, tasks, approved time off.
* Every manager gets a team summary; the general manager can get the whole company.
* No API user or key: press "Connect to Toome" in Settings. Toome reads only the fields
  this module exposes (employees, attendance, tasks, approved time off, company logo).
""",
    'version': '18.0.1.2.0',
    'category': 'Human Resources',
    'author': 'Toome',
    'website': 'https://toome.cloud',
    'license': 'LGPL-3',
    'images': ['static/description/banner.png'],
    # hr only: attendance / time off / project are read when installed, never required.
    'depends': ['base_setup', 'hr'],
    'data': [
        'views/res_config_settings_views.xml',
    ],
    'uninstall_hook': 'uninstall_hook',
    'installable': True,
    'application': False,
}
