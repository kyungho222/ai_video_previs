"""Atomic local recovery snapshots under runtime, independent of process memory."""
import json
from pathlib import Path
from uuid import UUID, uuid4


def _path(directory, job_id):
    try:
        ident = str(UUID(job_id))
    except (ValueError, TypeError, AttributeError):
        raise ValueError('작업 ID 형식이 올바르지 않습니다.') from None
    return Path(directory) / (ident + '.json')


def save_execution_checkpoint(directory, job, history, *, state='running'):
    target = _path(directory, job['id'])
    target.parent.mkdir(parents=True, exist_ok=True)
    text = json.dumps({'version':1,'state':state,'job':job,'history':history},
                      ensure_ascii=False, allow_nan=False)
    partial = target.with_suffix('.' + uuid4().hex + '.part')
    try:
        partial.write_text(text, encoding='utf-8')
        partial.replace(target)
    finally:
        partial.unlink(missing_ok=True)


def load_execution_checkpoint(directory, job_id):
    value = json.loads(_path(directory,job_id).read_text('utf-8'))
    if value.get('version') != 1 or (value.get('job') or {}).get('id') != str(UUID(job_id)):
        raise ValueError('실행 체크포인트 정보가 일치하지 않습니다.')
    if value.get('state') == 'completed':
        raise ValueError('이미 완료된 작업입니다.')
    return value
