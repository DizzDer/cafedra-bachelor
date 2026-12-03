"""Fill the supplied Word template, preserving all other OOXML parts."""
from pathlib import Path
from xml.dom import minidom as D
import io,zipfile,json,html,base64
from decimal import Decimal

ROOT=Path(__file__).with_name('templates')
KEYS=['course','term','subject','students','program','credits','auditory','lecture','practice','lab','outside','training','industry','pedagogical','research_practice','research','thesis','gak','diploma','hours']
def children(node,tag):return [n for n in node.childNodes if n.nodeType==n.ELEMENT_NODE and n.tagName==tag]
def first(node,tag):
 nodes=node.getElementsByTagName(tag);return nodes[0] if nodes else None
def txt(node):return ''.join(n.firstChild.data if n.firstChild else '' for n in node.getElementsByTagName('w:t'))
def val(node,tag,default=''):
 e=first(node,tag);return e.getAttribute('w:val') if e else default
def settext(node,value):
 """Replace slot content, retaining its first paragraph and run styling."""
 dom=node.ownerDocument;p=first(node,'w:p') if node.tagName!='w:p' else node
 pp=first(p,'w:pPr') if p else None;rp=first(p,'w:rPr') if p else None
 pp=pp.cloneNode(True) if pp else None;rp=rp.cloneNode(True) if rp else None
 if node.tagName=='w:p':
  for ch in list(node.childNodes):node.removeChild(ch)
  p=node
 else:
  for ch in list(node.childNodes):
   if ch.nodeType==ch.ELEMENT_NODE and ch.tagName!='w:tcPr':node.removeChild(ch)
  p=dom.createElement('w:p');node.appendChild(p)
 if pp:p.appendChild(pp)
 run=dom.createElement('w:r');p.appendChild(run)
 if rp:run.appendChild(rp)
 for i,line in enumerate(str(value).split('\n')):
  if i:run.appendChild(dom.createElement('w:br'))
  t=dom.createElement('w:t');t.setAttribute('xml:space','preserve');t.appendChild(dom.createTextNode(line));run.appendChild(t)
def decimal(v):return Decimal(str(v or '0').replace(',','.'))
def number(v):return format(v,'f').rstrip('0').rstrip('.') if '.' in format(v,'f') else str(v)
def entries(row):
 r=dict(row);r['auditory']=number(sum((decimal(r.get(k)) for k in ('lecture','practice','lab')),Decimal(0)))
 if r.get('other'):r['outside']=number(decimal(r.get('outside'))+decimal(r['other']))
 return [r.get(k,'') for k in KEYS]
def fillrow(row,values):
 for cell,value in zip(children(row,'w:tc'),values):settext(cell,value)
 # Data rows may grow when a subject name or programme is long.
 for h in list(row.getElementsByTagName('w:trHeight')):h.parentNode.removeChild(h)
def pagebreak(dom):
 p=dom.createElement('w:p');r=dom.createElement('w:r');b=dom.createElement('w:br');b.setAttribute('w:type','page');r.appendChild(b);p.appendChild(r);return p
def paragraph(dom,text):
 p=dom.createElement('w:p');settext(p,text);return p
