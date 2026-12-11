"""Run: odoo-bin -d <db> -u toome_connector --test-enable --test-tags /toome_connector --stop-after-init"""
from datetime import timedelta
from unittest.mock import patch

from odoo import fields
from odoo.tests import TransactionCase, tagged


@tagged('post_install', '-at_install')
class TestToomeAssistant(TransactionCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        Users = cls.env['res.users'].with_context(no_reset_password=True)
        base = cls.env.ref('base.group_user')
        cls.plain = Users.create({'name': 'TM Plain', 'login': 'tm.plain@example.com', 'email': 'tm.plain@example.com',
                                  'groups_id': [(6, 0, [base.id])]})
        cls.other = Users.create({'name': 'TM Other', 'login': 'tm.other@example.com', 'email': 'tm.other@example.com',
                                  'groups_id': [(6, 0, [base.id])]})
        Emp = cls.env['hr.employee']
        cls.e_plain = Emp.create({'name': 'TM Plain', 'user_id': cls.plain.id})
        cls.e_other = Emp.create({'name': 'TM Other', 'user_id': cls.other.id, 'mobile_phone': '+20 100 987 6543'})
        cls.assistant = cls.env['toome.assistant'].sudo()

    def _call(self, action, ident, args=None):
        return self.assistant.run(action, ident, args)

    # --------------------------------------------------------------- identity
    def test_identity(self):
        self.assertEqual(self._call('whoami', {'email': 'TM.Plain@Example.com'})['user'], 'TM Plain')
        self.assertEqual(self._call('whoami', {'phone': '201009876543'})['user'], 'TM Other')
        self.assertEqual(self._call('whoami', {'uid': self.plain.id})['error'], 'unknown_user')
        self.assertEqual(self._call('whoami', {'email': 'nobody@example.com'})['error'], 'unknown_user')
        self.plain.active = False
        self.assertEqual(self._call('whoami', {'email': 'tm.plain@example.com'})['error'], 'unknown_user')

    def test_fixed_list_and_pause(self):
        ident = {'email': 'tm.plain@example.com'}
        self.assertEqual(self._call('unlink_everything', ident)['error'], 'unknown_action')
        self.assertEqual(self._call('_a_whoami', ident)['error'], 'unknown_action')
        self.env['ir.config_parameter'].sudo().set_param('toome_connector.assistant_disabled', 'True')
        self.assertEqual(self._call('whoami', ident)['error'], 'assistant_disabled')

    # ----------------------------------------------------------- access rights
    def test_runs_as_the_person_not_sudo(self):
        """An action that needs rights the person lacks is refused by Odoo itself."""
        def reads_parameters(this, args):
            this.env['ir.config_parameter'].search([]).mapped('value')
            return {}
        cls = type(self.env['toome.assistant'])
        with patch.object(cls, 'ACTIONS', {**cls.ACTIONS, 'probe': ('_probe', 'read')}), \
                patch.object(cls, '_probe', reads_parameters, create=True):
            self.assertEqual(self._call('probe', {'email': 'tm.plain@example.com'})['error'], 'forbidden')

    def test_attendance_team_only_when_attendance_manager(self):
        if 'hr.attendance' not in self.env:
            self.skipTest('hr_attendance not installed')
        now = fields.Datetime.now()
        self.env['hr.attendance'].create({'employee_id': self.e_other.id, 'check_in': now - timedelta(minutes=5)})
        ident = {'email': 'tm.plain@example.com'}
        res = self._call('attendance_today', ident, {'scope': 'team'})
        self.assertEqual(res['employees'], [])
        self.assertEqual(res['note'], 'not_attendance_manager')
        me = self._call('attendance_today', ident, {'scope': 'me'})
        self.assertEqual([e['name'] for e in me['employees']], ['TM Plain'])

    def test_leaves_and_tasks_need_a_team(self):
        ident = {'email': 'tm.plain@example.com'}
        if 'hr.leave' in self.env:
            self.assertEqual(self._call('leaves_on', ident, {'scope': 'team'})['note'], 'not_leave_approver')
            self.assertEqual(self._call('leaves_pending', ident)['note'], 'not_leave_approver')
            self.assertTrue(self._call('leave_balance', ident)['ok'])
            self.assertEqual(self._call('leaves_on', ident, {'date_from': 'tomorrow'})['error'], 'invalid')
        if 'project.task' in self.env:
            self.assertEqual(self._call('tasks_list', ident, {'scope': 'team'})['note'], 'no_team')
            project = self.env['project.project'].create({'name': 'TM Project'})
            self.env['project.task'].create({'name': 'TM Late', 'project_id': project.id, 'user_ids': [(6, 0, [self.plain.id])],
                                             'date_deadline': fields.Datetime.now() - timedelta(days=1)})
            mine = self._call('tasks_list', ident, {'filter': 'overdue'})
            self.assertEqual([t['name'] for t in mine['tasks']], ['TM Late'])
            self.assertTrue(mine['tasks'][0]['overdue'])

    def test_team_members_that_odoo_hides_are_reported(self):
        """Time off the manager may not read is counted as hidden, never shown as "nobody is off"."""
        ident = {'email': 'tm.plain@example.com'}
        Emp = self.env['hr.employee']
        hidden = Emp.create({'name': 'TM Hidden', 'parent_id': self.e_plain.id})
        if 'leave_manager_id' in Emp._fields:
            hidden.leave_manager_id = self.env.ref('base.user_admin')
            approved = Emp.create({'name': 'TM Approved', 'parent_id': self.e_plain.id})
            approved.leave_manager_id = self.plain
            res = self._call('leaves_on', ident, {'scope': 'team'})
            self.assertTrue(res['ok'])
            self.assertEqual(res['hidden'], 1)
        if 'project.task' in self.env:
            self.assertEqual(self._call('tasks_list', ident, {'scope': 'team'})['note'], 'team_no_users')
