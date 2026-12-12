"""Task messages outbox: who is told, what is skipped, and collected once."""
from datetime import datetime, timedelta

import pytz

from odoo import fields
from odoo.tests import TransactionCase, tagged

ALL = ['task_assigned', 'task_due', 'task_done', 'task_comment']


@tagged('post_install', '-at_install')
class TestToomeEvents(TransactionCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        if 'project.task' not in cls.env:
            return
        groups = [(6, 0, [cls.env.ref('base.group_user').id, cls.env.ref('project.group_project_user').id])]
        # a timezone where it is noon now, so reminders are allowed whenever the tests run
        tz = 'Etc/GMT%+d' % (datetime.utcnow().hour - 12)

        def user(name):
            login = 'tme.%s@example.com' % name.lower()
            return cls.env['res.users'].with_context(no_reset_password=True).create(
                {'name': 'TME ' + name, 'login': login, 'email': login, 'tz': tz, 'groups_id': groups})
        cls.boss, cls.ali, cls.mona = user('Boss'), user('Ali'), user('Mona')
        # work_email too: the employee and the user share one contact, and a user without an e-mail cannot post
        cls.env['hr.employee'].create({'name': 'TME Ali Emp', 'user_id': cls.ali.id, 'work_email': cls.ali.email,
                                       'mobile_phone': '+20 100 000 0001'})
        cls.project = cls.env['project.project'].create({'name': 'TME Sales', 'privacy_visibility': 'employees'})
        cls.link = cls.env['toome.link'].sudo()
        cls.link._set('token_hash', 'test')
        cls.events = cls.env['toome.event'].sudo()
        cls.events.collect(ALL, [])

    def setUp(self):
        super().setUp()
        if 'project.task' not in self.env:
            self.skipTest('project not installed')

    def _task(self, users, by=None, **vals):
        return self.env['project.task'].with_user(by or self.boss).create(
            {'name': 'TME Offer', 'project_id': self.project.id, 'user_ids': [(6, 0, users.ids)], **vals})

    def _got(self, task, kinds=ALL):
        return [e for e in self.events.collect(kinds, [])['events'] if e['task']['id'] == task.id]

    def test_assigned(self):
        task = self._task(self.ali | self.boss)
        got = self._got(task)
        self.assertEqual([(e['kind'], e['to']['name'], e['by']) for e in got], [('task_assigned', 'TME Ali Emp', 'TME Boss')])
        self.assertEqual(got[0]['to']['mobile'], '+20 100 000 0001')
        self.assertEqual(got[0]['task']['project'], 'TME Sales')
        # collected once
        self.events.collect(ALL, [got[0]['id']])
        self.assertFalse(self._got(task))
        # only the new person hears about it
        task.with_user(self.boss).write({'user_ids': [(4, self.mona.id)]})
        self.assertEqual([e['to']['name'] for e in self._got(task)], ['TME Mona'])
        # unassigned before Toome collected: nothing to say
        task.with_user(self.boss).write({'user_ids': [(3, self.mona.id)]})
        self.assertFalse(self._got(task))

    def test_done_goes_to_who_assigned(self):
        task = self._task(self.boss, by=self.mona)
        task.with_user(self.boss).write({'user_ids': [(6, 0, self.ali.ids)]})
        self.events.collect(ALL, [e['id'] for e in self._got(task)])
        task.with_user(self.ali).write({'state': '1_done'})
        self.assertEqual([(e['kind'], e['to']['name'], e['by']) for e in self._got(task)], [('task_done', 'TME Boss', 'TME Ali')])
        task.with_user(self.ali).write({'state': '01_in_progress'})
        self.assertFalse(self._got(task), 'reopened before it was collected')

    def test_comment(self):
        task = self._task(self.ali)
        self.events.collect(ALL, [e['id'] for e in self._got(task)])
        task.with_user(self.ali).message_post(body='Draft sent. ' + 'x' * 300, message_type='comment')
        got = self._got(task)
        self.assertEqual([(e['kind'], e['to']['name'], e['by']) for e in got], [('task_comment', 'TME Boss', 'TME Ali')])
        self.assertTrue(got[0]['text'].startswith('Draft sent.'))
        self.assertLessEqual(len(got[0]['text']), 151)
        self.events.collect(ALL, [got[0]['id']])
        task.with_user(self.boss).message_post(body='Thanks', message_type='comment')
        self.assertEqual([e['to']['name'] for e in self._got(task)], ['TME Ali Emp'])
        # system notes are not comments
        self.events.collect(ALL, [e['id'] for e in self._got(task)])
        task.with_user(self.boss).message_post(body='tracking')
        self.assertFalse(self._got(task))

    def test_due_tomorrow_once(self):
        tz = pytz.timezone(self.ali.tz)
        noon = tz.localize(datetime.now(tz).replace(tzinfo=None, hour=12, minute=0, second=0, microsecond=0) + timedelta(days=1))
        due = noon.astimezone(pytz.utc).replace(tzinfo=None)
        task = self._task(self.ali, date_deadline=due)
        self.assertEqual([e['kind'] for e in self._got(task)], ['task_assigned'], 'assigned today already shows the deadline')
        rows = self.events.search([('task_id', '=', task.id)])
        self.env.cr.execute("UPDATE toome_event SET done = true, create_date = create_date - interval '3 days' WHERE id IN %s", [tuple(rows.ids)])
        self.events.invalidate_model()
        got = self._got(task)
        self.assertEqual([(e['kind'], e['task']['deadline'][11:]) for e in got], [('task_due', '12:00')])
        self.events.collect(ALL, [got[0]['id']])
        self.assertFalse(self._got(task))

    def test_switched_off(self):
        self.events.collect(['task_done'], [])
        task = self._task(self.ali)
        task.with_user(self.boss).message_post(body='hi', message_type='comment')
        self.assertFalse(self._got(task, ['task_done']))
        self.assertFalse(self._got(task), 'switching a kind on later does not send old messages')
        self.link._set('events_until', fields.Datetime.to_string(fields.Datetime.now() - timedelta(hours=1)))
        self.assertEqual(self.events._wanted(), [])
        self.link._set('token_hash', False)
        before = self.events.search_count([])
        self._task(self.ali)
        self.assertEqual(self.events.search_count([]), before, 'nothing is recorded when not connected')

    def test_failure_does_not_block_the_user(self):
        from unittest.mock import patch
        with patch.object(type(self.events), '_record_assigned', side_effect=ValueError('x')), self.assertLogs('odoo.addons.toome_connector.models.toome_event', 'ERROR'):
            task = self._task(self.ali)
        self.assertTrue(task.exists())
