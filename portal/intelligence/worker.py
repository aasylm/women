"""Start with python -m intelligence.worker. No management DB access."""
import argparse,time,os
from intelligence import store,engine

def main():
    p=argparse.ArgumentParser();p.add_argument('--db');p.add_argument('--once',action='store_true');a=p.parse_args();path=a.db or store.location();store.setup(path)
    print('Commission intelligence worker started',flush=True)
    while True:
        if os.getenv('INTEL_AUTO_SYNC','0')=='1':
            with store.connect(path) as c:
                last=c.execute("SELECT MAX(created) FROM jobs WHERE kind='sync'").fetchone()[0]
                active=c.execute("SELECT 1 FROM jobs WHERE kind='sync' AND state IN ('queued','running')").fetchone()
            if not active and (last is None or time.time()-last>=86400):store.enqueue(path,'__scheduler__','sync','Ежедневная проверка источников')
        worked=engine.run_one(path)
        if a.once:break
        if not worked:time.sleep(2)
if __name__=='__main__':main()
