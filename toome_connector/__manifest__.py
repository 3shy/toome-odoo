{
    'name': 'Toome for Odoo: WhatsApp Daily Reports',
    'summary': 'Daily WhatsApp reports for every employee and manager (attendance, tasks, approved time off) via Toome. One-click connect, no API keys.',
    'description': """
Toome for Odoo
==============
One-click connection between Odoo and Toome (toome.cloud).

* Every employee gets a daily WhatsApp card: check-in, check-out, newly assigned, open and overdue
  tasks, approved time off.
* Every manager gets a team summary, grouped by company when the team works in several; the general
  manager can get the whole company.
* Reports on request: a manager asks for any day of their own team, an administrator for all staff.
* No API user or key: press "Connect to Toome" in Settings. Toome reads only the fields
  this module exposes (employees, attendance, tasks, approved time off, company logo).
* Task messages (optional): a person gets a WhatsApp message when a task is assigned to them, is due
  tomorrow, is completed or gets a comment. Each kind is switched on separately in Toome.
* Welcome messages (optional): each new Odoo user gets the login link on WhatsApp, as a manager or an
  employee. The account owner chooses which access rights and employee tags make someone a manager,
  and whether messages leave on their own or only when sent by hand.
* Period reports: attendance day by day and the tasks of any period up to 62 days, sent by Toome as
  a PDF or Excel file.
* Invoices (with the Invoicing app): a person with invoicing rights writes "an invoice of 500 to
  Company X" on WhatsApp; Toome shows the real totals, and after confirmation creates it as a draft
  or posted, or moves an invoice between draft and posted. Never deletes, pays or e-mails invoices.
* Toome assistant: ask about attendance, time off and tasks, or create and assign a task, request
  time off and approve it. It acts as your own Odoo user with your own rights, changes one record
  at a time, only after you confirm, and never deletes. An administrator can pause it in Settings.
""",
    'version': '18.0.1.7.0',
    'category': 'Human Resources',
    'author': 'Toome',
    'website': 'https://toome.cloud',
    'license': 'LGPL-3',
    'images': ['static/description/banner.png'],
    # hr only: attendance / time off / project are read when installed, never required.
    'depends': ['base_setup', 'mail', 'hr'],
    'data': [
        'security/ir.model.access.csv',
        'views/res_config_settings_views.xml',
    ],
    'uninstall_hook': 'uninstall_hook',
    'installable': True,
    'application': False,
}
