"""18.0.1.7: people list (welcome messages, roles), period reports, invoices from WhatsApp."""
from datetime import timedelta

from odoo import fields
from odoo.tests import TransactionCase, tagged


@tagged('post_install', '-at_install')
class TestToomePeopleInvoices(TransactionCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.assistant = cls.env['toome.assistant'].sudo()
        cls.link = cls.env['toome.link'].sudo()
        cls.base = cls.env.ref('base.group_user')
        cls.boss = cls._user('TMP Boss', 'tmp.boss@example.com')
        cls.worker = cls._user('TMP Worker', 'tmp.worker@example.com')
        Emp = cls.env['hr.employee']
        cls.tag = cls.env['hr.employee.category'].create({'name': 'TMP Managers'})
        cls.e_boss = Emp.create({'name': 'TMP Boss', 'user_id': cls.boss.id, 'mobile_phone': '+966 50 111 2233',
                                 'category_ids': [(6, 0, cls.tag.ids)]})
        cls.e_worker = Emp.create({'name': 'TMP Worker', 'user_id': cls.worker.id, 'parent_id': cls.e_boss.id,
                                   'mobile_phone': '0501114455'})

    @classmethod
    def _user(cls, name, login, groups=()):
        return cls.env['res.users'].with_context(no_reset_password=True).create(
            {'name': name, 'login': login, 'email': login, 'groups_id': [(6, 0, [cls.base.id, *groups])]})

    # ------------------------------------------------------------------ people
    def test_people(self):
        since = fields.Datetime.to_string(fields.Datetime.now() - timedelta(minutes=5))
        res = self.link.people(since=since, catalog=True)
        rows = {r['login']: r for r in res['people']}
        boss, worker = rows['tmp.boss@example.com'], rows['tmp.worker@example.com']
        self.assertEqual((boss['reports'], boss['tags'], boss['mobile']), (1, ['TMP Managers'], '+966 50 111 2233'))
        self.assertEqual((worker['manager'], worker['company'], worker['reports']), ('TMP Boss', self.env.company.name, 0))
        self.assertFalse(worker['invoicing'])
        self.assertIn('TMP Managers', res['catalog']['tags'])
        self.assertTrue(res['catalog']['access'])
        self.assertNotIn('password', str(res))
        # only users created since the given time
        later = fields.Datetime.to_string(fields.Datetime.now() + timedelta(minutes=5))
        self.assertFalse([r for r in self.link.people(since=later)['people'] if r['login'].startswith('tmp.')])
        info = self.link.info()
        self.assertIn('people', info['features'])
        self.assertIn('invoices', info['features'])
        self.assertIn('account', info['modules'])
        self.assertIn('invoice_create', info['assistant']['actions'])

    def test_people_in_another_company(self):
        """A user and their employee in a branch company still come with their manager and team."""
        c2 = self.env['res.company'].create({'name': 'TMP Branch'})
        u = self.env['res.users'].create({'name': 'TMP Branch User', 'login': 'tmp.branch@example.com',
                                          'company_id': c2.id, 'company_ids': [(6, 0, c2.ids)]})
        emp = self.env['hr.employee'].create({'name': 'TMP Branch Emp', 'company_id': c2.id, 'user_id': u.id,
                                              'parent_id': self.e_boss.id})
        self.env['hr.employee'].create({'name': 'TMP Branch Helper', 'company_id': c2.id, 'parent_id': emp.id})
        rows = {r['login']: r for r in self.link.with_company(self.env.ref('base.main_company')).people()['people']}
        row = rows['tmp.branch@example.com']
        self.assertEqual((row['employee_id'], row['manager'], row['reports'], row['company']),
                         (emp.id, 'TMP Boss', 1, 'TMP Branch'))

    # ------------------------------------------------------------ period lists
    def test_attendance_days(self):
        if 'hr.attendance' not in self.env:
            self.skipTest('hr_attendance not installed')
        self.boss.groups_id = [(4, self.env.ref('hr_attendance.group_hr_attendance_officer').id)]
        today = fields.Date.today()
        first = today - timedelta(days=3)
        when = fields.Datetime.now() - timedelta(days=2)
        self.env['hr.attendance'].create({'employee_id': self.e_worker.id, 'check_in': when, 'check_out': when + timedelta(hours=8)})
        res = self.assistant.run('attendance_days', {'email': 'tmp.boss@example.com'},
                                 {'scope': 'team', 'date_from': str(first), 'date_to': str(today)})
        self.assertTrue(res['ok'], res)
        row = next(e for e in res['employees'] if e['name'] == 'TMP Worker')
        self.assertEqual(len(row['days']), 4)
        self.assertEqual(row['days_present'], 1)
        self.assertAlmostEqual(row['hours'], 8, places=1)
        too_long = self.assistant.run('attendance_days', {'email': 'tmp.boss@example.com'},
                                      {'scope': 'team', 'date_from': str(today - timedelta(days=90)), 'date_to': str(today)})
        self.assertEqual(too_long['error'], 'invalid')
        # a plain employee sees only themself
        mine = self.assistant.run('attendance_days', {'email': 'tmp.worker@example.com'}, {'scope': 'team'})
        self.assertNotIn('TMP Boss', [e['name'] for e in mine.get('employees', [])])

    def test_tasks_period(self):
        if 'project.task' not in self.env:
            self.skipTest('project not installed')
        project = self.env['project.project'].create({'name': 'TMP Project', 'privacy_visibility': 'employees'})
        due = fields.Datetime.now() + timedelta(hours=2)
        self.env['project.task'].create({'name': 'TMP Open', 'project_id': project.id, 'user_ids': [(6, 0, self.worker.ids)], 'date_deadline': due})
        self.env['project.task'].create({'name': 'TMP Private', 'user_ids': [(6, 0, self.worker.ids)]})
        self.boss.groups_id = [(4, self.env.ref('project.group_project_user').id)]
        res = self.assistant.run('tasks_period', {'email': 'tmp.boss@example.com'}, {'scope': 'team'})
        self.assertTrue(res['ok'], res)
        names = [t['name'] for t in res['tasks']]
        self.assertIn('TMP Open', names)
        self.assertNotIn('TMP Private', names)

    # ---------------------------------------------------------------- invoices
    def _accounting(self):
        if 'account.move' not in self.env:
            self.skipTest('account not installed')
        company = self.env.company
        if not company.chart_template:
            self.env['account.chart.template'].try_loading('generic_coa', company=company, install_demo=False)
        return self._user('TMP Accountant', 'tmp.acc@example.com',
                          [self.env.ref('account.group_account_invoice').id, self.env.ref('base.group_partner_manager').id])

    def test_invoice_plan_then_create_and_post(self):
        acc = self._accounting()
        me = {'email': 'tmp.acc@example.com'}
        customer = self.env['res.partner'].create({'name': 'TMP شركة النور', 'is_company': True})
        Move = self.env['account.move']
        before = Move.search_count([])
        plan = self.assistant.run('invoice_create', me, {'partner': 'شركه النور', 'lines': [{'name': 'Consulting', 'quantity': 2, 'price': 500}], 'tax': 0})
        self.assertTrue(plan['ok'], plan)
        self.assertTrue(plan['preview'])
        self.assertEqual(plan['summary']['partner'], 'TMP شركة النور')
        self.assertEqual((plan['summary']['untaxed'], plan['summary']['total'], plan['summary']['state']), (1000, 1000, 'draft'))
        self.assertEqual(Move.search_count([]), before, 'the plan must not leave an invoice behind')

        done = self.assistant.run('invoice_create', me, {'exec': plan['exec']})
        self.assertTrue(done['ok'], done)
        move = Move.browse(done['invoice']['id'])
        self.assertEqual((move.state, move.partner_id, move.create_uid, move.amount_total), ('draft', customer, acc, 1000))

        # post it, then back to draft
        post = self.assistant.run('invoice_state', me, {'invoice': str(move.id), 'to': 'posted'})
        self.assertEqual(post['summary']['to'], 'posted')
        self.assertTrue(self.assistant.run('invoice_state', me, {'exec': post['exec']})['ok'])
        self.assertEqual(move.state, 'posted')
        back = self.assistant.run('invoice_state', me, {'invoice': move.name, 'to': 'draft'})
        self.assertTrue(self.assistant.run('invoice_state', me, {'exec': back['exec']})['ok'])
        self.assertEqual(move.state, 'draft')

    def test_invoice_new_customer_posted_at_once(self):
        self._accounting()
        me = {'email': 'tmp.acc@example.com'}
        plan = self.assistant.run('invoice_create', me, {'partner': 'TMP عميل جديد تماما', 'lines': [{'name': 'Box', 'price': 100}], 'post': True, 'tax': 0})
        self.assertTrue(plan['summary']['new_partner'])
        self.assertFalse(self.env['res.partner'].search([('name', '=', 'TMP عميل جديد تماما')]))
        done = self.assistant.run('invoice_create', me, {'exec': plan['exec']})
        move = self.env['account.move'].browse(done['invoice']['id'])
        self.assertEqual((move.state, move.partner_id.name), ('posted', 'TMP عميل جديد تماما'))

    def test_new_customer_needs_contact_rights(self):
        self._accounting()
        billing_only = self._user('TMP Billing', 'tmp.bill@example.com', [self.env.ref('account.group_account_invoice').id])
        res = self.assistant.run('invoice_create', {'email': billing_only.login}, {'partner': 'TMP Nobody Yet', 'lines': [{'name': 'x', 'price': 1}]})
        self.assertEqual(res['error'], 'forbidden')

    def test_invoice_needs_rights(self):
        self._accounting()
        self.env['res.partner'].create({'name': 'TMP Client X'})
        plain = {'email': 'tmp.worker@example.com'}
        res = self.assistant.run('invoice_create', plain, {'partner': 'TMP Client X', 'lines': [{'name': 'x', 'price': 1}]})
        self.assertEqual(res['error'], 'forbidden')
        forged = {'exec': {'move_type': 'out_invoice', 'company_id': self.env.company.id, 'partner_name': 'TMP Forged',
                           'lines': [{'name': 'x', 'quantity': 1, 'price': 1}], 'tax_ids': None, 'post': True}}
        self.assertFalse(self.assistant.run('invoice_create', plain, forged)['ok'])
        self.assertFalse(self.env['res.partner'].search([('name', '=', 'TMP Forged')]))

    def test_invoice_asks_when_unclear(self):
        self._accounting()
        me = {'email': 'tmp.acc@example.com'}
        self.env['res.partner'].create([{'name': 'TMP Twin One'}, {'name': 'TMP Twin Two'}])
        res = self.assistant.run('invoice_create', me, {'partner': 'TMP Twin', 'lines': [{'name': 'x', 'price': 1}]})
        self.assertEqual((res['need']['field'], res['need']['reason']), ('partner', 'ambiguous'))
        res = self.assistant.run('invoice_create', me, {'partner': 'TMP Twin One', 'lines': [{'name': 'x'}]})
        self.assertEqual((res['need']['field'], res['need']['reason']), ('lines', 'price_required'))
        res = self.assistant.run('invoice_create', me, {'partner': 'TMP Twin One', 'lines': [{'name': 'x', 'price': 5}], 'tax': 7.77})
        self.assertEqual((res['need']['field'], res['need']['reason']), ('tax', 'not_found'))
