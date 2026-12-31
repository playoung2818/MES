import os
import unittest
from datetime import datetime
from unittest.mock import patch
from flask import Flask
from app.models import db, SalesOrder, ApprovedSO
from app.routes import bp
from app.tracker_api import classify, cpu_label, disk_label, gpu_label, memory_label


def line(n, item, qty, serials, notes=''):
    return dict(id=n, item=item, quantity=qty, serials=serials, notes=notes, inventory_site='WH01S-NTA')


class ClassifierTests(unittest.TestCase):
    def test_categories(self):
        cases = {'POC-715': 'system', 'Nuvo-9160GC-PoE': 'system', 'i9-14900': 'cpu', 'Core Ultra 7 265': 'cpu',
                 'Jetson-AGX64GB-OrinX1': 'cpu', 'jetson-orin-nx-16gb': 'cpu',
                 'GC-Jetson-NX16G-Orin-Nvidia': 'cpu', 'GC-JETSON-AGX64GB-ORIN-INDUSTRIAL-NVIDIA': 'cpu',
                 'DDR5-16GB-56-SM': 'memory', 'GC-RTX5070Ti-OC-MSI': 'gpu', 'SSD-1TB-TLC-SS-EVO': 'disk',
                 'M.280-SSD-256GB-P44-T5WT-TD2-a': 'disk', 'Win11Pro-ENG64': 'os', 'MezIO-V20': 'mezio',
                 'M.230-BTWIFI-AX210': 'wifi', 'mPCIe-CAN-IPEH-4047': 'can', 'M.2-LTE-7455': 'cellular',
                 'Ant-RP_SMAM-WiFi-108MM': None, 'Ant-SMAM-LTE': None, 'Cbl-W5M-M12A5F-40CM-PK-CANFD-TP': None,
                 'Cblkit-M12-POC-766AWP': None, 'PA-280W-ET3': None}
        for name, expected in cases.items():
            self.assertEqual(classify(name), expected, name)

    def test_labels(self):
        self.assertEqual(gpu_label('GC-RTX5070Ti-OC-MSI'), 'RTX5070Ti')
        self.assertEqual(gpu_label('GC-L4-Nvidia-601'), 'L4')
        self.assertEqual(cpu_label('GC-Jetson-NX16G-Orin-Nvidia'), 'Jetson-NX16G-Orin')
        self.assertEqual(cpu_label('GC-JETSON-AGX64GB-ORIN-INDUSTRIAL-NVIDIA'), 'JETSON-AGX64GB-ORIN-INDUSTRIAL')
        self.assertEqual(cpu_label('i7-12700E'), 'i7-12700E')
        self.assertEqual(disk_label('M.280-SSD-256GB-P44-T5WT-TD2-a'), 'NVME256GB')
        self.assertEqual(disk_label('M.280-SSD-128G-SATA-TLC5WT-TD'), 'SSD128GB')
        self.assertEqual(disk_label('HDD-4TB-54-SE'), 'HDD4TB')
        self.assertEqual(memory_label('DDR4-8GB-WT32-SM'), '8GB')


