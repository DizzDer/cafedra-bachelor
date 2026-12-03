"""Electronic forms, reusable commission and teaching-load import. No third-party packages."""
import base64, hashlib, html, io, json, math, posixpath, re, sqlite3, uuid, zipfile
from datetime import date
from xml.etree import ElementTree as ET
from xml.sax.saxutils import escape
from contextlib import contextmanager
from pathlib import Path
import template_plan

SOURCE_DATA=Path(__file__).with_name('source_data')/'workload.json'

def load_supplied_data(core):
 """Import the supplied workbook snapshot once; never replace existing edits."""
 if not SOURCE_DATA.exists():return
 with core.LOCK,db(core) as c:
  c.execute('CREATE TABLE IF NOT EXISTS source_imports (id TEXT PRIMARY KEY)')
  raw=SOURCE_DATA.read_bytes();digest=hashlib.sha256(raw).hexdigest()
  if c.execute('SELECT 1 FROM source_imports WHERE id=?',(digest,)).fetchone():return
  rows=json.loads(raw)
  for r in rows:
   c.execute('INSERT OR IGNORE INTO loads VALUES (?,?,?)',(r['id'],r['source'],json.dumps(r,ensure_ascii=False)))
  c.execute('INSERT INTO source_imports VALUES (?)',(digest,))

NS={'s':'http://schemas.openxmlformats.org/spreadsheetml/2006/main'}
PROFILE={'chair':'','members':'','secretary':'','dean':'','school':'','teacher':'','position':'','year':'2026/2027'}
EXTRA_HOURS={'outside':'Аудиториядан тыс / Внеаудиторные','training':'Оқу практикасы / Учебная практика','industry':'Өндірістік / Производственная','pedagogical':'Педагогикалық / Педагогическая','research_practice':'Зерттеу практикасы / Исследовательская практика','research':'МҒЗЖ, ДҒЗЖ / НИРМ, НИРД, ЭИРМ','thesis':'Диссертацияларға жетекшілік / Руководство диссертациями','gak':'ГАК жұмысы / Участие в ГАК','diploma':'Диплом жұмысына жетекшілік / Руководство дипломной работой'}
SECTIONS=[
 ('Оқу-әдістемелік жұмыс / Учебно-методическая работа',['Разработка УМК дисциплины','Издание учебника по рекомендации ВШ и учёного совета','Издание учебника по рекомендации министерства','Издание учебного или методического пособия по рекомендации ВШ','Издание пособия по рекомендации министерства','Электронные учебные средства по рекомендации министерства','Электронные учебные средства по рекомендации ВШ','Другие учебно-методические труды','Преподавание на иностранном языке','Академическая мобильность — внутренняя','Академическая мобильность — внешняя','Открытые учебные занятия']),
 ('Ғылыми-зерттеу жұмысы / Научно-исследовательская работа',['Госбюджетные научно-исследовательские работы','Международные проекты','Договорные работы','Подготовка и рассмотрение монографии','Издание монографии','Статьи в зарубежных журналах Scopus / Web of Science','Статьи в рекомендованных научных изданиях','Конференции ближнего и дальнего зарубежья','Конференции, симпозиумы и семинары в РК','Патенты, интеллектуальная собственность, коммерциализация','Руководство научной и творческой работой обучающихся вне нагрузки','Научные кружки','Научные выставки и конкурсы']),
 ('Ұйымдастырушылық-әдістемелік жұмыс / Организационно-методическая работа',['Методические семинары и мастер-классы','Олимпиады и конкурсы научных проектов','Ответственный за учебную, методическую, научную и профориентационную работу']),
 ('Тәрбие жұмысы / Воспитательная работа',['Кураторство группы','Руководство студенческим коллективом','Республиканские воспитательные мероприятия','Региональные воспитательные мероприятия','Общественные мероприятия города и области','Имиджевые мероприятия, выступления и публикации']),
 ('Біліктілікті арттыру / Повышение квалификации',['Республиканские курсы','Зарубежные курсы','Тематические семинары и тренинги','Защита диссертации'])]

