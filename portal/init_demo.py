from config import DB_PATH
from models import db
from services.portal import setup,regions
if __name__=='__main__':
    with db(DB_PATH) as c:setup(c);print('База готова. Регионов:',len(regions(c)))
