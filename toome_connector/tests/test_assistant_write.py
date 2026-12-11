"""Write actions: plan first (nothing changes), then run the exact plan as the asking person."""
from datetime import timedelta

from odoo import fields
from odoo.tests import TransactionCase, tagged


@tagged('post_install', '-at_install')
class TestToomeAssistantWrite(TransactionCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.assistant = cls.env['toome.assistant'].sudo()
        cls.base = cls.env.ref('base.group_user')
        cls.boss = cls._user('TMX Boss', 'tmx.boss@example.com')
        cls.ahmed = cls._user('TMX أحمد فؤاد', 'tmx.ahmed@example.com')
        cls.ahmed2 = cls._user('TMX أحمد سالم', 'tmx.ahmed2@example.com')
        Emp = cls.env['hr.employee']
        cls.e_boss = Emp.create({'name': 'TMX Boss', 'user_id': cls.boss.id})
        cls.e_ahmed = Emp.create({'name': 'TMX أحمد فؤاد', 'user_id': cls.ahmed.id, 'parent_id': cls.e_boss.id})
        Emp.create({'name': 'TMX Nouser'})
        cls.me = {'email': 'tmx.boss@example.com'}

    @classmethod
    def _user(cls, name, login):
        return cls.env['res.users'].with_context(no_reset_password=True).create(
            {'name': name, 'login': login, 'email': login, 'groups_id': [(6, 0, [cls.base.id])]})

    def _plan(self, action, args, ident=None):
        return self.assistant.run(action, ident or self.me, args)

    def _do(self, action, plan, ident=None):
        return self.assistant.run(action, ident or self.me, {'exec': plan['exec']})

    def _project(self):
        if 'project.task' not in self.env:
            self.skipTest('project not installed')
        self.boss.groups_id = [(4, self.env.ref('project.group_project_user').id)]
        stages = [(0, 0, {'name': 'TMX New'}), (0, 0, {'name': 'TMX Review'})]
        return self.env['project.project'].create({'name': 'TMX Sales', 'privacy_visibility': 'employees', 'type_ids': stages})

    def test_create_and_assign(self):
        project = self._project()
        Task = self.env['project.task']
        # same first name twice: ask, do not guess
        res = self._plan('task_create', {'name': 'TMX Offer', 'assignees': ['tmx احمد'], 'project': 'tmx sales'})
        self.assertEqual((res['need']['field'], res['need']['reason'], res['need']['total']), ('assignee', 'ambiguous', 2))
        again = self._plan('task_create', {'name': 'TMX Offer', 'assignees': [res['need']['options'][0]], 'project': 'TMX Sales'})
        self.assertEqual(len(again['exec']['user_ids']), 1)
        self.assertEqual(self._plan('task_create', {'name': 'x', 'assignees': ['TMX Nouser'], 'project': 'TMX Sales'})['need']['reason'], 'no_user')
        self.assertEqual(self._plan('task_create', {'name': 'x', 'assignees': ['TMX احمد فؤاد']})['need']['field'], 'project')

        due = fields.Date.to_string(fields.Date.today() + timedelta(days=3))
        plan = self._plan('task_create', {'name': 'TMX Offer', 'assignees': ['TMX احمد فؤاد'], 'project': 'TMX Sales', 'deadline': due + ' 14:00'})
        self.assertEqual(plan['summary']['assignees'], ['TMX أحمد فؤاد'])
        self.assertEqual(plan['summary']['deadline'], due + ' 14:00')
        self.assertFalse(Task.search([('name', '=', 'TMX Offer')]), 'the plan must not create anything')
        task = Task.browse(self._do('task_create', plan)['id'])
        self.assertEqual((task.user_ids, task.project_id, task.create_uid), (self.ahmed, project, self.boss))
        self.assertIn('TMX Boss', ' '.join(task.message_ids.mapped('body')))
        self.assertEqual(self._plan('task_create', {'name': 'x', 'deadline': '2020-01-01'})['error'], 'invalid')

    def test_update_task(self):
        project = self._project()
        task = self.env['project.task'].create({'name': 'TMX Change', 'project_id': project.id, 'user_ids': [(6, 0, [self.boss.id])]})
        plan = self._plan('task_update', {'task': 'tmx change', 'assign_to': ['tmx.ahmed2@example.com'], 'stage': 'review', 'done': True, 'note': 'hello'})
        self.assertEqual([c['field'] for c in plan['summary']['changes']], ['assignees', 'done', 'stage', 'note'])
        self.assertEqual(task.user_ids, self.boss)
        self.assertTrue(self._do('task_update', plan)['ok'])
        self.assertEqual((task.user_ids, task.stage_id.name, task.state), (self.ahmed2, 'TMX Review', '1_done'))

    def test_refused_halfway_changes_nothing(self):
        project = self._project()
        task = self.env['project.task'].create({'name': 'TMX Keep', 'project_id': project.id, 'user_ids': [(6, 0, [self.boss.id])]})
        res = self.assistant.run('task_update', self.me, {'exec': {'task_id': task.id, 'user_ids': [self.ahmed.id], 'follow_up_on': 'bad'}})
        self.assertEqual(res['error'], 'invalid')
        self.assertEqual(task.user_ids, self.boss)

    def test_no_project_rights_is_refused(self):
        project = self._project()
        task = self.env['project.task'].create({'name': 'TMX Locked', 'project_id': project.id, 'user_ids': [(6, 0, [self.boss.id])]})
        plain = {'email': 'tmx.ahmed@example.com'}
        forged = {'exec': {'name': 'TMX Forged', 'user_ids': [self.ahmed.id], 'project_id': project.id}}
        self.assertEqual(self.assistant.run('task_create', plain, forged)['error'], 'forbidden')
        self.assertFalse(self.env['project.task'].search([('name', '=', 'TMX Forged')]))
        self.assertEqual(self.assistant.run('task_update', plain, {'exec': {'task_id': task.id, 'done': True}})['error'], 'forbidden')
        self.assertNotEqual(task.state, '1_done')

    def test_time_off(self):
        if 'hr.leave' not in self.env:
            self.skipTest('hr_holidays not installed')
        self.env['hr.leave.type'].create({'name': 'TMX Off', 'requires_allocation': 'no', 'leave_validation_type': 'manager'})
        self.e_ahmed.leave_manager_id = self.boss
        ahmed = {'email': 'tmx.ahmed@example.com'}
        day = fields.Date.today() + timedelta(days=30)
        day = fields.Date.to_string(day + timedelta(days=(7 - day.weekday()) % 7))  # a Monday
        self.assertEqual(self._plan('leave_request', {'date_from': day}, ahmed)['need']['field'], 'type')
        plan = self._plan('leave_request', {'type': 'tmx off', 'date_from': day, 'reason': 'trip'}, ahmed)
        Leave = self.env['hr.leave']
        self.assertFalse(Leave.search([('employee_id', '=', self.e_ahmed.id)]))
        leave = Leave.browse(self._do('leave_request', plan, ahmed)['id'])
        self.assertEqual((leave.state, leave.employee_id), ('confirm', self.e_ahmed))

        # the employee cannot approve their own request; the approver can, once
        self.assertEqual(self._plan('leave_decide', {'request': 'TMX', 'decision': 'approve'}, ahmed)['note'], 'not_leave_approver')
        forged = {'exec': {'leave_id': leave.id, 'decision': 'approve', 'reason': ''}}
        self.assertFalse(self.assistant.run('leave_decide', ahmed, forged)['ok'])
        self.assertEqual(leave.state, 'confirm')
        plan = self._plan('leave_decide', {'request': 'TMX احمد', 'decision': 'approve'})
        self.assertEqual(plan['summary']['employee'], 'TMX أحمد فؤاد')
        self.assertTrue(self._do('leave_decide', plan)['ok'])
        self.assertEqual(leave.state, 'validate')
        self.assertEqual(self._do('leave_decide', plan)['error'], 'invalid')
