import base64,io,json,sys,tempfile,unittest,zipfile
from pathlib import Path
from xml.etree import ElementTree as ET
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
import app,office

class OfficeTests(unittest.TestCase):
 def setUp(self):
  self.tmp=tempfile.TemporaryDirectory();app.DATA=Path(self.tmp.name);app.init_db()
  self.profile={**office.PROFILE,'chair':'Төраға Айдар Ерланұлы','members':'Бірінші Айша\nЕкінші Б.Қ.','secretary':'Хатшы А.Ж.','teacher':'Оқытушы А.Ә.'}
  office.profile(app,self.profile)
  self.form={'kind':'protocol','language':'kk','number':'1','date':'2026-10-11','start':'10:00','end':'10:20','student':'Тест Студент','program':'Тест бағдарлама','topic':'Тест тақырып','degree':'Бакалавр','grade':'A / 4 / 95','decision':'Комиссия енгізген тест шешімі'}
 def tearDown(self):self.tmp.cleanup()
 def test_signature_names_and_immutable_snapshot(self):
  result=office.create(app,self.form);snap=office.get(app,result['id']);self.assertIn('Төраға А.Е.',office.render_html(snap).decode());self.assertIn('Екінші Б.Қ.',office.render_html(snap).decode())
  office.profile(app,{**self.profile,'chair':'Жаңа Төраға'});self.assertEqual(snap,office.get(app,result['id']))
 def test_all_protocol_fields_and_docx(self):
  for lang in ('kk','ru'):
   s=office.get(app,office.create(app,{**self.form,'language':lang,'questions':'<script>Тест & сұрақ</script>'})['id'])
   self.assertNotIn('<script>Тест',office.render_html(s).decode())
   with zipfile.ZipFile(io.BytesIO(office.render_docx(s))) as z:
    xml=z.read('word/document.xml');ET.fromstring(xml);self.assertEqual(xml.count(b'w:type="page"'),2);self.assertIn('Тест Студент'.encode(),xml)
 def test_decision_required_and_commission_required(self):
  with self.assertRaises(app.ValidationError):office.create(app,{**self.form,'decision':''})
  office.profile(app,{**self.profile,'chair':''})
  with self.assertRaises(app.ValidationError):office.create(app,self.form)
 def test_teacher_hours_and_sections(self):
  data={'kind':'teacher','teacher':'Тест','year':'2026/2027','reviewed':True,'workload':[{'subject':'Пән','semester':'1','hours':'15,5'}],'activities':[{'section':str(i),'work':'Тест '+str(i)} for i in range(2,7)]}
  snap=office.get(app,office.create(app,data)['id']);self.assertIn('15.5',office.render_html(snap).decode())
  with zipfile.ZipFile(io.BytesIO(office.render_docx(snap))) as z:ET.fromstring(z.read('word/document.xml'))
  with self.assertRaises(app.ValidationError):office.create(app,{**data,'reviewed':False})
  data['workload'][0]['hours']='NaN'
  with self.assertRaises(app.ValidationError):office.create(app,data)
 def test_draft_persists(self):
  office.draft(app,{'kind':'protocol','values':{'student':'Сақталған'}})
  self.assertEqual(office.state(app)['drafts']['protocol']['student'],'Сақталған')
 def test_create_clears_only_matching_draft_after_success(self):
  protocol_draft={'student':'Аяқталмаған хаттама','questions':'Сақталуы тиіс сұрақ'}
  teacher_draft={'teacher':'Оқытушы жобасы','workload':[{'subject':'Сақталуы тиіс пән'}]}
  office.draft(app,{'kind':'protocol','values':protocol_draft})
  office.draft(app,{'kind':'teacher','values':teacher_draft})
  with self.assertRaises(app.ValidationError):office.create(app,{**self.form,'decision':''})
  self.assertEqual(office.state(app)['drafts'],{'protocol':protocol_draft,'teacher':teacher_draft})
  ident=office.create(app,self.form)['id']
  self.assertEqual(office.get(app,ident)['values']['student'],self.form['student'])
  self.assertEqual(office.state(app)['drafts'],{'teacher':teacher_draft})
 def test_xlsx_rejects_invalid_file(self):
  with self.assertRaises(app.ValidationError):office.import_load(app,{'name':'bad.xlsx','content':base64.b64encode(b'bad').decode()})
 def test_xlsx_headers_totals_and_repeat_import(self):
  out=io.BytesIO()
  def cell(ref,value):return '<c r="'+ref+'" t="inlineStr"><is><t>'+value+'</t></is></c>'
  with zipfile.ZipFile(out,'w') as z:
   z.writestr('xl/workbook.xml','<workbook xmlns="'+office.NS['s']+'" xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships"><sheets><sheet name="2 курс 1 сем" sheetId="1" r:id="rId1"/></sheets></workbook>')
   z.writestr('xl/_rels/workbook.xml.rels','<Relationships><Relationship Id="rId1" Target="worksheets/sheet1.xml"/></Relationships>')
   z.writestr('xl/worksheets/sheet1.xml','<worksheet xmlns="'+office.NS['s']+'"><sheetData><row r="1">'+cell('A1','Дисциплина')+cell('B1','ФИО преподавателя')+cell('C1','всего часов на лекции за семестр')+cell('D1','ИТОГО в часах')+'</row><row r="2">'+cell('A2','Пән')+cell('B2','Тест А.')+cell('C2','15')+cell('D2','45')+'</row></sheetData></worksheet>')
  payload={'name':'test.xlsx','content':base64.b64encode(out.getvalue()).decode()}
  office.import_load(app,payload);office.import_load(app,payload)
  rows=[r for r in office.state(app)['loads'] if r['source']=='test.xlsx'];self.assertEqual(len(rows),1);self.assertEqual(rows[0]['hours'],'45');self.assertEqual(rows[0]['lecture'],'15')

 def test_supplied_data_import_is_idempotent(self):
  first=office.state(app)['loads'];second=office.state(app)['loads']
  expected=json.loads(office.SOURCE_DATA.read_text(encoding='utf-8'))
  self.assertEqual(first,expected);self.assertEqual(second,first)
  self.assertEqual(len(first),12)
  self.assertEqual(len({r['sheet'] for r in first}),2)

 def test_formal_signature_block(self):
  snapshot=office.get(app,office.create(app,self.form)['id'])
  page=office.render_html(snapshot).decode()
  self.assertIn('signature-name',page)
  self.assertIn('signature-line',page)
  self.assertNotIn('Құжат жобасы',page)
  with zipfile.ZipFile(io.BytesIO(office.render_docx(snapshot))) as z:
   raw=z.read('word/document.xml')
   tree=ET.fromstring(raw);ns={'w':'http://schemas.openxmlformats.org/wordprocessingml/2006/main'}
   self.assertEqual(len(tree.findall('.//w:tbl',ns)),2)
   self.assertIn(b'<w:keepNext/>',raw)
   self.assertIn(b'<w:u w:val="single"/>',raw)
   self.assertNotIn('Құжат жобасы'.encode(),raw)

 def test_registry_update_and_stale_editor(self):
  ident=office.create(app,self.form)['id']
  update={**self.form,'update_id':ident,'expected_version':1,'student':'Жаңартылған студент'}
  self.assertEqual(office.create(app,update)['id'],ident)
  self.assertEqual(office.get(app,ident)['values']['student'],'Жаңартылған студент')
  self.assertEqual(office.state(app)['forms'][0]['version'],2)
  with self.assertRaises(app.ValidationError):office.create(app,update)
  with office.db(app) as c:
   old=json.loads(c.execute('SELECT payload FROM form_history WHERE form_id=?',(ident,)).fetchone()[0])
   self.assertEqual(old['values']['student'],self.form['student'])

 def test_original_teacher_template_preserved(self):
  import template_plan
  data=json.loads((template_plan.ROOT/'example.json').read_text(encoding='utf-8'))
  data.update(kind='teacher',reviewed=True)
  snapshot=office.get(app,office.create(app,data)['id'])
  with zipfile.ZipFile(template_plan.ROOT/'teacher.docx') as original,zipfile.ZipFile(io.BytesIO(office.render_docx(snapshot))) as output:
   for name in original.namelist():
    if name!='word/document.xml':self.assertEqual(original.read(name),output.read(name),name)
   ns={'w':'http://schemas.openxmlformats.org/wordprocessingml/2006/main'}
   root=ET.fromstring(output.read('word/document.xml'))
   wide=[t for t in root.findall('.//w:tbl',ns) if len(t.findall('w:tblGrid/w:gridCol',ns))==20]
   self.assertEqual(len(wide),2)
   self.assertTrue(wide[0].findall('.//w:textDirection',ns))
   expected_hours = sum(template_plan.decimal(row['hours']) for row in data['workload'])
   self.assertIn(template_plan.number(expected_hours),output.read('word/document.xml').decode())

if __name__=='__main__':unittest.main()