def render(s):
 raw=(ROOT/'teacher.docx').read_bytes()
 with zipfile.ZipFile(io.BytesIO(raw)) as z:parts={n:z.read(n) for n in z.namelist()}
 dom=D.parseString(parts['word/document.xml']);body=first(dom,'w:body');tables=children(body,'w:tbl');paras=children(body,'w:p');v=s['values'];profile=s['profile'];org=s['organization']
 cover=children(tables[1],'w:tr');approval=children(cover[0],'w:tc')[-1]
 settext(approval,'«Бекітемін» / «Утверждаю»\n'+(profile.get('school') or '________________________')+'\nДекан '+(profile.get('dean') or '________________________')+'\n________________________\n«___» ____________ '+v['year'][:4]+' ж/г')
 settext(children(cover[1],'w:tc')[0],'\n\n\nИНДИВИДУАЛЬНЫЙ ПЛАН РАБОТЫ ПРЕПОДАВАТЕЛЯ\n'+v['year'].replace('/','-')+' оқу жылы / учебный год\n')
 names=v['teacher'].split(maxsplit=2)
 for i,(cell,label) in enumerate(zip(children(cover[2],'w:tc'),['Тегі / Фамилия','Аты / Имя','Әкесінің аты / Отчество'])):settext(cell,label+'  '+(names[i] if i<len(names) else '________________'))
 settext(children(cover[3],'w:tc')[0],'Атқаратын қызметі, ғылыми дәрежесі, атағы /\nЗанимаемая должность, ученая степень, звание '+v.get('position',''))
 settext(paras[7],org.get('city','Астана')+', '+v['year'][:4])
 # Keep the actual 20-column table and its merged, vertically rotated headers.
 source=tables[2];original=children(source,'w:tr');annual=Decimal(0)
 body.insertBefore(pagebreak(dom),source)
 for sem in ('1','2'):
  tab=source.cloneNode(True)
  for r in children(tab,'w:tr'):tab.removeChild(r)
  indices=[0,1,2,3,4] if sem=='1' else [10,11,12,13]
  for ix in indices:
   header=original[ix].cloneNode(True)
   if ix==10:settext(children(header,'w:tc')[0],'Көктемгі семестр\nВесенний семестр')
   pr=first(header,'w:trPr')
   if pr is None:pr=dom.createElement('w:trPr');header.insertBefore(pr,header.firstChild)
   if not first(pr,'w:tblHeader'):pr.appendChild(dom.createElement('w:tblHeader'))
   tab.appendChild(header)
  rows=[r for r in v['workload'] if r['semester']==sem];totals=[Decimal(0)]*20
  for r in rows:
   values=entries(r);row=original[5].cloneNode(True);fillrow(row,values);tab.appendChild(row)
   for j in range(5,20):totals[j]+=decimal(values[j])
  if not rows:
   row=original[5].cloneNode(True);fillrow(row,['']*20);tab.appendChild(row)
  total=original[9 if sem=='1' else 19].cloneNode(True);cells=children(total,'w:tc')
  # The autumn total's first three cells are horizontally merged.
  col=0
  for c in cells:
   span=int(val(c,'w:gridSpan','1') or '1')
   if col>=5:settext(c,number(totals[col]) if totals[col] else '')
   col+=span
  tab.appendChild(total);annual+=totals[19]
  if sem=='2':
   total=original[20].cloneNode(True);cells=children(total,'w:tc')
   for j,c in enumerate(cells):settext(c,'Жалпы / Всего' if j==4 else number(annual) if j==len(cells)-1 else '')
   tab.appendChild(total)
  body.insertBefore(tab,source)
  if sem=='1':body.insertBefore(pagebreak(dom),source)
 body.removeChild(source)
 for sec,ti in enumerate([4,6,8,10,12],2):
  tab=tables[ti];rows=children(tab,'w:tr');data=[a for a in v['activities'] if a['section']==str(sec)]
  for r in rows[3:]:tab.removeChild(r)
  for i,a in enumerate(data):
   row=rows[min(i+3,len(rows)-1)].cloneNode(True);fillrow(row,[str(i+1),a['work'],a['first'],a['second'],a['mark']]);tab.appendChild(row)
 # Update only the approval text, retaining the template's guidance paragraphs.
 for p in tables[13].getElementsByTagName('w:p'):
  if txt(p).startswith(('Жоғары мектеп отырысында талқыланды','Обсуждено и утверждено')) and v.get('approval'):settext(p,v['approval'])
 settext(paras[22],v.get('conclusion') or '________________________________________________________________________________')
 settext(paras[23],'')
 from office import short_name
 settext(paras[25],'Оқытушы / Преподаватель   __________________   '+short_name(v['teacher']))
 anchor=paras[25].nextSibling
 def append(p):body.insertBefore(p,anchor)
 append(paragraph(dom,'Декан   __________________   '+short_name(profile.get('dean',''))+'   (қолы / подпись)'))
 if v.get('include_gak')=='yes':
  append(paragraph(dom,'ГАК / МАК'))
  tab=dom.createElement('w:tbl');pr=dom.createElement('w:tblPr');tab.appendChild(pr)
  borders=dom.createElement('w:tblBorders');pr.appendChild(borders)
  for edge in ('top','left','bottom','right','insideH','insideV'):
   e=dom.createElement('w:'+edge);e.setAttribute('w:val','nil');borders.appendChild(e)
  grid=dom.createElement('w:tblGrid');tab.appendChild(grid)
  for width in (4200,5400,4000):
   c=dom.createElement('w:gridCol');c.setAttribute('w:w',str(width));grid.appendChild(c)
  for role,name in [('Төраға / Председатель',profile.get('chair',''))]+[('Комиссия мүшесі / Член комиссии',n) for n in profile.get('members','').splitlines() if n.strip()]+[('Хатшы / Секретарь',profile.get('secretary',''))]:
   tr=dom.createElement('w:tr');tab.appendChild(tr)
   for value in (role,short_name(name),'________________ (қолы / подпись)'):
    tc=dom.createElement('w:tc');tr.appendChild(tc);settext(tc,value)
  append(tab)
 append(paragraph(dom,'М.О. / М.П. __________________'))
 parts['word/document.xml']=dom.toxml(encoding='UTF-8');out=io.BytesIO()
 with zipfile.ZipFile(out,'w',zipfile.ZIP_DEFLATED) as z:
  for n,b in parts.items():z.writestr(n,b)
 return out.getvalue()