@contextmanager
def db(core):
 c=sqlite3.connect(core.DATA/'OfficeDb.sqlite3');c.row_factory=sqlite3.Row
 c.execute('CREATE TABLE IF NOT EXISTS settings (id INTEGER PRIMARY KEY,payload TEXT NOT NULL)')
 c.execute('CREATE TABLE IF NOT EXISTS loads (id TEXT PRIMARY KEY,source TEXT NOT NULL,payload TEXT NOT NULL)')
 c.execute('CREATE TABLE IF NOT EXISTS forms (id TEXT PRIMARY KEY,kind TEXT NOT NULL,title TEXT NOT NULL,stamp TEXT NOT NULL,payload TEXT NOT NULL)')
 c.execute('CREATE TABLE IF NOT EXISTS drafts (kind TEXT PRIMARY KEY,payload TEXT NOT NULL)')
 c.execute('CREATE TABLE IF NOT EXISTS form_history (id INTEGER PRIMARY KEY,form_id TEXT NOT NULL,stamp TEXT NOT NULL,payload TEXT NOT NULL)')
 try:
  with c:yield c
 finally:c.close()

def state(core):
 load_supplied_data(core)
 with db(core) as c:
  row=c.execute('SELECT payload FROM settings WHERE id=1').fetchone()
  return {'profile':{**PROFILE,**(json.loads(row[0]) if row else {})},'loads':[json.loads(r[0]) for r in c.execute('SELECT payload FROM loads ORDER BY rowid')],'forms':[dict(r) for r in c.execute('SELECT id,kind,title,stamp,1+(SELECT COUNT(*) FROM form_history h WHERE h.form_id=forms.id) AS version FROM forms ORDER BY stamp DESC')],'sections':json.loads((template_plan.ROOT/'sections.json').read_text(encoding='utf-8')),'example':json.loads((template_plan.ROOT/'example.json').read_text(encoding='utf-8')),'drafts':{r[0]:json.loads(r[1]) for r in c.execute('SELECT kind,payload FROM drafts')}}

def draft(core,data):
 kind=data.get('kind');values=data.get('values')
 if kind not in ('protocol','teacher') or not isinstance(values,dict):raise core.ValidationError('Некорректный черновик')
 payload=json.dumps(values,ensure_ascii=False)
 if len(payload)>200000:raise core.ValidationError('Черновик слишком большой')
 with core.LOCK,db(core) as c:c.execute('INSERT INTO drafts VALUES (?,?) ON CONFLICT(kind) DO UPDATE SET payload=excluded.payload',(kind,payload))
 return {'ok':True}

def text(data,key,limit=1000):
 v=data.get(key,'')
 if not isinstance(v,str) or len(v)>limit or any(ord(ch)<32 and ch not in '\n\r\t' for ch in v):raise ValueError('Некорректное поле: '+key)
 return v.strip()

def profile(core,data):
 clean={k:text(data,k,3000 if k=='members' else 300) for k in PROFILE}
 if len(clean['members'].splitlines())>12:raise core.ValidationError('Не более 12 членов комиссии')
 core.academic_year(clean['year'])
 with core.LOCK,db(core) as c:c.execute('INSERT INTO settings VALUES (1,?) ON CONFLICT(id) DO UPDATE SET payload=excluded.payload',(json.dumps(clean,ensure_ascii=False),))
 return {'ok':True}

