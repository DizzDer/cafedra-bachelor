(function () {
  'use strict';

  const E = (value) =>
    String(value ?? '').replace(
      /[&<>"']/g,
      (ch) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' })[ch],
    );
  const Q = (selector) => document.querySelector(selector);
  const reviewLabels = {
    pending: 'Не рассмотрено',
    recommend: 'Рекомендовано к рассмотрению',
    verify: 'Требует проверки',
  };
  const bandLabels = { above: 'GPA от 3.50', below: 'GPA ниже 3.50', pending: 'Недостаточно данных' };
  const S = {
    generation: 0,
    listRequest: 0,
    detailRequest: 0,
    selected: '',
    overview: null,
    details: new Map(),
    drafts: new Map(),
    archived: new Map(),
    query: '',
    band: '',
    group: '',
    sort: 'name',
    year: 0,
    loading: false,
    detailLoading: false,
    error: '',
    listError: '',
    nextKey: 1,
  };
  let calculationFrame = null;
  const active = () => typeof current !== 'undefined' && current === 'gpa' && !!Q('#gpa-root');
  const root = () => Q('#gpa-root');
  const clone = (value) => JSON.parse(JSON.stringify(value));
  const number = (value) =>
    Number(
      String(value ?? '')
        .trim()
        .replace(',', '.'),
    );
  const blank = (value) => value === null || value === undefined || String(value).trim() === '';
  const pretty = (value) =>
    value === null || value === undefined || !Number.isFinite(Number(value))
      ? '—'
      : Number(value).toFixed(2);
  const creditLabel = (value) =>
    Number(value || 0).toLocaleString('ru-RU', { maximumFractionDigits: 4 });
  const dateLabel = (value) => {
    if (!value) return '—';
    const d = new Date(value);
    return Number.isNaN(d.getTime())
      ? String(value).replace('T', ' ')
      : d.toLocaleString('ru-RU', {
          day: '2-digit',
          month: 'short',
          year: 'numeric',
          hour: '2-digit',
          minute: '2-digit',
        });
  };
  function tell(message) {
    if (typeof toast === 'function') toast(message);
  }
  function apiGpa(path = '', method = 'GET', body) {
    return api('gpa' + (path ? '/' + encodeURIComponent(path) : ''), method, body);
  }
  function newKey() {
    return 'draft-' + S.nextKey++;
  }
  function normalizeGrade(row) {
    return {
      key: row.id !== undefined && row.id !== null ? 'saved-' + row.id : newKey(),
      id: row.id,
      subject: String(row.subject || ''),
      semester: String(row.semester || 1),
      credits: blank(row.credits) ? '' : String(row.credits),
      score: blank(row.score) ? '' : String(row.score),
      examImported: false,
      examVerified: false,
    };
  }
  function draftFrom(detail) {
    return {
      id: String(detail.student.id),
      baseRevision: detail.revision,
      group: String(detail.student.group || ''),
      grades: (detail.grades || []).map(normalizeGrade),
      reviewStatus: detail.student.review?.status || 'pending',
      reviewNote: detail.student.review?.note || '',
      reviewTouched: false,
      reviewAck: false,
      dirty: false,
      saving: false,
      conflict: false,
      error: '',
      removed: [],
      savedAt: '',
    };
  }
  function currentDraft() {
    return S.drafts.get(S.selected);
  }
  function currentDetail() {
    return S.details.get(S.selected);
  }
  function threshold() {
    return Number(currentDetail()?.threshold ?? S.overview?.threshold ?? 3.5);
  }
  function scale() {
    return [...(currentDetail()?.scale || S.overview?.scale || [])].sort(
      (a, b) => Number(b.min) - Number(a.min),
    );
  }

  // Exact rational arithmetic gives the same HALF_UP rounding as the server,
  // including e.g. 3.495 -> 3.50. The server remains authoritative after save.
  function gcd(a, b) {
    a = a < 0n ? -a : a;
    while (b) {
      const r = a % b;
      a = b;
      b = r;
    }
    return a || 1n;
  }
  function fraction(n, d = 1n) {
    const g = gcd(n, d);
    return { n: n / g, d: d / g };
  }
  function decimal(value) {
    let s = String(value).trim().replace(',', '.');
    if (!/^[+]?(?:\d+(?:\.\d*)?|\.\d+)(?:e[+-]?\d+)?$/i.test(s)) return null;
    const parts = s.replace(/^\+/, '').toLowerCase().split('e');
    let exponent = Number(parts[1] || 0);
    if (!Number.isInteger(exponent) || Math.abs(exponent) > 20) return null;
    const text = parts[0],
      dot = text.indexOf('.'),
      precision = dot < 0 ? 0 : text.length - dot - 1;
    const digits = text.replace('.', '');
    exponent -= precision;
    const n = BigInt(digits || '0');
    return exponent >= 0 ? fraction(n * 10n ** BigInt(exponent)) : fraction(n, 10n ** BigInt(-exponent));
  }
  const add = (a, b) => fraction(a.n * b.d + b.n * a.d, a.d * b.d);
  const multiply = (a, b) => fraction(a.n * b.n, a.d * b.d);
  function roundedGpa(weighted, credits) {
    if (!credits.n) return null;
    const n = weighted.n * credits.d * 100n,
      d = weighted.d * credits.n;
    const cents = (n * 2n + d) / (2n * d);
    return Number(cents) / 100;
  }
  function gradeFor(score) {
    if (blank(score)) return null;
    const value = number(score);
    if (!Number.isFinite(value) || value < 0 || value > 100) return null;
    return scale().find((row) => value >= Number(row.min)) || null;
  }
  function calculate(rows, semesters = [1, 2, 3, 4, 5, 6]) {
    let weighted = fraction(0n),
      credits = fraction(0n),
      graded = 0,
      pending = 0,
      invalid = 0;
    const seen = new Set();
    for (const row of rows) {
      const semester = number(row.semester);
      if (!semesters.includes(semester)) continue;
      seen.add(semester);
      const c = number(row.credits),
        cFraction = decimal(row.credits),
        grade = gradeFor(row.score);
      const validCredit = !blank(row.credits) && Number.isFinite(c) && c > 0 && c <= 60 && !!cFraction;
      if (
        !String(row.subject).trim() ||
        !validCredit ||
        (!blank(row.score) && !grade) ||
        (row.examImported && !row.examVerified)
      )
        invalid++;
      if (blank(row.score)) {
        pending++;
        continue;
      }
      if (!grade || !validCredit) continue;
      const points = decimal(grade.points);
      if (!points) continue;
      weighted = add(weighted, multiply(cFraction, points));
      credits = add(credits, cFraction);
      graded++;
    }
    const missing = semesters.filter((s) => !seen.has(s)),
      gpa = roundedGpa(weighted, credits),
      complete = !missing.length && !pending && !invalid && gpa !== null;
    return {
      gpa,
      credits: Number(credits.n) / Number(credits.d),
      graded,
      total: rows.filter((r) => semesters.includes(number(r.semester))).length,
      pending,
      missing,
      invalid,
      band: complete ? (gpa >= threshold() ? 'above' : 'below') : 'pending',
    };
  }
  function badge(band, label) {
    return (
      '<span class="gpa-badge gpa-' + E(band) + '">' + E(label || bandLabels[band] || band) + '</span>'
    );
  }
  function markDirty({ review = false, resetAck = true } = {}) {
    const d = currentDraft();
    if (!d) return;
    d.dirty = true;
    d.error = '';
    if (review) d.reviewTouched = true;
    else if (resetAck) d.reviewAck = false;
    scheduleCalculation();
  }
  function scheduleCalculation() {
    if (calculationFrame !== null) cancelAnimationFrame(calculationFrame);
    calculationFrame = requestAnimationFrame(() => {
      calculationFrame = null;
      if (active()) refreshComputed();
    });
  }
  function closeDialog() {
    const dialog = Q('#gpa-dialog');
    if (dialog?.open) dialog.close();
  }
  function dialog(title, html) {
    let el = Q('#gpa-dialog');
    if (!el) {
      el = document.createElement('dialog');
      el.id = 'gpa-dialog';
      el.className = 'gpa-dialog';
      el.setAttribute('aria-labelledby', 'gpa-dialog-title');
      document.body.append(el);
    }
    el.innerHTML =
      '<div class="dialog-head"><h2 id="gpa-dialog-title">' +
      E(title) +
      '</h2><button type="button" class="icon" data-gpa="close-dialog" aria-label="Закрыть">×</button></div><div class="gpa-dialog-body">' +
      html +
      '</div>';
    if (!el.open) el.showModal();
  }

  function allStudents() {
    return S.overview?.students || [];
  }
  function filteredStudents() {
    const query = S.query.trim().toLocaleLowerCase();
    return allStudents()
      .filter(
        (s) =>
          (!S.band || s.band === S.band) &&
          (!S.group || String(s.group || '') === S.group) &&
          (!query || [s.name, s.program, s.group].join(' ').toLocaleLowerCase().includes(query)),
      )
      .sort((a, b) =>
        S.sort === 'gpa'
          ? Number(b.gpa ?? -1) - Number(a.gpa ?? -1) ||
            String(a.name).localeCompare(String(b.name), 'ru')
          : String(a.name).localeCompare(String(b.name), 'ru'),
      );
  }
  function metrics() {
    const students = allStudents();
    return (
      '<div class="gpa-metrics">' +
      [
        [students.length, 'Студентов', 'В текущей базе'],
        [
          students.filter((s) => s.band === 'above').length,
          'GPA от ' + pretty(threshold()),
          'Полные данные за 6 семестров',
        ],
        [students.filter((s) => s.band === 'below').length, 'Ниже порога', 'Нужен анализ преподавателя'],
        [
          students.filter((s) => s.band === 'pending').length,
          'Неполные данные',
          'Не хватает оценок / семестров',
        ],
      ]
        .map(
          ([n, t, h]) =>
            '<div class="gpa-metric"><span>' +
            E(t) +
            '</span><strong>' +
            E(n) +
            '</strong><small>' +
            E(h) +
            '</small></div>',
        )
        .join('') +
      '</div>'
    );
  }
  function shell() {
    const groups = [
      ...new Set(
        allStudents()
          .map((s) => String(s.group || ''))
          .filter(Boolean),
      ),
    ].sort((a, b) => a.localeCompare(b, 'ru'));
    return (
      '<section id="gpa-root" class="gpa-module"><div class="gpa-intro"><div><p class="eyebrow">БАКАЛАВРИАТ · УСПЕВАЕМОСТЬ</p><h2>Оценки, кредиты и GPA</h2><p>От первого семестра до сводки за три курса. Пересчёт при вводе, сохранение — по вашему решению.</p></div><div class="gpa-intro-actions"><span class="gpa-threshold">Внутренний порог <b>' +
      pretty(S.overview?.threshold ?? 3.5) +
      '</b></span><a href="/api/gpa.csv" class="secondary gpa-download">CSV по всей базе</a></div></div><div id="gpa-cohort-metrics">' +
      metrics() +
      '</div><div class="gpa-policy-note"><span class="gpa-note-symbol" aria-hidden="true">i</span><p>GPA считается по <strong>итоговым оценкам из транскрипта</strong>, с весом в кредитах. Порог ' +
      pretty(S.overview?.threshold ?? 3.5) +
      ' — индикатор для внутреннего рассмотрения, а не решение о допуске, поступлении или отчислении. <a href="https://aiu.kz/students/documents?lang=kk" target="_blank" rel="noopener noreferrer">Академические документы AIU</a></p></div><div id="gpa-list-error"></div><div class="gpa-layout"><aside class="gpa-roster card"><div class="gpa-roster-head"><h3>Студенты</h3><button type="button" class="ghost" data-gpa="refresh" aria-label="Обновить список">Обновить</button></div><div class="gpa-roster-tools"><label class="gpa-search-label">Поиск<input id="gpa-search" type="search" placeholder="ФИО, группа, программа…" value="' +
      E(S.query) +
      '" autocomplete="off"></label><div class="gpa-filter-chips" aria-label="Фильтр по GPA">' +
      [
        ['', 'Все'],
        ['above', '≥ ' + pretty(S.overview?.threshold ?? 3.5)],
        ['below', '< ' + pretty(S.overview?.threshold ?? 3.5)],
        ['pending', 'Неполные'],
      ]
        .map(
          ([key, label]) =>
            '<button type="button" data-gpa-band="' +
            key +
            '" class="' +
            (S.band === key ? 'active' : '') +
            '" aria-pressed="' +
            String(S.band === key) +
            '">' +
            E(label) +
            '</button>',
        )
        .join('') +
      '</div><div class="gpa-small-filters"><label>Группа<select id="gpa-group-filter"><option value="">Все группы</option>' +
      groups
        .map(
          (g) =>
            '<option value="' +
            E(g) +
            '" ' +
            (S.group === g ? 'selected' : '') +
            '>' +
            E(g) +
            '</option>',
        )
        .join('') +
      '</select></label><label>Порядок<select id="gpa-sort"><option value="name" ' +
      (S.sort === 'name' ? 'selected' : '') +
      '>По имени</option><option value="gpa" ' +
      (S.sort === 'gpa' ? 'selected' : '') +
      '>По GPA</option></select></label></div></div><div id="gpa-roster-count" class="gpa-roster-count"></div><div id="gpa-students" class="gpa-students"></div></aside><section id="gpa-editor" class="gpa-editor" aria-live="polite"></section></div><p class="gpa-session-note">Черновики сохраняются в памяти текущей сессии. При выходе из аккаунта они очищаются. Изменения в базе появляются только после нажатия «Сохранить».</p></section>'
    );
  }
  function paintRoster() {
    if (!active()) return;
    const rows = filteredStudents();
    Q('#gpa-roster-count').textContent = 'Найдено: ' + rows.length + ' · всего: ' + allStudents().length;
    Q('#gpa-students').innerHTML =
      rows
        .map((s) => {
          const id = String(s.id),
            d = S.drafts.get(id),
            initials = String(s.name || '')
              .split(/\s+/)
              .filter(Boolean)
              .slice(0, 2)
              .map((v) => v[0])
              .join('');
          return (
            '<button type="button" class="gpa-student ' +
            (S.selected === id ? 'selected' : '') +
            '" data-gpa-student="' +
            E(id) +
            '" ' +
            (S.selected === id ? 'aria-current="true"' : '') +
            '><span class="gpa-student-avatar">' +
            E(initials) +
            '</span><span class="gpa-student-main"><strong>' +
            E(s.name) +
            '</strong><small>' +
            E(s.group || 'Группа не указана') +
            ' · ' +
            E(s.program) +
            '</small><span class="gpa-student-state">' +
            E(
              s.band === 'pending'
                ? 'Неполные данные'
                : reviewLabels[s.review?.status] || 'Не рассмотрено',
            ) +
            (s.review?.stale ? ' · оценки изменены' : '') +
            (d?.dirty ? ' · черновик' : '') +
            '</span></span><span class="gpa-student-score gpa-' +
            E(s.band) +
            '">' +
            pretty(s.gpa) +
            '<small>GPA</small></span></button>'
          );
        })
        .join('') ||
      '<div class="gpa-empty"><h3>Студентов не найдено</h3><p>' +
        (allStudents().length
          ? 'Измените поиск или фильтр.'
          : 'Добавьте студента в основной базе, затем вернитесь к оценкам.') +
        '</p><button type="button" data-nav="students" class="secondary">Открыть студентов</button></div>';
    document.querySelectorAll('[data-gpa-band]').forEach((b) => {
      b.classList.toggle('active', b.dataset.gpaBand === S.band);
      b.setAttribute('aria-pressed', String(b.dataset.gpaBand === S.band));
    });
  }
  function yearSummary(d) {
    const total = calculate(d.grades);
    return (
      '<div class="gpa-live-total"><div><span>Предварительный GPA за 3 курса</span><strong>' +
      pretty(total.gpa) +
      '</strong><small>' +
      creditLabel(total.credits) +
      ' кредитов в расчёте · ' +
      total.graded +
      ' из ' +
      total.total +
      ' дисциплин с оценкой</small></div><div class="gpa-live-band">' +
      badge(total.band) +
      '<p>' +
      (total.missing.length
        ? 'Не заполнены семестры: ' + total.missing.join(', ')
        : total.pending
          ? 'Есть дисциплины без итоговой оценки'
          : total.invalid
            ? 'Проверьте незаполненные или импортированные строки'
            : 'Все 6 семестров представлены') +
      '</p></div></div><div class="gpa-year-grid">' +
      [1, 2, 3]
        .map((year) => {
          const stats = calculate(d.grades, [year * 2 - 1, year * 2]);
          return (
            '<div class="gpa-year-card"><span>' +
            year +
            ' курс <small>' +
            (year * 2 - 1) +
            '–' +
            year * 2 +
            ' семестры</small></span><strong>' +
            pretty(stats.gpa) +
            '</strong><small>' +
            creditLabel(stats.credits) +
            ' кредитов · ' +
            stats.graded +
            '/' +
            stats.total +
            ' оценок</small><div class="gpa-semester-pair">' +
            [year * 2 - 1, year * 2]
              .map((semester) => {
                const st = calculate(d.grades, [semester]);
                return '<span><b>' + semester + ' сем.</b> ' + pretty(st.gpa) + '</span>';
              })
              .join('') +
            '</div></div>'
          );
        })
        .join('') +
      '</div>'
    );
  }
  function rawGradeRow(row, index) {
    const grade = gradeFor(row.score);
    return (
      '<tr data-gpa-row="' +
      E(row.key) +
      '"><td class="gpa-number">' +
      (index + 1) +
      '</td><td class="gpa-subject-cell"><input data-gpa-field="subject" data-gpa-key="' +
      E(row.key) +
      '" aria-label="Название дисциплины ' +
      (index + 1) +
      '" value="' +
      E(row.subject) +
      '" maxlength="200" placeholder="Название дисциплины">' +
      (row.examImported
        ? '<span class="gpa-imported-note">Из экзаменов · сверить с транскриптом</span>'
        : '') +
      '</td><td><select data-gpa-field="semester" data-gpa-key="' +
      E(row.key) +
      '" aria-label="Семестр дисциплины ' +
      (index + 1) +
      '">' +
      [1, 2, 3, 4, 5, 6]
        .map(
          (n) =>
            '<option value="' +
            n +
            '" ' +
            (Number(row.semester) === n ? 'selected' : '') +
            '>' +
            n +
            ' сем.</option>',
        )
        .join('') +
      '</select></td><td><input data-gpa-field="credits" data-gpa-key="' +
      E(row.key) +
      '" aria-label="Кредиты дисциплины ' +
      (index + 1) +
      '" inputmode="decimal" value="' +
      E(row.credits) +
      '" placeholder="Кредиты" maxlength="20"></td><td><input data-gpa-field="score" data-gpa-key="' +
      E(row.key) +
      '" aria-label="Итоговая оценка дисциплины ' +
      (index + 1) +
      '" inputmode="decimal" value="' +
      E(row.score) +
      '" placeholder="0–100" maxlength="20"></td><td><span class="gpa-auto-letter" data-gpa-auto="' +
      E(row.key) +
      '">' +
      E(grade?.letter || '—') +
      '</span><small class="gpa-auto-points" data-gpa-points="' +
      E(row.key) +
      '">' +
      (grade ? pretty(grade.points) : 'Не оценено') +
      '</small></td><td class="gpa-check-cell">' +
      (row.examImported
        ? '<label class="gpa-check-label"><input type="checkbox" data-gpa-verify="' +
          E(row.key) +
          '" ' +
          (row.examVerified ? 'checked' : '') +
          '>Итоговая проверена</label>'
        : '<span class="gpa-manual-grade">' + (row.id ? 'В ведомости' : 'Ручной ввод') + '</span>') +
      '</td><td><button type="button" class="gpa-remove" data-gpa-remove="' +
      E(row.key) +
      '" aria-label="Убрать дисциплину ' +
      (index + 1) +
      '">×</button></td></tr>'
    );
  }
  function paintGradeTable() {
    const d = currentDraft();
    if (!active() || !d || !Q('#gpa-grade-rows')) return;
    const rows = d.grades.filter((r) => !S.year || Math.ceil(Number(r.semester) / 2) === S.year);
    Q('#gpa-grade-rows').innerHTML =
      rows.map((row, index) => rawGradeRow(row, index)).join('') ||
      '<tr><td colspan="8"><div class="gpa-empty gpa-empty-grades"><h3>Дисциплин пока нет</h3><p>Добавьте строку или перенесите зарегистрированные экзамены в черновик. Кредиты и итоговые оценки укажите по транскрипту.</p></div></td></tr>';
    Q('#gpa-visible-count').textContent =
      'Показано: ' + rows.length + ' · всего в черновике: ' + d.grades.length;
    const undo = Q('#gpa-undo');
    if (undo) undo.hidden = !d.removed.length;
  }
  function editorHtml(detail, d) {
    const s = detail.student,
      archived = S.archived.get(String(s.id)) || [],
      candidates = detail.exam_candidates || [];
    return (
      '<div class="gpa-student-heading"><div><p class="eyebrow">КАРТОЧКА УСПЕВАЕМОСТИ</p><h2>' +
      E(s.name) +
      '</h2><p>' +
      E(s.program) +
      ' · поступление ' +
      E(s.year) +
      '</p></div><span class="gpa-revision">Версия <b id="gpa-revision-number">' +
      E(d.baseRevision) +
      '</b></span></div><div id="gpa-conflict"></div><div class="gpa-detail-card"><div id="gpa-live-summary">' +
      yearSummary(d) +
      '</div><div class="gpa-record-meta"><label>Учебная группа<input id="gpa-student-group" value="' +
      E(d.group) +
      '" maxlength="80" placeholder="Например: ИС-24А"></label><div class="gpa-saved-reference"><span>Сохранено в базе</span><strong>GPA ' +
      pretty(s.gpa) +
      '</strong><small>' +
      E(s.band === 'pending' ? 'Данные за 6 семестров неполные' : bandLabels[s.band] || '') +
      '</small></div></div></div><div class="gpa-detail-card gpa-grades-card"><div class="gpa-grades-title"><div><h3>Итоговые оценки по дисциплинам</h3><p>Одна строка — одна дисциплина. Пустая оценка не участвует в расчёте GPA.</p></div><button type="button" class="primary" data-gpa="add-grade">+ Дисциплина</button></div><div class="gpa-grade-toolbar"><div class="gpa-year-tabs" aria-label="Фильтр дисциплин по курсу">' +
      [
        [0, 'Все курсы'],
        [1, '1 курс'],
        [2, '2 курс'],
        [3, '3 курс'],
      ]
        .map(
          ([key, label]) =>
            '<button type="button" data-gpa-year="' +
            key +
            '" class="' +
            (S.year === key ? 'active' : '') +
            '" aria-pressed="' +
            String(S.year === key) +
            '">' +
            label +
            '</button>',
        )
        .join('') +
      '</div><small id="gpa-visible-count"></small></div><div class="gpa-grade-table-wrap"><table class="gpa-grade-table"><thead><tr><th>№</th><th>Дисциплина</th><th>Семестр</th><th>Кредиты</th><th>Итог, 0–100</th><th>Буква / балл</th><th>Источник</th><th></th></tr></thead><tbody id="gpa-grade-rows"></tbody></table></div><div class="gpa-grade-foot"><button type="button" class="ghost" data-gpa="add-grade">+ Добавить дисциплину</button><button type="button" id="gpa-undo" class="ghost" data-gpa="undo-remove" hidden>Вернуть удалённую строку</button></div><div class="gpa-exams-callout"><div><strong>Уже есть зарегистрированные экзамены?</strong><p>' +
      (candidates.length
        ? 'Доступно ' +
          candidates.length +
          ' записей. Экзаменационный балл может отличаться от итоговой оценки: сверьте с транскриптом, укажите кредиты и отметьте проверенные строки.'
        : 'Завершённые экзамены студента появятся здесь. Можно заполнить итоговые оценки вручную.') +
      '</p></div><button type="button" class="secondary" data-gpa="import-exams" ' +
      (!candidates.length ? 'disabled' : '') +
      '>В черновик</button></div></div><div class="gpa-detail-card gpa-review-card"><div class="gpa-grades-title"><div><h3>Рассмотрение преподавателем</h3><p>Ручная отметка для внутренней работы кафедры. Автоматического решения система не принимает.</p></div>' +
      badge(
        s.review?.stale ? 'pending' : 'review',
        s.review?.stale ? 'Оценки изменены' : reviewLabels[s.review?.status] || 'Не рассмотрено',
      ) +
      '</div>' +
      (s.review?.stale
        ? '<div class="gpa-review-stale">Ранее сохранённая отметка требует повторного рассмотрения после изменения оценок.</div>'
        : '') +
      '<div class="gpa-review-fields"><label>Результат рассмотрения<select id="gpa-review-status">' +
      Object.entries(reviewLabels)
        .map(
          ([value, label]) =>
            '<option value="' +
            value +
            '" ' +
            (d.reviewStatus === value ? 'selected' : '') +
            '>' +
            E(label) +
            '</option>',
        )
        .join('') +
      '</select></label><label>Комментарий преподавателя<textarea id="gpa-review-note" maxlength="2000" placeholder="Что проверено, что нужно уточнить…">' +
      E(d.reviewNote) +
      '</textarea></label></div><label class="gpa-review-confirm"><input id="gpa-review-confirm" type="checkbox" ' +
      (d.reviewAck ? 'checked' : '') +
      '>Подтверждаю рассмотрение текущих оценок и сохраняю эту отметку</label><p class="gpa-review-note">Без подтверждения сохраняются оценки и группа; изменённые оценки делают прежнюю отметку устаревшей.</p></div><div class="gpa-save-bar"><div><strong id="gpa-save-state">Изменений нет</strong><small id="gpa-save-hint">Данные в базе не меняются при вводе</small></div><button type="button" id="gpa-save-button" class="primary" data-gpa="save">Сохранить все оценки</button></div><div id="gpa-editor-error" role="alert"></div><div class="gpa-editor-links"><button type="button" data-gpa="scale" class="ghost">Как считается GPA</button><button type="button" data-gpa="download-draft" class="ghost">Скачать черновик JSON</button>' +
      (archived.length
        ? '<button type="button" data-gpa="archives" class="ghost">Предыдущий черновик (' +
          archived.length +
          ')</button>'
        : '') +
      '</div><section class="gpa-detail-card gpa-history"><div class="gpa-grades-title"><div><h3>История изменений</h3><p>События сохранения из базы данных</p></div><span class="gpa-history-count">' +
      (detail.history || []).length +
      '</span></div><ol>' +
      (detail.history || [])
        .slice()
        .sort((a, b) => String(b.at).localeCompare(String(a.at)))
        .map((h) => '<li><time>' + E(dateLabel(h.at)) + '</time><p>' + E(h.description) + '</p></li>')
        .join('') +
      '</ol>' +
      (!(detail.history || []).length
        ? '<p class="gpa-no-history">Изменений оценок ещё не было.</p>'
        : '') +
      '</section>'
    );
  }
  function paintEditor() {
    if (!active()) return;
    const host = Q('#gpa-editor'),
      detail = currentDetail(),
      d = currentDraft();
    if (S.detailLoading && !detail) {
      host.innerHTML = '<div class="gpa-editor-loading">Загружаем оценки студента…</div>';
      return;
    }
    if (!detail || !d) {
      host.innerHTML =
        '<div class="gpa-select-student"><span aria-hidden="true">GPA</span><h3>Выберите студента</h3><p>В карточке доступны дисциплины, кредиты, оценки и сводка за три курса.</p></div>';
      return;
    }
    host.innerHTML = editorHtml(detail, d);
    paintGradeTable();
    refreshComputed();
  }
  function refreshComputed() {
    if (!active()) return;
    const d = currentDraft();
    if (!d || !Q('#gpa-live-summary')) return;
    Q('#gpa-editor')
      .querySelectorAll(
        'input,textarea,select,[data-gpa-remove],[data-gpa="add-grade"],[data-gpa="undo-remove"]',
      )
      .forEach((el) => {
        el.disabled = d.saving;
      });
    const importButton = Q('#gpa-editor').querySelector('[data-gpa="import-exams"]');
    if (importButton)
      importButton.disabled = d.saving || !(currentDetail()?.exam_candidates || []).length;
    Q('#gpa-live-summary').innerHTML = yearSummary(d);
    const letters = new Map(d.grades.map((r) => [r.key, gradeFor(r.score)]));
    document
      .querySelectorAll('[data-gpa-auto]')
      .forEach((el) => (el.textContent = letters.get(el.dataset.gpaAuto)?.letter || '—'));
    document.querySelectorAll('[data-gpa-points]').forEach((el) => {
      const g = letters.get(el.dataset.gpaPoints);
      el.textContent = g ? pretty(g.points) : 'Не оценено';
    });
    const save = Q('#gpa-save-button');
    if (save) {
      save.disabled = !d.dirty || d.saving || d.conflict;
      save.textContent = d.saving ? 'Сохраняем…' : 'Сохранить все оценки';
    }
    Q('#gpa-save-state').textContent = d.saving
      ? 'Сохраняем данные…'
      : d.conflict
        ? 'Нужно сравнить версии'
        : d.dirty
          ? 'Есть несохранённые изменения'
          : d.savedAt
            ? 'Изменения сохранены'
            : 'Изменений нет';
    Q('#gpa-save-state').className = d.conflict ? 'conflict' : d.dirty ? 'dirty' : 'saved';
    Q('#gpa-save-hint').textContent =
      d.savedAt && !d.dirty
        ? 'Сохранено ' + d.savedAt
        : d.conflict
          ? 'Ваш черновик сохранён в памяти сессии'
          : 'Пересчёт выполняется сразу, запись в базу — по кнопке';
    const error = Q('#gpa-editor-error');
    error.innerHTML = d.error ? '<p class="gpa-inline-error">' + E(d.error) + '</p>' : '';
    const conflict = Q('#gpa-conflict');
    if (conflict)
      conflict.innerHTML = d.conflict
        ? '<div class="gpa-conflict"><strong>В другой вкладке уже сохранена новая версия</strong><p>Ваши изменения не потеряны и не перезаписали чужие данные. Сравните версии, затем откройте актуальную версию и перенесите нужные правки вручную.</p><div><button type="button" class="secondary" data-gpa="compare">Сравнить версии</button><button type="button" class="secondary" data-gpa="use-server">Открыть версию сервера</button><button type="button" class="ghost" data-gpa="download-draft">Черновик JSON</button></div></div>'
        : '';
    const ack = Q('#gpa-review-confirm');
    if (ack) ack.checked = d.reviewAck;
    paintRoster();
  }

  async function loadOverview({ silent = false } = {}) {
    const generation = S.generation,
      request = ++S.listRequest;
    if (!silent) S.loading = true;
    try {
      const data = await apiGpa();
      if (generation !== S.generation || request !== S.listRequest) return;
      S.overview = data;
      S.listError = '';
      if (!S.selected && data.students?.length) S.selected = String(data.students[0].id);
      if (active()) {
        Q('#gpa-cohort-metrics').innerHTML = metrics();
        paintRoster();
        Q('#gpa-list-error').innerHTML = '';
      }
      return data;
    } catch (error) {
      if (generation !== S.generation) return;
      S.listError = error.message;
      if (active())
        Q('#gpa-list-error').innerHTML =
          '<div class="gpa-inline-error">Не удалось обновить список. ' +
          E(error.message) +
          ' <button type="button" data-gpa="refresh" class="ghost">Повторить</button></div>';
      throw error;
    } finally {
      if (generation === S.generation) S.loading = false;
    }
  }
  async function selectStudent(id, { scroll = false } = {}) {
    const key = String(id),
      generation = S.generation,
      request = ++S.detailRequest;
    S.selected = key;
    S.detailLoading = true;
    if (active()) {
      paintRoster();
      paintEditor();
    }
    try {
      const detail = await apiGpa(key);
      if (generation !== S.generation || request !== S.detailRequest) return;
      S.details.set(key, detail);
      const old = S.drafts.get(key);
      if (!old || (!old.dirty && !old.saving)) {
        S.drafts.set(key, draftFrom(detail));
      } else if (old.baseRevision !== detail.revision) {
        old.conflict = true;
        old.error = 'Версия в базе изменилась. Сначала сравните её с вашим черновиком.';
      }
      S.detailLoading = false;
      if (active()) {
        paintEditor();
        if (scroll && window.matchMedia('(max-width: 1180px)').matches)
          Q('#gpa-editor').scrollIntoView({ behavior: 'smooth', block: 'start' });
      }
    } catch (error) {
      if (generation !== S.generation || request !== S.detailRequest) return;
      S.detailLoading = false;
      if (active())
        Q('#gpa-editor').innerHTML =
          '<div class="gpa-detail-card"><h3>Не удалось загрузить оценки</h3><p class="gpa-inline-error">' +
          E(error.message) +
          '</p><button type="button" data-gpa="retry-detail" class="secondary">Повторить</button></div>';
    }
  }
  async function render(options = {}) {
    if (typeof options === 'string') options = { studentId: options };
    if (options.studentId) S.selected = String(options.studentId);
    const content = Q('#content');
    if (!content) return;
    content.innerHTML = shell();
    paintRoster();
    paintEditor();
    const generation = S.generation;
    try {
      await loadOverview();
      if (generation !== S.generation || !active()) return;
      const groupControl = Q('#gpa-group-filter'),
        value = groupControl.value;
      groupControl.innerHTML =
        '<option value="">Все группы</option>' +
        [
          ...new Set(
            allStudents()
              .map((s) => String(s.group || ''))
              .filter(Boolean),
          ),
        ]
          .sort()
          .map(
            (g) =>
              '<option ' +
              (g === value ? 'selected ' : '') +
              'value="' +
              E(g) +
              '">' +
              E(g) +
              '</option>',
          )
          .join('');
      if (S.selected) await selectStudent(S.selected);
      else paintEditor();
    } catch {}
  }
  function open(id) {
    S.selected = String(id);
    return render({ studentId: id });
  }
  function reset() {
    S.generation++;
    S.listRequest++;
    S.detailRequest++;
    S.selected = '';
    S.overview = null;
    S.details.clear();
    S.drafts.clear();
    S.archived.clear();
    S.query = '';
    S.band = '';
    S.group = '';
    S.year = 0;
    S.error = '';
    S.listError = '';
    S.detailLoading = false;
    S.loading = false;
    if (calculationFrame !== null) {
      cancelAnimationFrame(calculationFrame);
      calculationFrame = null;
    }
    closeDialog();
    const dialogEl = Q('#gpa-dialog');
    if (dialogEl) dialogEl.innerHTML = '';
    if (root()) root().innerHTML = '';
  }
  function validation(d) {
    const errors = [];
    if (d.group.length > 80) errors.push('Группа: не более 80 символов.');
    for (let i = 0; i < d.grades.length; i++) {
      const r = d.grades[i],
        name = 'Строка ' + (i + 1) + ': ';
      if (!r.subject.trim() || r.subject.trim().length > 200)
        errors.push(name + 'укажите название дисциплины (до 200 символов).');
      const c = number(r.credits);
      if (blank(r.credits) || !Number.isFinite(c) || c <= 0 || c > 60 || !decimal(r.credits))
        errors.push(name + 'кредиты должны быть больше 0 и не более 60.');
      if (![1, 2, 3, 4, 5, 6].includes(number(r.semester))) errors.push(name + 'семестр — от 1 до 6.');
      if (
        !blank(r.score) &&
        (!Number.isFinite(number(r.score)) || number(r.score) < 0 || number(r.score) > 100)
      )
        errors.push(name + 'итоговая оценка должна быть от 0 до 100 или пустой.');
      if (r.examImported && !r.examVerified)
        errors.push(name + 'сверьте оценку с транскриптом и отметьте её как итоговую.');
    }
    if (d.reviewTouched && !d.reviewAck)
      errors.push('Для сохранения результата рассмотрения отметьте подтверждение текущих оценок.');
    return errors;
  }
  function snapshot(d) {
    return {
      revision: d.baseRevision,
      group: d.group.trim(),
      grades: d.grades.map((row) => ({
        ...(row.id !== undefined && row.id !== null ? { id: row.id } : {}),
        subject: row.subject.trim(),
        semester: number(row.semester),
        credits: number(row.credits),
        score: blank(row.score) ? null : number(row.score),
      })),
      ...(d.reviewAck ? { review: { status: d.reviewStatus, note: d.reviewNote.trim() } } : {}),
    };
  }
  async function save() {
    const id = S.selected,
      d = currentDraft(),
      generation = S.generation;
    if (!d || d.saving || d.conflict) return;
    const errors = validation(d);
    if (errors.length) {
      d.error =
        errors.slice(0, 4).join(' ') + (errors.length > 4 ? ' Ещё ошибок: ' + (errors.length - 4) : '');
      refreshComputed();
      Q('#gpa-editor-error')?.scrollIntoView({ behavior: 'smooth', block: 'nearest' });
      return;
    }
    d.saving = true;
    d.error = '';
    refreshComputed();
    const payload = snapshot(d);
    try {
      let detail = await apiGpa(id, 'PUT', payload);
      if (generation !== S.generation) return;
      if (!detail?.student || !Array.isArray(detail.grades)) detail = await apiGpa(id);
      if (generation !== S.generation) return;
      S.details.set(id, detail);
      const saved = draftFrom(detail);
      saved.savedAt = new Date().toLocaleTimeString('ru-RU', { hour: '2-digit', minute: '2-digit' });
      S.drafts.set(id, saved);
      if (active() && S.selected === id) paintEditor();
      tell('Оценки и GPA сохранены');
      await loadOverview({ silent: true }).catch(() => {});
    } catch (error) {
      if (generation !== S.generation) return;
      d.error = error.message;
      if (error.status === 409 || /верси|revision|conflict|другой вклад/i.test(error.message)) {
        d.conflict = true;
        try {
          const latest = await apiGpa(id);
          if (generation === S.generation) S.details.set(id, latest);
        } catch {}
      }
    } finally {
      if (generation === S.generation) {
        d.saving = false;
        const currentD = S.drafts.get(id);
        if (currentD) currentD.saving = false;
        if (active() && S.selected === id) refreshComputed();
      }
    }
  }
  function compareHtml() {
    const d = currentDraft(),
      detail = currentDetail();
    if (!d || !detail) return '';
    const rows = (list, local) =>
      '<div class="gpa-compare-table"><table><thead><tr><th>Дисциплина</th><th>Сем.</th><th>Кред.</th><th>Итог</th></tr></thead><tbody>' +
      list
        .map(
          (r) =>
            '<tr><td>' +
            E(r.subject) +
            '</td><td>' +
            E(r.semester) +
            '</td><td>' +
            E(r.credits) +
            '</td><td>' +
            E(blank(r.score) ? '—' : r.score) +
            '</td></tr>',
        )
        .join('') +
      '</tbody></table></div>';
    return (
      '<p>Автоматического объединения нет: сравните данные и перенесите нужные правки в актуальную версию. Старый черновик останется в памяти сессии.</p><div class="gpa-compare-grid"><section><h3>Ваш черновик · база v' +
      E(d.baseRevision) +
      '</h3><p>Группа: ' +
      E(d.group || '—') +
      '</p>' +
      rows(d.grades, true) +
      '</section><section><h3>Сервер · v' +
      E(detail.revision) +
      '</h3><p>Группа: ' +
      E(detail.student.group || '—') +
      '</p>' +
      rows(detail.grades, false) +
      '</section></div><div class="gpa-dialog-actions"><button type="button" data-gpa="download-draft" class="secondary">Скачать мой черновик</button><button type="button" data-gpa="use-server" class="primary">Открыть актуальную версию</button></div>'
    );
  }
  function useServer() {
    const d = currentDraft(),
      detail = currentDetail();
    if (!d || !detail) return;
    const records = S.archived.get(S.selected) || [];
    if (d.dirty) records.push({ at: new Date().toISOString(), draft: clone(d) });
    S.archived.set(S.selected, records.slice(-5));
    S.drafts.set(S.selected, draftFrom(detail));
    closeDialog();
    if (active()) paintEditor();
    tell('Открыта версия сервера. Старый черновик доступен для сравнения.');
  }
  function downloadDraft() {
    const d = currentDraft(),
      detail = currentDetail();
    if (!d || !detail) return;
    const payload = {
      format: 'AIU_GPA_DRAFT',
      saved_to_database: false,
      student: { id: S.selected, name: detail.student.name },
      created_at: new Date().toISOString(),
      base_revision: d.baseRevision,
      draft: clone(d),
    };
    const url = URL.createObjectURL(
      new Blob([JSON.stringify(payload, null, 2)], { type: 'application/json;charset=utf-8' }),
    );
    const a = document.createElement('a');
    a.href = url;
    a.download = 'GPA-draft-' + S.selected + '.json';
    a.click();
    setTimeout(() => URL.revokeObjectURL(url), 1000);
  }
  function showArchives() {
    const records = S.archived.get(S.selected) || [];
    dialog(
      'Предыдущие черновики',
      '<p>Эти копии не записаны в базу и будут очищены при выходе из аккаунта. Их можно использовать, чтобы вручную перенести нужные правки.</p>' +
        records
          .slice()
          .reverse()
          .map(
            (item) =>
              '<details class="gpa-archive"><summary>' +
              E(dateLabel(item.at)) +
              ' · исходная версия ' +
              E(item.draft.baseRevision) +
              '</summary><pre>' +
              E(
                JSON.stringify(
                  {
                    group: item.draft.group,
                    grades: item.draft.grades.map((r) => ({
                      subject: r.subject,
                      semester: r.semester,
                      credits: r.credits,
                      score: r.score,
                    })),
                    reviewStatus: item.draft.reviewStatus,
                    reviewNote: item.draft.reviewNote,
                  },
                  null,
                  2,
                ),
              ) +
              '</pre></details>',
          )
          .join(''),
    );
  }
  function showScale() {
    dialog(
      'Как рассчитывается GPA',
      '<div class="gpa-formula">GPA = Σ (кредиты × цифровой балл) / Σ кредитов</div><p>В знаменателе только кредиты дисциплин с итоговой оценкой. Пустая оценка не равна нулю: она ожидает заполнения. Оценка <strong>0</strong> учитывается как результат по шкале, а не как пропуск.</p><p>Расчёт округляется до двух знаков методом HALF_UP. Для индикатора «от ' +
        pretty(threshold()) +
        '» нужны данные всех шести семестров без неоценённых дисциплин.</p><div class="gpa-scale-table"><table><thead><tr><th>Нижняя граница, включительно</th><th>Буквенная оценка</th><th>Цифровой балл</th></tr></thead><tbody>' +
        scale()
          .map(
            (row) =>
              '<tr><td>' +
              E(row.min) +
              '</td><td>' +
              E(row.letter) +
              '</td><td>' +
              pretty(row.points) +
              '</td></tr>',
          )
          .join('') +
        '</tbody></table></div><p class="gpa-policy-note">Используйте итоговые оценки и кредиты из проверенного транскрипта. Рекомендация преподавателя — отдельная ручная отметка. <a href="https://aiu.kz/students/documents?lang=kk" target="_blank" rel="noopener noreferrer">Академические документы AIU</a></p>',
    );
  }
  function importExams() {
    const d = currentDraft(),
      detail = currentDetail();
    if (!d || !detail) return;
    const seen = new Set(
      d.grades.map(
        (r) => r.subject.trim().toLocaleLowerCase().replace(/\s+/g, ' ') + '|' + Number(r.semester),
      ),
    );
    let added = 0,
      skipped = 0;
    for (const exam of detail.exam_candidates || []) {
      const key =
        String(exam.subject || '')
          .trim()
          .toLocaleLowerCase()
          .replace(/\s+/g, ' ') +
        '|' +
        Number(exam.semester);
      if (seen.has(key)) {
        skipped++;
        continue;
      }
      seen.add(key);
      d.grades.push({
        key: newKey(),
        subject: String(exam.subject || ''),
        semester: String(exam.semester),
        credits: '',
        score: blank(exam.score) ? '' : String(exam.score),
        examImported: true,
        examVerified: false,
      });
      added++;
    }
    if (added) {
      S.year = 0;
      d.dirty = true;
      d.reviewAck = false;
      paintEditor();
    }
    tell(
      added
        ? 'Добавлено в черновик: ' +
            added +
            '. Укажите кредиты и проверьте итоговые оценки.' +
            (skipped ? ' Дубликатов пропущено: ' + skipped + '.' : '')
        : 'Новых дисциплин нет — совпадения уже присутствуют.',
    );
  }

  document.addEventListener('input', (event) => {
    if (!active() || !root().contains(event.target)) return;
    const d = currentDraft();
    if (event.target.id === 'gpa-search') {
      S.query = event.target.value;
      paintRoster();
      return;
    }
    if (!d || d.saving) return;
    const field = event.target.dataset.gpaField;
    if (field) {
      const row = d.grades.find((r) => r.key === event.target.dataset.gpaKey);
      if (row) {
        row[field] = event.target.value;
        markDirty();
      }
      return;
    }
    if (event.target.id === 'gpa-student-group') {
      d.group = event.target.value;
      markDirty();
    }
    if (event.target.id === 'gpa-review-note') {
      d.reviewNote = event.target.value;
      markDirty({ review: true, resetAck: false });
    }
  });
  document.addEventListener('change', (event) => {
    if (!active() || !root().contains(event.target)) return;
    const el = event.target;
    if (el.id === 'gpa-group-filter') {
      S.group = el.value;
      paintRoster();
      return;
    }
    if (el.id === 'gpa-sort') {
      S.sort = el.value;
      paintRoster();
      return;
    }
    const d = currentDraft();
    if (!d || d.saving) return;
    if (el.dataset.gpaField) {
      const row = d.grades.find((r) => r.key === el.dataset.gpaKey);
      if (row) {
        row[el.dataset.gpaField] = el.value;
        markDirty();
      }
      return;
    }
    if (el.dataset.gpaVerify) {
      const row = d.grades.find((r) => r.key === el.dataset.gpaVerify);
      if (row) {
        row.examVerified = el.checked;
        markDirty();
      }
      return;
    }
    if (el.id === 'gpa-review-status') {
      d.reviewStatus = el.value;
      markDirty({ review: true, resetAck: false });
    }
    if (el.id === 'gpa-review-confirm') {
      d.reviewAck = el.checked;
      if (el.checked) d.reviewTouched = true;
      markDirty({ review: el.checked, resetAck: false });
    }
  });
  document.addEventListener('click', (event) => {
    const target = event.target.closest(
      '[data-gpa],[data-gpa-student],[data-gpa-band],[data-gpa-year],[data-gpa-remove]',
    );
    if (!target) return;
    const inModule = active() && root().contains(target),
      inDialog = Q('#gpa-dialog')?.contains(target);
    if (!inModule && !inDialog) return;
    const d = currentDraft();
    if (target.dataset.gpaStudent) {
      selectStudent(target.dataset.gpaStudent, { scroll: true });
      return;
    }
    if (target.hasAttribute('data-gpa-band')) {
      S.band = target.dataset.gpaBand;
      paintRoster();
      return;
    }
    if (target.hasAttribute('data-gpa-year')) {
      S.year = Number(target.dataset.gpaYear);
      document.querySelectorAll('[data-gpa-year]').forEach((b) => {
        b.classList.toggle('active', Number(b.dataset.gpaYear) === S.year);
        b.setAttribute('aria-pressed', String(Number(b.dataset.gpaYear) === S.year));
      });
      paintGradeTable();
      return;
    }
    if (target.dataset.gpaRemove && d && !d.saving) {
      const index = d.grades.findIndex((r) => r.key === target.dataset.gpaRemove);
      if (index >= 0) {
        d.removed.push({ index, row: d.grades.splice(index, 1)[0] });
        markDirty();
        paintGradeTable();
      }
      return;
    }
    switch (target.dataset.gpa) {
      case 'close-dialog':
        closeDialog();
        break;
      case 'refresh':
        loadOverview()
          .then(() => {
            if (S.selected && !currentDraft()?.dirty) return selectStudent(S.selected);
          })
          .catch(() => {});
        break;
      case 'retry-detail':
        selectStudent(S.selected);
        break;
      case 'add-grade':
        if (d && !d.saving) {
          d.grades.push({
            key: newKey(),
            subject: '',
            semester: String(S.year ? S.year * 2 - 1 : 1),
            credits: '',
            score: '',
            examImported: false,
            examVerified: false,
          });
          markDirty();
          paintGradeTable();
          const rows = Q('#gpa-grade-rows').querySelectorAll('tr');
          rows[rows.length - 1]?.querySelector('input')?.focus();
        }
        break;
      case 'undo-remove':
        if (d?.removed.length && !d.saving) {
          const item = d.removed.pop();
          d.grades.splice(Math.min(item.index, d.grades.length), 0, item.row);
          markDirty();
          paintGradeTable();
        }
        break;
      case 'save':
        save();
        break;
      case 'scale':
        showScale();
        break;
      case 'compare':
        dialog('Сравнение версий', compareHtml());
        break;
      case 'use-server':
        useServer();
        break;
      case 'download-draft':
        downloadDraft();
        break;
      case 'archives':
        showArchives();
        break;
      case 'import-exams':
        if (!d?.saving) importExams();
        break;
    }
  });
  document.addEventListener('keydown', (event) => {
    if (active() && (event.ctrlKey || event.metaKey) && event.key.toLowerCase() === 's') {
      event.preventDefault();
      save();
    }
  });
  window.addEventListener('beforeunload', (event) => {
    if ([...S.drafts.values()].some((d) => d.dirty || d.saving)) {
      event.preventDefault();
      event.returnValue = '';
    }
  });
  window.BachelorGpa = { render, open, reset, clear: reset };
})();
