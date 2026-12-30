import io
import json
import unittest
import urllib.error
from datetime import datetime
from unittest.mock import patch
from flask import Flask
from app.models import db, SalesOrder, ApprovedSO
from app.routes import bp
from app.tracker_push import build_payload, form_defaults, form_values


def line(n, item, qty, serials, notes=''):
    return dict(id=n, item=item, quantity=qty, serials=serials, notes=notes, inventory_site='WH01S-NTA')


class FakeResponse(io.BytesIO):
    status = 201

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


class TrackerPushTests(unittest.TestCase):
    def setUp(self):
        self.env = patch.dict('os.environ', {'TRACKER_EMAIL': 'me@x.com', 'TRACKER_PASSWORD': 'pw'})
        self.env.start()
        self.addCleanup(self.env.stop)
        self.app = Flask('app')
        self.app.config.update(TESTING=True, SECRET_KEY='test', SQLALCHEMY_DATABASE_URI='sqlite:///:memory:')
        db.init_app(self.app)
        self.app.register_blueprint(bp)
        self.context = self.app.app_context()
        self.context.push()
        db.create_all()
        self.client = self.app.test_client()
        db.session.add(ApprovedSO(sales_order='SO-1', items=[], metadata_fields={'ship_date': '2026-12-18'},
                                  workflow_status='released_to_mes', approved_at=datetime.now(), source_present=True))
        db.session.add(SalesOrder(id='wo1', sales_order='SO-1', release_number=1, customer='Globus',
            document_number='WO-2612-0001', pushed_at=datetime(2026, 12, 10),
            items=[line(1, 'POC-712', 2, ['Q1', 'Q2']), line(2, 'DDR5-16GB-56-SM', 4, ['M1', 'M2', 'M3', 'M4']),
                   line(3, 'M.230-BTWIFI-AX210', 2, ['W1', 'W2'])]))
        db.session.commit()
        with self.client.session_transaction() as s:
            s['planning_csrf'] = 'tok'

    def tearDown(self):
        db.session.remove()
        db.drop_all()
        self.context.pop()

    def form(self, **extra):
        page = self.client.get('/generated/wo/wo1/tracker')
        self.assertEqual(page.status_code, 200)
        data = dict(csrf_token='tok', wo='SO-1', customers='Globus', pn='POC-712', csn='Q1\nQ2\n\n',
                    memorysize='16GBX2', ldtime='2026-12-18', memoryinstall='on', wifiinstall='on',
                    withwifi='on', withSIM='on')
        data.update(extra)
        return data

    def test_defaults_come_from_wo(self):
        from app.tracker_api import tracker_entry
        order, approval = SalesOrder.query.one(), db.session.get(ApprovedSO, 'SO-1')
        v = form_defaults(tracker_entry(order, approval), order, approval)
        self.assertEqual((v['wo'], v['customers'], v['pn'], v['csn'], v['memorysize'], v['ldtime']),
                         ('SO-1', 'Globus', 'POC-712', 'Q1\nQ2', '16GBX2', '2026-12-18'))
        self.assertTrue(v['withwifi'] and v['memoryinstall'])
        self.assertFalse(v['withSIM'] or v['packgo'] or v['cpuinstall'])

    def test_first_line_and_lead_time_copied_as_is(self):
        db.session.get(ApprovedSO, 'SO-1').metadata_fields = {'ship_date': '2027-12-31'}
        order = SalesOrder.query.one()
        order.items = [line(1, 'XYZ-100', 1, ['S1', '', 'S1', 'S2']), line(2, 'POC-712', 1, ['Q1'])]
        db.session.commit()
        page = self.client.get('/generated/wo/wo1/tracker').get_data(as_text=True)
        self.assertIn('value="XYZ-100"', page)
        self.assertIn('S1\nS2</textarea>', page)
        self.assertIn('value="2027-12-31"', page)
        self.assertIn('value="Globus"', page)
        self.assertNotIn('placeholder; lead time left blank', page)

    def test_payload_omits_blanks_and_checks_rules(self):
        from werkzeug.datastructures import MultiDict
        payload, errors = build_payload(form_values(MultiDict(dict(
            wo='W', customers='C', pn='P', csn='A\nA\nB', cpuinstall='on', osinstall='x' * 41, ldtime='12/18'))))
        self.assertEqual(payload['csn'], ['A', 'B'])
        self.assertNotIn('gpu', payload)
        self.assertIs(payload['cpuinstall'], True)
        self.assertIs(payload['packgo'], False)
        self.assertEqual(set(errors), {'cputype', 'osinstall', 'ldtime'})

    def test_doc_items_end_marker(self):
        from app.tracker_push import with_end_marker
        self.assertEqual(with_end_marker('GPU-RTX4080|WIFI'), 'GPU-RTX4080|WIFI|End of Part')
        self.assertEqual(with_end_marker('A|End of Part|'), 'A|End of Part')  # never doubled
        self.assertEqual(with_end_marker(' A | |B '), 'A|B|End of Part')
        self.assertEqual(with_end_marker(''), 'End of Part')
        page = self.client.get('/generated/wo/wo1/tracker').get_data(as_text=True)
        self.assertIn('value="POC-712x2|DDR5-16GB-56-SMx4|M.230-BTWIFI-AX210x2|End of Part"', page)

    def test_doc_items_match_word_picking_rows(self):
        from app.tracker_push import doc_items_from_wo
        order = SalesOrder.query.one()
        order.items = [line(1, 'PB-9250J-SA', 1, ['Q3700391']), line(2, 'PA-480W-DIN', '1', ['SC200U4698']),
                       line(3, 'Cbl-PC-OW3-180CM1', 1, ['NA']), line(4, 'Removed', 0, [])]
        self.assertEqual(doc_items_from_wo(order), 'PB-9250J-SAx1|PA-480W-DINx1|Cbl-PC-OW3-180CM1x1|End of Part')

    def test_csrf_required(self):
        self.assertEqual(self.client.post('/generated/wo/wo1/tracker', data=self.form(csrf_token='bad')).status_code, 403)

    def test_local_errors_do_not_call_tracker(self):
        with patch('app.tracker_push.urllib.request.urlopen') as urlopen:
            r = self.client.post('/generated/wo/wo1/tracker', data=self.form(pn='POC-712, POC-715'))
        urlopen.assert_not_called()
        self.assertEqual(r.status_code, 400)
        self.assertIn(b'Only one product model', r.data)

    def test_success_sends_basic_auth_and_redirects(self):
        body = json.dumps({'ok': True, 'message': '2 work order(s) created.',
                           'workorders': [{'id': 7, 'wo': 'WO-2612-0001', 'csn': 'Q1'},
                                          {'id': 8, 'wo': 'WO-2612-0001', 'csn': 'Q2'}]}).encode()
        with patch('app.tracker_push.urllib.request.urlopen', return_value=FakeResponse(body)) as urlopen:
            r = self.client.post('/generated/wo/wo1/tracker', data=self.form())
        req = urlopen.call_args[0][0]
        sent = json.loads(req.data)
        self.assertEqual(req.get_header('Authorization'), 'Basic bWVAeC5jb206cHc=')
        self.assertEqual(sent['csn'], ['Q1', 'Q2'])
        self.assertTrue(sent['withSIM'] and sent['memoryinstall'])
        self.assertNotIn('operator', sent)
        self.assertEqual(sent['doc_items'], 'End of Part')
        self.assertEqual(r.status_code, 302)
        with self.client.session_transaction() as s:
            self.assertIn('7, 8', s['_flashes'][0][1])

    def test_pn_field_has_tracker_model_picker(self):
        page = self.client.get('/generated/wo/wo1/tracker').get_data(as_text=True)
        self.assertIn('list="pn-models"', page)
        self.assertIn('data-models-url="/tracker/models"', page)
        self.assertIn('tracker-pn.js', page)
        self.assertIn('value="POC-712"', page)

    def test_no_login_section_on_page(self):
        page = self.client.get('/generated/wo/wo1/tracker').get_data(as_text=True)
        self.assertNotIn('Tracker login', page)
        self.assertNotIn('password', page.lower())
        self.assertNotIn('me@x.com', page)

    def test_push_disabled_without_env_login(self):
        with patch.dict('os.environ', {'TRACKER_PASSWORD': ''}), \
             patch('app.tracker_push.urllib.request.urlopen') as urlopen:
            page = self.client.get('/generated/wo/wo1/tracker').get_data(as_text=True)
            self.assertIn('Push is disabled', page)
            r = self.client.post('/generated/wo/wo1/tracker', data=self.form())
        urlopen.assert_not_called()
        self.assertEqual(r.status_code, 503)

    def test_tracker_validation_errors_shown(self):
        body = json.dumps({'ok': False, 'message': 'Validation failed. No work order was created.',
                           'errors': {'csn': ['Same WO# with same CSN#'], 'pn': ["Doesn't find this PN in database."]}})
        err = urllib.error.HTTPError('u', 400, 'Bad', {}, io.BytesIO(body.encode()))
        with patch('app.tracker_push.urllib.request.urlopen', side_effect=err):
            r = self.client.post('/generated/wo/wo1/tracker', data=self.form())
        self.assertEqual(r.status_code, 400)
        self.assertIn(b'Same WO# with same CSN#', r.data)
        self.assertIn(b'PN in database', r.data)

    def test_unreachable_tracker(self):
        with patch('app.tracker_push.urllib.request.urlopen', side_effect=urllib.error.URLError('refused')):
            r = self.client.post('/generated/wo/wo1/tracker', data=self.form())
        self.assertEqual(r.status_code, 502)
        self.assertIn(b'Could not reach', r.data)


if __name__ == '__main__':
    unittest.main()
