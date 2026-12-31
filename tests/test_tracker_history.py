import json
import os
import tempfile
import unittest
from datetime import date
from unittest.mock import patch

from app import tracker_history
from app.tracker_history import (customer_match, find_customized, load_history, name_related, parse_history,
                                 so_key, sync_history)

QUERY = '''<table><tr><td>Daniel K</td><td>0</td><td>0</td><td>0</td><td>0</td><td>0</td><td>0</td><td>0</td>
<td>0</td><td>0</td><td>0</td><td>0</td><td>0</td><td>0</td><td>0</td><td>672.0</td></tr></table>
<table><tr><td> 14423 </td><td> SO-20251241 </td><td> Boston Scientific </td>
<td> N9006DE-PoE-UL-i9IC-DS-BS01-25 </td><td> P2900541 </td><td> 09/29 17:19 </td><td> 09/30 11:50 </td>
<td> Neena Jacob </td><td> 09/30 11:50 </td><td> Dennis Hu </td><td> 09/30 12:56 </td><td> 9.0 </td>
<td><a href="/ViewReport/SO-20251241/P2900541">x</a></td></tr></table>'''


def model(pn, **extra):
    return dict(dict(pn=pn, customized=True, bios='B', mb_prefix='M', sop=f'{pn}.pdf', flags='SOP'), **extra)


CUSTOMIZED = {m['pn'].casefold(): m for m in [
    model('N9006DE-PoE-UL-i9IC-DS-BS01-25'), model('SER-19334-005'), model('SER-19334-022'),
    model('NRU-220S-JAO64G'), model('Nuvo-9160GC-i7HC-MM02')]}


