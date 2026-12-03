import csv,io,math, re
from datetime import date
TABLES={
'indicators':('id name direction unit category kind frequency_months source base_year','id name direction unit category kind frequency_months source'),
'indicator_values':('indicator_id year value kind source locator verification','indicator_id year value kind source'),
'gggi_overall':('year rank score source','year rank score source'),
'gggi_components':('year component score national_value source','year component score national_value source'),
'recommendations':('id title status source priority details','id title status source'),
'documents':('id title type organ number date revision url verification level','id title level')}
NULLABLE={'value','score','national_value','rank','base_year'}
INTS={'year','rank','frequency_months','base_year','level'}
FLOATS={'value','score','national_value'}
ENUM={'direction':{'higher','lower'},'status':{'учтено','частично','формально','не учтено','не установлено'}}
KEYS={'indicators':('id',),'indicator_values':('indicator_id','year','kind','source'),'gggi_overall':('year',),'gggi_components':('year','component'),'recommendations':('id',),'documents':('id',)}
def validate_records(table,records):
    if table not in TABLES: raise ValueError('Неизвестная таблица')
    allowed,required=map(str.split,TABLES[table]); out=[]; seen=set()
    for n,r in enumerate(records,2):
        if not set(required)<=r.keys() or set(r)-set(allowed): raise ValueError(f'Строка {n}: неверные столбцы; ожидаются {allowed}')
        row={}
        for k,v in r.items():
            v='' if v is None else str(v).strip()
            if not v and k in NULLABLE: row[k]=None; continue
            if not v and k in required: raise ValueError(f'Строка {n}: пустое обязательное поле {k}')
            if len(v)>12000: raise ValueError('Слишком длинное поле')
            if k in INTS:
                v=int(v) if v else None
                if v is not None and k in ('year','base_year') and not 1900<=v<=2100: raise ValueError('Неверный год')
                if k=='level' and v not in (1,2,3,4): raise ValueError('Уровень источника 1–4')
                if k=='frequency_months' and not 1<=v<=120: raise ValueError('Неверная периодичность')
                if k=='rank' and v is not None and v<1: raise ValueError('Неверное место')
            elif k in FLOATS:
                v=float(v.replace(',','.')); 
                if not math.isfinite(v): raise ValueError('Недопустимое число')
            if k in ENUM and v not in ENUM[k]: raise ValueError(f'Недопустимое поле {k}: {v}')
            if k=='kind' and v not in ({'actual','official','project'} if table=='indicator_values' else {'result','context'}): raise ValueError('Неверный тип')
            if k in ('id','indicator_id') and not re.fullmatch(r'[A-Za-z0-9_-]{1,100}',v): raise ValueError('ID: латинские буквы, цифры, дефис, подчёркивание')
            if k=='url' and v and not re.match(r'^https?://[^\s]+$',v): raise ValueError('Ссылка должна быть HTTP(S)')
            row[k]=v
        key=tuple(row[k] for k in KEYS[table])
        if key in seen: raise ValueError(f'Строка {n}: дубликат')
        seen.add(key); out.append(row)
    if not out: raise ValueError('Нет строк')
    return out

def parse(table,content,filename):
    if filename.lower().endswith('.xlsx'):
        from openpyxl import load_workbook
        if not content.startswith(b'PK'): raise ValueError('Не XLSX')
        import zipfile
        with zipfile.ZipFile(io.BytesIO(content)) as z:
            if 'xl/workbook.xml' not in z.namelist() or sum(i.file_size for i in z.infolist())>80*1024*1024: raise ValueError('Неверный XLSX или слишком большой архив')
        wb=load_workbook(io.BytesIO(content),read_only=True,data_only=True); it=wb.active.values; h=[str(x) for x in next(it)];
        if len(h)!=len(set(h)): raise ValueError('Повторяющиеся заголовки')
        data=[dict(zip(h,r)) for r in it if any(x is not None for x in r)]; wb.close()
    elif filename.lower().endswith('.csv'):
        s=content.decode('utf-8-sig'); reader=csv.DictReader(io.StringIO(s)); data=list(reader)
        if not reader.fieldnames or len(reader.fieldnames)!=len(set(reader.fieldnames)): raise ValueError('Некорректные заголовки CSV')
    else: raise ValueError('Только CSV/XLSX')
    return validate_records(table,data)

def insert(c,table,records):
    for r in validate_records(table,records):
        keys=list(r); marks=','.join('?' for _ in keys)
        if table=='indicator_values':
            prior=c.execute('SELECT value FROM indicator_values WHERE indicator_id=? AND year=? AND kind=? AND source=?',tuple(r[k] for k in KEYS[table])).fetchone()
            if prior and prior[0]!=r['value']: raise ValueError('Конфликт внутри одного источника: исправление требует отдельной проверки')
        c.execute(f'INSERT INTO {table} ({",".join(keys)}) VALUES({marks}) ON CONFLICT DO NOTHING',tuple(r.values()))