class TrackerApiTests(unittest.TestCase):
    def setUp(self):
        self.app = Flask('app')
        self.app.config.update(TESTING=True, SECRET_KEY='test', SQLALCHEMY_DATABASE_URI='sqlite:///:memory:')
        db.init_app(self.app)
        self.app.register_blueprint(bp)
        self.context = self.app.app_context()
        self.context.push()
        db.create_all()
        self.client = self.app.test_client()
        self.env = patch.dict(os.environ, {'TRACKER_API_KEY': 'secret'})
        self.env.start()
        db.session.add(ApprovedSO(sales_order='SO-1', items=[], metadata_fields={'ship_date': '2026-12-18'},
                                  workflow_status='released_to_mes', approved_at=datetime.now(), source_present=True))
        db.session.add(SalesOrder(sales_order='SO-1', release_number=1, customer='Globus', customer_po='PO9',
            document_number='WO-2612-0001', pushed_at=datetime(2026, 12, 10), generated_date=datetime(2026, 12, 10),
            items=[line(1, 'POC-712', 2, ['Q1', 'Q2']),
                   line(2, 'DDR5-16GB-56-SM', 4, ['M1', 'M2', 'M3', 'M4']),
                   line(3, 'M.280-SSD-512GB-P44-T5WT-TD2-a', 2, ['NA'], 'Pre-installed in the unit'),
                   line(4, 'GC-RTX5070Ti-OC-MSI', 2, ['G1', 'G2']),
                   line(5, 'M.230-BTWIFI-AX210', 2, ['W1', 'W2']),
                   line(6, 'Win11Pro-ENG64', 2, ['K1', 'K2']),
                   line(7, 'Shipping Charge', 1, []),
                   line(8, 'PA-120W-OW', 2, ['NA'])]))
        db.session.commit()

    def tearDown(self):
        self.env.stop()
        db.session.remove()
        db.drop_all()
        self.context.pop()

    def get(self, url, key='secret'):
        return self.client.get(url, headers={'X-API-Key': key} if key else {})

    def test_requires_api_key(self):
        self.assertEqual(self.get('/api/tracker/workorders', key=None).status_code, 401)
        self.assertEqual(self.get('/api/tracker/workorders', key='wrong').status_code, 401)
        with patch.dict(os.environ, {'TRACKER_API_KEY': ''}):
            self.assertEqual(self.get('/api/tracker/workorders').status_code, 503)

    def test_entry_maps_tracker_form(self):
        data = self.get('/api/tracker/workorders/WO-2612-0001').get_json()
        self.assertEqual(data['workorder_number'], 'WO-2612-0001')
        self.assertEqual(data['customer_name'], 'Globus')
        self.assertEqual(data['lead_time'], '2026-12-18')
        self.assertEqual(data['lead_time_display'], '12/18/2026')
        self.assertEqual(data['product_model'], 'POC-712')
        self.assertEqual(data['chassis_serial_number'], 'Q1, Q2')
        self.assertEqual(data['memory'], '16GBX2')
        self.assertEqual(data['gpu'], 'RTX5070TiX1')
        self.assertEqual(data['disk'], 'NVME512GBX1')
        self.assertEqual(data['installation_os_name'], 'Win11Pro-ENG64')
        self.assertTrue(data['including_wifi'] and data['wifi_installation'])
        self.assertFalse(data['including_can'] or data['including_4g5g'])
        self.assertTrue(data['disk_preinstalled'])
        self.assertTrue(data['memory_installation'] and data['gpu_installation'])
        self.assertFalse(data['cpu_installation'])
        self.assertEqual(data['tags'], 'GPU-RTX5070Ti|NVME512GB|WIFI')
        self.assertEqual(data['unclassified_items'], ['PA-120W-OW'])
        self.assertEqual(data['warnings'], [])

    def test_uneven_quantities_and_placeholder_dates_warn(self):
        db.session.get(ApprovedSO, 'SO-1').metadata_fields = {'ship_date': '2027-07-04'}
        wo = SalesOrder.query.one()
        wo.items = [line(1, 'POC-712', 2, ['Q1']), line(2, 'DDR5-16GB-56-SM', 3, ['NA'])]
        db.session.commit()
        data = self.get('/api/tracker/workorders/WO-2612-0001').get_json()
        self.assertIsNone(data['lead_time'])
        self.assertEqual(data['memory'], '16GBX3(total)')
        self.assertEqual(len(data['warnings']), 3)

    def test_same_label_part_numbers_are_combined_before_dividing(self):
        wo = SalesOrder.query.one()
        wo.items = [line(1, 'POC-545', 8, [f'Q{n}' for n in range(8)]),
                    line(2, 'M.280-SSD-2TB-PCIe44-T5WT-TD2-a', 2, ['A', 'B']),
                    line(3, 'M.280-SSD-2TB-PCIe44-TLC5WT-TD', 6, list('CDEFGH'))]
        db.session.commit()
        data = self.get('/api/tracker/workorders/WO-2612-0001').get_json()
        self.assertEqual(data['disk'], 'NVME2TBX1')
        self.assertEqual(data['warnings'], [])

    def test_missing_and_list_filters(self):
        self.assertEqual(self.get('/api/tracker/workorders/WO-NOPE').status_code, 404)
        self.assertEqual(self.get('/api/tracker/workorders').get_json()['count'], 1)
        self.assertEqual(self.get('/api/tracker/workorders?since=2026-12-11').get_json()['count'], 0)
        self.assertEqual(self.get('/api/tracker/workorders?sales_order=SO-2').get_json()['count'], 0)
        self.assertEqual(self.get('/api/tracker/workorders?since=bad').status_code, 400)


if __name__ == '__main__':
    unittest.main()
