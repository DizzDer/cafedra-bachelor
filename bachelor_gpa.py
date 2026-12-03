"""Local bachelor's GPA cards for semesters 1–6; no admission decisions.

General-discipline scale: AIU Academic Policy (2023 edition, hosted on aiu.kz;
checked 2026-12-02), section 14, table 15.1, printed pages 74–75. The separate
foreign-language/ECTS conversion table is not used. The 3.50 screening threshold
and completeness checks below are this project's internal rule, not an assertion
of the university's admission requirements.
"""
import hashlib
import json
import re
import sqlite3
import uuid
from contextlib import contextmanager
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP


DB_NAME = 'BachelorGpaDb.sqlite3'
THRESHOLD = 3.5
SCALE = [
    {'min': 95, 'letter': 'A', 'points': 4.0},
    {'min': 90, 'letter': 'A-', 'points': 3.67},
    {'min': 85, 'letter': 'B+', 'points': 3.33},
    {'min': 80, 'letter': 'B', 'points': 3.0},
    {'min': 75, 'letter': 'B-', 'points': 2.67},
    {'min': 70, 'letter': 'C+', 'points': 2.33},
    {'min': 65, 'letter': 'C', 'points': 2.0},
    {'min': 60, 'letter': 'C-', 'points': 1.67},
    {'min': 55, 'letter': 'D+', 'points': 1.33},
    {'min': 50, 'letter': 'D', 'points': 1.0},
    {'min': 25, 'letter': 'FX', 'points': 0.5},
    {'min': 0, 'letter': 'F', 'points': 0.0},
]
POLICY_SOURCE = 'https://aiu.kz/media/academic_docs/2026/04/06/2023_%D0%90%D0%BA%D0%B0%D0%B4%D0%B5%D0%BC%D0%B8%D1%87%D0%B5%D1%81%D0%BA%D0%B0%D1%8F_%D0%BF%D0%BE%D0%BB%D0%B8%D1%82%D0%B8%D0%BA%D0%B0_AIU_SD2tM0D.pdf#page=75'
RULE = 'Средневзвешенный GPA по кредитам оценённых дисциплин; округление HALF_UP до 2 знаков перед сравнением с 3.50. Без оценок и при неполных данных результат предварительный. Отметки сотрудника не являются допуском к защите.'


class ConflictError(Exception):
    """Another editor already changed this student's GPA card."""


def _json(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':'), allow_nan=False)


@contextmanager
def _db(app):
    c = sqlite3.connect(app.DATA / DB_NAME, timeout=10)
    c.row_factory = sqlite3.Row
    try:
        with c:
            yield c
    finally:
        c.close()


def init(app):
    app.DATA.mkdir(parents=True, exist_ok=True)
    with app.LOCK, _db(app) as c:
        c.execute('''CREATE TABLE IF NOT EXISTS gpa_cards (
            student_id TEXT PRIMARY KEY, group_name TEXT NOT NULL, grades TEXT NOT NULL,
            revision INTEGER NOT NULL, data_revision INTEGER NOT NULL,
            review_status TEXT NOT NULL, review_note TEXT NOT NULL,
            review_data_revision INTEGER,
            updated_at TEXT NOT NULL)''')
        c.execute('''CREATE TABLE IF NOT EXISTS gpa_history (
            id INTEGER PRIMARY KEY, student_id TEXT NOT NULL, revision INTEGER NOT NULL,
            at TEXT NOT NULL, description TEXT NOT NULL, snapshot TEXT NOT NULL,
            UNIQUE(student_id,revision))''')
        c.execute('CREATE INDEX IF NOT EXISTS gpa_history_student ON gpa_history(student_id,id)')


def _student(app, ident):
    if not isinstance(ident, str):
        raise app.ValidationError('Студент не найден')
    student = app.get_record('students', ident)
    if not student:
        raise app.ValidationError('Студент не найден')
    return student


