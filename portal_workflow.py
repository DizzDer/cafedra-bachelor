"""Local approval register and immutable signing packets. No simulated EDS.

All acknowledgements are operator declarations, not authenticated signatures.
SHA-256 exposes accidental/local tampering; it is not a trusted timestamp or EDS.
"""
import base64
import hashlib
import json
import uuid

import office


NOTICE = {
    'ru': 'Внутреннее согласование фиксирует запись оператора. Это не ЭЦП и не подтверждение полномочий подписанта. Бумажная подпись отмечается со слов ответственного лица. Для юридически значимой электронной подписи требуется проверяемая интеграция с удостоверяющим центром и проверка сертификата.',
    'kk': 'Ішкі келісу оператордың жазбасын тіркейді. Бұл ЭЦҚ немесе қол қоюшы өкілеттігінің расталуы емес. Қағаздағы қол жауапты тұлғаның мәлімдемесі бойынша белгіленеді. Заңдық маңызы бар электрондық қол үшін куәландырушы орталықпен интеграция және сертификатты тексеру қажет.',
}
STATUSES = ('draft', 'in_review', 'ready_to_sign', 'paper_recorded', 'returned')


def _json(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':'), allow_nan=False)


def _sha(raw):
    return hashlib.sha256(raw).hexdigest()


def init(core):
    core.DATA.mkdir(parents=True, exist_ok=True)
    with core.LOCK, office.db(core) as c:
        c.execute('''CREATE TABLE IF NOT EXISTS portal_workflows (
            form_id TEXT PRIMARY KEY, status TEXT NOT NULL,
            bound_version INTEGER, bound_hash TEXT, snapshot_id TEXT,
            signers TEXT NOT NULL, revision INTEGER NOT NULL,
            updated_at TEXT NOT NULL, paper_reference TEXT NOT NULL,
            audit_head TEXT NOT NULL, audit_count INTEGER NOT NULL)''')
        c.execute('''CREATE TABLE IF NOT EXISTS portal_snapshots (
            id TEXT PRIMARY KEY, form_id TEXT NOT NULL, version INTEGER NOT NULL,
            content_hash TEXT NOT NULL, payload TEXT NOT NULL,
            docx_hash TEXT NOT NULL, docx BLOB NOT NULL, created_at TEXT NOT NULL,
            UNIQUE(form_id, version, content_hash))''')
        c.execute('''CREATE TABLE IF NOT EXISTS portal_workflow_events (
            id INTEGER PRIMARY KEY, form_id TEXT NOT NULL,
            payload TEXT NOT NULL, previous_hash TEXT NOT NULL,
            entry_hash TEXT NOT NULL)''')
        c.execute('CREATE INDEX IF NOT EXISTS portal_events_form ON portal_workflow_events(form_id,id)')


def _source(core, c, ident):
    row = c.execute('SELECT * FROM forms WHERE id=?', (ident,)).fetchone()
    if not row:
        raise core.ValidationError('Құжат табылмады / Документ не найден')
    result = dict(row)
    result['snapshot'] = json.loads(row['payload'])
    result['version'] = 1 + c.execute('SELECT COUNT(*) FROM form_history WHERE form_id=?', (ident,)).fetchone()[0]
    result['content_hash'] = _sha(_json(result['snapshot']).encode('utf-8'))
    return result


def _workflow(core, c, ident):
    c.execute("INSERT OR IGNORE INTO portal_workflows VALUES (?, 'draft', NULL, NULL, NULL, '[]', 0, ?, '', '', 0)", (ident, core.now()))
    return dict(c.execute('SELECT * FROM portal_workflows WHERE form_id=?', (ident,)).fetchone())


def _events(c, ident):
    return [dict(r) for r in c.execute('SELECT * FROM portal_workflow_events WHERE form_id=? ORDER BY id', (ident,))]


def _state_material(w):
    return {key: w[key] for key in ('status', 'bound_version', 'bound_hash', 'snapshot_id', 'signers',
                                  'revision', 'updated_at', 'paper_reference')}


