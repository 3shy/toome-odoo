"""Toome assistant: a fixed list of actions Toome may run in Odoo for a person.

Rules (kept on purpose, see SECURITY below)
-------------------------------------------
* Only the actions in ACTIONS exist. There is no generic "call any model/method":
  Toome sends an action name and a small dict of arguments, never a model name.
* Every action runs as the real Odoo user of the person asking (``with_user``,
  never ``sudo`` for the data it returns or changes), so Odoo's own access
  rights and record rules decide what that person may see or do.
* One exception, for people in charge: the manager set on an employee in Odoo (at any
  level) sees that employee's attendance, approved time off and project tasks in the
  day report and the attendance lists, exactly what Toome's daily team summary already
  sends them. HR managers and administrators see every employee of their companies.
  These lists are read with ``sudo`` but only for the employees found this way.
* The person is identified by e-mail (Toome account) or mobile number (a manager
  on WhatsApp). Toome can never pass a raw user id: that is only accepted from an
  Odoo session (the in-Odoo widget, later).
* An administrator can pause the assistant from Settings > Toome at any time.
"""
import re
from datetime import datetime, time, timedelta

import pytz

from odoo import api, fields, models, _
from odoo.exceptions import AccessError, UserError, ValidationError

MAX_ROWS = 200
MAX_TASKS = 50
MAX_DAYS = 62
CLOSED_TASK_STATES = ('1_done', '1_canceled')


def _digits(value):
    return re.sub(r'\D', '', value or '')


class Need(Exception):
    """A write action cannot be planned yet: Toome must ask the person (which Ahmed? which project?)."""

    def __init__(self, field, reason, query=None, options=None, total=0):
        super().__init__(field, reason)
        self.payload = {'field': field, 'reason': reason, 'query': query, 'options': options or [], 'total': total}


