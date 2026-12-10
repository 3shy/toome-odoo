{
    'name': 'Toome Connector',
    'summary': 'Connect Odoo to Toome: daily WhatsApp reports for employees (attendance, tasks, time off).',
    'description': """
Toome Connector
===============
One-click connection between Odoo and Toome (toome.cloud).

* No API user or key to create by hand: press "Connect to Toome" in Settings.
* Toome gets a private token that can read only the fields this module exposes
  (employees, attendance, tasks, approved time off, company logo) — nothing else.
* Used by Toome to send each employee a daily WhatsApp report for the previous day.
""",
    'version': '18.0.1.1.1',
    'category': 'Productivity',
    'author': 'Toome',
    'website': 'https://toome.cloud',
    'license': 'LGPL-3',
    # hr only: attendance / time off / project are read when installed, never required.
    'depends': ['base_setup', 'hr'],
    'data': [
        'views/res_config_settings_views.xml',
    ],
    'installable': True,
    'application': False,
}
