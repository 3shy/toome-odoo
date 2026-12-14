# Toome Connector for Odoo

Connect Odoo to [Toome](https://toome.cloud) — AI customer service and WhatsApp automation.

Branches follow Odoo series: `18.0` targets Odoo 18 (Community and Enterprise, self-hosted or Odoo.sh).
Odoo Online (SaaS) does not allow installing third-party Python modules.

## Features
- **One-click connection** — Settings → Toome → *Connect to Toome*. No API user or API key to create by hand.
- **Daily employee report on WhatsApp** — Toome sends each employee a card for the previous day:
  company logo and name, job title, first check-in / last check-out, newly assigned tasks, open tasks (overdue ones marked), approved time off.
- **Team summary for managers** — each manager (the employee's *Manager* field) can get one message a day
  covering the whole team: who checked in and when, who did not, tasks, and who is on time off. Employees are grouped by company when the team works in more than one.
- **Reports on request** — ask Toome for any day: a manager gets their own team, an HR manager or administrator gets everyone
  in their companies, an employee gets their own day. A company's name narrows the report to it and its branches.
- **Task messages on WhatsApp** (optional) — a task was assigned to you, is due tomorrow, was completed or got a comment.
  Each kind is switched on separately in Toome, and nobody is messaged about their own action.
- Attendance, Time Off and Project are optional: when a module is not installed its part is simply empty.

## Privacy and security
- Toome receives a private token; Odoo stores only its SHA-256 hash. Disconnect anytime from Settings.
- For reports, the token opens only the read-only `/toome/v1/*` endpoints, each returning a fixed list of fields
  (employee name, job title, manager, mobile, attendance times, task names, approved time off, company logo).
  Reports write nothing to Odoo. Salaries, accounting and other data are never exposed.
- Task messages are recorded in Odoo only while the account has them switched on in Toome. Toome receives the person's name
  and mobile, who did it, the task name, project, deadline and the first 150 characters of a comment. Records are deleted after 90 days.
- The Toome assistant uses `/toome/v1/x/<action>`: a fixed list of actions, run as the asking person's own Odoo user and rights.
  The employee's *Manager* in Odoo can also ask for what the team summary already sends them (attendance, approved time off, project tasks).
  Personal to-dos are never part of a team report.
  Changes need that person's confirmation, touch one record at a time and never delete. An administrator can pause it in Settings.

## Installation
1. Copy `toome_connector` into your addons path and restart Odoo.
2. Apps → Update Apps List → install **Toome Connector**.
3. Settings → Toome → **Connect to Toome**, sign in to Toome and approve.

## Endpoints (token required)
| Method | Path | Returns |
|---|---|---|
| GET | `/toome/v1/ping` | Odoo version, installed modules, companies, employee count |
| GET | `/toome/v1/daily_report?date=YYYY-MM-DD[&company_id=N]` | one entry per employee, plus their managers |
| GET | `/toome/v1/company/<id>/logo` | company logo |
| POST | `/toome/v1/task_events` | waiting task messages; Toome confirms the ones it took |

## License
LGPL-3
