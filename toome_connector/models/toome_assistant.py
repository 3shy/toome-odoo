"""Toome assistant: a fixed list of actions Toome may run in Odoo for a person.

Rules (kept on purpose, see SECURITY below)
-------------------------------------------
* Only the actions in ACTIONS exist. There is no generic "call any model/method":
  Toome sends an action name and a small dict of arguments, never a model name.
* Every action runs as the real Odoo user of the person asking (``with_user``,
  never ``sudo`` for the data it returns or changes), so Odoo's own access
  rights and record rules decide what that person may see or do.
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


def _digits(value):
    return re.sub(r'\D', '', value or '')


class ToomeAssistant(models.AbstractModel):
    _name = 'toome.assistant'
    _description = 'Toome assistant actions'

    # name -> (method, kind). kind: 'read' (no change) or 'write' (Toome asks the person to confirm first)
    ACTIONS = {
        'whoami': ('_a_whoami', 'read'),
        'attendance_today': ('_a_attendance_today', 'read'),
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
        tail = phone[-9:]
        found = Users.browse()
        if 'hr.employee' in self.env:
            Employee = self.env['hr.employee'].sudo()
            for emp in Employee.search([('user_id', '!=', False), '|', ('mobile_phone', 'like', tail[-7:]), ('work_phone', 'like', tail[-7:])]):
                if any(_digits(p).endswith(tail) for p in (emp.mobile_phone, emp.work_phone) if p):
                    found |= emp.user_id
        for user in Users.search([('share', '=', False), '|', ('partner_id.mobile', 'like', tail[-7:]), ('partner_id.phone', 'like', tail[-7:])]):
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
            data = getattr(self.with_env(env), spec[0])(args if isinstance(args, dict) else {})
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

        'team' = the employees whose attendance this user manages in Odoo
        (Attendance manager field, or every employee for an attendance officer).
        The attendance records themselves are read as this user.
        """
        if 'hr.attendance' not in self.env:
            raise UserError(_('The Attendances app is not installed.'))
        scope = 'team' if args.get('scope') == 'team' else 'me'
        tz = self._tz()
        start, end = self._day_range(tz, fields.Date.context_today(self))
        Employee = self.env['hr.employee'].sudo()

        if scope == 'me':
            employees = self._me()
            if not employees:
                raise UserError(_('Your user is not linked to an employee.'))
        else:
            officer = any(
                self.env.user.has_group(x) for x in (
                    'hr_attendance.group_hr_attendance_officer', 'hr_attendance.group_hr_attendance_manager')
                if self.env.ref(x, raise_if_not_found=False))
            if officer:
                employees = Employee.search([('company_id', 'in', self.env.companies.ids)], limit=MAX_ROWS)
            elif 'attendance_manager_id' in Employee._fields:
                employees = Employee.search([('attendance_manager_id', '=', self.env.uid)], limit=MAX_ROWS)
            else:
                employees = Employee.browse()
            if not employees:
                return {'scope': scope, 'date': str(fields.Date.context_today(self)), 'employees': [],
                        'counts': {'present': 0, 'absent': 0, 'on_leave': 0},
                        'note': 'not_attendance_manager'}

        # read as the user: Odoo's rules decide; no model access at all raises AccessError
        atts = self.env['hr.attendance'].search(
            [('employee_id', 'in', employees.ids), ('check_in', '>=', start), ('check_in', '<', end)], order='check_in')
        leaves = self.env['hr.leave'].browse()
        if 'hr.leave' in self.env:
            try:
                leaves = self.env['hr.leave'].search([
                    ('employee_id', 'in', employees.ids), ('state', '=', 'validate'),
                    ('date_from', '<', end), ('date_to', '>', start)])
            except AccessError:
                pass

        rows, counts = [], {'present': 0, 'absent': 0, 'on_leave': 0}
        for emp in employees:
            mine = atts.filtered(lambda a: a.employee_id == emp)
            leave = leaves.filtered(lambda l: l.employee_id == emp)[:1]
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
                'status': status,
                'check_in': self._local(tz, mine[0].check_in) if mine else None,
                'check_out': self._local(tz, last.check_out) if mine and last.check_out else None,
                'hours': round(sum(mine.mapped('worked_hours')), 2) if mine else 0,
                'leave': leave.holiday_status_id.name if leave else None,
            })
        order = {'absent': 0, 'on_leave': 1, 'present': 2}
        rows.sort(key=lambda r: (order[r['status']], r['name'] or ''))
        return {'scope': scope, 'date': str(fields.Date.context_today(self)), 'employees': rows, 'counts': counts}