def _integrity(c, w):
    previous = ''
    rows = _events(c, w['form_id'])
    for number, row in enumerate(rows, 1):
        try:
            event = json.loads(row['payload'])
            if event['sequence'] != number or event['form_id'] != w['form_id']:
                return False
        except (ValueError, KeyError, TypeError):
            return False
        calculated = _sha((previous + '\n' + row['payload']).encode('utf-8'))
        if row['previous_hash'] != previous or row['entry_hash'] != calculated:
            return False
        previous = row['entry_hash']
    if len(rows) != w['audit_count'] or previous != w['audit_head']:
        return False
    if rows:
        return event.get('state') == _state_material(w)
    return w['status'] == 'draft' and w['revision'] == 0 and not w['bound_hash'] and w['signers'] == '[]'


def _append(core, c, w, action, actor, details):
    stored = dict(c.execute('SELECT * FROM portal_workflows WHERE form_id=?', (w['form_id'],)).fetchone())
    if not _integrity(c, stored):
        raise core.ValidationError('Цепочка журнала нарушена. Изменения заблокированы; восстановите проверенную резервную копию.')
    w.update(updated_at=core.now(), revision=w['revision'] + 1)
    event = {'id': str(uuid.uuid4()), 'form_id': w['form_id'],
             'sequence': w['audit_count'] + 1, 'at': w['updated_at'],
             'action': action, 'actor': actor, 'details': details, 'state': _state_material(w)}
    payload = _json(event)
    digest = _sha((w['audit_head'] + '\n' + payload).encode('utf-8'))
    c.execute('INSERT INTO portal_workflow_events(form_id,payload,previous_hash,entry_hash) VALUES (?,?,?,?)',
              (w['form_id'], payload, w['audit_head'], digest))
    w.update(audit_head=digest, audit_count=event['sequence'])


def _save(c, w):
    c.execute('''UPDATE portal_workflows SET status=?,bound_version=?,bound_hash=?,snapshot_id=?,
                 signers=?,revision=?,updated_at=?,paper_reference=?,audit_head=?,audit_count=? WHERE form_id=?''',
              (w['status'], w['bound_version'], w['bound_hash'], w['snapshot_id'], w['signers'],
               w['revision'], w['updated_at'], w['paper_reference'], w['audit_head'], w['audit_count'], w['form_id']))


def _sync(core, ident):
    """Commit invalidation separately, including when the following command fails."""
    with office.db(core) as c:
        source = _source(core, c, ident)
        w = _workflow(core, c, ident)
        changed = w['bound_version'] is not None and (
            source['version'] != w['bound_version'] or source['content_hash'] != w['bound_hash'])
        if changed and _integrity(c, w):
            details = {
                'previous_version': w['bound_version'], 'previous_hash': w['bound_hash'],
                'current_version': source['version'], 'current_hash': source['content_hash']}
            w.update(status='draft', bound_version=None, bound_hash=None, snapshot_id=None, signers='[]', paper_reference='')
            _append(core, c, w, 'content_changed', 'system', details)
            _save(c, w)
        return changed


def _recommended(source):
    s = source['snapshot']; p = s.get('profile', {}); v = s.get('values', {})
    if s.get('kind') == 'protocol':
        return ([{'role': 'Төраға / Председатель', 'name': p.get('chair', '')}]
                + [{'role': 'ГАК мүшесі / Член ГАК', 'name': n.strip()} for n in p.get('members', '').splitlines() if n.strip()]
                + [{'role': 'Хатшы / Секретарь', 'name': p.get('secretary', '')}])
    return [{'role': 'Оқытушы / Преподаватель', 'name': v.get('teacher', '')},
            {'role': 'Декан', 'name': p.get('dean', '')}]


