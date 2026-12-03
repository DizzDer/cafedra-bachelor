"""Private source library and reproducible document exports.

Original files are served byte for byte. Generated exports contain blank signature
lines; neither the archive manifest nor an internal hash is an electronic signature.
"""
import hashlib
import io
import json
import zipfile
from pathlib import Path

import office


ROOT = Path(__file__).resolve().parent
ORIGINAL_ROOT = ROOT / 'source_data' / 'originals'
ORIGINALS = {
    'teacher-original': {
        'filename': 'original-plan.doc',
        'mime': 'application/msword',
        'title': 'Индивидуальный план преподавателя · исходный DOC',
        'title_kk': 'Оқытушының жеке жоспары · бастапқы DOC',
        'kind': 'teacher', 'language': 'kk-ru',
    },
    'protocol-kk': {
        'filename': 'protocol-kk.pdf', 'mime': 'application/pdf',
        'title': 'ДР · исходный образец на казахском',
        'title_kk': 'ДР · қазақ тіліндегі бастапқы үлгі',
        'kind': 'protocol', 'language': 'kk',
    },
    'protocol-ru': {
        'filename': 'protocol-ru.pdf', 'mime': 'application/pdf',
        'title': 'ДР · исходный образец на русском',
        'title_kk': 'ДР · орыс тіліндегі бастапқы үлгі',
        'kind': 'protocol', 'language': 'ru',
    },
}
NOTICE = (
    'Исходные файлы предоставлены пользователем и доступны только после входа. '
    'Подписи и печати в исходных сканах не переносятся в новые документы. '
    'SHA-256 подтверждает совпадение байтов, а не полномочия подписанта или ЭЦП.'
)


def _json_bytes(value):
    return (json.dumps(value, ensure_ascii=False, sort_keys=True, indent=2) + '\n').encode('utf-8')


def _digest(content):
    return hashlib.sha256(content).hexdigest()


def _stable_docx(content):
    """Normalize ZIP container timestamps without changing any OOXML part bytes."""
    output = io.BytesIO()
    with zipfile.ZipFile(io.BytesIO(content)) as source:
        with zipfile.ZipFile(output, 'w', zipfile.ZIP_DEFLATED) as target:
            for item in source.infolist():
                entry = zipfile.ZipInfo(item.filename, (2026, 1, 1, 0, 0, 0))
                entry.compress_type = zipfile.ZIP_DEFLATED
                entry.external_attr = item.external_attr
                target.writestr(entry, source.read(item.filename))
    return output.getvalue()


def originals(core):
    """Return fixed source IDs and metadata without disclosing filesystem paths."""
    result = []
    for ident, source in ORIGINALS.items():
        path = ORIGINAL_ROOT / source['filename']
        item = {'id': ident, **source, 'available': path.is_file(), 'notice': NOTICE}
        if item['available']:
            content = path.read_bytes()
            item.update(size=len(content), sha256=_digest(content))
        result.append(item)
    return result


def original(core, ident):
    """Return (content, MIME, safe filename) for an allowlisted original only."""
    if not isinstance(ident, str) or ident not in ORIGINALS:
        raise core.ValidationError('Исходный файл не найден')
    source = ORIGINALS[ident]
    path = ORIGINAL_ROOT / source['filename']
    if not path.is_file():
        raise core.ValidationError('Исходный файл отсутствует в комплекте проекта')
    return path.read_bytes(), source['mime'], source['filename']


def history(core, form_id):
    """Return ordered, immutable historical snapshots followed by current version."""
    with core.LOCK, office.db(core) as con:
        current = con.execute('SELECT stamp,payload FROM forms WHERE id=?', (form_id,)).fetchone()
        if current is None:
            raise core.ValidationError('Форма не найдена')
        rows = list(con.execute(
            'SELECT stamp,payload FROM form_history WHERE form_id=? ORDER BY id', (form_id,)))
        rows.append(current)
        versions = []
        for index, row in enumerate(rows, 1):
            snapshot = json.loads(row['payload'])
            versions.append({
                'version': index, 'stamp': row['stamp'],
                'title': snapshot['title'], 'kind': snapshot['kind'],
                'language': snapshot['language'], 'current': index == len(rows),
                'sha256': _digest(_json_bytes(snapshot)), 'snapshot': snapshot,
            })
    return {'id': form_id, 'current_version': len(versions), 'versions': versions}


def version(core, form_id, version_number):
    """Return the exact saved snapshot. Version numbering starts at one."""
    if isinstance(version_number, bool) or not isinstance(version_number, int) or version_number < 1:
        raise core.ValidationError('Некорректный номер версии')
    result = history(core, form_id)
    if version_number > result['current_version']:
        raise core.ValidationError('Версия документа не найдена')
    return result['versions'][version_number - 1]['snapshot']


def bundle(core, form_id):
    """Return a ZIP of a consistent saved version and verifiable file manifest."""
    with core.LOCK:
        result = history(core, form_id)
        current = result['versions'][-1]
        snapshot = current['snapshot']
        preview = office.render_html(snapshot).replace(b'"/document.css"', b'"document.css"')
        preview = preview.replace(b'"/document.js"', b'"document.js"')
        files = {
            'document.docx': _stable_docx(office.render_docx(snapshot)),
            'preview.html': preview,
            'snapshot.json': _json_bytes(snapshot),
            'document.css': (ROOT / 'static' / 'document.css').read_bytes(),
            'document.js': (ROOT / 'static' / 'document.js').read_bytes(),
        }
        manifest = {
            'format': 'aiu-document-bundle/v1', 'form_id': form_id,
            'version': current['version'], 'saved_at': current['stamp'],
            'title': snapshot['title'], 'kind': snapshot['kind'],
            'language': snapshot['language'], 'snapshot_sha256': current['sha256'],
            'signature_status': 'unsigned',
            'notice_ru': 'Пакет для проверки и подписания уполномоченными лицами. '
                         'Не содержит новой подписи, печати или ЭЦП. Хеш не является ЭЦП.',
            'notice_kk': 'Уәкілетті тұлғалардың тексеруі мен қол қоюына арналған пакет. '
                         'Жаңа қолтаңба, мөр немесе ЭЦҚ жоқ. Хеш ЭЦҚ болып табылмайды.',
            'files': {name: {'sha256': _digest(content), 'size': len(content)}
                      for name, content in files.items()},
        }
        files['manifest.json'] = _json_bytes(manifest)
    output = io.BytesIO()
    with zipfile.ZipFile(output, 'w', zipfile.ZIP_DEFLATED) as archive:
        for name, content in files.items():
            # Fixed timestamps make export bytes reproducible for a saved version.
            entry = zipfile.ZipInfo(name, (2026, 1, 1, 0, 0, 0))
            entry.compress_type = zipfile.ZIP_DEFLATED
            archive.writestr(entry, content)
    return output.getvalue()
