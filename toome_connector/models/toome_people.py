"""People list for Toome (18.0.1.7): who has an Odoo user, how to reach them and what they may do.

Toome uses it to
* send the welcome message (with the login link) to each new user, as a manager or an employee:
  the account owner chooses in Toome which access rights and which employee tags make someone a manager;
* know, on the company's WhatsApp number, who is a manager and who handles invoices.

Fixed fields only: name, login, work contact, company, manager, job, tags, access right names.
Never passwords, salaries, private addresses or documents.
"""
from odoo import api, fields, models

PEOPLE_MAX = 2000


class ToomeLinkPeople(models.AbstractModel):
    _inherit = 'toome.link'

    @api.model
    def installed(self):
        res = super().installed()
        res['account'] = bool(self.env['ir.module.module'].sudo().search_count(
            [('name', '=', 'account'), ('state', '=', 'installed')]))
        return res

    @api.model
    def info(self):
        res = super().info()
        res['features'] = res['features'] + ['people', 'attendance_days', 'tasks_period', 'invoices']
        return res

    @api.model
    def _user_type_category(self):
        return self.env.ref('base.module_category_user_type', raise_if_not_found=False)

    @api.model
    def _access_names(self, groups):
        """'Category / Group' for the access rights shown on the user form (not the user type)."""
        skip = self._user_type_category()
        return sorted({g.full_name for g in groups if g.category_id and g.category_id != skip and g.category_id.visible})

    @api.model
    def people(self, since=None, catalog=False):
        """Internal, active users (newest first), with their employee when there is one.

        since: a UTC datetime; only users created from then on.
        """
        Users = self.env['res.users'].sudo()
        domain = [('share', '=', False)]
        if since:
            domain.append(('create_date', '>=', since))
        users = Users.search(domain, order='create_date desc, id desc', limit=PEOPLE_MAX)
        invoicing = self.env.ref('account.group_account_invoice', raise_if_not_found=False)
        has_hr = 'hr.employee' in self.env
        rows = []
        for u in users:
            emp = u.employee_ids[:1] if has_hr else None
            mobile = (emp and (emp.mobile_phone or emp.work_phone)) or u.partner_id.mobile or u.partner_id.phone or None
            company = (emp and emp.company_id) or u.company_id
            rows.append({
                'user_id': u.id,
                'employee_id': emp.id if emp else None,
                'name': (emp and emp.name) or u.name,
                'login': u.login,
                'email': (emp and emp.work_email) or u.email or None,
                'mobile': mobile,
                'company': company.name,
                'company_id': company.id,
                'job': (emp and emp.job_title) or '',
                'manager': emp.parent_id.name if emp and emp.parent_id else None,
                'manager_id': emp.parent_id.id if emp and emp.parent_id else None,
                'reports': len(emp.child_ids) if emp else 0,
                'tags': emp.category_ids.mapped('name') if emp else [],
                'access': self._access_names(u.groups_id),
                'invoicing': bool(invoicing and invoicing in u.groups_id),
                'created': fields.Datetime.to_string(u.create_date),
            })
        out = {'people': rows, 'truncated': len(users) >= PEOPLE_MAX}
        if catalog:
            skip = self._user_type_category()
            groups = self.env['res.groups'].sudo().search([('category_id', '!=', False)])
            out['catalog'] = {
                'access': sorted({g.full_name for g in groups if g.category_id != skip and g.category_id.visible}),
                'tags': sorted(self.env['hr.employee.category'].sudo().search([]).mapped('name')) if has_hr else [],
            }
        return out