def xlsx_rows(raw):
 """Read only cell values. Never execute formulas, links or macros."""
 with zipfile.ZipFile(io.BytesIO(raw)) as z:
  if len(z.infolist())>500 or sum(i.file_size for i in z.infolist())>30_000_000:raise ValueError('Книга слишком большая')
  def xml(path):
   b=z.read(path)
   if b'<!DOCTYPE' in b or b'<!ENTITY' in b:raise ValueError('Недопустимый XML')
   return ET.fromstring(b)
  strings=[''.join(n.itertext()) for n in xml('xl/sharedStrings.xml').findall('s:si',NS)] if 'xl/sharedStrings.xml' in z.namelist() else []
  rels={r.attrib['Id']:r.attrib['Target'] for r in xml('xl/_rels/workbook.xml.rels')}
  result=[]
  for sheet in xml('xl/workbook.xml').findall('s:sheets/s:sheet',NS):
   target=rels[sheet.attrib['{http://schemas.openxmlformats.org/officeDocument/2006/relationships}id']]
   path=target.lstrip('/') if target.startswith('/') else posixpath.normpath('xl/'+target)
   if not path.startswith('xl/worksheets/'):continue
   root=xml(path);rows={};cells={}
   for row in root.findall('s:sheetData/s:row',NS):
    rn=int(row.attrib['r']);values={}
    for cell in row.findall('s:c',NS):
     ref=cell.attrib['r'];letters=re.match('[A-Z]+',ref)[0];col=0
     for ch in letters:col=col*26+ord(ch)-64
     if col>256:continue
     typ=cell.attrib.get('t');v=cell.find('s:v',NS)
     value=v.text if v is not None and v.text is not None else ''
     if typ=='s':value=strings[int(value)] if value else ''
     elif typ=='inlineStr':value=''.join(cell.find('s:is',NS).itertext())
     elif typ=='e':value=''
     values[col]=value;cells[ref]=value
    rows[rn]=values
   # Reuse the top-left value only within actual merged regions.
   for merge in root.findall('s:mergeCells/s:mergeCell',NS):
    a,b=merge.attrib['ref'].split(':');ma=re.fullmatch(r'([A-Z]+)(\d+)',a);mb=re.fullmatch(r'([A-Z]+)(\d+)',b)
    if ma[1]!=mb[1]:continue
    col=0
    for ch in ma[1]:col=col*26+ord(ch)-64
    for rn in range(int(ma[2]),min(int(mb[2]),10000)+1):rows.setdefault(rn,{})[col]=cells.get(a,'')
   for rn,values in rows.items():
    if any('дисциплин' in str(v).lower() for v in values.values()) and any('фио' in str(v).lower() for v in values.values()):header=values;header_row=rn;break
   else:continue
   def find(term):return next((k for k,v in header.items() if term in ' '.join(str(v).lower().split())),None)
   cols={'subject':find('дисциплин'),'language':find('язык'),'program':next((k for k,v in header.items() if str(v).strip()=='ОП'),None),'credits':find('кредит'),'teacher':find('фио'),'hours':find('итого в часах'),'lecture':find('всего часов на лекции'),'practice':find('всего часов на прак')}
   # The total "в часах" column is the last such heading, not student ECTS workload.
   totals=[k for k,v in header.items() if 'итого' in str(v).lower() and 'час' in str(v).lower()]
   cols['hours']=totals[-1] if totals else None
   last={};sem=re.search(r'([12])\s*сем',sheet.attrib['name'],re.I)
   for rn,row in sorted(rows.items()):
    if rn<=header_row:continue
    teacher=str(row.get(cols['teacher'],'')).strip()
    subject=str(row.get(cols['subject'],'')).strip()
    if 'фио преподавателя' in teacher.lower() or subject.lower()=='дисциплина':continue
    if not any(str(v).strip() for v in row.values()):last={};continue
    if subject and re.search(r'итого|всего|барлығы',subject,re.I):last={};continue
    for key in ('subject','program','language'):
     v=str(row.get(cols[key],'')).strip()
     if v:last[key]=v
    if not teacher or not last.get('subject'):continue
    item={k:str(row.get(col,'')).strip() for k,col in cols.items()}
    item['warning']=''
    for key in ('lecture','practice','hours'):
     if item[key] and not re.fullmatch(r'\d+(?:[.,]\d+)?',item[key]):
      item['warning']+=' '+key+': '+item[key];item[key]=''
    item.update({k:last.get(k,'') for k in ('subject','program','language')})
    item.update(sheet=sheet.attrib['name'],row=rn,semester=sem[1] if sem else '',source_ref=f"{sheet.attrib['name']}!{rn}")
    result.append(item)
  if not result:raise ValueError('Не найдена таблица с заголовками Дисциплина и ФИО преподавателя')
  if len(result)>3000:raise ValueError('Не более 3000 строк')
  return result

