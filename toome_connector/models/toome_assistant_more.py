"""Toome assistant, 18.0.1.7: period reports and invoices.

* attendance_days: every day of a period (up to 62 days) for me or my team: check-in, check-out,
  hours, approved time off. Toome turns it into a PDF or Excel file on WhatsApp.
* tasks_period: the tasks of a period (deadline or creation in it), open and finished.
* invoice_create / invoice_state: an invoice (or vendor bill) written the way the person asked,
  as a draft or posted, and moving an invoice between draft and posted. Same two steps as the
  other writes: the plan returns the real totals (Odoo computes them in a savepoint that is then
  undone) and changes nothing; the person confirms; then it runs as that person, whose own
  Invoicing rights decide. Never deletes, never pays, never sends the invoice by e-mail.
"""
import re
from datetime import timedelta

import pytz

from odoo import fields, models, _
from odoo.exceptions import UserError

from .toome_assistant import CLOSED_TASK_STATES, MAX_DAYS, MAX_ROWS, Need
from .toome_assistant_write import MAX_OPTIONS, ToomeAssistantWrite, _norm

MAX_LINES = 20
MAX_PERIOD_TASKS = 500
MOVE_TYPES = {'invoice': 'out_invoice', 'bill': 'in_invoice', 'credit_note': 'out_refund'}


class _Undo(Exception):
    """Raised inside a savepoint to throw away a preview record."""