def _card(c, ident):
    row = c.execute('SELECT * FROM gpa_cards WHERE student_id=?', (ident,)).fetchone()
    return dict(row) if row else {'student_id': ident, 'group_name': '', 'grades': '[]', 'revision': 0,
           'data_revision': 0, 'review_status': 'pending', 'review_note': '',
           'review_data_revision': None, 'updated_at': ''}


def _decimal(app, value, field, low, high, positive=False):
    if isinstance(value, bool) or not isinstance(value, (str, int, float, Decimal)):
        raise app.ValidationError(field + ': введите число')
    if isinstance(value, str):
        value = value.strip().replace(',', '.')
        if not re.fullmatch(r'\d+(?:\.\d{1,2})?', value):
            raise app.ValidationError(field + ': допустимо до двух знаков после запятой')
    try:
        number = Decimal(str(value))
    except InvalidOperation:
        raise app.ValidationError(field + ': введите число') from None
    if (not number.is_finite() or number < low or number > high or (positive and number <= 0)
            or number != number.quantize(Decimal('0.01'))):
        raise app.ValidationError(field + ': проверьте диапазон и точность числа')
    return number


def _text(app, value, field, minimum=0, maximum=200):
    if not isinstance(value, str) or not minimum <= len(value.strip()) <= maximum or any(ord(ch) < 32 for ch in value):
        raise app.ValidationError(field + ': заполните корректное значение')
    return value.strip()


def _clean_grades(app, incoming, existing):
    if not isinstance(incoming, list) or len(incoming) > 300:
        raise app.ValidationError('Оценки: укажите не более 300 дисциплин')
    known = {row['id'] for row in existing}
    identifiers = set()
    subjects = set()
    result = []
    for item in incoming:
        if not isinstance(item, dict):
            raise app.ValidationError('Некорректная строка дисциплины')
        ident = item.get('id')
        if ident in (None, ''):
            ident = str(uuid.uuid4())
        elif not isinstance(ident, str) or ident not in known:
            raise app.ValidationError('Строка дисциплины не принадлежит этой карточке. Обновите страницу.')
        if ident in identifiers:
            raise app.ValidationError('Одна строка дисциплины передана несколько раз')
        identifiers.add(ident)
        subject = _text(app, item.get('subject'), 'Дисциплина', 2, 200)
        semester = item.get('semester')
        if isinstance(semester, str) and re.fullmatch('[1-6]', semester):
            semester = int(semester)
        if type(semester) is not int or not 1 <= semester <= 6:
            raise app.ValidationError('Семестр: от 1 до 6')
        key = (semester, ' '.join(subject.casefold().split()))
        if key in subjects:
            raise app.ValidationError('Дисциплина в этом семестре уже указана. Исправьте строку вместо дублирования.')
        subjects.add(key)
        credits = _decimal(app, item.get('credits'), 'Кредиты', Decimal('0'), Decimal('60'), positive=True)
        score = item.get('score')
        if score is None or (isinstance(score, str) and not score.strip()):
            score = None
        else:
            score = _decimal(app, score, 'Балл', Decimal('0'), Decimal('100'))
        result.append({'id': ident, 'subject': subject, 'semester': semester,
                       'credits': float(credits), 'score': float(score) if score is not None else None})
    return sorted(result, key=lambda row: (row['semester'], row['subject'].casefold(), row['id']))


def _mapped(row):
    if row['score'] is None:
        return {**row, 'letter': None, 'points': None}
    grade = next(s for s in SCALE if Decimal(str(row['score'])) >= s['min'])
    return {**row, 'letter': grade['letter'], 'points': grade['points']}


def _totals(rows):
    graded = [r for r in rows if r['score'] is not None]
    credits = sum((Decimal(str(r['credits'])) for r in graded), Decimal(0))
    weighted = sum((Decimal(str(r['points'])) * Decimal(str(r['credits'])) for r in graded), Decimal(0))
    gpa = (weighted / credits).quantize(Decimal('0.01'), rounding=ROUND_HALF_UP) if credits else None
    return {'gpa': float(gpa) if gpa is not None else None, 'credits': float(credits),
            'graded': len(graded), 'total': len(rows)}


