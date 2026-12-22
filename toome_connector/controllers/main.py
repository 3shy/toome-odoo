"""HTTP endpoints.

/toome/connected          browser lands here after approving on Toome (admin session)
/toome/v1/register        Toome -> Odoo, once, with the one-time state + the new token
/toome/v1/ping            token check + Odoo version / installed modules / counts
/toome/v1/daily_report    one card's worth of data per employee for a given day
/toome/v1/company/<id>/logo   company logo bytes (cached by Toome)
/toome/v1/task_events     waiting task messages (assigned / due / done / comment); Toome confirms what it took
/toome/v1/x/<action>      assistant: one action from a fixed list, run as the asking person's Odoo user
/toome/v1/people          internal users (name, login, work contact, manager, tags, access names): welcome messages and roles

Databases: public routes resolve the database by Odoo's dbfilter (or the only
database). With several databases, run Odoo with a dbfilter per hostname.
"""
import base64
import json
import logging
from datetime import date, datetime, timedelta

from odoo import http
from odoo.http import request
from odoo.tools.mimetypes import guess_mimetype

_logger = logging.getLogger(__name__)


def _json(data, status=200):
    return request.make_json_response(data, status=status)


def _bearer():
    header = request.httprequest.headers.get('Authorization', '')
    return header[7:].strip() if header.lower().startswith('bearer ') else ''


class ToomeController(http.Controller):

    def _authorized(self):
        return request.env['toome.link'].sudo().check_token(_bearer())

    @http.route('/toome/connected', type='http', auth='user', methods=['GET'])
    def connected(self, **kw):
        return request.redirect('/odoo/settings#toome_connector')

    @http.route('/toome/v1/register', type='http', auth='public', methods=['POST'], csrf=False, save_session=False)
    def register(self, **kw):
        try:
            body = json.loads(request.httprequest.get_data() or b'{}')
        except ValueError:
            return _json({'ok': False, 'error': 'bad_json'}, 400)
        link = request.env['toome.link'].sudo()
        ok, error = link.register(body.get('state'), body.get('token'), body.get('account_name'))
        if not ok:
            _logger.warning('Toome register refused: %s', error)
            return _json({'ok': False, 'error': error}, 403)
        _logger.info('Toome connected (account: %s)', body.get('account_name'))
        return _json({'ok': True, **link.info()})

    @http.route('/toome/v1/ping', type='http', auth='public', methods=['GET'], csrf=False, save_session=False)
    def ping(self, **kw):
        if not self._authorized():
            return _json({'ok': False, 'error': 'unauthorized'}, 401)
        return _json({'ok': True, **request.env['toome.link'].sudo().info()})

    @http.route('/toome/v1/daily_report', type='http', auth='public', methods=['GET'], csrf=False, save_session=False)
    def daily_report(self, date=None, company_id=None, **kw):
        if not self._authorized():
            return _json({'ok': False, 'error': 'unauthorized'}, 401)
        try:
            day = datetime.strptime(date, '%Y-%m-%d').date() if date else _yesterday()
        except ValueError:
            return _json({'ok': False, 'error': 'bad_date'}, 400)
        try:
            cid = int(company_id) if company_id else None
        except ValueError:
            return _json({'ok': False, 'error': 'bad_company'}, 400)
        data = request.env['toome.link'].sudo().daily_report(day, cid)
        return _json({'ok': True, **data})

    @http.route('/toome/v1/company/<int:company_id>/logo', type='http', auth='public', methods=['GET'], csrf=False, save_session=False)
    def company_logo(self, company_id, **kw):
        if not self._authorized():
            return _json({'ok': False, 'error': 'unauthorized'}, 401)
        company = request.env['res.company'].sudo().browse(company_id).exists()
        if not company or not company.logo:
            return _json({'ok': False, 'error': 'no_logo'}, 404)
        raw = base64.b64decode(company.logo)
        return request.make_response(raw, headers=[
            ('Content-Type', guess_mimetype(raw, default='image/png')),
            ('Cache-Control', 'no-store'),
        ])

    @http.route('/toome/v1/task_events', type='http', auth='public', methods=['POST'], csrf=False, save_session=False)
    def task_events(self, **kw):
        if not self._authorized():
            return _json({'ok': False, 'error': 'unauthorized'}, 401)
        try:
            body = json.loads(request.httprequest.get_data() or b'{}')
        except ValueError:
            body = None
        if not isinstance(body, dict):
            return _json({'ok': False, 'error': 'bad_json'}, 400)
        kinds = [k for k in body.get('kinds') or [] if isinstance(k, str)]
        ack = [i for i in body.get('ack') or [] if type(i) is int][:500]
        return _json({'ok': True, **request.env['toome.event'].sudo().collect(kinds, ack)})

    @http.route('/toome/v1/people', type='http', auth='public', methods=['GET'], csrf=False, save_session=False)
    def people(self, since=None, catalog=None, **kw):
        if not self._authorized():
            return _json({'ok': False, 'error': 'unauthorized'}, 401)
        try:
            when = datetime.strptime(since, '%Y-%m-%d %H:%M:%S') if since else None
        except ValueError:
            return _json({'ok': False, 'error': 'bad_date'}, 400)
        return _json({'ok': True, **request.env['toome.link'].sudo().people(since=when, catalog=catalog == '1')})

    @http.route('/toome/v1/x/<string:action>', type='http', auth='public', methods=['POST'], csrf=False, save_session=False)
    def assistant_action(self, action, **kw):
        if not self._authorized():
            return _json({'ok': False, 'error': 'unauthorized'}, 401)
        try:
            body = json.loads(request.httprequest.get_data() or b'{}')
        except ValueError:
            return _json({'ok': False, 'error': 'bad_json'}, 400)
        if not isinstance(body, dict):
            return _json({'ok': False, 'error': 'bad_json'}, 400)
        ident = body.get('as') if isinstance(body.get('as'), dict) else {}
        # a raw user id is only trusted from an Odoo session, never from Toome
        ident = {k: v for k, v in ident.items() if k in ('email', 'phone') and isinstance(v, str)}
        res = request.env['toome.assistant'].sudo().run(action, ident, body.get('args'))
        if res.get('ok'):
            return _json(res)
        status = {'unknown_action': 404, 'unknown_user': 404, 'forbidden': 403, 'assistant_disabled': 423}.get(res.get('error'), 400)
        _logger.info('Toome assistant action %s refused: %s', action, res.get('error'))
        return _json(res, status)


def _yesterday():
    return date.today() - timedelta(days=1)