def import_load(core,data):
 raw=base64.b64decode(data.get('content',''),validate=True)
 if len(raw)>600_000:raise core.ValidationError('XLSX: не более 600 КБ')
 try:rows=xlsx_rows(raw)
 except (ValueError,KeyError,ET.ParseError,zipfile.BadZipFile) as e:raise core.ValidationError('Не удалось прочитать XLSX: '+str(e))
 source=text(data,'name',200);digest=hashlib.sha256(raw).hexdigest()
 with core.LOCK,db(core) as c:
  for i,r in enumerate(rows):
   r.update(id=digest+':'+str(i),source=source)
   c.execute('INSERT OR IGNORE INTO loads VALUES (?,?,?)',(r['id'],source,json.dumps(r,ensure_ascii=False)))
 return {'count':len(rows),'message':'Повторная загрузка того же файла не дублирует строки'}

PROTOCOL_FIELDS=['number','date','start','end','student','program','topic','supervisor','consultant','reviewer','pages','illustrations','supervisor_review','review_grade','informal_reviews','minutes','questions','knowledge','grade','opinions','degree','decision','issue_diploma']
def create(core,data):
 kind=data.get('kind');lang=data.get('language','kk')
 if kind not in ('protocol','teacher') or lang not in ('ru','kk'):raise core.ValidationError('Выберите форму и язык')
 with core.LOCK:
  p=state(core)['profile'];org=__import__('documents').settings(core)
  if kind=='protocol':
   values={k:text(data,k,5000 if k in ('questions','opinions') else 1000) for k in PROTOCOL_FIELDS}
   for k in ('number','student','program','topic','date','start','end','degree','grade','decision'):
    if not values[k]:raise core.ValidationError('Заполните поле: '+k)
   date.fromisoformat(values['date'])
   if not re.fullmatch(r'(?:[01]\d|2[0-3]):[0-5]\d',values['start']) or not re.fullmatch(r'(?:[01]\d|2[0-3]):[0-5]\d',values['end']) or values['end']<=values['start']:raise core.ValidationError('Проверьте время начала и окончания')
   if not p['chair'] or not p['secretary'] or not p['members'].strip():raise core.ValidationError('Сначала сохраните состав ГАК')
   title=values['student']+' · № '+values['number']
  else:
   values={k:text(data,k,5000 if k=='conclusion' else 300) for k in ('teacher','position','year','approval','conclusion','include_gak')}
   if values['include_gak']=='yes' and not all(p.get(k,'').strip() for k in ('chair','members','secretary')):raise core.ValidationError('ГАК бөлімін қосу үшін төраға, мүшелер және хатшыны сақтаңыз')
   if not values['teacher']:raise core.ValidationError('Укажите преподавателя')
   core.academic_year(values['year']);rows=data.get('workload',[]);activities=data.get('activities',[])
   if not isinstance(rows,list) or len(rows)>150 or not isinstance(activities,list) or len(activities)>200:raise core.ValidationError('Слишком много строк')
   cleaned=[]
   for row in rows:
    r={k:text(row,k,500) for k in ('subject','program','language','semester','course','term','students','credits','lecture','practice','lab','other','hours','source_ref',*EXTRA_HOURS)}
    if not r['subject'] or r['semester'] not in ('1','2'):raise core.ValidationError('Укажите дисциплину и семестр 1 или 2')
    for key in ('credits','lecture','practice','lab','other','hours',*EXTRA_HOURS):
     if r[key]:
      num=float(r[key].replace(',','.'))
      if not math.isfinite(num) or not 0<=num<=10000:raise core.ValidationError('Проверьте часы')
    cleaned.append(r)
   values['workload']=cleaned
   values['activities']=[{k:text(a,k,2000) for k in ('section','work','first','second','mark')} for a in activities]
   if any(a['section'] not in [str(i) for i in range(2,7)] for a in values['activities']):raise core.ValidationError('Раздел работы: от 2 до 6')
   if data.get('reviewed') is not True:raise core.ValidationError('Подтвердите проверку распределения часов')
   title=values['teacher']+' · '+values['year']
  ident=str(uuid.uuid4());stamp=core.now();snap={'profile':p,'organization':org,'kind':kind,'language':lang,'values':values,'title':title}
  with db(core) as c:
   update_id=data.get('update_id')
   if update_id:
    previous=c.execute('SELECT kind,stamp,payload FROM forms WHERE id=?',(update_id,)).fetchone()
    if not previous or previous['kind']!=kind:raise core.ValidationError('Құжат табылмады немесе түрі сәйкес емес')
    # Stale editor cannot silently replace a newer version.
    version=1+c.execute('SELECT COUNT(*) FROM form_history WHERE form_id=?',(update_id,)).fetchone()[0]
    if data.get('expected_version')!=version:raise core.ValidationError('Құжат басқа терезеде жаңартылды. Реестрден қайта ашыңыз.')
    c.execute('INSERT INTO form_history(form_id,stamp,payload) VALUES (?,?,?)',(update_id,previous['stamp'],previous['payload']))
    ident=update_id;c.execute('UPDATE forms SET title=?,stamp=?,payload=? WHERE id=?',(title,stamp,json.dumps(snap,ensure_ascii=False),ident))
   else:c.execute('INSERT INTO forms VALUES (?,?,?,?,?)',(ident,kind,title,stamp,json.dumps(snap,ensure_ascii=False)))
   c.execute('DELETE FROM drafts WHERE kind=?',(kind,))
  return {'id':ident}