class ToomeAssistant(models.AbstractModel):
    _name = 'toome.assistant'
    _description = 'Toome assistant actions'

    # name -> (method, kind). kind: 'read' (no change) or 'write' (Toome asks the person to confirm first)
    ACTIONS = {
        'whoami': ('_a_whoami', 'read'),
        'attendance_today': ('_a_attendance_today', 'read'),
        'attendance_period': ('_a_attendance_period', 'read'),
        'leaves_on': ('_a_leaves_on', 'read'),
        'leave_balance': ('_a_leave_balance', 'read'),
        'leaves_pending': ('_a_leaves_pending', 'read'),
        'tasks_list': ('_a_tasks_list', 'read'),
        'day_report': ('_a_day_report', 'read'),
    }

    # ----------------------------------------------------------------- state
    @api.model
    def enabled(self):
        return not self.env['toome.link']._get('assistant_disabled')

    @api.model
    def catalog(self):
        return {name: kind for name, (_m, kind) in self.ACTIONS.items()}

    # -------------------------------------------------------------- identity
    @api.model
    def resolve_user(self, ident):
        """Internal, active user for {'email': ...} or {'phone': ...}; empty recordset when not exactly one."""
        Users = self.env['res.users'].sudo()
        none = Users.browse()
        if not isinstance(ident, dict):
            return none

        email = (ident.get('email') or '').strip()
        if email:
            users = Users.search(['|', ('login', '=ilike', email), ('email', '=ilike', email), ('share', '=', False)], limit=2)
            return users if len(users) == 1 else none

        phone = _digits(ident.get('phone'))
        if len(phone) < 8:
            return none
        # Numbers are stored with any spacing ("+20 100 ..."), so compare digits in Python, not in SQL.
        tail = phone[-9:]
        found = Users.browse()
        if 'hr.employee' in self.env:
            for emp in self.env['hr.employee'].sudo().search([('user_id', '!=', False), '|', ('mobile_phone', '!=', False), ('work_phone', '!=', False)]):
                if any(_digits(p).endswith(tail) for p in (emp.mobile_phone, emp.work_phone) if p):
                    found |= emp.user_id
        for user in Users.search([('share', '=', False)]):
            if any(_digits(p).endswith(tail) for p in (user.partner_id.mobile, user.partner_id.phone) if p):
                found |= user
        found = found.filtered(lambda u: u.active and not u.share)
        return found if len(found) == 1 else none

    # ------------------------------------------------------------------- run
    @api.model
    def run(self, action, ident, args=None):
        """Called (sudo) by the controller. Returns a JSON-able dict with ok/error."""
        if not self.enabled():
            return {'ok': False, 'error': 'assistant_disabled'}
        spec = self.ACTIONS.get(action or '')
        if not spec:
            return {'ok': False, 'error': 'unknown_action'}
        user = self.resolve_user(ident)
        if not user:
            return {'ok': False, 'error': 'unknown_user'}

        env = self.env(user=user.id, su=False, context=dict(
            self.env.context, allowed_company_ids=user.company_ids.ids, lang=user.lang or 'en_US', tz=user.tz))
        try:
            person, args = self.with_env(env), args if isinstance(args, dict) else {}
            if spec[1] == 'write' and isinstance(args.get('exec'), dict):
                # the savepoint undoes everything when Odoo refuses halfway (errors are answered, not raised)
                with env.cr.savepoint():
                    data = getattr(person, '_do_' + action)(args['exec'])
            else:
                data = getattr(person, spec[0])(args)
                if spec[1] == 'write':
                    data['preview'] = True
        except Need as need:
            return {'ok': True, 'kind': spec[1], 'user': user.name, 'preview': True, 'need': need.payload}
        except AccessError:
            return {'ok': False, 'error': 'forbidden', 'user': user.name}
        except (UserError, ValidationError) as e:
            return {'ok': False, 'error': 'invalid', 'message': str(e)[:300]}
        return {'ok': True, 'kind': spec[1], 'user': user.name, **data}

    # --------------------------------------------------------------- helpers
    def _tz(self):
        name = self.env.user.tz or self.env.company.partner_id.tz or 'UTC'
        try:
            return pytz.timezone(name)
        except pytz.UnknownTimeZoneError:
            return pytz.utc

    @staticmethod
    def _day_range(tz, day):
        start = tz.localize(datetime.combine(day, time.min)).astimezone(pytz.utc).replace(tzinfo=None)
        return start, start + timedelta(days=1)

    @staticmethod
    def _local(tz, dt):
        return pytz.utc.localize(dt).astimezone(tz).strftime('%H:%M') if dt else None

    def _me(self):
        """The asking person's own employee (any company they work in)."""
        return self.env.user.sudo().employee_ids[:1]

    def _has_any_group(self, *xmlids):
        return any(self.env.user.has_group(x) for x in xmlids if self.env.ref(x, raise_if_not_found=False))

    def _my_employee_required(self):
        emp = self._me()
        if not emp:
            raise UserError(_('Your user is not linked to an employee.'))
        return emp

    def _subordinates(self):
        """Everyone below the asking person in the org chart (in any company)."""
        mine = self.env.user.sudo().employee_ids
        if not mine:
            return mine
        return self.env['hr.employee'].sudo().search([('id', 'child_of', mine.ids), ('id', 'not in', mine.ids)], limit=MAX_ROWS)

    def _sees_all_staff(self):
        """HR managers and administrators: every employee of the companies they work in."""
        return self._has_any_group('hr.group_hr_manager', 'base.group_system')

    def _team(self):
        if self._sees_all_staff():
            return self.env['hr.employee'].sudo().search(
                [('company_id', 'in', self.env.companies.ids)], order='company_id, name', limit=MAX_ROWS)
        return self._subordinates()

    def _scope(self, args):
        """'me' or 'team'. An administrator who is not an employee has no "me": they mean the staff."""
        if args.get('scope') == 'team' or (not self._me() and self._sees_all_staff()):
            return 'team'
        return 'me'

    def _in_company(self, employees, name):
        """Only the employees of one company (and its branches), chosen among the companies of ``employees``."""
        if not employees or not isinstance(name, str) or not name.strip():
            return employees
        companies = employees.sudo().mapped('company_id')
        companies |= companies.mapped('parent_ids')
        company = self._pick('company', name[:200], companies, lambda c: [c.name], lambda c: c.name)
        return employees.filtered(lambda e: company in e.company_id.parent_ids | e.company_id)

    def _attendance_employees(self, scope):
        """(employees, note). 'team' = the people below this user, plus those whose attendance they manage (or all for an officer)."""
        if scope == 'me':
            return self._my_employee_required(), None
        Employee = self.env['hr.employee'].sudo()
        if self._has_any_group('hr_attendance.group_hr_attendance_officer', 'hr_attendance.group_hr_attendance_manager'):
            employees = Employee.search([('company_id', 'in', self.env.companies.ids)], limit=MAX_ROWS)
        else:
            employees = self._team()
            if 'attendance_manager_id' in Employee._fields:
                employees |= Employee.search([('attendance_manager_id', '=', self.env.uid)], limit=MAX_ROWS)
        return employees, None if employees else 'not_attendance_manager'

    def _leave_employees(self, scope):
        """(employees, hidden, note). 'team' = whose time off this user approves (or all for an officer).

        Odoo silently hides other people's time off, so people below the user whose time off
        they do not approve are counted in ``hidden`` instead of looking like "nobody is off".
        """
        if scope == 'me':
            return self._my_employee_required(), 0, None
        Employee = self.env['hr.employee'].sudo()
        if self._has_any_group('hr_holidays.group_hr_holidays_user', 'hr_holidays.group_hr_holidays_manager'):
            employees = Employee.search([('company_id', 'in', self.env.companies.ids)], limit=MAX_ROWS)
            return employees, 0, None if employees else 'no_team'
        employees = Employee.browse()
        if 'leave_manager_id' in Employee._fields:
            employees = Employee.search([('leave_manager_id', '=', self.env.uid)], limit=MAX_ROWS)
        hidden = len(self._team() - employees)
        return employees, hidden, None if employees else 'not_leave_approver'

    @staticmethod
    def _parse_day(value, default):
        try:
            return datetime.strptime(value, '%Y-%m-%d').date() if value else default
        except (TypeError, ValueError):
            raise UserError(_('Dates must look like 2026-12-31.'))

    def _leave_row(self, lv):
        return {
            'employee': lv.employee_id.sudo().name,
            'company': lv.employee_id.sudo().company_id.name,
            'type': lv.holiday_status_id.name,
            'from': lv.request_date_from.isoformat() if lv.request_date_from else None,
            'to': lv.request_date_to.isoformat() if lv.request_date_to else None,
            'days': lv.number_of_days,
            'state': lv.state,
        }

    # ---------------------------------------------------------------- actions
    def _a_whoami(self, args):
        """Who Toome is talking to: name, job, company, and how many people report to them."""
        emp = self._me()
        team = emp.child_ids if emp else self.env['hr.employee'].sudo().browse()
        return {
            'name': self.env.user.name,
            'login': self.env.user.login,
            'lang': self.env.user.lang,
            'tz': self.env.user.tz or '',
            'employee': {
                'name': emp.name,
                'job': emp.job_title or emp.job_id.name or '',
                'department': emp.department_id.name or '',
                'company': emp.company_id.name or '',
                'manager': emp.parent_id.name or '',
                'direct_reports': len(team),
            } if emp else None,
            'modules': self.env['toome.link'].sudo().installed(),
        }

    def _a_attendance_today(self, args):
        """Today's attendance: 'me' (default) or 'team'.

        'team' = see ``_attendance_employees``; only those employees' records are read.
        """
        if 'hr.attendance' not in self.env:
            raise UserError(_('The Attendances app is not installed.'))
        scope = self._scope(args)
        tz = self._tz()
        start, end = self._day_range(tz, fields.Date.context_today(self))
        employees, note = self._attendance_employees(scope)
        employees = self._in_company(employees, args.get('company'))
        if note:
            return {'scope': scope, 'date': str(fields.Date.context_today(self)), 'employees': [],
                    'counts': {'present': 0, 'absent': 0, 'on_leave': 0}, 'note': note}

        # me: read as the user, Odoo's rules decide. team: the employees above are the limit.
        team = scope == 'team'
        atts = self.env['hr.attendance'].sudo(team).search(
            [('employee_id', 'in', employees.ids), ('check_in', '>=', start), ('check_in', '<', end)], order='check_in')
        leaves = self.env['hr.leave'].browse() if 'hr.leave' in self.env else None
        if leaves is not None:
            try:
                leaves = leaves.sudo(team).search([
                    ('employee_id', 'in', employees.ids), ('state', '=', 'validate'),
                    ('date_from', '<', end), ('date_to', '>', start)])
            except AccessError:
                pass

        rows, counts = [], {'present': 0, 'absent': 0, 'on_leave': 0}
        for emp in employees:
            mine = atts.filtered(lambda a: a.employee_id == emp)
            leave = leaves.filtered(lambda l: l.employee_id == emp)[:1] if leaves is not None else None
            if mine:
                status = 'present'
            elif leave:
                status = 'on_leave'
            else:
                status = 'absent'
            counts[status] += 1
            last = mine[-1:] if mine else mine
            rows.append({
                'name': emp.name,
                'job': emp.job_title or '',
                'company': emp.company_id.name,
                'status': status,
                'check_in': self._local(tz, mine[0].check_in) if mine else None,
                'check_out': self._local(tz, last.check_out) if mine and last.check_out else None,
                'hours': round(sum(mine.mapped('worked_hours')), 2) if mine else 0,
                'leave': leave.holiday_status_id.name if leave else None,
            })
        order = {'absent': 0, 'on_leave': 1, 'present': 2}
        rows.sort(key=lambda r: (order[r['status']], r['name'] or ''))
        return {'scope': scope, 'date': str(fields.Date.context_today(self)), 'employees': rows, 'counts': counts}

    def _a_attendance_period(self, args):
        """Days present and worked hours per employee: 'week' (last 7 days) or 'month' (this month so far)."""
        if 'hr.attendance' not in self.env:
            raise UserError(_('The Attendances app is not installed.'))
        scope = self._scope(args)
        tz = self._tz()
        today = fields.Date.context_today(self)
        first = today.replace(day=1) if args.get('period') == 'month' else today - timedelta(days=6)
        employees, note = self._attendance_employees(scope)
        employees = self._in_company(employees, args.get('company'))
        if note:
            return {'scope': scope, 'from': str(first), 'to': str(today), 'employees': [], 'note': note}
        start, _end = self._day_range(tz, first)
        _start, end = self._day_range(tz, today)
        atts = self.env['hr.attendance'].sudo(scope == 'team').search(
            [('employee_id', 'in', employees.ids), ('check_in', '>=', start), ('check_in', '<', end)], order='check_in')
        rows = []
        for emp in employees:
            mine = atts.filtered(lambda a: a.employee_id == emp)
            rows.append({
                'name': emp.name,
                'company': emp.company_id.name,
                'days': len({pytz.utc.localize(a.check_in).astimezone(tz).date() for a in mine}),
                'hours': round(sum(mine.mapped('worked_hours')), 1),
            })
        rows.sort(key=lambda r: (-r['hours'], r['name'] or ''))
        return {'scope': scope, 'from': str(first), 'to': str(today), 'employees': rows}

    def _a_leaves_on(self, args):
        """Approved and waiting time off that overlaps a date range (default: today + 6 days)."""
        if 'hr.leave' not in self.env:
            raise UserError(_('The Time Off app is not installed.'))
        scope = self._scope(args)
        today = fields.Date.context_today(self)
        first = self._parse_day(args.get('date_from'), today)
        last = self._parse_day(args.get('date_to'), first + timedelta(days=6) if args.get('date_from') is None else first)
        if last < first or (last - first).days > MAX_DAYS:
            raise UserError(_('Choose a period of up to %s days.', MAX_DAYS))
        employees, hidden, note = self._leave_employees(scope)
        employees = self._in_company(employees, args.get('company'))
        if note:
            return {'scope': scope, 'from': str(first), 'to': str(last), 'leaves': [], 'hidden': hidden, 'note': note}
        leaves = self.env['hr.leave'].search([
            ('employee_id', 'in', employees.ids), ('state', 'in', ('confirm', 'validate1', 'validate')),
            ('request_date_from', '<=', last), ('request_date_to', '>=', first),
        ], order='request_date_from', limit=MAX_ROWS)
        return {'scope': scope, 'from': str(first), 'to': str(last), 'hidden': hidden,
                'leaves': [self._leave_row(lv) for lv in leaves]}

    def _a_leave_balance(self, args):
        """My remaining days per time off type that needs an allocation."""
        if 'hr.leave.allocation' not in self.env:
            raise UserError(_('The Time Off app is not installed.'))
        emp = self._my_employee_required()
        today = fields.Date.context_today(self)
        allocations = self.env['hr.leave.allocation'].search([
            ('employee_id', '=', emp.id), ('state', '=', 'validate'),
            '|', ('date_to', '=', False), ('date_to', '>=', today)])
        types = {}
        for al in allocations:
            row = types.setdefault(al.holiday_status_id.name, {'allocated': 0.0, 'taken': 0.0})
            row['allocated'] += al.number_of_days
            row['taken'] += al.leaves_taken if 'leaves_taken' in al._fields else 0.0
        return {'types': [{'type': k, 'allocated': round(v['allocated'], 2), 'taken': round(v['taken'], 2),
                           'left': round(v['allocated'] - v['taken'], 2)} for k, v in types.items()]}

    def _a_leaves_pending(self, args):
        """Time off requests waiting for this person's approval."""
        leaves, note = self._pending_leaves()
        return {'leaves': [dict(self._leave_row(lv), id=lv.id) for lv in leaves], **({'note': note} if note else {})}

    def _pending_leaves(self):
        """(requests waiting for this person's approval, note)."""
        if 'hr.leave' not in self.env:
            raise UserError(_('The Time Off app is not installed.'))
        Leave = self.env['hr.leave']
        Employee = self.env['hr.employee'].sudo()
        domain = [('state', 'in', ('confirm', 'validate1'))]
        if self._has_any_group('hr_holidays.group_hr_holidays_user', 'hr_holidays.group_hr_holidays_manager'):
            domain.append(('employee_id.company_id', 'in', self.env.companies.ids))
        else:
            mine = Employee.search([('leave_manager_id', '=', self.env.uid)]) if 'leave_manager_id' in Employee._fields else Employee
            if not mine:
                return Leave.browse(), 'not_leave_approver'
            domain.append(('employee_id', 'in', mine.ids))
        return Leave.search(domain, order='request_date_from', limit=MAX_TASKS), None

    def _a_tasks_list(self, args):
        """My open tasks, or my team's ('team' = people below me, or all staff for an administrator).

        filter: open | overdue | today. The tasks themselves are read as this user.
        """
        if 'project.task' not in self.env:
            raise UserError(_('The Project app is not installed.'))
        scope = 'team' if args.get('scope') == 'team' else 'me'
        flt = args.get('filter') if args.get('filter') in ('open', 'overdue', 'today') else 'open'
        if scope == 'me':
            users = self.env.user
        else:
            team = self._in_company(self._team(), args.get('company'))
            users = team.mapped('user_id')
            if not users:
                return {'scope': scope, 'filter': flt, 'tasks': [], 'total': 0, 'note': 'team_no_users' if team else 'no_team'}
        Task = self.env['project.task']
        domain = [('user_ids', 'in', users.ids)]
        if 'state' in Task._fields:
            domain.append(('state', 'not in', CLOSED_TASK_STATES))
        else:
            domain.append(('stage_id.fold', '=', False))
        tz = self._tz()
        now = fields.Datetime.now()
        if flt == 'overdue':
            domain.append(('date_deadline', '<', now))
        elif flt == 'today':
            start, end = self._day_range(tz, fields.Date.context_today(self))
            domain += [('date_deadline', '>=', start), ('date_deadline', '<', end)]
        total = Task.search_count(domain)
        tasks = Task.search(domain, order='date_deadline asc, priority desc, id desc', limit=MAX_TASKS)
        return {'scope': scope, 'filter': flt, 'total': total, 'tasks': [{
            'id': t.id,
            'name': t.name,
            'project': t.project_id.sudo().name or '',
            'stage': t.stage_id.name or '',
            'assignees': t.user_ids.sudo().mapped('name'),
            'deadline': pytz.utc.localize(t.date_deadline).astimezone(tz).strftime('%Y-%m-%d %H:%M') if t.date_deadline else None,
            'overdue': bool(t.date_deadline and t.date_deadline < now),
        } for t in tasks]}

    def _a_day_report(self, args):
        """One day for me or my team: attendance, approved time off, open / overdue / newly assigned tasks.

        Same data as the daily WhatsApp cards (default: yesterday). Mobile numbers are left out, and a
        person's private to-dos are never part of a team report.
        """
        scope = self._scope(args)
        today = fields.Date.context_today(self)
        day = self._parse_day(args.get('date'), today - timedelta(days=1))
        if day > today:
            raise UserError(_('Choose a day that is not in the future.'))
        employees = self._team() if scope == 'team' else self._my_employee_required()
        out = {'scope': scope, 'date': str(day), 'companies': [], 'employees': []}
        if not employees:
            return dict(out, note='no_team')
        employees = self._in_company(employees, args.get('company'))
        data = self.env['toome.link'].sudo().daily_report(day, employees=employees)
        bosses = {e.id for e in employees if not e.parent_id and e.child_ids}
        for row in data['employees']:
            row.pop('mobile', None)
            busy = row['first_check_in'] or row['tasks'] or row['on_leave']
            if scope == 'team':
                if row['id'] in bosses and not busy:
                    continue  # only manages people: no attendance or tasks of their own
                for key in ('tasks', 'new_tasks', 'open_tasks'):
                    row[key] = [t for t in row.get(key, []) if not t['private']]
                counts = row.get('team_counts') or {}
                row.update(open_total=counts.get('open', 0), overdue_total=counts.get('overdue', 0), new_total=counts.get('new', 0))
            out['employees'].append(row)
        return dict(out, companies=data['companies'], modules=data['modules'])
