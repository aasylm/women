import io,json
from docx import Document
from docx.shared import Pt

def export(problem,signal,analyses,recs,edited=None):
    d=Document(); style=d.styles['Normal']; style.font.name='Arial'; style.font.size=Pt(12); style.paragraph_format.line_spacing=1.15
    d.add_heading('Аналитическая справка',0); d.add_paragraph('Проект. Требует экспертной проверки. Демонстрационный прототип.')
    for name,val in [('Цель',problem['title']),('Проблема',problem['description']),('Масштаб',problem['scale']),('Статус доказательств',problem['evidence']),('Расчёт сигнала',signal['calculation'] if signal else ''),('Ведущий орган (предложение)',problem['lead']),('Состояние проблемы',problem['problem_status']),('Состояние действий',problem['action_status']),('Связанные документы и рекомендации',problem['links'])]:
        d.add_heading(name,2); d.add_paragraph(val or 'Не установлено')
    d.add_heading('Проверенные специалистом материалы',2)
    for a in analyses:
        if a['reviewed_text']:
            d.add_paragraph(a['reviewed_text'])
        else:
            payload=json.loads(a['result']); ans=payload['answer']
            d.add_heading('Задача: '+a['task'],3); d.add_paragraph(ans['summary'])
            for st in ans['statements']:
                d.add_paragraph(st['label']+': '+st['text']+' ['+', '.join(st['source_ids'])+']')
            for key,title in [('hypotheses','Гипотезы и проверка'),('existing_measures','Действующие меры'),('related_recommendations','Связанные рекомендации'),('options','Варианты решений'),('limitations','Ограничения'),('data_needed','Необходимые данные')]:
                if ans[key]:
                    d.add_heading(title,3)
                    for item in ans[key]:
                        d.add_paragraph(' | '.join(f'{k}: {v}' for k,v in item.items()) if isinstance(item,dict) else item)
            d.add_heading('Источники запроса',3)
            for src in payload.get('sources',[]):
                d.add_paragraph(' | '.join(str(src.get(k,'')) for k in ['source_id','title','source','locator','url'] if src.get(k)))
    if not analyses: d.add_paragraph('Нет подтверждённого ИИ-анализа. Факты, гипотезы, меры, варианты и ограничения требуют ручной проверки.')
    d.add_heading('Проекты рекомендаций и ответы',2)
    for r in recs: d.add_paragraph(f"{r['text']} | {r['recipient']} | срок {r['deadline']} | {r['response'] or 'ответ не получен'} | {r['reason']}")
    d.add_heading('Дополнения специалиста / источники',2); d.add_paragraph(edited or 'Уточнить первоисточники перед использованием.')
    b=io.BytesIO(); d.save(b); b.seek(0); return b
