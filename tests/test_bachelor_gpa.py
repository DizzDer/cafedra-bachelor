"""Synthetic GPA arithmetic, persistence and authenticated HTTP regressions."""
import csv
import io
import json
import sqlite3
import sys
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import app
import bachelor_gpa


class BachelorGpaTests(unittest.TestCase):
    def setUp(self):
        temporary_root = ROOT / 'temp'
        temporary_root.mkdir(exist_ok=True)
        self.tmp = tempfile.TemporaryDirectory(prefix='gpa-tests-', dir=temporary_root)
        self.previous_data = app.DATA
        self.previous_sessions = set(app.SESSIONS)
        self.server = None
        self.thread = None
        self.addCleanup(self.cleanup_test_state)
        app.DATA = Path(self.tmp.name)
        app.init_db()
        self.ident = app.save('students', {
            'name': 'Синтетикалық Студент', 'program': 'Тест бағдарламасы',
            'year': date.today().year, 'supervisor': 'Тест Жетекші',
            'email': '', 'status': app.STATUSES['students'][0],
        })['id']
        self.original_student_status = app.get_record('students', self.ident)['status']
        session = 'gpa-test-' + uuid.uuid4().hex
        app.SESSIONS.add(session)
        self.headers = {'Cookie': 'arm_session=' + session, 'X-CSRF-Token': app.TOKEN}

    def cleanup_test_state(self):
        if self.server is not None:
            self.server.shutdown()
            self.server.server_close()
            self.thread.join(timeout=5)
        app.DATA = self.previous_data
        app.SESSIONS.clear()
        app.SESSIONS.update(self.previous_sessions)
        self.tmp.cleanup()

    def start_http(self):
        self.server = app.ThreadingHTTPServer(('127.0.0.1', 0), app.Handler)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.base = 'http://127.0.0.1:' + str(self.server.server_port)

    def request(self, path, method='GET', payload=None, headers=None):
        request = urllib.request.Request(
            self.base + path, method=method,
            data=json.dumps(payload, ensure_ascii=False).encode('utf-8') if payload is not None else None,
            headers={'Content-Type': 'application/json', **(self.headers if headers is None else headers)},
        )
        try:
            response = urllib.request.urlopen(request, timeout=10)
        except urllib.error.HTTPError as error:
            response = error
        with response:
            return response.status, response.headers, response.read()

    def json_request(self, path, method='GET', payload=None, headers=None, expected=200):
        status, returned_headers, body = self.request(path, method, payload, headers)
        self.assertEqual(status, expected, body.decode('utf-8', errors='replace')[:1000])
        self.assertEqual(returned_headers.get_content_type(), 'application/json')
        return json.loads(body)

    def detail(self):
        return bachelor_gpa.detail(app, self.ident)

    @staticmethod
    def grade(semester, score=95, credits=3, subject=None):
        return {'subject': subject if subject is not None else ('Тест пәні ' + str(semester)),
                'semester': semester, 'credits': credits, 'score': score}

    @classmethod
    def complete_grades(cls, score=95):
        return [cls.grade(semester, score) for semester in range(1, 7)]

    def payload(self, grades=None, group=None, revision=None, review=None):
        current = self.detail()
        if grades is None:
            grades = [{key: grade[key] for key in ('id', 'subject', 'semester', 'credits', 'score')}
                      for grade in current['grades']]
        result = {'revision': current['revision'] if revision is None else revision,
                  'group': current['student']['group'] if group is None else group,
                  'grades': grades}
        if review is not None:
            result['review'] = review
        return result

    def save(self, **kwargs):
        bachelor_gpa.save(app, self.ident, self.payload(**kwargs))
        return self.detail()

    def test_weighted_gpa_uses_credits_and_groups_years(self):
        detail = self.save(grades=[self.grade(1, 100, 1), self.grade(2, 65, 3)])
        student = detail['student']
        self.assertAlmostEqual(float(student['gpa']), 2.50)
        self.assertEqual(student['graded'], 2)
        self.assertEqual(student['total'], 2)
        self.assertEqual(student['band'], 'pending')
        self.assertEqual(student['missing_semesters'], [3, 4, 5, 6])
        self.assertEqual(student['missing_years'], [2, 3])
        self.assertEqual({grade['points'] for grade in detail['grades']}, {4, 2})

    def test_round_half_up_threshold_uses_displayed_two_decimals(self):
        # Exactly 3.495 -> 3.50. All six semesters are represented.
        credits = ['16.50', '16.50', '16.50', '16.83', '16.83', '16.84']
        grades = [self.grade(i + 1, 95 if i < 3 else 80, credit)
                  for i, credit in enumerate(credits)]
        rounded_up = self.save(grades=grades)
        self.assertEqual(float(rounded_up['student']['gpa']), 3.50)
        self.assertEqual(rounded_up['student']['band'], 'above')
        # 3.4949 -> 3.49; a premature intermediate rounding would get this wrong.
        credits = ['16.49', '16.50', '16.50', '16.83', '16.84', '16.84']
        grades = [self.grade(i + 1, 95 if i < 3 else 80, credit)
                  for i, credit in enumerate(credits)]
        rounded_down = self.save(grades=grades)
        self.assertEqual(float(rounded_down['student']['gpa']), 3.49)
        self.assertEqual(rounded_down['student']['band'], 'below')

    def test_missing_score_is_not_zero_and_does_not_enter_denominator(self):
        detail = self.save(grades=[self.grade(1, 0, 3), self.grade(2, None, 9),
                                  self.grade(3, '', 6)])
        student = detail['student']
        self.assertEqual(float(student['gpa']), 0.0)
        self.assertEqual(student['graded'], 1)
        self.assertEqual(student['total'], 3)
        self.assertEqual(student['band'], 'pending')
        self.assertEqual(sum(grade['score'] is None for grade in detail['grades']), 2)
        scored = next(grade for grade in detail['grades'] if grade['score'] == 0)
        self.assertEqual(scored['letter'], 'F')
        self.assertEqual(float(scored['points']), 0.0)

    def test_all_ungraded_has_no_gpa(self):
        detail = self.save(grades=self.complete_grades(score=None))
        self.assertIsNone(detail['student']['gpa'])
        self.assertEqual(detail['student']['graded'], 0)
        self.assertEqual(detail['student']['band'], 'pending')

    def test_f_and_fx_boundaries_are_distinct(self):
        scores = [0, 24, 25, 49, 50, 100]
        detail = self.save(grades=[self.grade(i + 1, score, 1) for i, score in enumerate(scores)])
        by_score = {int(grade['score']): grade for grade in detail['grades']}
        self.assertEqual([by_score[s]['letter'] for s in scores], ['F', 'F', 'FX', 'FX', 'D', 'A'])
        self.assertEqual([float(by_score[s]['points']) for s in scores], [0, 0, .5, .5, 1, 4])
        self.assertEqual(float(detail['student']['gpa']), 1.0)

    def test_missing_semester_keeps_high_gpa_pending(self):
        detail = self.save(grades=self.complete_grades()[:-1])
        self.assertEqual(float(detail['student']['gpa']), 4.0)
        self.assertEqual(detail['student']['missing_semesters'], [6])
        self.assertEqual(detail['student']['band'], 'pending')

    def test_material_change_invalidates_review_without_changing_student_status(self):
        saved = self.save(grades=self.complete_grades(), group='GPA-TEST')
        reviewed = self.save(review={'status': 'recommend', 'note': 'Синтетикалық тексеріс'})
        self.assertEqual(reviewed['student']['review']['status'], 'recommend')
        self.assertFalse(reviewed['student']['review']['stale'])
        self.assertEqual(reviewed['data_revision'], saved['data_revision'])
        changed = self.save(grades=self.complete_grades(score=80))
        self.assertEqual(changed['student']['band'], 'below')
        self.assertTrue(changed['student']['review']['stale'])
        self.assertEqual(changed['student']['review']['status'], 'pending')
        self.assertEqual(changed['student']['review']['note'], 'Синтетикалық тексеріс')
        self.assertGreater(changed['data_revision'], reviewed['data_revision'])
        self.assertEqual(app.get_record('students', self.ident)['status'], self.original_student_status)
        confirmed = self.save(review={'status': 'verify', 'note': 'Қайта тексерілді'})
        self.assertFalse(confirmed['student']['review']['stale'])
        self.assertEqual(confirmed['student']['review']['status'], 'verify')
        self.assertEqual(app.get_record('students', self.ident)['status'], self.original_student_status)

    def test_unchanged_snapshot_keeps_revision_and_grade_ids(self):
        first = self.save(grades=self.complete_grades(), group='GPA-TEST')
        second = self.save()
        self.assertEqual(second['revision'], first['revision'])
        self.assertEqual(second['data_revision'], first['data_revision'])
        self.assertEqual(second['grades'], first['grades'])

    def test_invalid_snapshot_is_atomic(self):
        self.save(grades=self.complete_grades(), group='GPA-TEST',
                  review={'status': 'verify', 'note': 'Бастапқы тексеріс'})
        before = self.detail()
        for invalid in [self.grade(1, 101), self.grade(1, -1), self.grade(0, 95),
                        self.grade(7, 95), self.grade(1, 95, 0), self.grade(1, 95, '1.001'),
                        self.grade(1, 95, subject='')]:
            with self.subTest(invalid=invalid):
                with self.assertRaises(app.ValidationError):
                    bachelor_gpa.save(app, self.ident, self.payload(grades=[invalid], group='SHOULD-NOT-SAVE'))
                self.assertEqual(self.detail(), before)

    def test_grades_and_recorded_review_guard_student_deletion(self):
        self.save(grades=self.complete_grades())
        self.assertFalse(bachelor_gpa.can_delete(app, self.ident))
        with self.assertRaises(app.ValidationError):
            app.delete('students', self.ident)
        self.assertIsNotNone(app.get_record('students', self.ident))
        self.save(grades=[], review={'status': 'verify', 'note': 'Қолмен тексерілген жазба'})
        self.assertFalse(bachelor_gpa.can_delete(app, self.ident))
        with self.assertRaises(app.ValidationError):
            app.delete('students', self.ident)

    def test_group_only_empty_card_can_be_deleted(self):
        self.save(grades=[], group='EMPTY-TEST')
        self.assertTrue(bachelor_gpa.can_delete(app, self.ident))
        app.delete('students', self.ident)
        self.assertIsNone(app.get_record('students', self.ident))

    def test_explicitly_cleared_grades_and_review_allow_deletion(self):
        self.save(grades=self.complete_grades(), review={'status': 'recommend', 'note': 'Тексерілген'})
        self.save(grades=[])
        self.assertFalse(bachelor_gpa.can_delete(app, self.ident))
        self.save(grades=[], review={'status': 'pending', 'note': ''})
        self.assertTrue(bachelor_gpa.can_delete(app, self.ident))
        app.delete('students', self.ident)
        self.assertIsNone(app.get_record('students', self.ident))

    def test_sqlite_reopen_preserves_snapshot_and_revision(self):
        before = self.save(grades=self.complete_grades(), group='GPA-PERSIST',
                           review={'status': 'recommend', 'note': 'Тұрақтылық тексерісі'})
        database = app.DATA / 'BachelorGpaDb.sqlite3'
        self.assertTrue(database.is_file())
        connection = sqlite3.connect(database)
        try:
            self.assertEqual(connection.execute('PRAGMA integrity_check').fetchone()[0], 'ok')
        finally:
            connection.close()
        bachelor_gpa.init(app)
        app.init_db()
        self.assertEqual(self.detail(), before)

    def test_http_routes_require_auth_and_csrf(self):
        self.start_http()
        for path in ['/api/gpa', '/api/gpa/' + self.ident, '/api/gpa.csv']:
            self.json_request(path, headers={}, expected=401)
        payload = self.payload(grades=self.complete_grades())
        self.json_request('/api/gpa/' + self.ident, 'PUT', payload, headers={}, expected=401)
        self.json_request('/api/gpa/' + self.ident, 'PUT', payload,
                          headers={'Cookie': self.headers['Cookie']}, expected=403)
        self.json_request('/api/gpa/' + self.ident, 'PUT', payload,
                          headers={**self.headers, 'X-CSRF-Token': 'incorrect'}, expected=403)
        self.assertEqual(self.detail()['grades'], [])

    def test_http_put_get_and_stale_conflict(self):
        self.start_http()
        path = '/api/gpa/' + self.ident
        original = self.json_request(path)
        payload = self.payload(grades=self.complete_grades(), group='HTTP-TEST', revision=original['revision'])
        self.json_request(path, 'PUT', payload)
        saved = self.json_request(path)
        self.assertEqual(saved['student']['group'], 'HTTP-TEST')
        self.assertEqual(float(saved['student']['gpa']), 4.0)
        self.json_request(path, 'PUT', {**payload, 'group': 'STALE-OVERWRITE'}, expected=409)
        self.assertEqual(self.json_request(path), saved)
        overview = self.json_request('/api/gpa')
        self.assertIn(self.ident, json.dumps(overview))

    def test_two_concurrent_writers_cannot_silently_overwrite(self):
        self.start_http()
        path = '/api/gpa/' + self.ident
        revision = self.detail()['revision']
        barrier = threading.Barrier(2)

        def write(group):
            payload = self.payload(grades=self.complete_grades(), group=group, revision=revision)
            barrier.wait(timeout=10)
            status, _, body = self.request(path, 'PUT', payload)
            return status, group, body

        with ThreadPoolExecutor(max_workers=2) as executor:
            results = list(executor.map(write, ['CONCURRENT-A', 'CONCURRENT-B']))
        self.assertEqual(sorted(status for status, _, _ in results), [200, 409])
        winner = next(group for status, group, _ in results if status == 200)
        self.assertEqual(self.detail()['student']['group'], winner)
        self.assertEqual(len(self.detail()['grades']), 6)

    def test_http_exam_candidates_choose_latest_completed_attempt_per_semester(self):
        for subject, semester, attempt, score, status in [
            ('Тест алгебра', 1, 1, 90, 'Сдан'),
            ('ТЕСТ  АЛГЕБРА', 1, 2, 30, 'Не сдан'),
            ('Тест алгебра', 1, 3, None, 'Запланирован'),
            ('Тест алгебра', 2, 1, 80, 'Сдан'),
            ('Кейінгі семестр', 7, 1, 85, 'Сдан'),
        ]:
            app.save('exams', {'student_id': self.ident, 'subject': subject,
                              'semester': semester, 'attempt': attempt, 'grade': score,
                              'exam_date': date.today().isoformat(), 'status': status})
        self.start_http()
        detail = self.json_request('/api/gpa/' + self.ident)
        by_semester = {row['semester']: row for row in detail['exam_candidates']}
        self.assertEqual(set(by_semester), {1, 2})
        self.assertEqual(by_semester[1]['attempt'], 2)
        self.assertEqual(by_semester[1]['score'], 30)
        self.assertEqual(by_semester[2]['score'], 80)
        self.assertEqual(detail['grades'], [])  # Suggestions are not imported automatically.

    def test_http_csv_escapes_untrusted_formula_cells(self):
        student = app.get_record('students', self.ident)
        app.save('students', {**student, 'name': '=DEMO()', 'program': '@DEMO'}, self.ident)
        self.save(grades=self.complete_grades(), group='+GROUP',
                  review={'status': 'verify', 'note': '=DEMO-NOTE'})
        self.start_http()
        status, headers, body = self.request('/api/gpa.csv')
        self.assertEqual(status, 200)
        self.assertEqual(headers.get_content_type(), 'text/csv')
        self.assertIn('attachment', headers.get('Content-Disposition', ''))
        rows = list(csv.reader(io.StringIO(body.decode('utf-8-sig')), delimiter=';'))
        self.assertEqual(len(rows), 2)
        self.assertEqual(rows[1][0], "'=DEMO()")
        self.assertEqual(rows[1][1], "'+GROUP")
        self.assertEqual(rows[1][2], "'@DEMO")
        self.assertEqual(rows[1][-1], "'=DEMO-NOTE")
        self.assertIn('4,00', rows[1])


if __name__ == '__main__':
    unittest.main(verbosity=2)
