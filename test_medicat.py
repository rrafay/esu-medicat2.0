import argparse
from collections import defaultdict
from datetime import datetime
import json
from pathlib import Path
import sys
import tempfile
import types
import unittest
from unittest.mock import MagicMock, patch
import medicat as m


def record(**updates):
    row = dict(pidm=1, term_code='202630', student_id='P00000001',
               bio_pidm=1, student_pidm=1, last_name='Example', first_name='Test',
               middle_initial=None, sex='F', birth_date=datetime(2000, 2, 3),
               admit_term='202530', full_part='F', street='1 Example St',
               city='Example', state='PA', zip='00000', home_phone=None,
               second_phone=None, email='test@example.invalid', levl='UG', earned_hours=0)
    row.update(updates)
    return row


class Tests(unittest.TestCase):
    def test_field_layout(self):
        values = m.fields(record(), 'FR', datetime(2026, 11, 24))
        self.assertEqual(len(values), 43)
        self.assertEqual(values[14], '02/03/2000')
        self.assertEqual(values[32:36], ['1', '01/01/2025', '3', 'ESU'])
        self.assertEqual(values[42], '11/24/2026')

    def test_reject_bad_data(self):
        for changes in ({'sex':'*'}, {'birth_date':None}, {'last_name':'bad|name'},
                        {'student_pidm':None}, {'admit_term':'invalid'}):
            with self.subTest(changes=changes), self.assertRaises(m.ValidationError):
                m.fields(record(**changes), 'FR', datetime(2026, 11, 24))

    def test_phone_rules(self):
        self.assertEqual(m.phone('000123', True), '123')
        self.assertEqual(m.phone('(570) 555-1234'), '5705551234')
        self.assertEqual(m.phone('**********', True), '')
        with self.assertRaises(m.ValidationError):
            m.phone('bad', True)

    def test_class_rules_and_ambiguity(self):
        rule = dict(levl='UG', from_hours=0, to_hours=29, class_code='FR', attributes=[])
        self.assertEqual(m.class_code(record(), [rule], []), 'FR')
        with self.assertRaises(m.ValidationError):
            m.class_code(record(), [rule, dict(rule, class_code='SO')], [])
        attributed = dict(rule, class_code='SO', attributes=['HON'])
        self.assertEqual(m.class_code(record(), [rule, attributed], [('202630','HON')]), 'SO')
        self.assertEqual(m.class_code(record(), [rule, attributed], [('202730','HON')]), 'FR')

    def export_rows(self, rows, directory):
        connection = MagicMock()
        cursor = connection.cursor.return_value.__enter__.return_value
        cursor.fetchone.return_value = [datetime(2026, 11, 24)]
        names = list(record())
        cursor.description = [(n.upper(),) for n in names]
        cursor.fetchmany.side_effect = [[tuple(r[n] for n in names) for r in rows], []]
        with patch.object(m, 'read_rules', return_value=[]), patch.object(
                m, 'read_attributes', return_value=defaultdict(list)):
            result = m.export(connection, directory, '003320')
        self.assertEqual(cursor.execute.call_args.kwargs['email_type'], 'UNIV')
        return result

    def test_export_format_and_univ(self):
        with tempfile.TemporaryDirectory() as tmp:
            path, stats = self.export_rows([record()], Path(tmp))
            self.assertEqual(stats['records'], 1)
            self.assertTrue(path.read_bytes().endswith(b'\r\n'))
            self.assertEqual(path.read_bytes().count(b'|'), 42)

    def test_duplicate_and_empty_never_publish(self):
        for rows in ([], [record(), record()]):
            with tempfile.TemporaryDirectory() as tmp:
                with self.assertRaises(m.ValidationError):
                    self.export_rows(rows, Path(tmp))
                self.assertFalse((Path(tmp) / 'ESU_MEDICAT.txt').exists())

    def test_uniform_birth_dates_never_publish(self):
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(m.ValidationError):
                self.export_rows([record(), record(pidm=2, student_id='P00000002')], Path(tmp))
            self.assertFalse((Path(tmp) / 'ESU_MEDICAT.txt').exists())

    def job(self, mode, export_error=False, transfer_error=False, email_error=False):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            def fake_export(connection, folder, vpdi, minimum):
                if export_error:
                    raise m.ValidationError('Synthetic validation failure')
                path = folder / 'ESU_MEDICAT.txt'
                path.write_text('synthetic data')
                return path, {'records':1}
            driver = types.SimpleNamespace(makedsn=MagicMock(), connect=MagicMock())
            with patch.dict(sys.modules, {'oracledb':driver}), patch.dict(
                    'os.environ', {'ONESIS_USER':'test', 'ONESIS_PASSWORD':'fake', 'MEDICAT_PASSWORD':'fake'}), patch.object(
                    m, 'export', side_effect=fake_export), patch.object(
                    m, 'transfer', side_effect=RuntimeError('failure') if transfer_error else None) as transfer, patch.object(
                    m, 'notify', side_effect=RuntimeError('failure') if email_error else None) as notify:
                rc = m.run(argparse.Namespace(mode=mode, notify=mode=='upload', min_records=1), root)
            manifest = json.loads(next(root.glob('runs/*/status.json')).read_text())
            result = (rc, manifest, transfer.call_count, notify.call_count,
                      len(list(root.glob('runs/*/ESU_MEDICAT.txt'))), len(list(root.glob('previous/*.txt'))))
            import logging
            logging.shutdown()
            logging.getLogger().handlers.clear()
            return result

    def test_export_only_no_external_delivery(self):
        rc, state, transfers, emails, retained, archives = self.job('export-only')
        self.assertEqual((rc, transfers, emails, retained, archives), (0,0,0,1,0))

    def test_failed_export_no_upload(self):
        self.assertEqual(self.job('upload', export_error=True)[2], 0)

    def test_failed_upload_retains_file(self):
        rc, state, _, _, retained, archives = self.job('upload', transfer_error=True)
        self.assertEqual((rc, state['stage'], retained, archives), (1,'upload_attempted',1,0))

    def test_email_failure_after_success_archives(self):
        rc, state, _, _, retained, archives = self.job('upload', email_error=True)
        self.assertEqual((rc, state['stage'], retained, archives), (2,'archived',0,1))

    def test_host_key_mismatch_rejected(self):
        key = MagicMock()
        key.asbytes.return_value = b'untrusted-key'
        with self.assertRaises(m.ValidationError):
            m.verify_host_key(key)


if __name__ == '__main__':
    unittest.main()
