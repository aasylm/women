import io,re,zipfile
from models import rows

def normalize(s): return s.lower().replace('ё','е')
def stems(s):
    words=re.findall(r'[а-яa-z0-9]+',normalize(s)); return [re.sub(r'(ыми|ими|ого|ему|ому|ами|ями|ая|яя|ой|ый|ий|ые|ие|ов|ев|ам|ям|ом|ем|ах|ях|ы|и|а|я|у|ю|е|о)$','',w) if len(w)>5 else w for w in words]
def extract(content,filename):
    ext=filename.lower().rsplit('.',1)[-1]
    if ext=='pdf' and content.startswith(b'%PDF-'):
        from pypdf import PdfReader
        r=PdfReader(io.BytesIO(content)); return [(f'стр. {i}',p.extract_text() or '') for i,p in enumerate(r.pages,1)]
    if ext=='docx' and content.startswith(b'PK'):
        from docx import Document
        with zipfile.ZipFile(io.BytesIO(content)) as z:
            if 'word/document.xml' not in z.namelist() or sum(x.file_size for x in z.infolist())>80*1024*1024: raise ValueError('Неверный DOCX или слишком большой архив')
        d=Document(io.BytesIO(content)); return [(f'абзац {i}',p.text) for i,p in enumerate(d.paragraphs,1)]+[(f'таблица {i}', '\n'.join(' | '.join(cell.text for cell in row.cells) for row in t.rows)) for i,t in enumerate(d.tables,1)]
    if ext=='txt':
        t=content.decode('utf-8-sig');
        if '\x00' in t: raise ValueError('Не текстовый файл')
        return [('текст',t)]
    raise ValueError('Тип файла не соответствует расширению (PDF/DOCX/TXT)')
def add_document(c,docid,revision,filename,content):
    parts=extract(content,filename)
    if not any(t.strip() for _,t in parts): raise ValueError('Текст не извлечён: вероятно, скан. OCR не включён.')
    vid=c.execute('INSERT INTO document_versions(document_id,revision,filename) VALUES(?,?,?)',(docid,revision,filename)).lastrowid
    for loc,t in parts:
        for start in range(0,len(t),1500):
            chunk=t[start:start+1800].strip()
            if not chunk: continue
            fid=c.execute('INSERT INTO fragments(version_id,locator,text) VALUES(?,?,?)',(vid,loc,chunk)).lastrowid
            c.execute('INSERT INTO fragments_fts(rowid,body) VALUES(?,?)',(fid,' '.join(stems(chunk))))
    return vid

def search(c,q,limit=12):
    tokens=list(dict.fromkeys(stems(q)))[:18]
    if not tokens: return []
    expr=' OR '.join('"'+x+'"*' for x in tokens)
    return rows(c,'''SELECT f.id AS fragment_id, 'D:'||d.id||':'||f.id AS source_id,f.locator,f.text,d.title,d.url,d.level,v.revision FROM fragments_fts JOIN fragments f ON f.id=fragments_fts.rowid JOIN document_versions v ON v.id=f.version_id JOIN documents d ON d.id=v.document_id WHERE fragments_fts MATCH ? ORDER BY bm25(fragments_fts) LIMIT ?''',(expr,limit))
