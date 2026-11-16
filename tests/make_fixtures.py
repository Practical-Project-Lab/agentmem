"""Writes the synthetic transcripts in tests/fixtures (hand-written, not real sessions).

todoapp (Claude Code, cwd /work/todoapp): session A picks SQLite + alembic; session B, nine days later, switches to
Postgres because of write-lock errors (a replacement the pipeline must link) and picks pytest-postgresql.
notes (omp, cwd /work/notes): picks click over argparse.
subagents/agent-x.jsonl: must be ignored by discovery.
"""
import json, os
HERE = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'fixtures')

def cc(sid, cwd, turns):
    out, n = [], 0
    for ts, role, content in turns:
        n += 1
        rec = {'type': role, 'sessionId': sid, 'cwd': cwd, 'uuid': f'{sid[:4]}-{n}', 'timestamp': ts,
               'message': {'role': role, 'content': content}}
        if role == 'assistant': rec['message']['model'] = 'claude-sonnet-5-5'
        out.append(rec)
    return out

def tool(i, name, inp): return {'type': 'tool_use', 'id': f't{i}', 'name': name, 'input': inp}
def result(i, txt='ok'): return [{'type': 'tool_result', 'tool_use_id': f't{i}', 'content': txt}]

A = cc('aaaaaaaa-0000-4000-8000-000000000001', '/work/todoapp', [
    ('2026-03-01T09:00:00Z', 'user', '할 일 앱 저장소를 정하자. SQLite랑 Postgres 중에 뭐가 나을까? 지금은 혼자 로컬에서만 돌려.'),
    ('2026-03-01T09:00:20Z', 'assistant', [{'type': 'text', 'text': '지금처럼 단일 사용자·로컬 실행이면 SQLite가 맞습니다. 별도 서버가 필요 없고 파일 하나로 백업도 쉽습니다. Postgres는 동시 쓰기가 많아질 때 고려하면 됩니다.'}]),
    ('2026-03-01T09:01:00Z', 'user', '좋아, 저장소는 SQLite로 가자. 스키마 변경은 alembic으로 관리하고, 수동 ALTER는 쓰지 말자.'),
    ('2026-03-01T09:01:30Z', 'assistant', [{'type': 'text', 'text': 'SQLite + alembic으로 설정하겠습니다.'},
                                            tool(1, 'Write', {'file_path': '/work/todoapp/db.py', 'content': 'import sqlite3\nENGINE_URL = "sqlite:///todo.db"\n'})]),
    ('2026-03-01T09:01:31Z', 'user', result(1)),
    ('2026-03-01T09:02:00Z', 'assistant', [{'type': 'text', 'text': 'db.py에 SQLite 엔진을 두고 alembic 초기 리비전을 만들었습니다.'}]),
])
B = cc('bbbbbbbb-0000-4000-8000-000000000002', '/work/todoapp', [
    ('2026-03-10T14:00:00Z', 'user', '워커를 3개로 늘렸더니 database is locked 에러가 계속 나. 동시 쓰기 때문이야. 저장소를 Postgres로 바꾸자.'),
    ('2026-03-10T14:00:30Z', 'assistant', [{'type': 'text', 'text': '동시 쓰기에서 SQLite 파일 락이 병목입니다. SQLite 대신 Postgres로 전환하겠습니다. 마이그레이션은 계속 alembic을 씁니다.'},
                                            tool(2, 'Edit', {'file_path': '/work/todoapp/db.py', 'old_string': 'sqlite:///todo.db', 'new_string': 'postgresql://localhost/todo'})]),
    ('2026-03-10T14:00:31Z', 'user', result(2)),
    ('2026-03-10T14:01:00Z', 'user', '테스트는 실제 Postgres로 돌리자. 목(mock) DB는 쓰지 말고 pytest-postgresql 픽스처를 쓰는 걸로.'),
    ('2026-03-10T14:01:40Z', 'assistant', [{'type': 'text', 'text': 'pytest-postgresql 픽스처로 테스트를 바꾸겠습니다. 목 DB는 제거합니다.'},
                                            tool(3, 'Write', {'file_path': '/work/todoapp/tests/conftest.py', 'content': 'from pytest_postgresql import factories\n'})]),
    ('2026-03-10T14:01:41Z', 'user', result(3)),
    ('2026-03-10T14:02:00Z', 'assistant', [{'type': 'text', 'text': 'db.py를 Postgres로 바꾸고 conftest.py에 pytest-postgresql 픽스처를 추가했습니다.'}]),
])
SUB = cc('aaaaaaaa-0000-4000-8000-000000000001', '/work/todoapp', [
    ('2026-03-01T09:01:40Z', 'user', '서브에이전트 작업: 저장소는 MongoDB로 하기로 했다고 가정하고 조사해.'),
])
C = [
    {'type': 'session', 'id': 'cccccccc-0000-4000-8000-000000000003', 'timestamp': '2026-03-05T10:00:00Z', 'cwd': '/work/notes'},
    {'type': 'model_change', 'timestamp': '2026-03-05T10:00:00Z', 'model': 'gpt-5.5'},
    {'type': 'message', 'id': 'm1', 'timestamp': '2026-03-05T10:00:05Z', 'cwd': '/work/notes',
     'message': {'role': 'user', 'content': [{'type': 'text', 'text': 'notes CLI 인자 파싱을 argparse에서 click으로 바꾸자. 서브커맨드가 늘어서 argparse 코드가 너무 길어졌어.'}]}},
    {'type': 'message', 'id': 'm2', 'timestamp': '2026-03-05T10:00:40Z',
     'message': {'role': 'assistant', 'content': [{'type': 'text', 'text': 'argparse 대신 click으로 바꾸겠습니다. 서브커맨드는 click group으로 묶습니다.'},
                                                   {'type': 'toolCall', 'id': 'c1', 'name': 'edit', 'arguments': {'path': '/work/notes/cli.py', 'oldText': 'import argparse', 'newText': 'import click'}}]}},
    {'type': 'message', 'id': 'm3', 'timestamp': '2026-03-05T10:00:41Z', 'message': {'role': 'toolResult', 'toolCallId': 'c1', 'content': [{'type': 'text', 'text': 'ok'}]}},
    {'type': 'message', 'id': 'm4', 'timestamp': '2026-03-05T10:01:00Z',
     'message': {'role': 'assistant', 'content': [{'type': 'text', 'text': 'cli.py를 click group 기반으로 바꿨습니다.'}]}},
]

def w(path, recs):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, 'w') as f:
        for r in recs: f.write(json.dumps(r, ensure_ascii=False) + '\n')

if __name__ == '__main__':
    w(os.path.join(HERE, 'claude', 'aaaaaaaa-0000-4000-8000-000000000001.jsonl'), A)
    w(os.path.join(HERE, 'claude', 'bbbbbbbb-0000-4000-8000-000000000002.jsonl'), B)
    w(os.path.join(HERE, 'claude', 'aaaaaaaa-0000-4000-8000-000000000001', 'subagents', 'agent-x.jsonl'), SUB)
    w(os.path.join(HERE, 'omp', '2026-03-05_cccccccc-0000-4000-8000-000000000003.jsonl'), C)
    print('fixtures written')
