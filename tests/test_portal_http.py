"""HTTP integration of the private portal, immutable packets and Word previews."""
import base64
import hashlib
import html
import io
import json
import re
import sys
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
import zipfile
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import app
import office
import template_plan
import portal_library


WORD_MIME = 'application/vnd.openxmlformats-officedocument.wordprocessingml.document'


class PortalHTTPTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.previous_data = app.DATA
        self.previous_sessions = set(app.SESSIONS)
        app.DATA = Path(self.tmp.name)
        app.init_db()
        salt = '34' * 16
        (app.DATA / 'auth.json').write_text(json.dumps({'salt': salt, 'hash': app.password_hash('portal-test-password', salt)}))
        office.profile(app, {**office.PROFILE, 'chair': 'Тест Төраға', 'members': 'Тест Мүше',
                             'secretary': 'Тест Хатшы', 'dean': 'Тест Декан'})
        self.form = {'kind': 'protocol', 'language': 'kk', 'number': 'HTTP-1', 'date': '2026-11-22',
                     'start': '10:00', 'end': '10:20', 'student': 'Бастапқы Студент', 'program': 'Тест бағдарлама',
                     'topic': 'Тест тақырып', 'degree': 'Бакалавр', 'grade': 'A', 'decision': 'Тест шешім'}
        self.ident = office.create(app, self.form)['id']
        self.server = app.ThreadingHTTPServer(('127.0.0.1', 0), app.Handler)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.base = 'http://127.0.0.1:' + str(self.server.server_port)
        self.headers = {}

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join()
        app.DATA = self.previous_data
        app.SESSIONS.clear()
        app.SESSIONS.update(self.previous_sessions)
        self.tmp.cleanup()

    def req(self, path, method='GET', data=None, headers=None):
        request = urllib.request.Request(self.base + path, method=method,
                  data=json.dumps(data, ensure_ascii=False).encode() if data is not None else None,
                  headers={'Content-Type': 'application/json', **(headers or {})})
        try:
            response = urllib.request.urlopen(request, timeout=10)
        except urllib.error.HTTPError as exc:
            response = exc
        with response:
            return response.status, response.headers, response.read()

    def json_req(self, path, method='GET', data=None, headers=None, expected=200):
        status, returned_headers, body = self.req(path, method, data, self.headers if headers is None else headers)
        self.assertEqual(status, expected, body.decode(errors='replace')[:1000])
        self.assertTrue(returned_headers.get_content_type().startswith('application/json'))
        return json.loads(body)

    def login(self):
        status, headers, _ = self.req('/api/login', 'POST', {'password': 'portal-test-password'})
        self.assertEqual(status, 200)
        cookie = headers['Set-Cookie']
        self.assertIn('HttpOnly', cookie)
        self.assertIn('SameSite=Strict', cookie)
        self.headers = {'Cookie': cookie.split(';')[0]}
        self.headers['X-CSRF-Token'] = self.json_req('/api/state')['csrf']

    def test_public_portal_assets_have_exact_mime_and_no_private_state(self):
        for path, mime in (('/pro.css', 'text/css'), ('/pro.js', 'text/javascript'),
                           ('/autosave.js', 'text/javascript'),
                           ('/official-resources.json', 'application/json')):
            with self.subTest(path=path):
                status, headers, body = self.req(path)
                self.assertEqual(status, 200)
                self.assertEqual(headers.get_content_type(), mime)
                self.assertEqual(headers['X-Content-Type-Options'], 'nosniff')
                self.assertGreater(len(body), 10)
                if path.endswith('.json'):
                    resources = json.loads(body)
                    self.assertTrue(resources['resources'])
                    self.assertTrue(all(r['url'].startswith('https://') for r in resources['resources']))
        status, headers, page = self.req('/')
        self.assertEqual(status, 200)
        self.assertIn(b'/pro.js', page)
        self.assertNotIn('Бастапқы Студент'.encode(), page)
        self.assertNotIn("'unsafe-inline'", headers['Content-Security-Policy'])

    def test_all_private_portal_routes_require_session(self):
        for path, method, data in (
            ('/api/portal/state', 'GET', None),
            ('/api/portal/originals', 'GET', None),
            ('/api/portal/original/protocol-kk', 'GET', None),
            ('/api/portal/history/' + self.ident, 'GET', None),
            ('/api/portal/version/' + self.ident + '/1.docx', 'GET', None),
            ('/api/portal/bundle/' + self.ident + '.zip', 'GET', None),
            ('/api/portal/packet/' + self.ident + '.json', 'GET', None),
            ('/api/portal/workflow/' + self.ident, 'POST', {'action': 'submit'}),
        ):
            with self.subTest(path=path):
                status, _, _ = self.req(path, method, data)
                self.assertEqual(status, 401)

    def test_authorized_state_and_csrf_protect_mutation(self):
        self.login()
        state = self.json_req('/api/portal/state')
        document = next(d for d in state['documents'] if d['id'] == self.ident)
        self.assertEqual(document['status'], 'draft')
        self.assertTrue(document['integrity_ok'])
        self.assertFalse(state['capabilities']['qualified_signature'])
        data = {'action': 'submit', 'actor': 'Тест Оператор', 'expected_revision': 0,
                'signers': [{'role': 'Төраға', 'name': 'Тест Төраға'}]}
        for token in (None, 'wrong-token'):
            headers = {key: value for key, value in self.headers.items() if key != 'X-CSRF-Token'}
            if token:
                headers['X-CSRF-Token'] = token
            status, _, _ = self.req('/api/portal/workflow/' + self.ident, 'POST', data, headers)
            self.assertEqual(status, 403)
        self.assertEqual(self.json_req('/api/portal/state')['documents'][0]['revision'], 0)
        result = self.json_req('/api/portal/workflow/' + self.ident, 'POST', data)
        self.assertEqual(result['document']['status'], 'in_review')

    def test_submit_approve_and_packet_export_exact_artifact_hash(self):
        self.login()
        path = '/api/portal/workflow/' + self.ident
        result = self.json_req(path, 'POST', {'action': 'submit', 'actor': 'Тест Оператор', 'expected_revision': 0,
                           'signers': [{'role': 'Төраға', 'name': 'Тест Төраға'}]})
        revision = result['document']['revision']
        result = self.json_req(path, 'POST', {'action': 'approve', 'actor': 'Тест Оператор',
                               'expected_revision': revision, 'signer_index': 0, 'comment': 'Тексерілді'})
        self.assertEqual(result['document']['status'], 'ready_to_sign')
        status, headers, body = self.req('/api/portal/packet/' + self.ident + '.json', headers=self.headers)
        self.assertEqual(status, 200)
        self.assertEqual(headers.get_content_type(), 'application/json')
        self.assertIn('attachment', headers['Content-Disposition'])
        packet = json.loads(body)
        artifact = base64.b64decode(packet['artifact']['content_base64'], validate=True)
        self.assertEqual(hashlib.sha256(artifact).hexdigest(), packet['artifact']['sha256'])
        with zipfile.ZipFile(io.BytesIO(artifact)) as archive:
            self.assertIsNone(archive.testzip())
            self.assertIn('Бастапқы Студент'.encode(), archive.read('word/document.xml'))
        self.assertEqual(packet['document']['bound_version'], 1)
        self.assertEqual(packet['snapshot_sha256'], packet['document']['bound_hash'])
        self.assertTrue(packet['integrity_ok'])
        self.assertFalse(packet['signature_verified'])
        self.assertEqual(packet['audit_count'], 2)
        # A forged or stale revision must not mutate the register.
        self.json_req(path, 'POST', {'action': 'signed', 'actor': 'Тест Оператор', 'expected_revision': 2}, expected=400)
        self.assertEqual(self.json_req('/api/portal/state')['documents'][0]['status'], 'ready_to_sign')

    def test_http_history_versions_bundle_and_old_word_content(self):
        self.login()
        self.json_req('/api/office/forms', 'POST', {**self.form, 'student': 'Жаңартылған Студент',
                      'update_id': self.ident, 'expected_version': 1}, expected=201)
        history = self.json_req('/api/portal/history/' + self.ident)
        self.assertEqual(history['current_version'], 2)
        self.assertEqual([v['version'] for v in history['versions']], [1, 2])
        self.assertFalse(history['versions'][0]['current'])
        self.assertTrue(history['versions'][1]['current'])
        for version, expected, absent in ((1, 'Бастапқы Студент', 'Жаңартылған Студент'),
                                           (2, 'Жаңартылған Студент', 'Бастапқы Студент')):
            status, headers, body = self.req('/api/portal/version/' + self.ident + '/' + str(version) + '.docx', headers=self.headers)
            self.assertEqual(status, 200)
            self.assertEqual(headers.get_content_type(), WORD_MIME)
            with zipfile.ZipFile(io.BytesIO(body)) as archive:
                document = archive.read('word/document.xml')
                self.assertIn(expected.encode(), document)
                self.assertNotIn(absent.encode(), document)
        status, headers, body = self.req('/api/portal/bundle/' + self.ident + '.zip', headers=self.headers)
        self.assertEqual(status, 200)
        self.assertEqual(headers.get_content_type(), 'application/zip')
        with zipfile.ZipFile(io.BytesIO(body)) as archive:
            self.assertIsNone(archive.testzip())
            manifest = json.loads(archive.read('manifest.json'))
            self.assertEqual(manifest['version'], 2)
            self.assertEqual(manifest['signature_status'], 'unsigned')
            for name, metadata in manifest['files'].items():
                content = archive.read(name)
                self.assertEqual(len(content), metadata['size'])
                self.assertEqual(hashlib.sha256(content).hexdigest(), metadata['sha256'])
            self.assertIn('Жаңартылған Студент'.encode(), archive.read('snapshot.json'))
        self.json_req('/api/portal/version/' + self.ident + '/99.docx', expected=400)
        self.json_req('/api/portal/version/' + self.ident + '/bad.docx', expected=400)

    def test_private_originals_are_allowlisted_with_exact_download_hashes(self):
        self.login()
        fixtures = Path(self.tmp.name) / 'originals'
        fixtures.mkdir()
        for source in portal_library.ORIGINALS.values():
            filename = source['filename']
            (fixtures / filename).write_bytes(f'HTTP test fixture: {filename}'.encode())
        with patch.object(portal_library, 'ORIGINAL_ROOT', fixtures):
            originals = self.json_req('/api/portal/originals')
            self.assertEqual({item['id'] for item in originals}, {'teacher-original', 'protocol-kk', 'protocol-ru'})
            for item in originals:
                self.assertTrue(item['available'])
                status, headers, body = self.req('/api/portal/original/' + item['id'], headers=self.headers)
                self.assertEqual(status, 200)
                self.assertEqual(headers.get_content_type(), item['mime'])
                self.assertEqual(hashlib.sha256(body).hexdigest(), item['sha256'])
                self.assertEqual(len(body), item['size'])
                self.assertIn('attachment', headers['Content-Disposition'])
        self.json_req('/api/portal/original/auth.json', expected=400)

    def test_preserved_teacher_preview_csp_allows_exact_style_hashes_and_data_logo(self):
        self.login()
        data = json.loads((template_plan.ROOT / 'example.json').read_text(encoding='utf-8'))
        data.update(kind='teacher', reviewed=True, teacher='HTTP Тест Оқытушы')
        ident = self.json_req('/api/office/forms', 'POST', data, expected=201)['id']
        status, headers, body = self.req('/api/office/forms/' + ident, headers=self.headers)
        self.assertEqual(status, 200)
        self.assertEqual(headers.get_content_type(), 'text/html')
        page = body.decode('utf-8')
        self.assertIn('HTTP Тест Оқытушы', page)
        self.assertIn('src="data:image/png;base64,', page)
        styles = re.findall(r'<style[^>]*>(.*?)</style>', page, re.S)
        attributes = [html.unescape(value) for value in re.findall(r' style="([^"]*)"', page)]
        self.assertTrue(styles)
        self.assertTrue(attributes)
        expected_hashes = {"'sha256-" + base64.b64encode(hashlib.sha256(value.encode()).digest()).decode() + "'"
                           for value in styles + attributes}
        policy = headers['Content-Security-Policy']
        directives = {piece.strip().split()[0]: piece.strip().split()[1:] for piece in policy.split(';') if piece.strip()}
        actual_hashes = {value for value in directives['style-src'] if value.startswith("'sha256-")}
        self.assertEqual(actual_hashes, expected_hashes)
        self.assertIn("'unsafe-hashes'", directives['style-src'])
        self.assertNotIn("'unsafe-inline'", policy)
        self.assertNotIn("'unsafe-eval'", policy)
        self.assertEqual(directives['script-src'], ["'self'"])
        self.assertEqual(directives['img-src'], ["'self'", 'data:'])
        self.assertEqual(directives['frame-ancestors'], ["'none'"])
        # Main portal has no need for inline styles and must retain its tighter CSP.
        _, main_headers, _ = self.req('/')
        self.assertNotIn("'unsafe-hashes'", main_headers['Content-Security-Policy'])


if __name__ == '__main__':
    unittest.main()