class ToomeAssistantMore(models.AbstractModel):
    _inherit = 'toome.assistant'

    ACTIONS = dict(ToomeAssistantWrite.ACTIONS, **{
        'attendance_days': ('_a_attendance_days', 'read'),
        'tasks_period': ('_a_tasks_period', 'read'),
        'invoice_create': ('_plan_invoice_create', 'write'),
        'invoice_state': ('_plan_invoice_state', 'write'),
    })

    # ---------------------------------------------------------------- period
    def _period(self, args):
        today = fields.Date.context_today(self)
        first = self._parse_day(args.get('date_from'), today.replace(day=1))
        last = self._parse_day(args.get('date_to'), today)
        last = min(last, today)
        if last < first:
            raise UserError(_('The period ends before it starts.'))
        if (last - first).days + 1 > MAX_DAYS:
            raise UserError(_('Choose a period of up to %s days.', MAX_DAYS))
        return first, last

    def _a_attendance_days(self, args):
        """One row per employee and day: first check-in, last check-out, hours, approved time off."""
        if 'hr.attendance' not in self.env:
            raise UserError(_('The Attendances app is not installed.'))
        scope = self._scope(args)
        first, last = self._period(args)
        employees, note = self._attendance_employees(scope)
        employees = self._in_company(employees, args.get('company'))
        out = {'scope': scope, 'from': str(first), 'to': str(last), 'employees': []}
        if note:
            return dict(out, note=note)
        team = scope == 'team'
        tz = self._tz()
        start, _e = self._day_range(tz, first)
        _s, end = self._day_range(tz, last)
        atts = self.env['hr.attendance'].sudo(team).search(
            [('employee_id', 'in', employees.ids), ('check_in', '>=', start), ('check_in', '<', end)], order='check_in')
        leaves = self.env['hr.leave'].browse() if 'hr.leave' in self.env else None
        if leaves is not None:
            leaves = leaves.sudo(team).search([
                ('employee_id', 'in', employees.ids), ('state', '=', 'validate'),
                ('request_date_from', '<=', last), ('request_date_to', '>=', first)])
        days = [first + timedelta(days=i) for i in range((last - first).days + 1)]
        for emp in employees.sorted(lambda e: (e.company_id.name or '', e.name or '')):
            mine = atts.filtered(lambda a: a.employee_id == emp)
            by_day = {}
            for a in mine:
                by_day.setdefault(pytz.utc.localize(a.check_in).astimezone(tz).date(), []).append(a)
            off = leaves.filtered(lambda lv: lv.employee_id == emp) if leaves is not None else []
            rows = []
            for day in days:
                got = by_day.get(day, [])
                leave = next((lv for lv in off if lv.request_date_from <= day <= lv.request_date_to), None)
                outs = [a.check_out for a in got if a.check_out]
                rows.append({
                    'date': str(day),
                    'check_in': self._local(tz, got[0].check_in) if got else None,
                    'check_out': self._local(tz, max(outs)) if outs else None,
                    'hours': round(sum(a.worked_hours for a in got), 2) if got else 0,
                    'leave': leave.holiday_status_id.name if leave else None,
                })
            out['employees'].append({
                'name': emp.name, 'company': emp.company_id.name, 'job': emp.job_title or '',
                'days_present': sum(1 for r in rows if r['check_in']),
                'hours': round(sum(r['hours'] for r in rows), 2),
                'days': rows,
            })
        return out

    def _a_tasks_period(self, args):
        """Tasks whose deadline or creation falls in the period, open and finished ('me' or 'team')."""
        if 'project.task' not in self.env:
            raise UserError(_('The Project app is not installed.'))
        scope = 'team' if args.get('scope') == 'team' else 'me'
        first, last = self._period(args)
        out = {'scope': scope, 'from': str(first), 'to': str(last), 'tasks': [], 'total': 0}
        if scope == 'me':
            users = self.env.user
        else:
            team = self._in_company(self._team(), args.get('company'))
            users = team.mapped('user_id')
            if not users:
                return dict(out, note='team_no_users' if team else 'no_team')
        tz = self._tz()
        start, _e = self._day_range(tz, first)
        _s, end = self._day_range(tz, last)
        Task = self.env['project.task']
        domain = [('user_ids', 'in', users.ids), '|',
                  '&', ('date_deadline', '>=', start), ('date_deadline', '<', end),
                  '&', ('create_date', '>=', start), ('create_date', '<', end)]
        if scope == 'team':
            domain.append(('project_id', '!=', False))  # private to-dos stay private
        total = Task.search_count(domain)
        now = fields.Datetime.now()
        tasks = Task.search(domain, order='date_deadline asc, id', limit=MAX_PERIOD_TASKS)
        out['total'] = total
        out['tasks'] = [{
            'id': t.id,
            'name': t.name,
            'project': t.project_id.sudo().name or '',
            'assignees': t.user_ids.sudo().mapped('name'),
            'created': self._local(tz, t.create_date)[:10] if t.create_date else None,
            'deadline': pytz.utc.localize(t.date_deadline).astimezone(tz).strftime('%Y-%m-%d %H:%M') if t.date_deadline else None,
            'state': 'done' if t.state == '1_done' else 'canceled' if t.state == '1_canceled' else 'open',
            'overdue': bool(t.state not in CLOSED_TASK_STATES and t.date_deadline and t.date_deadline < now),
        } for t in tasks]
        return out

    # --------------------------------------------------------------- invoices
    def _moves(self):
        return self._require('account.move', _('The Invoicing app is not installed.'))

    def _issuing_company(self, name):
        companies = self.env.companies
        if not self._text(name, 200) or len(companies) == 1:
            return self.env.company
        return self._pick('company', name, companies, lambda c: [c.name], lambda c: c.name)

    def _partner(self, query, company):
        """(partner, new name). Not found: a new contact with exactly that name. Several: ask."""
        name = self._text(query, 200)
        if not name:
            raise Need('partner', 'required')
        Partner = self.env['res.partner']
        words = _norm(name).split()
        domain = [('company_id', 'in', [False, company.id])]
        for w in words[:3]:
            # «شركه» = «شركة», «احمد» = «أحمد»: one-letter wildcard where Arabic spellings vary
            domain.append(('name', 'ilike', re.sub('[اأإآٱهةيى]', '_', w[:20])))
        found = Partner.search(domain, limit=MAX_ROWS)
        if not found and words:
            found = Partner.search([('company_id', 'in', [False, company.id]), ('name', 'ilike', name)], limit=MAX_ROWS)
        # contacts of a company are listed under it; the company itself is the one invoiced
        top = found.filtered(lambda p: not p.parent_id) or found
        try:
            return self._pick('partner', name, top, lambda p: [p.name, p.ref], lambda p: p.display_name), ''
        except Need as need:
            if need.payload['reason'] == 'not_found':
                return Partner.browse(), name
            raise

    def _tax(self, value, company, use):
        """A percentage the person named (15 -> the 15% sale tax); 0 = no tax; None = Odoo's default."""
        if value is None or value == '':
            return None
        try:
            rate = float(value)
        except (TypeError, ValueError):
            raise UserError(_('The tax must be a percentage, for example 15.'))
        if rate == 0:
            return self.env['account.tax'].browse()
        taxes = self.env['account.tax'].search([
            ('type_tax_use', '=', use), ('amount_type', '=', 'percent'), ('active', '=', True),
            ('company_id', 'in', company.parent_ids.ids or company.ids)])
        hit = taxes.filtered(lambda t: abs(t.amount - rate) < 0.001)
        if len(hit) > 1:
            hit = hit.filtered(lambda t: not t.price_include) or hit
        if not hit:
            raise Need('tax', 'not_found', query=str(value), options=taxes[:MAX_OPTIONS].mapped('name'), total=len(taxes))
        return hit[:1]

    def _lines(self, value):
        lines = value if isinstance(value, list) else []
        out = []
        for line in lines[:MAX_LINES + 1]:
            if not isinstance(line, dict):
                continue
            name = self._text(line.get('name'), 300)
            try:
                qty = float(line.get('quantity') or 1)
                price = float(line.get('price'))
            except (TypeError, ValueError):
                raise Need('lines', 'price_required', query=name or None)
            if qty <= 0 or price < 0:
                raise UserError(_('Quantities must be above zero and prices not below zero.'))
            out.append({'name': name or _('Service'), 'quantity': qty, 'price': price})
        if not out:
            raise Need('lines', 'required')
        if len(out) > MAX_LINES:
            raise UserError(_('Up to %s lines in one invoice.', MAX_LINES))
        return out

    def _move_vals(self, ex, partner):
        tax = ex.get('tax_ids')
        line_vals = []
        for line in ex['lines']:
            vals = {'name': line['name'], 'quantity': line['quantity'], 'price_unit': line['price']}
            if tax is not None:
                vals['tax_ids'] = [(6, 0, tax)]
            line_vals.append((0, 0, vals))
        vals = {'move_type': ex['move_type'], 'partner_id': partner.id, 'invoice_line_ids': line_vals}
        if ex.get('date'):
            vals['invoice_date'] = ex['date']
        if self._text(ex.get('ref'), 120):
            vals['ref' if ex['move_type'] == 'in_invoice' else 'payment_reference'] = self._text(ex['ref'], 120)
        return vals

    def _make_move(self, ex):
        """Creates the move as the person (and the new contact when asked). Returns the move."""
        company = self.env['res.company'].browse(ex['company_id'])
        if company not in self.env.companies:
            raise UserError(_('You do not work in that company.'))
        me = self.with_company(company)
        if type(ex.get('partner_id')) is int:
            partner = me.env['res.partner'].browse(ex['partner_id']).exists()
            if not partner:
                raise UserError(_('That contact no longer exists.'))
            partner.check_access('read')
        else:
            new_name = self._text(ex.get('partner_name'), 200)
            if not new_name:
                raise UserError(_('The invoice needs a customer.'))
            partner = me.env['res.partner'].create({'name': new_name, 'company_id': False})
        move = me.env['account.move'].create(me._move_vals(ex, partner))
        if ex.get('post'):
            move.action_post()
        return move

    @staticmethod
    def _move_row(move):
        return {
            'id': move.id, 'name': move.name if move.name and move.name != '/' else None,
            'type': move.move_type, 'state': move.state, 'partner': move.partner_id.display_name,
            'company': move.company_id.name, 'date': str(move.invoice_date) if move.invoice_date else None,
            'untaxed': move.amount_untaxed, 'tax': move.amount_tax, 'total': move.amount_total,
            'currency': move.currency_id.name,
        }

    def _plan_invoice_create(self, args):
        Move = self._moves()
        Move.check_access('create')
        move_type = MOVE_TYPES.get(args.get('type') or 'invoice')
        if not move_type:
            raise UserError(_('Choose an invoice, a vendor bill or a credit note.'))
        company = self._issuing_company(args.get('company'))
        partner, new_name = self._partner(args.get('partner'), company)
        lines = self._lines(args.get('lines'))
        tax = self._tax(args.get('tax'), company, 'purchase' if move_type == 'in_invoice' else 'sale')
        date = str(self._parse_day(args['date'], None)) if args.get('date') else None
        ex = {'move_type': move_type, 'company_id': company.id, 'partner_id': partner.id or None,
              'partner_name': new_name or None, 'lines': lines, 'tax_ids': tax.ids if tax is not None else None,
              'date': date, 'post': bool(args.get('post')), 'ref': self._text(args.get('ref'), 120) or None}
        # the real totals (taxes, currency, rounding) from Odoo itself, then undone
        try:
            with self.env.cr.savepoint():
                preview = self._make_move(dict(ex, post=False))
                summary = self._move_row(preview)
                raise _Undo()
        except _Undo:
            pass
        finally:
            self.env.invalidate_all()
        summary.update(id=None, name=None, state='posted' if ex['post'] else 'draft', new_partner=bool(new_name),
                       lines=lines, tax=summary['tax'])
        return {'summary': summary, 'exec': ex}

    def _do_invoice_create(self, ex):
        self._moves()
        if not isinstance(ex.get('lines'), list) or ex.get('move_type') not in MOVE_TYPES.values() or type(ex.get('company_id')) is not int:
            raise UserError(_('The invoice is not complete.'))
        ex = dict(ex, lines=self._lines(ex['lines']))
        tax = ex.get('tax_ids')
        if tax is not None:
            ex['tax_ids'] = self.env['account.tax'].browse(self._int_ids(tax)).exists().ids
        move = self._make_move(ex)
        self._trace(move)
        return {'invoice': self._move_row(move)}

    def _find_move(self, query):
        Move = self._moves()
        domain = [('move_type', 'in', list(MOVE_TYPES.values())), ('company_id', 'in', self.env.companies.ids)]
        text = self._text(str(query or ''), 120)
        if not text or _norm(text) in ('last', 'اخر', 'اخر فاتوره', 'الاخيره'):
            move = Move.search(domain + [('create_uid', '=', self.env.uid)], order='id desc', limit=1)
            if not move:
                raise Need('invoice', 'required')
            return move
        moves = Move.search(domain + ['|', '|', ('name', 'ilike', text), ('ref', 'ilike', text), ('partner_id.name', 'ilike', text)],
                            order='id desc', limit=MAX_ROWS)
        number = text.lstrip('#')
        if number.isdigit():
            moves |= Move.search(domain + [('id', '=', int(number))])
        return self._pick('invoice', text, moves, lambda m: [m.name, m.ref, m.partner_id.name],
                          lambda m: '%s — %s — %s %s' % (m.name or '#%s' % m.id, m.partner_id.display_name, m.amount_total, m.currency_id.name))

    def _plan_invoice_state(self, args):
        to = args.get('to')
        if to not in ('posted', 'draft'):
            raise Need('to', 'required')
        move = self._find_move(args.get('invoice'))
        move.check_access('write')
        if move.state == to:
            return {'note': 'already_' + to, 'summary': self._move_row(move)}
        if to == 'posted' and move.state != 'draft':
            raise UserError(_('Only a draft can be posted.'))
        return {'summary': dict(self._move_row(move), to=to), 'exec': {'move_id': move.id, 'to': to}}

    def _do_invoice_state(self, ex):
        Move = self._moves()
        if type(ex.get('move_id')) is not int or ex.get('to') not in ('posted', 'draft'):
            raise UserError(_('The request is not complete.'))
        move = Move.browse(ex['move_id']).exists()
        if not move or move.company_id not in self.env.companies:
            raise UserError(_('That invoice no longer exists.'))
        if ex['to'] == 'posted':
            if move.state != 'draft':
                raise UserError(_('Only a draft can be posted.'))
            move.action_post()
        elif move.state != 'draft':
            move.button_draft()
        self._trace(move)
        return {'invoice': self._move_row(move)}
