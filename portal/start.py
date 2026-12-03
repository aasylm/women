"""One-command local/Codespaces launch; management and worker remain separate processes."""
import os,sys,subprocess,time,signal
from pathlib import Path
ROOT=Path(__file__).resolve().parent
os.chdir(ROOT)
# Environment or Codespaces Secrets take precedence. Only explicit .env KEY=VALUE lines.
p=ROOT/'.env'
if p.exists():
    for line in p.read_text(encoding='utf8').splitlines():
        if not line.strip() or line.lstrip().startswith('#') or '=' not in line:continue
        k,v=line.split('=',1);k=k.strip();v=v.strip().strip('"').strip("'")
        if k and k.isidentifier():os.environ.setdefault(k,v)
children=[]
try:
    children=[subprocess.Popen([sys.executable,'-m','intelligence.worker']),subprocess.Popen([sys.executable,'app.py'])]
    while all(x.poll() is None for x in children):time.sleep(.5)
    if any(x.returncode not in (None,0) for x in children):raise SystemExit('Один из процессов остановился. Проверьте вывод терминала.')
except KeyboardInterrupt:pass
finally:
    for x in children:
        if x.poll() is None:x.terminate()
    for x in children:
        try:x.wait(timeout=5)
        except subprocess.TimeoutExpired:x.kill()