def _view(c, source, w):
    events = []
    for row in _events(c, w['form_id']):
        try:
            event = json.loads(row['payload'])
            if not isinstance(event, dict):
                raise ValueError('Invalid event')
        except (ValueError, TypeError):
            event = {'action': 'invalid_event', 'actor': '', 'at': '', 'details': {'comment': 'Повреждённая запись журнала'}}
        events.append(dict(event, hash=row['entry_hash'], previous_hash=row['previous_hash']))
    return {'id': w['form_id'], 'form_id': w['form_id'], 'kind': source['kind'], 'title': source['title'],
            'version': source['version'], 'current_hash': source['content_hash'], 'status': w['status'],
            'revision': w['revision'], 'updated_at': w['updated_at'], 'bound_version': w['bound_version'],
            'bound_hash': w['bound_hash'], 'signers': json.loads(w['signers']), 'recommended_signers': _recommended(source),
            'paper_reference': w['paper_reference'], 'events': events, 'integrity_ok': _integrity(c, w),
            'can_download_packet': bool(w['snapshot_id']), 'signature_verified': False}


def state(core):
    init(core)
    with core.LOCK:
        with office.db(core) as c:
            ids = [r[0] for r in c.execute('SELECT id FROM forms ORDER BY stamp DESC')]
        for ident in ids:
            _sync(core, ident)
        with office.db(core) as c:
            result = [_view(c, _source(core, c, ident), _workflow(core, c, ident)) for ident in ids]
    return {'documents': result, 'counts': {s: sum(r['status'] == s for r in result) for s in STATUSES},
            'capabilities': {'qualified_signature': False, 'internal_approval': True, 'paper_declaration': True,
                             'signing_packet': True, 'authenticated_signers': False}, 'notice': NOTICE}


def _text(core, data, key, minimum=0, maximum=200):
    value = data.get(key, '')
    if not isinstance(value, str) or not minimum <= len(value.strip()) <= maximum or any(ord(c) < 32 and c not in '\r\n\t' for c in value):
        raise core.ValidationError('Заполните корректно поле: ' + key)
    return value.strip()


def _signers(core, data):
    signers = data.get('signers')
    if not isinstance(signers, list) or not 1 <= len(signers) <= 15:
        raise core.ValidationError('Укажите от 1 до 15 согласующих')
    result = []; seen = set()
    for signer in signers:
        if not isinstance(signer, dict):
            raise core.ValidationError('Некорректный список согласующих')
        item = {'role': _text(core, signer, 'role', 2), 'name': _text(core, signer, 'name', 3)}
        key = ' '.join(item['name'].casefold().split())
        if key in seen:
            raise core.ValidationError('Один согласующий указан несколько раз')
        seen.add(key); result.append(item)
    return result