def _summary(student, card):
    rows = [_mapped(r) for r in json.loads(card['grades'])]
    summary = {key: student.get(key) for key in ('id', 'name', 'program', 'year')}
    summary.update(group=card['group_name'], **_totals(rows))
    semesters = {r['semester'] for r in rows}
    missing = [s for s in range(1, 7) if s not in semesters]
    incomplete = bool(missing) or summary['graded'] != summary['total'] or not rows
    summary['band'] = 'pending' if incomplete else ('above' if summary['gpa'] >= THRESHOLD else 'below')
    summary['missing_semesters'] = missing
    summary['missing_years'] = [year for year in range(1, 4) if not any((s + 1) // 2 == year for s in semesters)]
    summary['years'] = []
    for year in range(1, 4):
        year_rows = [r for r in rows if (r['semester'] + 1) // 2 == year]
        summary['years'].append({'year': year, **_totals(year_rows),
                                 'missing_semesters': [s for s in (year * 2 - 1, year * 2) if s not in semesters]})
    stale = card['review_data_revision'] is not None and card['review_data_revision'] != card['data_revision']
    summary['review'] = {'status': 'pending' if stale else card['review_status'], 'note': card['review_note'],
                         'stale': stale, 'previous_status': card['review_status'] if stale else None}
    return summary


def _metadata():
    return {'threshold': THRESHOLD, 'scale': [dict(row) for row in SCALE], 'rule': RULE,
            'scale_source': POLICY_SOURCE, 'scale_checked_on': '2026-12-02'}


def overview(app):
    init(app)
    with app.LOCK, _db(app) as c:
        students = [_summary(student, _card(c, student['id'])) for student in app.records('students')]
    return {'students': students, **_metadata()}


def _detail(c, student):
    card = _card(c, student['id'])
    return {'student': _summary(student, card), 'grades': [_mapped(r) for r in json.loads(card['grades'])],
            'revision': card['revision'], 'data_revision': card['data_revision'],
            'history': [dict(row) for row in c.execute(
                'SELECT at,description,revision FROM gpa_history WHERE student_id=? ORDER BY id DESC', (student['id'],))],
            **_metadata()}


def detail(app, student_id):
    init(app)
    with app.LOCK, _db(app) as c:
        return _detail(c, _student(app, student_id))


def save(app, student_id, data):
    init(app)
    if not isinstance(data, dict):
        raise app.ValidationError('Некорректная карточка оценок')
    with app.LOCK, _db(app) as c:
        # Revisions are read after obtaining SQLite's write reservation as well as
        # the application's lock, so two local processes cannot overwrite edits.
        c.execute('BEGIN IMMEDIATE')
        student = _student(app, student_id)
        card = _card(c, student_id)
        if type(data.get('revision')) is not int or data['revision'] != card['revision']:
            raise ConflictError('Карточка изменена в другой вкладке. Обновите данные перед сохранением.')
        group = _text(app, data.get('group', ''), 'Группа', maximum=80)
        rows = _clean_grades(app, data.get('grades'), json.loads(card['grades']))
        payload = _json(rows)
        material_changed = group != card['group_name'] or payload != card['grades']
        data_revision = card['data_revision'] + int(material_changed)
        review_status = card['review_status']; review_note = card['review_note']
        review_data_revision = card['review_data_revision']
        if 'review' in data:
            review = data['review']
            if not isinstance(review, dict) or review.get('status') not in ('pending', 'recommend', 'verify'):
                raise app.ValidationError('Выберите корректную отметку рассмотрения')
            review_status = review['status']
            review_note = review.get('note', '')
            if not isinstance(review_note, str) or len(review_note) > 2000 or any(ord(ch) < 32 and ch not in '\n\r\t' for ch in review_note):
                raise app.ValidationError('Примечание: не более 2000 символов')
            review_note = review_note.strip()
            review_data_revision = data_revision
        review_changed = (review_status, review_note, review_data_revision) != (
            card['review_status'], card['review_note'], card['review_data_revision'])
        if not material_changed and not review_changed:
            return _detail(c, student)
        card.update(group_name=group, grades=payload, data_revision=data_revision,
                    revision=card['revision'] + 1, review_status=review_status, review_note=review_note,
                    review_data_revision=review_data_revision, updated_at=app.now())
        c.execute('''INSERT INTO gpa_cards (student_id,group_name,grades,revision,data_revision,review_status,review_note,review_data_revision,updated_at) VALUES (?,?,?,?,?,?,?,?,?)
                     ON CONFLICT(student_id) DO UPDATE SET group_name=excluded.group_name,grades=excluded.grades,
                     revision=excluded.revision,data_revision=excluded.data_revision,review_status=excluded.review_status,
                     review_note=excluded.review_note,review_data_revision=excluded.review_data_revision,
                     updated_at=excluded.updated_at''',
                  tuple(card[key] for key in ('student_id', 'group_name', 'grades', 'revision', 'data_revision',
                                             'review_status', 'review_note', 'review_data_revision', 'updated_at')))
        pieces = []
        if material_changed:
            pieces.append('Обновлены дисциплины/группа: строк ' + str(len(rows)) + ', оценено ' + str(sum(r['score'] is not None for r in rows)))
        if review_changed:
            pieces.append('Записана отметка сотрудника: ' + {'pending': 'ожидает рассмотрения', 'recommend': 'рекомендовать', 'verify': 'проверить'}[review_status])
        elif material_changed and review_data_revision is not None:
            pieces.append('Прежнее рассмотрение требует повторного подтверждения')
        description = '. '.join(pieces)
        # Audit snapshot shares the transaction with card changes. A failed audit
        # insert rolls back the entire save, rather than leaving an unlogged edit.
        snapshot = {**card, 'grades': rows, 'material_sha256': hashlib.sha256(payload.encode('utf-8')).hexdigest()}
        c.execute('INSERT INTO gpa_history(student_id,revision,at,description,snapshot) VALUES (?,?,?,?,?)',
                  (student_id, card['revision'], card['updated_at'], description, _json(snapshot)))
        return _detail(c, student)


def can_delete(app, student_id):
    init(app)
    with app.LOCK, _db(app) as c:
        # A mistaken card can be cleared and its student profile removed. Audit
        # snapshots remain keyed by the old stable UUID; deletion never removes
        # this module's historical snapshots or assigns them to another person.
        card = _card(c, student_id)
        return not (json.loads(card['grades']) or card['review_status'] != 'pending' or card['review_note'])


def seed(app):
    """Explicit optional seed for the three exact legacy synthetic demo profiles.

    Never called by init/overview/detail, never replaces an existing card, and
    never fabricates records for an arbitrary user/student list.
    """
    init(app)
    examples = {
        ('Алина Серикова', 'Информационные системы', 'Ахметов М. К.'): (95, 90),
        ('Данияр Ибраев', 'Программная инженерия', 'Смагулова А. Т.'): (85, 80),
        ('Мария Волкова', 'Информационные системы', 'Ахметов М. К.'): (90, None),
    }
    subjects = {
        1: ('Математический анализ', 'Введение в программирование'),
        2: ('Линейная алгебра', 'Алгоритмы и структуры данных'),
        3: ('Объектно-ориентированное программирование', 'Базы данных'),
        4: ('Веб-программирование', 'Операционные системы'),
        5: ('Компьютерные сети', 'Тестирование программного обеспечения'),
        6: ('Архитектура программных систем', 'Проектирование информационных систем'),
    }
    count = 0
    with app.LOCK:
        for student in app.records('students'):
            scores = examples.get((student.get('name'), student.get('program'), student.get('supervisor')))
            if scores is None:
                continue
            with _db(app) as c:
                if c.execute('SELECT 1 FROM gpa_cards WHERE student_id=?', (student['id'],)).fetchone():
                    continue
            grades = [{'subject': subject, 'semester': semester, 'credits': 3,
                       'score': scores[index]} for semester in range(1, 7)
                      for index, subject in enumerate(subjects[semester])]
            save(app, student['id'], {'revision': 0, 'group': 'DEMO-3', 'grades': grades})
            count += 1
    return {'seeded': count}