class MatchingTests(unittest.TestCase):
    def test_parse_skips_score_table(self):
        self.assertEqual(parse_history(QUERY), [[14423, 'SO-20251241', 'Boston Scientific',
                                                 'N9006DE-PoE-UL-i9IC-DS-BS01-25']])

    def test_customer_match(self):
        self.assertEqual(customer_match('Boston Scientific', 'Boston Scientific (CC)'), 2)
        self.assertEqual(customer_match('Aerflite Canada Inc.', 'AERFLITE CANADA INC'), 2)
        self.assertEqual(customer_match('Celestica LLC', 'Celestica LLC - Monterrey'), 2)
        self.assertEqual(customer_match('FireFly Automatix, Inc.', 'FireFly Robotics Inc.'), 1)
        self.assertEqual(customer_match('Boston Scientific', 'Inficon Inc.'), 0)
        self.assertEqual(customer_match('', 'Inficon Inc.'), 0)

    def test_name_related_handles_nuvo_short_form(self):
        self.assertTrue(name_related('N9006DE-PoE-UL-i9IC-DS-BS01-25', ['Nuvo-9006DE-PoE-UL']))
        self.assertTrue(name_related('Nuvo-9160GC-i7HC-MM02', ['Nuvo-9160GC']))
        self.assertFalse(name_related('SER-19334-005', ['CS-RM44-601']))

    def test_so_key_strips_release_suffix(self):
        self.assertEqual(so_key('SO-20261112(P2F)'), 'SO-20261112')

    def test_boston_base_item_gets_customized_model(self):
        rows = [[1, 'SO-1', 'Boston Scientific', 'N9006DE-PoE-UL-i9IC-DS-BS01-25'],
                [2, 'SO-2', 'Boston Scientific (CC)', 'N9006DE-PoE-UL-i9IC-DS-BS01-25']]
        found = find_customized('SO-9', 'Boston Scientific', ['Nuvo-9006DE-PoE-UL', 'DDR5'], rows, CUSTOMIZED, {})
        self.assertEqual([(m['pn'], m['level'], m['count'], m['last_wo']) for m in found],
                         [('N9006DE-PoE-UL-i9IC-DS-BS01-25', 'strong', 2, 'SO-2')])
        self.assertEqual(found[0]['sop'], 'N9006DE-PoE-UL-i9IC-DS-BS01-25.pdf')

    def test_unrelated_name_found_through_past_mes_items_most_recent_first(self):
        rows = [[5, 'SO-1', 'Aerflite Canada Inc.', 'SER-19334-005'],
                [9, 'SO-2(P2F)', 'Aerflite Canada Inc', 'SER-19334-022']]
        past = {'SO-1': ['CS-RM44-601'], 'SO-2': ['CS-RM44-601']}
        found = find_customized('SO-9', 'Aerflite Canada Inc.', ['CS-RM44-601'], rows, CUSTOMIZED, past)
        self.assertEqual([m['pn'] for m in found], ['SER-19334-022', 'SER-19334-005'])
        self.assertEqual(found[0]['base_items'], ['CS-RM44-601'])

    def test_other_product_is_only_a_customer_note(self):
        rows = [[1, 'SO-1', 'Boston Scientific', 'N9006DE-PoE-UL-i9IC-DS-BS01-25']]
        found = find_customized('SO-9', 'Boston Scientific', ['POC-610'], rows, CUSTOMIZED, {'SO-1': ['Nuvo-9006DE-PoE-UL']})
        self.assertEqual(found[0]['level'], 'customer')

    def test_other_customer_and_shared_models_are_ignored(self):
        rows = [[1, 'SO-1', 'Monteris Medical', 'Nuvo-9160GC-i7HC-MM02']]
        rows += [[10 + i, f'SO-{10 + i}', name, 'NRU-220S-JAO64G']
                 for i, name in enumerate(['Aeva', 'Coast', 'Deep Sky', 'Harvest Moon'])]
        self.assertEqual(find_customized('SO-9', 'Aerflite Canada', ['Nuvo-9160GC'], rows, CUSTOMIZED, {}), [])
        self.assertEqual(find_customized('SO-9', 'Aeva Inc.', ['NRU-220S'], rows, CUSTOMIZED, {}), [])

    def test_same_so_already_pushed_comes_first(self):
        rows = [[1, 'SO-9(P2F)', 'Old name', 'SER-19334-005'], [2, 'SO-3', 'Aerflite Canada', 'SER-19334-022']]
        found = find_customized('SO-9', 'Aerflite Canada', ['CS-RM44-601'], rows, CUSTOMIZED, {'SO-3': ['CS-RM44-601']})
        self.assertEqual([(m['pn'], m['level']) for m in found], [('SER-19334-005', 'same_so'), ('SER-19334-022', 'strong')])


class SyncTests(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        self.path = os.path.join(self.dir.name, 'tracker_history.json')

    def test_full_then_incremental_merge(self):
        pages = []

        def session(email, password):
            def get(path, timeout=None):
                pages.append(path)
                return '', QUERY
            return get

        with patch('app.tracker_history.tracker_session', session):
            sync_history(self.path, ('me', 'pw'), today=date(2026, 12, 30))
            data = load_history(self.path)
            data['rows'].append([1, 'SO-OLD', 'Old', 'POC-712'])
            with open(self.path, 'w') as fh:
                json.dump(data, fh)
            sync_history(self.path, ('me', 'pw'), today=date(2026, 12, 31))
        self.assertIn('startdate=2015-01-01', pages[0])
        self.assertIn('startdate=2026-12-27', pages[1])  # synced day minus OVERLAP_DAYS
        self.assertEqual([r[0] for r in load_history(self.path)['rows']], [1, 14423])

    def test_missing_file_starts_background_build(self):
        with patch('app.tracker_history.threading.Thread') as thread:
            tracker_history._state.update(running=False, error=None)
            data, status = tracker_history.ensure_history(self.path, ('me', 'pw'))
        self.addCleanup(tracker_history._state.update, running=False, error=None)
        self.assertEqual((data, status), (None, 'building'))
        thread.return_value.start.assert_called_once()
        self.assertEqual(tracker_history.ensure_history(self.path, None)[1], 'no_login')


if __name__ == '__main__':
    unittest.main()
