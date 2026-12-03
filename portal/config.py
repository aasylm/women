import os
from pathlib import Path
ROOT=Path(__file__).resolve().parent
DB_PATH=Path(os.getenv('DB_PATH',ROOT/'data'/'demo_v52.db'))
GROQ_MODEL=os.getenv('GROQ_MODEL','openai/gpt-oss-120b')
MAX_UPLOAD=20*1024*1024
TRAJECTORY_TOLERANCE=0.10
STALE_GRACE_MONTHS=6
