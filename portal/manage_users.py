"""Run only in the trusted server terminal, not in a web request."""
import argparse,getpass
from config import DB_PATH
from models import db
from services import portal as p,security as sec
parser=argparse.ArgumentParser();parser.add_argument('action',choices=['add','disable','list','regions']);parser.add_argument('username',nargs='?');parser.add_argument('territory',nargs='?');a=parser.parse_args()
with db(DB_PATH) as c:
    p.setup(c);sec.setup(c)
    if a.action=='regions':print('\n'.join([p.NATIONAL]+p.regions(c)))
    elif a.action=='list':
        for r in c.execute('SELECT username,territory,enabled FROM beta_users'):print(*r)
    elif a.action=='disable':c.execute('UPDATE beta_users SET enabled=0 WHERE username=?',(a.username,));print('Account disabled')
    else:
        if not a.username or a.territory not in [p.NATIONAL]+p.regions(c):parser.error('Use regions to list exact territories')
        pw=getpass.getpass('Password (12+ characters): ')
        if pw!=getpass.getpass('Repeat password: '):raise SystemExit('Passwords differ')
        sec.add_user(c,a.username,a.territory,pw);print('Account ready')
