import hashlib
import io
import json
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import app
import office
import portal_library as library


class PortalLibraryTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.previous_data = app.DATA
        app.DATA = Path(self.tmp.name)
        app.init_db()
        office.profile(app, {**office.PROFILE, 'chair': 'Төраға А.Б.',
                            'members': 'Мүше Б.В.', 'secretary': 'Хатшы В.Г.'})
        self.form = {
            'kind': 'protocol', 'language': 'kk', 'number': '13',
            'date': '2026-11-22', 'start': '10:00', 'end': '10:20',
            'student': 'Тест Студент', 'program': 'Тест бағдарлама',
            'topic': 'Тест тақырып', 'degree': 'Бакалавр',
            'grade': 'A / 4 / 95', 'decision': 'Тест шешім',
        }

    def tearDown(self):
        app.DATA = self.previous_data
        self.tmp.cleanup()

    def test_original_download_is_byte_identical_and_metadata_hash_matches(self):
        originals = Path(self.tmp.name) / 'fixtures'
        originals.mkdir()
        for source in library.ORIGINALS.values():
            filename = source['filename']
            (originals / filename).write_bytes(f'Test fixture: {filename}'.encode())
        with patch.object(library, 'ORIGINAL_ROOT', originals):
            self.assert_original_contents()

    def assert_original_contents(self):
        for meta in library.originals(app):
            self.assertTrue(meta['available'], meta['id'])
            content, mime, filename = library.original(app, meta['id'])
            self.assertEqual(content, (library.ORIGINAL_ROOT / filename).read_bytes())
            self.assertEqual(len(content), meta['size'])
            self.assertEqual(hashlib.sha256(content).hexdigest(), meta['sha256'])
            self.assertEqual(mime, meta['mime'])

    def test_original_allowlist_rejects_traversal_and_filenames(self):
        for ident in ('../app.py', 'protocol-kk.pdf', '%2e%2e/app.py', '', None):
            with self.assertRaises(app.ValidationError):
                library.original(app, ident)

    def test_missing_original_is_explicit(self):
        with patch.object(library, 'ORIGINAL_ROOT', Path(self.tmp.name) / 'missing'):
            self.assertFalse(any(row['available'] for row in library.originals(app)))
            with self.assertRaises(app.ValidationError):
                library.original(app, 'protocol-kk')

    def test_version_history_preserves_saved_snapshots(self):
        ident = office.create(app, self.form)['id']
        original = office.get(app, ident)
        office.create(app, {**self.form, 'update_id': ident, 'expected_version': 1,
                           'student': 'Жаңартылған Студент'})
        result = library.history(app, ident)
        self.assertEqual(result['current_version'], 2)
        self.assertEqual([v['current'] for v in result['versions']], [False, True])
        self.assertEqual(library.version(app, ident, 1), original)
        self.assertEqual(library.version(app, ident, 2)['values']['student'], 'Жаңартылған Студент')
        self.assertNotEqual(result['versions'][0]['sha256'], result['versions'][1]['sha256'])
        for number in (0, 3, True, '1'):
            with self.assertRaises(app.ValidationError):
                library.version(app, ident, number)
        with self.assertRaises(app.ValidationError):
            library.history(app, 'missing')

    def test_bundle_hashes_and_unsigned_signature_slots(self):
        ident = office.create(app, self.form)['id']
        content = library.bundle(app, ident)
        self.assertEqual(content, library.bundle(app, ident))
        with zipfile.ZipFile(io.BytesIO(content)) as archive:
            self.assertIsNone(archive.testzip())
            manifest = json.loads(archive.read('manifest.json'))
            self.assertEqual(manifest['version'], 1)
            self.assertEqual(manifest['signature_status'], 'unsigned')
            for filename, meta in manifest['files'].items():
                raw = archive.read(filename)
                self.assertEqual(hashlib.sha256(raw).hexdigest(), meta['sha256'])
                self.assertEqual(len(raw), meta['size'])
            self.assertEqual(manifest['snapshot_sha256'],
                             hashlib.sha256(archive.read('snapshot.json')).hexdigest())
            preview = archive.read('preview.html').decode('utf-8')
            self.assertIn('signature-line', preview)
            self.assertIn('Төраға А.Б.', preview)
            self.assertNotIn('src="/document.js"', preview)
            self.assertIn('src="document.js"', preview)
            with zipfile.ZipFile(io.BytesIO(archive.read('document.docx'))) as word:
                xml = word.read('word/document.xml').decode('utf-8')
                self.assertIn('________________', xml)
                self.assertIn('М.О. / М.П.', xml)

    def test_docx_timestamp_normalization_preserves_all_part_bytes(self):
        archives = []
        for timestamp in ((2026, 1, 1, 1, 2, 4), (2026, 11, 22, 12, 20, 30)):
            output = io.BytesIO()
            with zipfile.ZipFile(output, 'w') as word:
                entry = zipfile.ZipInfo('word/document.xml', timestamp)
                word.writestr(entry, '<w>Бастапқы мазмұн</w>'.encode('utf-8'))
            archives.append(output.getvalue())
        self.assertNotEqual(archives[0], archives[1])
        stable = [library._stable_docx(content) for content in archives]
        self.assertEqual(stable[0], stable[1])
        with zipfile.ZipFile(io.BytesIO(stable[0])) as word:
            self.assertEqual(word.read('word/document.xml'), '<w>Бастапқы мазмұн</w>'.encode('utf-8'))


if __name__ == '__main__':
    unittest.main()