def get(core,ident):
 with db(core) as c:r=c.execute('SELECT payload FROM forms WHERE id=?',(ident,)).fetchone()
 if not r:raise core.ValidationError('Форма не найдена')
 return json.loads(r[0])

def short_name(value):
 parts=value.strip().split()
 if len(parts)<2 or any('.' in x for x in parts[1:]):return value
 return parts[0]+' '+''.join(x[0]+'.' for x in parts[1:])

def blocks(s):
 kk=s['language']=='kk';v=s['values'];p=s['profile'];org=s['organization'];b=[]
 def t(ru,kz):return kz if kk else ru
 def line(label,key):b.append(('text',label+': '+(v.get(key) or '________________________')))
 def signatures():
  members=[n for n in p['members'].splitlines() if n.strip()]
  b.append(('signatures',[[t('Председатель','Төраға'),short_name(p['chair']),t('(подпись)','(қолы)')]]+[[t('Члены комиссии','Комиссия мүшелері') if i==0 else '',short_name(n),t('(подпись)','(қолы)')] for i,n in enumerate(members)]+[[t('Секретарь','Хатшы'),short_name(p['secretary']),t('(подпись)','(қолы)')]]))
  b.append(('small','М.О. / М.П. __________________'))
 if s['kind']=='protocol':
  b.extend([('center',org['university_kk' if kk else 'university_ru']),('title',t('ПРОТОКОЛ № ','№ ')+v['number']+t(' заседания аттестационной комиссии',' АТТЕСТАТТАУ КОМИССИЯСЫ ОТЫРЫСЫНЫҢ ХАТТАМАСЫ')),('small',t('Заполняется на каждого выпускника','Әрбір бітірушіге толтырылады'))])
  b.append(('text',v['date']+' · '+v['start']+' — '+v['end']))
  for label,key in [(t('Студент','Студент'),'student'),(t('Образовательная программа','Білім беру бағдарламасы'),'program'),(t('Тема дипломной работы (проекта)','Дипломдық жұмыстың (жобаның) тақырыбы'),'topic')]:line(label,key)
  b.append(('text',t('Присутствовали','Қатысқандар')+':'))
  b.extend([('text',t('Председатель: ','Төраға: ')+p['chair']),('text',t('Члены комиссии: ','Комиссия мүшелері: ')+p['members'])])
  for label,key in [(t('Научный руководитель','Ғылыми жетекші'),'supervisor'),(t('Консультант','Кеңес беруші'),'consultant'),(t('Рецензент','Сын-пікір беруші'),'reviewer')]:line(label,key)
  b.append(('text',t('Представленные материалы','Ұсынылған материалдар')+':'))
  for label,key in [(t('Дипломная работа, страниц','Дипломдық жұмыс, бет саны'),'pages'),(t('Чертежи и таблицы, листов','Сызбалар мен кестелер, парақ саны'),'illustrations'),(t('Отзыв руководителя, допуск к защите','Жетекші пікірі, қорғауға жіберу'),'supervisor_review'),(t('Рецензия и оценка','Сын-пікір және баға'),'review_grade'),(t('Неофициальные отзывы','Бейресми пікірлер'),'informal_reviews')]:line(label,key)
  b.append(('page',''))
  for label,key in [(t('Продолжительность доклада, минут','Баяндама ұзақтығы, минут'),'minutes'),(t('Заданные вопросы','Қойылған сұрақтар'),'questions'),(t('Уровень теоретической и специальной подготовки','Теориялық және арнайы дайындық деңгейі'),'knowledge'),(t('Оценка выполнения и защиты работы','Жұмысты орындау және қорғау бағасы'),'grade'),(t('Особые мнения членов комиссии','Комиссия мүшелерінің ерекше пікірлері'),'opinions')]:line(label,key)
  signatures();b.append(('page',''))
  b.append(('title',t('ПРОТОКОЛ № '+v['number']+' решения аттестационной комиссии','Аттестаттау комиссиясының шешімі № '+v['number']+' ХАТТАМА')))
  b.append(('text',v['date']+' · '+v['start']+' — '+v['end']))
  b.extend([('text',t('Председатель: ','Төраға: ')+p['chair']),('text',t('Члены комиссии: ','Комиссия мүшелері: ')+p['members'])])
  for label,key in [(t('Студент','Студент'),'student'),(t('Образовательная программа','Білім беру бағдарламасы'),'program'),(t('Дипломная работа','Дипломдық жұмыс'),'topic'),(t('Оценка защиты','Қорғау бағасы'),'grade'),(t('Решение комиссии','Комиссия шешімі'),'decision'),(t('Присуждаемая степень (согласно решению)','Берілетін дәреже (шешімге сәйкес)'),'degree'),(t('Особые мнения','Ерекше пікірлер'),'opinions'),(t('Решение о выдаче диплома','Диплом беру туралы шешім'),'issue_diploma')]:line(label,key)
  signatures()
 else:
  b.extend([('center',org['university_kk']),('center',org['university_ru']),('text','Бекітемін / Утверждаю: '+p['dean']),('text',p['school']),('title','ОҚЫТУШЫНЫҢ ЖЕКЕ ЖҰМЫС ЖОСПАРЫ / ИНДИВИДУАЛЬНЫЙ ПЛАН РАБОТЫ ПРЕПОДАВАТЕЛЯ'),('text',v['year']),('text',v['teacher']),('text',v['position']),('text',org['city']),('page',''),('title','1. ОҚУ ЖҰМЫСЫ / УЧЕБНАЯ РАБОТА')])
  for sem,label in [('1','Күзгі семестр / Осенний семестр'),('2','Көктемгі семестр / Весенний семестр')]:
   rows=[r for r in v['workload'] if r['semester']==sem];b.append(('title',label))
   b.append(('table',[['Пән / Дисциплина','ББ / ОП','Тіл / Язык','Студенттер / Студенты','Кредиттер / Кредиты']]+[[r[k] for k in ('subject','program','language','students','credits')] for r in rows]))
   b.append(('table',[['Пән / Дисциплина','Дәріс / Лекции','Практика','Зертх. / Лаб.','Басқа / Прочее','Барлығы / Всего']]+[[r[k] for k in ('subject','lecture','practice','lab','other','hours')] for r in rows]))
   details=[]
   for r in rows:
    if r.get('course') or r.get('term'):details.append([r['subject'],'Курс / семестр',r.get('course','')+' / '+r.get('term','')])
    details.extend([[r['subject'],label,r.get(key,'')] for key,label in EXTRA_HOURS.items() if r.get(key)])
   if details:b.append(('table',[['Пән / Дисциплина','Жұмыс түрі / Вид работы','Сағат / Часы']]+details))
   total=sum(float(r['hours'].replace(',','.')) for r in rows if r['hours'])
   b.append(('text',f'Семестр бойынша / Итого за семестр: {total:g} сағ. / ч.'))
  annual=sum(float(r['hours'].replace(',','.')) for r in v['workload'] if r['hours'])
  b.append(('text',f'Оқу жылы бойынша / Итого за учебный год: {annual:g} сағ. / ч.'))
  for i,(title,defaults) in enumerate(SECTIONS,2):
   b.extend([('page',''),('title',f'{i}. {title}'),('table',[['Жұмыс / Работа','I семестр','II семестр','Декан белгісі / Отметка декана']]+[[a[k] for k in ('work','first','second','mark')] for a in v['activities'] if a['section']==str(i)])])
  b.extend([('text','Талқылау және бекіту / Рассмотрение и утверждение: '+v['approval']),('text','Декан қорытындысы / Заключение декана: '+v['conclusion']),('signatures',[['Оқытушы / Преподаватель',short_name(v['teacher']),'(қолы / подпись)'],['Декан',short_name(p['dean']),'(қолы / подпись)']])])
 return b

