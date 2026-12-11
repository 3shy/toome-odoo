"""Toome assistant: the actions that change something in Odoo.

Every write has two steps:
1. ``_plan_<action>(args)`` finds the people/records by name, checks the asking person's
   access rights and returns a summary plus ``exec`` (the exact record ids). Nothing changes.
   When a name matches several records, or none, it raises Need and Toome asks the person.
2. ``_do_<action>(exec)`` runs after the person confirmed, as that person, in a savepoint.

One record at a time, no delete, no bulk changes.
"""
import re
import unicodedata
from datetime import datetime, time

import pytz

from odoo import fields, models, _
from odoo.exceptions import UserError
from odoo.tools import plaintext2html

from .toome_assistant import CLOSED_TASK_STATES, MAX_ROWS, Need, ToomeAssistant

MAX_OPTIONS = 8
MAX_ASSIGNEES = 5


def _norm(value):
    """Case, accents and common Arabic spelling variants do not matter when matching names."""
    text = unicodedata.normalize('NFKD', str(value or '')).lower()
    text = ''.join(c for c in text if not unicodedata.combining(c)).replace('ـ', '')
    text = re.sub('[أإآٱ]', 'ا', text).replace('ة', 'ه').replace('ى', 'ي')
    return ' '.join(re.sub(r'[^\w@.+-]+', ' ', text).split())


def _match(query, rows):
    """rows: [(key, [names])]. Exact name first; otherwise every word of the query starts a word of the name."""
    q = _norm(query)
    if not q:
        return []
    named = [(key, [_norm(n) for n in names if n]) for key, names in rows]
    exact = [key for key, names in named if q in names]
    if exact:
        return exact
    words = q.split()
    return [key for key, names in named
            if any(all(any(t.startswith(w) for t in name.split()) for w in words) for name in names)]