def preview(s):
 """HTML reading view of the same filled template, including merged headings."""
 with zipfile.ZipFile(io.BytesIO(render(s))) as z:
  dom=D.parseString(z.read('word/document.xml'));logo=base64.b64encode(z.read('word/media/image1.png')).decode()
 def para(p):
  if p.getElementsByTagName('w:drawing') or p.getElementsByTagName('w:pict'):return '<img class="aiu-logo" src="data:image/png;base64,'+logo+'">'
  if any(b.getAttribute('w:type')=='page' for b in p.getElementsByTagName('w:br')):return '<div class="page-break"></div>'
  align=val(p,'w:jc','left');align='justify' if align=='both' else align
  lines=[]
  for r in p.getElementsByTagName('w:r'):
   st='font-weight:bold;' if first(r,'w:b') is not None else ''
   content=''.join(html.escape(n.firstChild.data if n.firstChild else '') if n.tagName=='w:t' else '<br>' if n.tagName=='w:br' else '' for n in r.childNodes if n.nodeType==n.ELEMENT_NODE)
   lines.append('<span style="'+st+'">'+content+'</span>')
  return '<p style="text-align:'+html.escape(align)+'">'+''.join(lines)+'</p>'
 def table(tab):
  rows=children(tab,'w:tr');grid=first(tab,'w:tblGrid');widths=[int(n.getAttribute('w:w') or 1) for n in children(grid,'w:gridCol')];total=sum(widths)
  result='<table class="template-table"><colgroup>'+''.join('<col style="width:'+str(100*w/total)+'%">' for w in widths)+'</colgroup>'
  mapped=[]
  for r in rows:
   col=0;cells=[]
   for c in children(r,'w:tc'):
    span=int(val(c,'w:gridSpan','1') or '1');cells.append((col,span,c));col+=span
   mapped.append(cells)
  for i,cells in enumerate(mapped):
   result+='<tr>'
   for col,span,c in cells:
    merge=first(c,'w:vMerge')
    if merge and merge.getAttribute('w:val')!='restart':continue
    rowspan=1
    if merge:
     for later in mapped[i+1:]:
      found=next((c2 for col2,_,c2 in later if col2==col),None)
      if found is None or first(found,'w:vMerge') is None or val(found,'w:vMerge')=='restart':break
      rowspan+=1
    vertical=val(c,'w:textDirection') in ('btLr','tbRl');content=''.join(para(p) for p in children(c,'w:p'))
    result+='<td colspan="'+str(span)+'" rowspan="'+str(rowspan)+'">'+('<div class="vertical-heading">'+content+'</div>' if vertical else content)+'</td>'
   result+='</tr>'
  return result+'</table>'
 content=''.join(table(n) if n.tagName=='w:tbl' else para(n) if n.tagName=='w:p' else '' for n in first(dom,'w:body').childNodes if n.nodeType==n.ELEMENT_NODE)
 css='''body{font:12pt "Times New Roman";background:#eee;color:#000}article{width:277mm;margin:20px auto;padding:10mm;background:white}table{width:100%;border-collapse:collapse;table-layout:fixed;margin:8px 0}td{border:1px solid black;padding:3px;vertical-align:middle;overflow-wrap:break-word}p{margin:2px 0}td p{font-size:10pt}.vertical-heading{writing-mode:vertical-rl;transform:rotate(180deg);min-height:62mm;max-height:85mm;margin:auto}.vertical-heading p{font-size:9pt}.aiu-logo{width:40mm}.page-break{break-before:page;margin-top:20px}nav{font:14px Arial;padding:15px;background:white}nav button{padding:10px}tr{break-inside:avoid}@page{size:A4 landscape;margin:10mm}@media print{body{background:white}nav{display:none}article{width:auto;padding:0;margin:0}.page-break{margin:0}}'''
 return ('<!doctype html><html lang="kk"><meta charset="utf-8"><title>'+html.escape(s['title'])+'</title><style>'+css+'</style><script src="/document.js" defer></script><nav><button id="print-document">Басып шығару / PDF</button> Шаблонды дәл сақтау үшін Word жүктеңіз. Мөрді жауапты тұлға қояды.</nav><article>'+content+'</article></html>').encode()
