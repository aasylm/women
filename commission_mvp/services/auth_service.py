ROLES={'Руководитель':{'read'},'Аналитик':{'read','problem','ai','recommendation'},'Эксперт':{'read','review'},'Администратор':{'read','import','rules','documents'}}
def allowed(role,permission): return permission in ROLES.get(role,set())
