"""Open / new / overdue tasks in the daily report, and the day report on request (who may ask about whom)."""
from datetime import timedelta

from odoo import fields
from odoo.tests import TransactionCase, tagged


@tagged('post_install', '-at_install')
class TestToomeDayReport(TransactionCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        Company = cls.env['res.company']
        cls.c1 = Company.create({'name': 'TR Petroly'})
        cls.c2 = Company.create({'name': 'TR Ghoyoum'})
        cls.branch = Company.create({'name': 'TR Petroly Jeddah', 'parent_id': cls.c1.id})
        companies = cls.c1 | cls.c2 | cls.branch
        cls.env.user.company_ids |= companies
        cls.env = cls.env(context=dict(cls.env.context, allowed_company_ids=companies.ids))
        base = cls.env.ref('base.group_user')

        def user(login, company, groups=base):
            return cls.env['res.users'].with_context(no_reset_password=True).create({
                'name': login, 'login': login + '@example.com', 'email': login + '@example.com',
                'company_id': company.id, 'company_ids': [(6, 0, company.ids)], 'groups_id': [(6, 0, (base | groups).ids)]})

        def employee(name, company, boss=None, usr=None):
            return cls.env['hr.employee'].create({'name': name, 'company_id': company.id, 'mobile_phone': '+201000000000',
                                                  'parent_id': boss.id if boss else False, 'user_id': usr.id if usr else False})
        cls.u_boss, cls.u_a, cls.u_b = user('tr.boss', cls.c1), user('tr.a', cls.c1), user('tr.b', cls.c2)
        cls.u_admin = user('tr.admin', cls.c1, cls.env.ref('hr.group_hr_manager'))
        cls.u_admin.company_ids = [(6, 0, companies.ids)]
        cls.boss = employee('TR Boss', cls.c1, None, cls.u_boss)
        cls.a = employee('TR A', cls.c1, cls.boss, cls.u_a)
        cls.b = employee('TR B', cls.c2, cls.boss, cls.u_b)
        cls.low = employee('TR Low', cls.branch, cls.a)
        cls.stranger = employee('TR Stranger', cls.c2)
        cls.assistant = cls.env['toome.assistant'].sudo()

    def _ask(self, login, action='day_report', **args):
        return self.assistant.run(action, {'email': login + '@example.com'}, args)

    def _names(self, res):
        return sorted(e['name'] for e in res['employees'])

    def _today(self, user):
        # the asking user's today: the action refuses a day in the future, and near midnight
        # the test runner's timezone can already be on the next day
        return str(fields.Date.context_today(user))

    # ------------------------------------------------------------------ scope
    def test_manager_gets_only_their_people(self):
        res = self._ask('tr.boss', scope='team')
        self.assertEqual(self._names(res), ['TR A', 'TR B', 'TR Low'], 'every level below, in every company')
        self.assertFalse(any('mobile' in e for e in res['employees']))
        self.assertEqual(self._names(self._ask('tr.a', scope='team')), ['TR Low'])
        self.assertEqual(self._ask('tr.b', scope='team')['note'], 'no_team')
        self.assertEqual(self._names(self._ask('tr.b', scope='me')), ['TR B'])
        self.assertEqual(self._ask('tr.boss', scope='team', date='2999-01-01')['error'], 'invalid')

    def test_administrator_gets_everyone_and_needs_no_employee(self):
        names = self._names(self._ask('tr.admin'))
        self.assertTrue({'TR A', 'TR B', 'TR Low', 'TR Stranger'} <= set(names))
        self.assertNotIn('TR Boss', names, 'only manages people: no empty row')
        if 'hr.attendance' in self.env:
            listed = self._names(self._ask('tr.admin', 'attendance_today'))
            self.assertTrue({'TR A', 'TR Stranger'} <= set(listed))

    def test_company_filter_includes_branches(self):
        self.assertEqual(self._names(self._ask('tr.boss', scope='team', company='TR Petroly')), ['TR A', 'TR Low'])
        self.assertEqual(self._names(self._ask('tr.boss', scope='team', company='TR Ghoyoum')), ['TR B'])
        self.assertEqual(self._ask('tr.boss', scope='team', company='Nothing')['need']['field'], 'company')

    def test_manager_reads_team_attendance(self):
        if 'hr.attendance' not in self.env:
            self.skipTest('hr_attendance not installed')
        self.env['hr.attendance'].create({'employee_id': self.b.id, 'check_in': fields.Datetime.now() - timedelta(minutes=1)})
        res = self._ask('tr.boss', 'attendance_today', scope='team')
        self.assertEqual({e['name']: e['status'] for e in res['employees']},
                         {'TR A': 'absent', 'TR B': 'present', 'TR Low': 'absent'})
        self.assertEqual({e['name']: e['days'] for e in self._ask('tr.boss', 'attendance_period', scope='team')['employees']}['TR B'], 1)
        self.assertEqual(self._ask('tr.b', 'attendance_today', scope='team')['note'], 'not_attendance_manager')

    # ------------------------------------------------------------------ tasks
    def test_tasks_new_open_overdue_private(self):
        if 'project.task' not in self.env:
            self.skipTest('project not installed')
        Task = self.env['project.task'].with_context(mail_create_nolog=True)
        now = fields.Datetime.now()
        project = self.env['project.project'].create({'name': 'TR Project', 'company_id': False})
        late = Task.create({'name': 'TR late', 'project_id': project.id, 'user_ids': [(6, 0, self.u_b.ids)], 'date_deadline': now - timedelta(days=3)})
        Task.create({'name': 'TR closed', 'project_id': project.id, 'user_ids': [(6, 0, self.u_a.ids)], 'state': '1_done'})
        todo = Task.with_user(self.u_a).with_context(allowed_company_ids=self.u_a.company_ids.ids).create({'name': 'TR private', 'user_ids': [(6, 0, self.u_a.ids)], 'date_deadline': now - timedelta(days=1)})
        # assigned long ago to B, handed to A today
        self.env['toome.link'].sudo()._set('token_hash', 'test')  # assignments are recorded while connected
        self.env['toome.event'].sudo().search([]).unlink()
        late.date_assign = now - timedelta(days=40)
        late.write({'user_ids': [(6, 0, self.u_a.ids)]})

        mine = self._ask('tr.a', scope='me', date=self._today(self.u_a))['employees'][0]
        self.assertEqual([t['name'] for t in mine['new_tasks']], ['TR late'], 'reassigned today; own to-do is not "assigned"')
        self.assertEqual([t['name'] for t in mine['open_tasks']], ['TR late', 'TR private'], 'earliest deadline first, closed left out')
        self.assertEqual((mine['open_total'], mine['overdue_total']), (2, 2))
        self.assertIn('TR closed', [t['name'] for t in mine['tasks'] if t['done']])

        team = {e['name']: e for e in self._ask('tr.boss', scope='team', date=self._today(self.u_boss))['employees']}
        self.assertEqual([t['name'] for t in team['TR A']['open_tasks']], ['TR late'], 'private to-do hidden from the manager')
        self.assertNotIn(todo.id, [t['id'] for t in team['TR A']['tasks']])
        self.assertEqual((team['TR A']['open_total'], team['TR A']['overdue_total'], team['TR A']['new_total']), (1, 1, 1))
        self.assertEqual(team['TR B']['open_total'], 0)

    def test_administrator_sees_tasks_of_all_companies(self):
        if 'project.task' not in self.env:
            self.skipTest('project not installed')
        self.u_admin.groups_id |= self.env.ref('project.group_project_manager')
        project = self.env['project.project'].create({'name': 'TR Project', 'company_id': False})
        for usr in (self.u_a, self.u_b):
            self.env['project.task'].create({'name': 'TR ' + usr.login, 'project_id': project.id, 'user_ids': [(6, 0, usr.ids)]})
        names = [t['name'] for t in self._ask('tr.admin', 'tasks_list', scope='team')['tasks']]
        self.assertIn('TR tr.a@example.com', names)
        self.assertIn('TR tr.b@example.com', names)
        one = [t['name'] for t in self._ask('tr.admin', 'tasks_list', scope='team', company='TR Ghoyoum')['tasks']]
        self.assertEqual(one, ['TR tr.b@example.com'])

    def test_daily_report_lists_company_tree(self):
        data = self.env['toome.link'].sudo().daily_report(fields.Date.context_today(self.env.user))
        tree = {c['name']: c['parent_id'] for c in data['companies']}
        self.assertEqual(tree['TR Petroly Jeddah'], self.c1.id)
        self.assertIn('TR Boss', [e['name'] for e in data['employees']])
