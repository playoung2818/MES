import unittest
from unittest.mock import patch
from flask import Flask
from app import tracker_models
from app.models import db
from app.routes import bp
from app.tracker_models import merge, parse_customized, parse_datalist

REGISTER = '''<input id="pn" list="id_datalist" name="pn"><datalist id="id_datalist">
<option value="POC-712"><option value="Nuvo-9002E-IFCN-CF1"><option value="POC-712">
<option value="A &amp; B"></datalist><select><option value="not-a-model"></select>'''
CUSTOMIZED = '''<table><thead><tr><th>Production</th></tr></thead><tbody>
<tr><td> Nuvo-9002E-IFCN-CF1</td><td> NV9KA005.Build250114</td><td> BNV90020 EC900202</td>
<td> SF019_A_Nuvo-9006E-Inficon_V1.8.pdf</td><td>  BIOS SOP <span>Chassis</span></td></tr>
<tr><td> POC-715-CGN1</td><td> POC7A003</td><td> UC071500</td><td> ToDo</td><td> </td></tr>
</tbody></table>'''


class ParseTests(unittest.TestCase):
    def test_datalist_only_and_deduplicated(self):
        self.assertEqual(parse_datalist(REGISTER), ['POC-712', 'Nuvo-9002E-IFCN-CF1', 'A & B'])

    def test_customized_rows(self):
        rows = parse_customized(CUSTOMIZED)
        self.assertEqual(rows[0], dict(pn='Nuvo-9002E-IFCN-CF1', bios='NV9KA005.Build250114',
                                       mb_prefix='BNV90020 EC900202', sop='SF019_A_Nuvo-9006E-Inficon_V1.8.pdf',
                                       flags='BIOS SOP Chassis'))
        self.assertEqual(rows[1]['sop'], '')  # "ToDo" is not a file

    def test_merge_marks_customized_and_keeps_extra(self):
        models = merge(parse_datalist(REGISTER), parse_customized(CUSTOMIZED))
        by = {m['pn']: m for m in models}
        self.assertFalse(by['POC-712']['customized'])
        self.assertTrue(by['Nuvo-9002E-IFCN-CF1']['customized'])
        self.assertTrue(by['POC-715-CGN1']['customized'])  # only on /customized, still suggested
        self.assertEqual(len(models), 4)


class EndpointTests(unittest.TestCase):
    def setUp(self):
        tracker_models._cache.update(models=None, fetched_at=0.0)
        self.addCleanup(tracker_models._cache.update, models=None, fetched_at=0.0)
        self.app = Flask('app')
        self.app.config.update(TESTING=True, SECRET_KEY='t', SQLALCHEMY_DATABASE_URI='sqlite:///:memory:')
        db.init_app(self.app)
        self.app.register_blueprint(bp)
        self.client = self.app.test_client()

    def test_no_login_reports_error(self):
        with patch.dict('os.environ', {'TRACKER_EMAIL': '', 'TRACKER_PASSWORD': ''}):
            body = self.client.get('/tracker/models').get_json()
        self.assertFalse(body['ok'])
        self.assertIn('TRACKER_EMAIL', body['error'])

    def test_fetch_is_cached_and_stale_list_kept_on_failure(self):
        models = [dict(pn='POC-712', customized=False, bios='', mb_prefix='', sop='', flags='')]
        with patch.dict('os.environ', {'TRACKER_EMAIL': 'me@x.com', 'TRACKER_PASSWORD': 'pw'}), \
             patch('app.tracker_models.fetch_models', return_value=models) as fetch:
            self.assertEqual(self.client.get('/tracker/models').get_json()['models'], models)
            self.client.get('/tracker/models')
            fetch.assert_called_once_with('me@x.com', 'pw')
            fetch.side_effect = OSError('down')
            body = self.client.get('/tracker/models?refresh=1').get_json()
        self.assertTrue(body['ok'])
        self.assertEqual(body['models'], models)
        self.assertIn('Could not reach', body['error'])


if __name__ == '__main__':
    unittest.main()