def transition(core, form_id, data):
    init(core)
    if not isinstance(data, dict):
        raise core.ValidationError('Некорректный запрос')
    with core.LOCK:
        if _sync(core, form_id):
            raise core.ValidationError('Документ изменён: старое согласование отменено. Обновите реестр и отправьте новую версию.')
        with office.db(core) as c:
            source = _source(core, c, form_id); w = _workflow(core, c, form_id)
            if type(data.get('expected_revision')) is not int or data['expected_revision'] != w['revision']:
                raise core.ValidationError('Карточка обновлена в другой вкладке. Обновите реестр.')
            if not _integrity(c, w):
                raise core.ValidationError('Цепочка журнала нарушена. Изменения заблокированы.')
            actor = _text(core, data, 'actor', 3)
            comment = _text(core, data, 'comment', maximum=2000)
            action = data.get('action'); details = {'comment': comment}
            if action == 'submit':
                if w['status'] not in ('draft', 'returned'):
                    raise core.ValidationError('Эту версию уже отправили на согласование')
                signers = _signers(core, data)
                snapshot = c.execute('SELECT id FROM portal_snapshots WHERE form_id=? AND version=? AND content_hash=?',
                                     (form_id, source['version'], source['content_hash'])).fetchone()
                if snapshot:
                    snapshot_id = snapshot[0]
                else:
                    snapshot_id = str(uuid.uuid4()); document = office.render_docx(source['snapshot'])
                    c.execute('INSERT INTO portal_snapshots VALUES (?,?,?,?,?,?,?,?)', (snapshot_id, form_id,
                              source['version'], source['content_hash'], _json(source['snapshot']), _sha(document), document, core.now()))
                w.update(status='in_review', bound_version=source['version'], bound_hash=source['content_hash'],
                         snapshot_id=snapshot_id, signers=_json(signers), paper_reference='')
                details.update(version=source['version'], content_hash=source['content_hash'], signers=signers)
            elif action == 'approve':
                if w['status'] != 'in_review':
                    raise core.ValidationError('Документ не находится на согласовании')
                signers = json.loads(w['signers']); pending = next(i for i, s in enumerate(signers) if not s.get('approved_at'))
                if type(data.get('signer_index')) is not int or data['signer_index'] != pending:
                    raise core.ValidationError('Подтверждайте согласующих по очереди')
                signers[pending].update(approved_at=core.now(), recorded_by=actor, comment=comment,
                                        acknowledgement_type='operator_recorded')
                w.update(signers=_json(signers), status='ready_to_sign' if all(s.get('approved_at') for s in signers) else 'in_review')
                details.update(signer_index=pending, signer_name=signers[pending]['name'], declaration='operator_recorded_not_signature')
            elif action == 'return':
                if w['status'] not in ('in_review', 'ready_to_sign') or not comment:
                    raise core.ValidationError('Возврат доступен до подписи; укажите причину')
                w['status'] = 'returned'
            elif action == 'record_paper':
                if w['status'] != 'ready_to_sign':
                    raise core.ValidationError('Сначала завершите внутреннее согласование')
                if data.get('confirmed') is not True:
                    raise core.ValidationError('Подтвердите, что бумажный оригинал подписан и проверен ответственным лицом')
                reference = _text(core, data, 'paper_reference', 3, 500)
                w.update(status='paper_recorded', paper_reference=reference)
                details.update(paper_reference=reference, declaration='paper_original_reported_by_operator_not_eds')
            elif action == 'reset':
                if w['status'] == 'draft' or not comment:
                    raise core.ValidationError('Укажите причину повторного открытия документа')
                w.update(status='draft', bound_version=None, bound_hash=None, snapshot_id=None, signers='[]', paper_reference='')
            else:
                raise core.ValidationError('Неизвестное действие. Электронная подпись в этой версии не подключена.')
            _append(core, c, w, action, actor, details); _save(c, w)
            return {'ok': True, 'document': _view(c, source, w), 'notice': NOTICE}


def packet(core, form_id):
    init(core)
    with core.LOCK:
        _sync(core, form_id)
        with office.db(core) as c:
            source = _source(core, c, form_id); w = _workflow(core, c, form_id)
            if not _integrity(c, w):
                raise core.ValidationError('Журнал повреждён. Пакет не может быть сформирован.')
            if not w['snapshot_id']:
                raise core.ValidationError('Сначала отправьте текущую версию на согласование')
            snap = c.execute('SELECT * FROM portal_snapshots WHERE id=?', (w['snapshot_id'],)).fetchone()
            if not snap or _sha(snap['docx']) != snap['docx_hash'] or _sha(snap['payload'].encode('utf-8')) != snap['content_hash']:
                raise core.ValidationError('Контрольная сумма зафиксированного документа не совпадает')
            view = _view(c, source, w)
            return {'format': 'AIU_LOCAL_SIGNING_PACKET', 'format_version': 1, 'generated_at': core.now(),
                    'document': view, 'snapshot': json.loads(snap['payload']), 'snapshot_sha256': snap['content_hash'],
                    'artifact': {'filename': 'AIU_' + form_id + '_v' + str(snap['version']) + '.docx',
                                 'media_type': 'application/vnd.openxmlformats-officedocument.wordprocessingml.document',
                                 'sha256': snap['docx_hash'], 'content_base64': base64.b64encode(snap['docx']).decode('ascii')},
                    'audit_head': w['audit_head'], 'audit_count': w['audit_count'], 'integrity_ok': True,
                    'integrity_scope': 'Local SHA-256 chain; not an independent timestamp or qualified signature',
                    'signature_verified': False, 'notice': NOTICE}


def verify_audit(core, form_id):
    init(core)
    with core.LOCK, office.db(core) as c:
        _source(core, c, form_id)
        w = _workflow(core, c, form_id)
        return {'ok': _integrity(c, w), 'head': w['audit_head'], 'count': w['audit_count']}