def render_html(s):
 if s['kind']=='teacher':return template_plan.preview(s)
 parts=[]
 for kind,val in blocks(s):
  if kind=='page':parts.append('<div class="page-break"></div>')
  elif kind in ('table','signatures'):
   sig=kind=='signatures';parts.append('<table class="'+('signatures' if sig else '')+'">')
   for i,row in enumerate(val):
    if sig:
     role,name,caption=row
     parts.append('<tr><td>'+html.escape(role)+'</td><td><span class="signature-name">'+html.escape(name or '________________________')+'</span></td><td><span class="signature-line"></span><small>'+html.escape(caption)+'</small></td></tr>')
     continue
    tag='th' if i==0 and not sig else 'td'
    parts.append('<tr>'+''.join(f'<{tag}>'+html.escape(str(x)).replace('\n','<br>')+f'</{tag}>' for x in row)+'</tr>')
   parts.append('</table>')
  else:parts.append('<p class="'+kind+'">'+html.escape(val).replace('\n','<br>')+'</p>')
 return ('<!doctype html><html lang="'+s['language']+'"><meta charset="utf-8"><title>'+html.escape(s['title'])+'</title><link rel="stylesheet" href="/document.css"><script src="/document.js" defer></script><nav><button id="print-document">Басып шығару / Печать PDF</button><span>Қол қоюға арналған нұсқа · Деректерді тексеріңіз / Версия для подписания · Проверьте сведения</span></nav><article>'+''.join(parts)+'</article></html>').encode()

