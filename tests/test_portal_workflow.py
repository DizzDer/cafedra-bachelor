import base64
import hashlib
import io
import json
import sys
import tempfile
import threading
import unittest
import zipfile
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import office
import portal_workflow as workflow


class WorkflowError(Exception):
    pass


class WorkflowTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.core = SimpleNamespace(DATA=Path(self.temp.name), LOCK=threading.RLock(),
                                    ValidationError=WorkflowError,
                                    now=lambda: datetime.now(timezone.utc).isoformat(timespec='microseconds'))
        workflow.init(self.core)
        self.ident = 'test-document'
        self.snapshot = {'kind': 'protocol', 'title': 'Тестовый протокол', 'language': 'ru',
                         'organization': {'university_ru': 'Тестовый университет', 'university_kk': 'Тест университеті'},
                         'profile': {**office.PROFILE, 'chair': 'Төраға А.Б.', 'members': 'Мүше В.Г.', 'secretary': 'Хатшы Д.Е.'},
                         'values': {key: '' for key in office.PROTOCOL_FIELDS}}
        self.snapshot['values'].update(number='1', date='2026-11-22', start='10:00', end='10:20',
                                       student='Тест Студент', program='Тест', topic='Тест тақырып',
                                       degree='Бакалавр', grade='A', decision='Тест шешім')
        with office.db(self.core) as c:
            c.execute('INSERT INTO forms VALUES (?,?,?,?,?)',
                      (self.ident, 'protocol', self.snapshot['title'], self.core.now(), json.dumps(self.snapshot)))
        self.signers = [{'role': 'Председатель', 'name': 'Төраға А.Б.'}, {'role': 'Секретарь', 'name': 'Хатшы Д.Е.'}]

    def tearDown(self):
        self.temp.cleanup()

    def current(self):
        return workflow.state(self.core)['documents'][0]

    def action(self, action, **extra):
        data = {'action': action, 'actor': 'Ответственный Оператор', 'expected_revision': self.current()['revision'], **extra}
        return workflow.transition(self.core, self.ident, data)['document']

    def submit(self):
        return self.action('submit', signers=self.signers)

    def ready(self):
        self.submit()
        self.action('approve', signer_index=0)
        return self.action('approve', signer_index=1)

    def test_complete_internal_approval_and_paper_record_never_becomes_eds(self):
        self.assertEqual(self.current()['status'], 'draft')
        self.submit()
        first = self.action('approve', signer_index=0)
        self.assertEqual(first['status'], 'in_review')
        self.assertEqual(first['signers'][0]['acknowledgement_type'], 'operator_recorded')
        ready = self.action('approve', signer_index=1)
        self.assertEqual(ready['status'], 'ready_to_sign')
        final = self.action('record_paper', confirmed=True, paper_reference='Оригинал № 12, папка ГАК')
        self.assertEqual(final['status'], 'paper_recorded')
        self.assertFalse(final['signature_verified'])
        self.assertTrue(workflow.verify_audit(self.core, self.ident)['ok'])
        self.assertFalse(workflow.state(self.core)['capabilities']['qualified_signature'])

    def test_packet_contains_exact_immutable_docx_and_snapshot_hashes(self):
        self.submit()
        packet = workflow.packet(self.core, self.ident)
        document = base64.b64decode(packet['artifact']['content_base64'])
        self.assertEqual(hashlib.sha256(document).hexdigest(), packet['artifact']['sha256'])
        with zipfile.ZipFile(io.BytesIO(document)) as z:
            self.assertIsNone(z.testzip())
            self.assertIn('Тест Студент'.encode(), z.read('word/document.xml'))
        canonical = json.dumps(packet['snapshot'], ensure_ascii=False, sort_keys=True, separators=(',', ':'), allow_nan=False)
        self.assertEqual(hashlib.sha256(canonical.encode()).hexdigest(), packet['snapshot_sha256'])
        self.assertEqual(packet['artifact'], workflow.packet(self.core, self.ident)['artifact'])
        self.assertIn('не ЭЦП', packet['notice']['ru'])
        self.assertFalse(packet['signature_verified'])

    def test_empty_or_duplicate_signers_rejected_without_events(self):
        for signers in ([], [{'role': 'Декан', 'name': ''}], [self.signers[0], self.signers[0]], 'bad'):
            with self.subTest(signers=signers), self.assertRaises(WorkflowError):
                self.action('submit', signers=signers)
        self.assertEqual(self.current()['revision'], 0)
        self.assertEqual(self.current()['events'], [])

    def test_invalid_status_actions_and_unconfirmed_paper_record_rejected(self):
        with self.assertRaises(WorkflowError):
            self.action('record_paper', confirmed=True, paper_reference='Оригинал')
        self.submit()
        with self.assertRaises(WorkflowError):
            self.action('approve', signer_index=1)
        with self.assertRaises(WorkflowError):
            self.action('approve', signer_index=True)
        with self.assertRaises(WorkflowError):
            self.action('signed')
        self.action('approve', signer_index=0)
        self.action('approve', signer_index=1)
        with self.assertRaises(WorkflowError):
            self.action('record_paper', confirmed=False, paper_reference='Оригинал')
        self.assertEqual(self.current()['status'], 'ready_to_sign')

    def test_optimistic_revision_rejects_stale_tab_and_boolean_revision(self):
        self.submit()
        for revision in (0, True, '1'):
            with self.subTest(revision=revision), self.assertRaises(WorkflowError):
                workflow.transition(self.core, self.ident, {'action': 'approve', 'actor': 'Оператор',
                                    'signer_index': 0, 'expected_revision': revision})
        self.assertEqual(self.current()['revision'], 1)

    def test_content_change_durably_invalidates_before_stale_action_fails(self):
        self.ready()
        old_revision = self.current()['revision']
        changed = json.loads(json.dumps(self.snapshot))
        changed['values']['grade'] = 'B'
        with office.db(self.core) as c:
            # Simulates an office update transaction, with history/version increment.
            c.execute('INSERT INTO form_history(form_id,stamp,payload) SELECT id,stamp,payload FROM forms WHERE id=?', (self.ident,))
            c.execute('UPDATE forms SET payload=? WHERE id=?', (json.dumps(changed), self.ident))
        with self.assertRaises(WorkflowError):
            workflow.transition(self.core, self.ident, {'action': 'record_paper', 'actor': 'Оператор',
                                'expected_revision': old_revision, 'confirmed': True, 'paper_reference': 'Тест'})
        current = self.current()
        self.assertEqual(current['status'], 'draft')
        self.assertEqual(current['version'], 2)
        self.assertEqual(current['signers'], [])
        self.assertIsNone(current['bound_hash'])
        self.assertEqual(current['events'][-1]['action'], 'content_changed')
        with self.assertRaises(WorkflowError):
            workflow.packet(self.core, self.ident)
        self.assertTrue(workflow.verify_audit(self.core, self.ident)['ok'])
        with office.db(self.core) as c:
            self.assertEqual(c.execute('SELECT COUNT(*) FROM portal_snapshots').fetchone()[0], 1)

    def test_same_version_direct_content_edit_also_invalidates(self):
        self.submit()
        changed = {**self.snapshot, 'title': 'Исправлено без увеличения версии'}
        with office.db(self.core) as c:
            c.execute('UPDATE forms SET payload=? WHERE id=?', (json.dumps(changed), self.ident))
        self.assertEqual(self.current()['status'], 'draft')

    def test_return_resubmit_and_reset_preserve_audit_and_old_snapshot(self):
        self.submit()
        with self.assertRaises(WorkflowError):
            self.action('return')
        self.action('return', comment='Проверьте состав комиссии')
        self.assertEqual(self.current()['status'], 'returned')
        self.submit()
        self.assertEqual(self.current()['signers'], self.signers)
        self.action('reset', comment='Открыто для уточнения')
        self.assertEqual(self.current()['status'], 'draft')
        self.assertEqual(len(self.current()['events']), 4)
        self.assertTrue(workflow.verify_audit(self.core, self.ident)['ok'])

    def test_event_corruption_blocks_mutation_and_packet_without_crashing_state(self):
        self.submit()
        with office.db(self.core) as c:
            c.execute("UPDATE portal_workflow_events SET payload='corrupt' WHERE form_id=?", (self.ident,))
        self.assertFalse(self.current()['integrity_ok'])
        with self.assertRaises(WorkflowError):
            self.action('approve', signer_index=0)
        with self.assertRaises(WorkflowError):
            workflow.packet(self.core, self.ident)

    def test_deleted_audit_tail_or_direct_status_change_detected(self):
        self.ready()
        with office.db(self.core) as c:
            c.execute('DELETE FROM portal_workflow_events WHERE id=(SELECT MAX(id) FROM portal_workflow_events)')
        self.assertFalse(workflow.verify_audit(self.core, self.ident)['ok'])
        self.assertFalse(self.current()['integrity_ok'])

    def test_direct_status_tamper_detected_even_when_events_unchanged(self):
        self.submit()
        with office.db(self.core) as c:
            c.execute("UPDATE portal_workflows SET status='paper_recorded' WHERE form_id=?", (self.ident,))
        self.assertFalse(workflow.verify_audit(self.core, self.ident)['ok'])

    def test_frozen_docx_tampering_prevents_download(self):
        self.submit()
        with office.db(self.core) as c:
            c.execute('UPDATE portal_snapshots SET docx=?', (b'altered',))
        with self.assertRaises(WorkflowError):
            workflow.packet(self.core, self.ident)

    def test_unknown_document_rejected(self):
        with self.assertRaises(WorkflowError):
            workflow.packet(self.core, 'missing')


if __name__ == '__main__':
    unittest.main()
