"""Task messages: a small outbox of things a person should hear about on WhatsApp.

Odoo only writes a row here; Toome collects the rows every minute (/toome/v1/task_events)
and sends the message from the company's own WhatsApp number. So saving a task never waits
for the network, and nothing is lost when the network is down.

* Rows are written only while Toome collects them (``_wanted``), and only for the kinds the
  account switched on in Toome.
* Nobody gets a message about something they did themselves.
* A failure here never blocks the user's own change (savepoint + log).
"""
import logging
from datetime import timedelta

import pytz

from odoo import api, fields, models, SUPERUSER_ID
from odoo.tools import html2plaintext

from .toome_assistant import CLOSED_TASK_STATES

_logger = logging.getLogger(__name__)

KINDS = ('task_assigned', 'task_due', 'task_done', 'task_comment')
BATCH = 50
EXPIRE_HOURS = 24     # an older message is no longer useful
KEEP_DAYS = 90
TEXT_LEN = 150
DUE_FROM_HOUR, DUE_TO_HOUR = 9, 21  # reminders leave during the day, in the person's own timezone


class ToomeEvent(models.Model):
    _name = 'toome.event'
    _description = 'Toome task message'
    _order = 'id'

    kind = fields.Selection([(k, k) for k in KINDS], required=True)
    # an id, not a relation: the Project app is optional
    task_id = fields.Integer(required=True, index=True)
    user_id = fields.Many2one('res.users', string='Recipient', required=True, ondelete='cascade', index=True)
    actor_id = fields.Many2one('res.users', ondelete='set null')
    actor_name = fields.Char()
    text = fields.Char()
    due_on = fields.Date()
    done = fields.Boolean(index=True, help='Collected by Toome, or no longer relevant')

    # ---------------------------------------------------------------- switches
    @api.model
    def _wanted(self):
        """Kinds to record now: empty when not connected or when Toome stopped collecting."""
        link = self.env['toome.link']
        until = link._get('events_until')
        if not until or not link.is_connected() or fields.Datetime.to_datetime(until) < fields.Datetime.now():
            return []
        return [k for k in (link._get('events_kinds') or '').split(',') if k in KINDS]

    @api.model
    def _keep_open(self, kinds):
        """Toome is collecting: remember the kinds for a day. Parameters are written rarely (it clears a cache)."""
        link = self.env['toome.link']
        value = ','.join(k for k in KINDS if k in kinds)
        if (link._get('events_kinds') or '') != value:
            link._set('events_kinds', value)
        until, now = link._get('events_until'), fields.Datetime.now()
        if not until or fields.Datetime.to_datetime(until) < now + timedelta(hours=12):
            link._set('events_until', fields.Datetime.to_string(now + timedelta(hours=24)))

    # --------------------------------------------------------------- recording
    @api.model
    def _safely(self, method, *args):
        try:
            with self.env.cr.savepoint():
                getattr(self.sudo(), method)(*args)
        except Exception:  # the person's own change must go through
            _logger.exception('Toome: could not record a task message (%s)', method)

    @api.model
    def _put(self, kind, task, users, actor=None, **extra):
        actor = actor or self.env['res.users'].browse(self.env.uid)
        for user in users:
            if user == actor or user.id == SUPERUSER_ID or user.share or not user.active:
                continue
            self.create({'kind': kind, 'task_id': task.id, 'user_id': user.id, 'actor_id': actor.id or False,
                         'actor_name': actor.sudo().name, **extra})

    @api.model
    def _owner(self, task):
        """Who follows the task up: the last person who assigned it, else who created it."""
        last = self.search([('task_id', '=', task.id), ('kind', '=', 'task_assigned')], order='id desc', limit=1)
        return last.actor_id or task.create_uid

    @api.model
    def _record_assigned(self, pairs):
        """pairs: [(task, users newly assigned)]. Always kept, so ``_owner`` knows who assigned."""
        on = 'task_assigned' in self._wanted()
        for task, users in pairs:
            self._put('task_assigned', task, users, done=not on)

    @api.model
    def _record_done(self, tasks):
        if 'task_done' in self._wanted():
            for task in tasks:
                self._put('task_done', task, self._owner(task))

    @api.model
    def _record_comment(self, message):
        if 'task_comment' not in self._wanted():
            return
        task = self.env['project.task'].sudo().browse(message.res_id).exists()
        if not task:
            return
        author = message.author_id.with_context(active_test=False).user_ids[:1]
        text = ' '.join(html2plaintext(message.body or '').split())
        users = (self._owner(task) | task.user_ids).filtered(lambda u: u.partner_id != message.author_id)
        # only people who may open the task read its comments
        users = users.filtered(lambda u: not u.share and u.active and self._may_read(task, u))
        name = message.author_id.name or message.email_from or ''
        extra = {'text': text[:TEXT_LEN] + ('…' if len(text) > TEXT_LEN else '')}
        if not author:  # an e-mail answer from someone without a user
            extra.update(actor_id=False, actor_name=name)
        self._put('task_comment', task, users, actor=author or None, **extra)

    @api.model
    def _may_read(self, task, user):
        return bool(self.env['project.task'].with_user(user).with_context(allowed_company_ids=user.company_ids.ids)
                    .search_count([('id', '=', task.id)]))

    @staticmethod
    def _zone(user):
        try:
            return pytz.timezone(user.tz or user.company_id.partner_id.tz or 'UTC')
        except pytz.UnknownTimeZoneError:
            return pytz.utc

    @api.model
    def _record_due(self):
        """One reminder per person and deadline, the day before, after 9:00 in the person's timezone."""
        now = fields.Datetime.now()
        assigned_on = 'task_assigned' in self._wanted()
        tasks = self.env['project.task'].sudo().search([
            ('date_deadline', '>', now), ('date_deadline', '<', now + timedelta(hours=52)),
            ('state', 'not in', CLOSED_TASK_STATES), ('user_ids', '!=', False)], limit=1000)
        for task in tasks:
            for user in task.user_ids.filtered(lambda u: u.active and not u.share):
                tz = self._zone(user)
                here = pytz.utc.localize(now).astimezone(tz)
                due = pytz.utc.localize(task.date_deadline).astimezone(tz).date()
                if due != here.date() + timedelta(days=1) or not DUE_FROM_HOUR <= here.hour < DUE_TO_HOUR:
                    continue
                midnight = tz.localize(here.replace(tzinfo=None, hour=0, minute=0, second=0, microsecond=0)).astimezone(pytz.utc).replace(tzinfo=None)
                mine = [('task_id', '=', task.id), ('user_id', '=', user.id)]
                if self.search_count(mine + [('kind', '=', 'task_due'), ('due_on', '=', due)]):
                    continue
                # assigned today: that message already shows the deadline
                if assigned_on and self.search_count(mine + [('kind', '=', 'task_assigned'), ('create_date', '>=', midnight)]):
                    continue
                self.create({'kind': 'task_due', 'task_id': task.id, 'user_id': user.id, 'due_on': due})

    # -------------------------------------------------------------- collecting
    @api.model
    def collect(self, kinds, ack):
        """Called (sudo) by the controller: marks ``ack`` as collected and returns the waiting messages."""
        kinds = [k for k in KINDS if k in kinds]
        if 'project.task' not in self.env:
            return {'events': [], 'note': 'no_project'}
        self.search([('id', 'in', ack), ('done', '=', False)]).write({'done': True})
        self._keep_open(kinds)
        if 'task_due' in kinds:
            self._safely('_record_due')

        now = fields.Datetime.now()
        self.search([('done', '=', False), '|', ('kind', 'not in', kinds),
                     ('create_date', '<', now - timedelta(hours=EXPIRE_HOURS))]).write({'done': True})
        self.search([('create_date', '<', now - timedelta(days=KEEP_DAYS))], limit=1000).unlink()

        out = []
        for event in self.search([('done', '=', False)], limit=BATCH):
            payload = event._payload()
            if payload:
                out.append(payload)
            else:
                event.done = True
        return {'events': out}

    def _payload(self):
        """The message's data, or None when it is no longer true (unassigned, reopened, deleted...)."""
        self.ensure_one()
        task, user = self.env['project.task'].sudo().browse(self.task_id).exists(), self.user_id
        if not task or not user.active:
            return None
        closed = task.state in CLOSED_TASK_STATES
        if self.kind in ('task_assigned', 'task_due') and (user not in task.user_ids or closed):
            return None
        if self.kind == 'task_done' and task.state != '1_done':
            return None
        tz = self._zone(user)
        deadline = pytz.utc.localize(task.date_deadline).astimezone(tz) if task.date_deadline else None
        if self.kind == 'task_due' and (not deadline or deadline.date() != self.due_on):
            return None
        emp = user.employee_ids[:1]
        return {
            'id': self.id,
            'kind': self.kind,
            'date': pytz.utc.localize(self.create_date).astimezone(tz).strftime('%Y-%m-%d'),
            'to': {'name': emp.name or user.name,
                   'mobile': emp.mobile_phone or user.partner_id.mobile or emp.work_phone or None},
            'by': self.actor_name or None,
            'task': {'id': task.id, 'name': task.name, 'project': task.project_id.name or None,
                     'deadline': deadline.strftime('%Y-%m-%d %H:%M') if deadline else None},
            'text': self.text or None,
        }