class ToomeAssistantWrite(models.AbstractModel):
    _inherit = 'toome.assistant'

    ACTIONS = dict(ToomeAssistant.ACTIONS, **{
        'task_create': ('_plan_task_create', 'write'),
        'task_update': ('_plan_task_update', 'write'),
        'leave_request': ('_plan_leave_request', 'write'),
        'leave_decide': ('_plan_leave_decide', 'write'),
    })

    # --------------------------------------------------------------- helpers
    @staticmethod
    def _text(value, limit):
        return value.strip()[:limit] if isinstance(value, str) else ''

    @staticmethod
    def _int_ids(value):
        return [v for v in value if type(v) is int and v > 0] if isinstance(value, list) else []

    def _pick(self, field, query, records, names, label):
        """The single record matching ``query``; asks (Need) when there is none or more than one."""
        by_id = {r.id: r for r in records}
        number = re.fullmatch(r'#?(\d+)', str(query).strip())
        keys = [int(number.group(1))] if number and int(number.group(1)) in by_id else _match(
            query, [(r.id, names(r)) for r in records])
        if not keys:
            # the answer to a previous question may be the whole option we showed
            keys = [r.id for r in records if _norm(label(r)) == _norm(query)]
        if len(keys) == 1:
            return by_id[keys[0]]
        raise Need(field, 'ambiguous' if keys else 'not_found', query=str(query)[:100],
                   options=[label(by_id[k]) for k in keys[:MAX_OPTIONS]], total=len(keys))

    def _person(self, query):
        if _norm(query) in ('me', 'انا', 'نفسي'):
            return self.env.user
        users = self.env['res.users'].sudo().search(
            [('share', '=', False), ('company_ids', 'in', self.env.companies.ids)])

        def names(u):
            return [u.name, u.login, u.email] + u.employee_ids.mapped('name')

        def label(u):
            job = u.employee_ids[:1].job_title
            return ' — '.join(x for x in (u.name, job, u.login) if x)
        try:
            user = self._pick('assignee', query, users, names, label)
        except Need as need:
            if need.payload['reason'] == 'not_found':
                staff = self.env['hr.employee'].sudo().search(
                    [('user_id', '=', False), ('company_id', 'in', self.env.companies.ids)])
                found = _match(query, [(e.name, [e.name]) for e in staff])
                if found:
                    raise Need('assignee', 'no_user', query=str(query)[:100], options=found[:MAX_OPTIONS], total=len(found))
            raise
        return self.env['res.users'].browse(user.id)

    def _people(self, value):
        value = value if isinstance(value, list) else [value]
        value = [v for v in value if isinstance(v, str) and v.strip()]
        if len(value) > MAX_ASSIGNEES:
            raise UserError(_('Choose up to %s people for one task.', MAX_ASSIGNEES))
        users = self.env['res.users'].browse()
        for name in value:
            users |= self._person(name)
        return users

    def _deadline(self, value):
        """'YYYY-MM-DD' (end of that day) or 'YYYY-MM-DD HH:MM', in the person's timezone -> UTC."""
        for fmt in ('%Y-%m-%d %H:%M', '%Y-%m-%d'):
            try:
                local = datetime.strptime(str(value).strip(), fmt)
            except ValueError:
                continue
            if fmt == '%Y-%m-%d':
                local = datetime.combine(local.date(), time(23, 59))
            utc = self._tz().localize(local).astimezone(pytz.utc).replace(tzinfo=None)
            if utc < fields.Datetime.now():
                raise UserError(_('The deadline is in the past.'))
            return utc
        raise UserError(_('Dates must look like 2026-12-31 or 2026-12-31 14:00.'))

    def _show(self, dt):
        return pytz.utc.localize(dt).astimezone(self._tz()).strftime('%Y-%m-%d %H:%M') if dt else None

    def _trace(self, record):
        """Leaves a line in the record's history, written by the person who confirmed."""
        arabic = (self.env.user.lang or '').startswith('ar')
        record.message_post(body=('تم عن طريق تومي بطلب %s' if arabic else 'Done with Toome, requested by %s') % self.env.user.name)

    def _require(self, model, message):
        if model not in self.env:
            raise UserError(message)
        return self.env[model]

    # ----------------------------------------------------------------- tasks
    def _plan_task_create(self, args):
        Task = self._require('project.task', _('The Project app is not installed.'))
        Task.check_access('create')
        name = self._text(args.get('name'), 200)
        if not name:
            raise Need('name', 'required')
        users = self._people(args.get('assignees') or ['me'])
        projects = self.env['project.project'].search([], limit=MAX_ROWS)
        project = self.env['project.project'].browse()
        if self._text(args.get('project'), 200):
            project = self._pick('project', args['project'], projects, lambda p: [p.name], lambda p: p.name)
        elif users != self.env.user:
            # a task without a project is private in Odoo, so someone else's task needs one
            raise Need('project', 'required', options=projects[:MAX_OPTIONS].mapped('name'), total=len(projects))
        deadline = self._deadline(args['deadline']) if args.get('deadline') else None
        description = self._text(args.get('description'), 2000)
        return {
            'summary': {'name': name, 'assignees': users.sudo().mapped('name'), 'project': project.name or None,
                        'deadline': self._show(deadline), 'description': description or None},
            'exec': {'name': name, 'user_ids': users.ids, 'project_id': project.id or None,
                     'deadline': fields.Datetime.to_string(deadline) if deadline else None, 'description': description},
        }

    def _do_task_create(self, ex):
        Task = self._require('project.task', _('The Project app is not installed.'))
        name, user_ids = self._text(ex.get('name'), 200), self._int_ids(ex.get('user_ids'))[:MAX_ASSIGNEES]
        if not name or not user_ids:
            raise UserError(_('The task needs a name and a person.'))
        vals = {'name': name, 'user_ids': [(6, 0, user_ids)]}
        if type(ex.get('project_id')) is int:
            project = self.env['project.project'].browse(ex['project_id'])
            project.check_access('read')
            vals['project_id'] = project.id
        if ex.get('deadline'):
            vals['date_deadline'] = fields.Datetime.to_datetime(ex['deadline'])
        if self._text(ex.get('description'), 2000):
            vals['description'] = plaintext2html(self._text(ex['description'], 2000))
        task = Task.create(vals)
        self._trace(task)
        return {'id': task.id, 'name': task.name, 'assignees': task.user_ids.sudo().mapped('name')}

    def _find_task(self, query):
        Task = self._require('project.task', _('The Project app is not installed.'))
        if not self._text(query, 200) and not isinstance(query, int):
            raise Need('task', 'required')
        number = re.fullmatch(r'#?(\d+)', str(query).strip())
        if number:
            tasks = Task.search([('id', '=', int(number.group(1)))])
        else:
            tasks = Task.search([('state', 'not in', CLOSED_TASK_STATES)], order='id desc', limit=2000)
        return self._pick('task', query, tasks, lambda t: [t.name],
                          lambda t: ' — '.join(x for x in ('#%s %s' % (t.id, t.name), t.project_id.sudo().name) if x))

    def _plan_task_update(self, args):
        task = self._find_task(args.get('task'))
        task.check_access('write')
        ex, changes = {'task_id': task.id}, []
        current = task.user_ids.sudo().mapped('name')

        if args.get('assign_to'):
            users = self._people(args['assign_to'])
            ex['user_ids'] = users.ids
            changes.append({'field': 'assignees', 'from': current, 'to': users.sudo().mapped('name')})
        elif args.get('add_assignees'):
            users = task.user_ids | self._people(args['add_assignees'])
            ex['user_ids'] = users.ids
            changes.append({'field': 'assignees', 'from': current, 'to': users.sudo().mapped('name')})
        if args.get('done') is True:
            ex['done'] = True
            changes.append({'field': 'done'})
        if self._text(args.get('stage'), 100):
            stages = task.project_id.sudo().type_ids
            stage = self._pick('stage', args['stage'], stages, lambda s: [s.name], lambda s: s.name)
            ex['stage_id'] = stage.id
            changes.append({'field': 'stage', 'from': task.stage_id.sudo().name or None, 'to': stage.name})
        if args.get('deadline'):
            deadline = self._deadline(args['deadline'])
            ex['deadline'] = fields.Datetime.to_string(deadline)
            changes.append({'field': 'deadline', 'from': self._show(task.date_deadline), 'to': self._show(deadline)})
        if self._text(args.get('note'), 2000):
            ex['note'] = self._text(args['note'], 2000)
            changes.append({'field': 'note', 'to': ex['note']})
        if args.get('follow_up_on'):
            day = self._parse_day(args['follow_up_on'], None)
            if day < fields.Date.context_today(self):
                raise UserError(_('The follow-up date is in the past.'))
            ex['follow_up_on'] = str(day)
            changes.append({'field': 'follow_up', 'to': str(day)})
        if not changes:
            raise Need('change', 'required')
        return {'summary': {'id': task.id, 'name': task.name, 'project': task.project_id.sudo().name or None, 'changes': changes},
                'exec': ex}

    def _do_task_update(self, ex):
        Task = self._require('project.task', _('The Project app is not installed.'))
        task = Task.browse(self._int_ids([ex.get('task_id')]))
        if not task.exists():
            raise UserError(_('The task no longer exists.'))
        task.check_access('write')
        vals = {}
        if self._int_ids(ex.get('user_ids')):
            vals['user_ids'] = [(6, 0, self._int_ids(ex['user_ids']))]
        if type(ex.get('stage_id')) is int:
            if ex['stage_id'] not in task.project_id.sudo().type_ids.ids:
                raise UserError(_('This stage is not part of the project.'))
            vals['stage_id'] = ex['stage_id']
        if ex.get('deadline'):
            vals['date_deadline'] = fields.Datetime.to_datetime(ex['deadline'])
        if vals:
            task.write(vals)
        if ex.get('done') is True:
            # after the stage: Odoo resets the state when the stage changes
            task.write({'state': '1_done'})
        if self._text(ex.get('note'), 2000):
            # 'comment' + the default internal note: colleagues see it, customers do not
            task.message_post(body=self._text(ex['note'], 2000), message_type='comment')
        if ex.get('follow_up_on'):
            task.activity_schedule('mail.mail_activity_data_todo', date_deadline=self._parse_day(ex['follow_up_on'], None),
                                   summary=task.name, user_id=self.env.uid)
        self._trace(task)
        return {'id': task.id, 'name': task.name}

    # -------------------------------------------------------------- time off
    def _plan_leave_request(self, args):
        Leave = self._require('hr.leave', _('The Time Off app is not installed.'))
        emp = self._my_employee_required()
        if not args.get('date_from'):
            raise Need('date_from', 'required')
        first = self._parse_day(args['date_from'], None)
        last = self._parse_day(args.get('date_to'), first)
        if last < first:
            raise UserError(_('The end date is before the start date.'))
        types = self.env['hr.leave.type'].search([('company_id', 'in', [False, emp.company_id.id])])
        if not self._text(args.get('type'), 100):
            raise Need('type', 'required', options=types[:MAX_OPTIONS].mapped('name'), total=len(types))
        kind = self._pick('type', args['type'], types, lambda t: [t.name], lambda t: t.name)
        vals = {'employee_id': emp.id, 'holiday_status_id': kind.id, 'request_date_from': first, 'request_date_to': last}
        balance = next((b for b in self._a_leave_balance({})['types'] if b['type'] == kind.name), None)
        return {
            'summary': {'type': kind.name, 'from': str(first), 'to': str(last), 'days': Leave.new(vals).number_of_days,
                        'left': balance['left'] if balance else None, 'reason': self._text(args.get('reason'), 300) or None},
            'exec': {'type_id': kind.id, 'from': str(first), 'to': str(last), 'reason': self._text(args.get('reason'), 300)},
        }

    def _do_leave_request(self, ex):
        Leave = self._require('hr.leave', _('The Time Off app is not installed.'))
        if type(ex.get('type_id')) is not int or not ex.get('from') or not ex.get('to'):
            raise UserError(_('The time off request is not complete.'))
        leave = Leave.create({
            'employee_id': self._my_employee_required().id,
            'holiday_status_id': ex['type_id'],
            'request_date_from': self._parse_day(ex['from'], None),
            'request_date_to': self._parse_day(ex['to'], None),
            'name': self._text(ex.get('reason'), 300) or False,
        })
        self._trace(leave)
        return {'id': leave.id, 'leave': self._leave_row(leave)}

    def _plan_leave_decide(self, args):
        decision = args.get('decision')
        if decision not in ('approve', 'refuse'):
            raise Need('decision', 'required')
        leaves, note = self._pending_leaves()
        if note:
            return {'note': note}
        if not leaves:
            return {'note': 'no_pending'}

        def label(lv):
            return '#%s %s — %s — %s' % (lv.id, lv.employee_id.sudo().name, lv.holiday_status_id.name, lv.request_date_from)
        if not str(args.get('request') or '').strip():
            raise Need('request', 'required', options=[label(lv) for lv in leaves[:MAX_OPTIONS]], total=len(leaves))
        leave = self._pick('request', args['request'], leaves, lambda lv: [lv.employee_id.sudo().name], label)
        leave.check_access('write')
        reason = self._text(args.get('reason'), 300)
        return {'summary': dict(self._leave_row(leave), decision=decision, reason=reason or None),
                'exec': {'leave_id': leave.id, 'decision': decision, 'reason': reason}}

    def _do_leave_decide(self, ex):
        leaves = self._pending_leaves()[0]
        leave = leaves.filtered(lambda lv: lv.id == ex.get('leave_id'))
        if not leave or ex.get('decision') not in ('approve', 'refuse'):
            raise UserError(_('This request is no longer waiting for your approval.'))
        if ex['decision'] == 'refuse':
            leave.action_refuse()
        elif leave.state == 'validate1':
            leave.action_validate()
        else:
            leave.action_approve()
        if self._text(ex.get('reason'), 300):
            leave.message_post(body=self._text(ex['reason'], 300))
        self._trace(leave)
        return {'id': leave.id, 'leave': self._leave_row(leave)}