def render_docx(s):
 if s['kind']=='teacher':return template_plan.render(s)
 def para(value,kind='text'):
  align='center' if kind in ('center','title') else 'left'
  style='<w:pStyle w:val="Title"/>' if kind=='title' else ''
  return '<w:p><w:pPr>'+style+f'<w:jc w:val="{align}"/><w:spacing w:after="100"/></w:pPr><w:r><w:rPr><w:rFonts w:ascii="Times New Roman" w:hAnsi="Times New Roman"/><w:sz w:val="'+('20' if kind=='small' else '24')+'"/>'+('<w:b/>' if kind in ('title','center') else '')+'</w:rPr>'+'<w:br/>'.join('<w:t xml:space="preserve">'+escape(x)+'</w:t>' for x in str(value).split('\n'))+'</w:r></w:p>'
 body=''
 for kind,val in blocks(s):
  if kind=='page':body+='<w:p><w:r><w:br w:type="page"/></w:r></w:p>';continue
  if kind not in ('table','signatures'):body+=para(val,kind);continue
  sig=kind=='signatures';n=len(val[0]);widths=([3000,3600,2300] if sig else [3300]+[5600//(n-1)]*(n-1))
  border='nil' if sig else 'single'
  body+='<w:tbl><w:tblPr><w:tblW w:w="8900" w:type="dxa"/><w:tblLayout w:type="fixed"/><w:tblBorders>'+''.join(f'<w:{k} w:val="{border}" w:sz="4" w:color="808080"/>' for k in ('top','left','bottom','right','insideH','insideV'))+'</w:tblBorders></w:tblPr><w:tblGrid>'+''.join(f'<w:gridCol w:w="{w}"/>' for w in widths)+'</w:tblGrid>'
  for i,row in enumerate(val):
   body+='<w:tr><w:trPr><w:cantSplit/>'+('<w:tblHeader/>' if i==0 and not sig else '')+'</w:trPr>'
   for j,cell in enumerate(row):
    if sig:
     # Keep the complete signature block on one page. Underline the name
     # and provide a separate blank line for the handwritten signature.
     content=para(cell or ('________________________' if j==1 else ''),'text')
     if j==0:content=content.replace('<w:rPr>','<w:rPr><w:b/>')
     if j==1:content=content.replace('<w:rPr>','<w:rPr><w:u w:val="single"/>')
     if j==2:content=para('________________\n'+cell,'small')
     content=content.replace('w:after="100"','w:after="40"')
     if i<len(val)-1:content=content.replace('<w:pPr>','<w:pPr><w:keepNext/>')
     content=content.replace('<w:pPr>','<w:pPr><w:keepLines/>')
    else:content=para(cell,'small')
    body+=f'<w:tc><w:tcPr><w:tcW w:w="{widths[j]}" w:type="dxa"/><w:vAlign w:val="top"/></w:tcPr>'+content+'</w:tc>'
   body+='</w:tr>'
  body+='</w:tbl>'+para('')
 out=io.BytesIO()
 with zipfile.ZipFile(out,'w',zipfile.ZIP_DEFLATED) as z:
  z.writestr('[Content_Types].xml','<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types"><Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/><Default Extension="xml" ContentType="application/xml"/><Override PartName="/word/document.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/><Override PartName="/word/styles.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.styles+xml"/></Types>')
  z.writestr('_rels/.rels','<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships"><Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="word/document.xml"/></Relationships>')
  z.writestr('word/_rels/document.xml.rels','<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships"><Relationship Id="rIdStyles" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/styles" Target="styles.xml"/></Relationships>')
  z.writestr('word/styles.xml','<w:styles xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"><w:style w:type="paragraph" w:styleId="Title"><w:name w:val="Title"/><w:rPr><w:b/><w:color w:val="000000"/></w:rPr></w:style></w:styles>')
  z.writestr('word/document.xml','<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"><w:body>'+body+'<w:sectPr><w:pgSz w:w="11906" w:h="16838"/><w:pgMar w:top="1134" w:right="1134" w:bottom="1134" w:left="1701"/></w:sectPr></w:body></w:document>')
 return out.getvalue()