class MailThread(models.AbstractModel):
    """Tasks are followed through mail.thread because the Project app may not be installed."""
    _inherit = 'mail.thread'

    @api.model
    def _toome_follow(self):
        return (self._name == 'project.task' and not self.env.context.get('import_file')
                and not self.env.context.get('install_mode') and self.env['toome.link'].is_connected())

    @api.model_create_multi
    def create(self, vals_list):
        records = super().create(vals_list)
        if records and records._toome_follow():
            pairs = [(t, t.user_ids) for t in records.sudo() if t.user_ids]
            self.env['toome.event']._safely('_record_assigned', pairs)
        return records

    def write(self, vals):
        if not ({'user_ids', 'state'} & vals.keys() and self._toome_follow()):
            return super().write(vals)
        before = {t.id: (t.user_ids, t.state) for t in self.sudo()}
        res = super().write(vals)
        tasks = self.sudo().exists()
        pairs = [(t, t.user_ids - before[t.id][0]) for t in tasks if t.user_ids - before[t.id][0]]
        done = tasks.filtered(lambda t: t.state == '1_done' and before[t.id][1] != '1_done')
        if pairs:
            self.env['toome.event']._safely('_record_assigned', pairs)
        if done:
            self.env['toome.event']._safely('_record_done', done)
        return res


class MailMessage(models.Model):
    _inherit = 'mail.message'

    @api.model_create_multi
    def create(self, vals_list):
        messages = super().create(vals_list)
        for message in messages.sudo():
            if (message.model == 'project.task' and message.res_id and message.message_type in ('comment', 'email')
                    and self.env['toome.link'].is_connected()):
                self.env['toome.event']._safely('_record_comment', message)
        return messages
