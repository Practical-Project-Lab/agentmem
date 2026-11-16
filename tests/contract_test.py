"""Contract test: every response of a running server (`agentmem serve`) must validate against agentmem/openapi.yaml.

usage: python tests/contract_test.py [--url http://localhost:8765] [--llm [--question Q --scope S]]   (needs pyyaml, jsonschema)
  --llm also exercises auto category and /v1/answer (a few LLM calls); --question / --scope pick the /v1/answer probe
"""
import argparse, json, os, sys, urllib.error, urllib.parse, urllib.request
import jsonschema, yaml

HERE = os.path.dirname(os.path.abspath(__file__))
SPEC = yaml.safe_load(open(os.path.join(os.path.dirname(HERE), 'agentmem', 'openapi.yaml')))

def check(obj, name):
    jsonschema.Draft202012Validator({'$ref': f'#/components/schemas/{name}', 'components': SPEC['components']}).validate(obj)

def call(url, method='GET', body=None):
    req = urllib.request.Request(url, method=method, data=json.dumps(body).encode() if body is not None else None,
                                 headers={'Content-Type': 'application/json'})
    try:
        with urllib.request.urlopen(req) as r: return r.status, json.loads(r.read())
    except urllib.error.HTTPError as e: return e.code, json.loads(e.read())

def main():
    ap = argparse.ArgumentParser(); ap.add_argument('--url', default='http://localhost:8765'); ap.add_argument('--llm', action='store_true'); ap.add_argument('--question', default='저장소는 무엇으로 하기로 했나?'); ap.add_argument('--scope')
    a = ap.parse_args(); U = a.url.rstrip('/'); ok = []
    def t(name, cond):
        ok.append(bool(cond)); print(('PASS ' if cond else 'FAIL ') + name)

    s, lst = call(U + '/v1/episodes?limit=3'); check(lst, 'EpisodeList'); t('list 200 + schema', s == 200 and len(lst['items']) == 3)
    starts = [e['time']['start'] for e in lst['items']]; t('list sorted by time.start', starts == sorted(starts))
    s, p2 = call(U + '/v1/episodes?limit=3&cursor=' + lst['next_cursor']); check(p2, 'EpisodeList')
    t('list cursor moves on', not {e['episode_id'] for e in p2['items']} & {e['episode_id'] for e in lst['items']})
    e0 = lst['items'][0]
    s, full = call(U + '/v1/episodes/' + urllib.parse.quote(e0['episode_id']) + '?detail=L1,L2,L3&l3_limit=5'); check(full, 'Episode')
    t('episode L1/L2/L3', s == 200 and set(full['messages']) == {'L1', 'L2', 'L3'} and len(full['messages']['L3']['items']) <= 5)
    t('L1.request full, final_reply present', 'request' in full['messages']['L1'] and 'final_reply' in full['messages']['L1'])
    s, ses = call(U + '/v1/sessions/' + e0['session_id']); check(ses, 'Session'); t('session 200 + schema', s == 200)
    s, err = call(U + '/v1/episodes/nope%231'); check(err, 'Error'); t('missing episode 404', s == 404 and err['error']['code'] == 'NOT_FOUND')

    q = {'query': 'fix failing test', 'category_mode': 'ignore', 'limit': 3}
    s, r = call(U + '/v1/search', 'POST', q); check(r, 'SearchResponse'); t('search ignore 200 + schema', s == 200 and r['query']['category'] is None)
    ids = [h['episode']['episode_id'] for h in r['results']]
    s, r2 = call(U + '/v1/search', 'POST', dict(q, filters={'exclude_ids': ids})); check(r2, 'SearchResponse')
    t('exclude_ids respected', not set(ids) & {h['episode']['episode_id'] for h in r2['results']})
    s, r3 = call(U + '/v1/search', 'POST', dict(q, filters={'episode_ids': ids[:1]})); check(r3, 'SearchResponse')
    t('episode_ids restricts', [h['episode']['episode_id'] for h in r3['results']] in ([], ids[:1]))
    s, r4 = call(U + '/v1/search', 'POST', dict(q, category='bugfix', category_mode='filter')); check(r4, 'SearchResponse')
    t('user category echoed', r4['query']['category']['source'] == 'user')
    s, r5 = call(U + '/v1/search', 'POST', dict(q, detail=['L3'], l3_limit=2)); check(r5, 'SearchResponse')
    t('detail L3 only', all(set(h['episode']['messages']) == {'L3'} and len(h['episode']['messages']['L3']['items']) <= 2 for h in r5['results']))
    s, bad = call(U + '/v1/search', 'POST', {'query': ''}); check(bad, 'Error'); t('empty query 400', s == 400)
    s, bad = call(U + '/v1/search', 'POST', {'query': 'x', 'detail': ['L9']}); t('bad detail 400', s == 400)
    s, cats = call(U + '/v1/categories'); t('categories', s == 200 and len(cats) == 9)
    s, rb = call(U + '/v1/search', 'POST', dict(q, retriever='bm25', caller='test')); check(rb, 'SearchResponse')
    t('retriever=bm25', s == 200 and 'dense' not in rb['index']['retriever'])
    s, bad = call(U + '/v1/search', 'POST', dict(q, retriever='x')); t('bad retriever 400', s == 400)
    s, bad = call(U + '/v1/answer', 'POST', {'query': ''}); check(bad, 'Error'); t('answer empty query 400', s == 400)
    if a.llm:
        s, r6 = call(U + '/v1/search', 'POST', {'query': '테스트 실패 고친 작업', 'limit': 2}); check(r6, 'SearchResponse')
        t('auto category', s == 200 and r6['query']['category']['source'] == 'auto')
        s, c = call(U + '/v1/classify', 'POST', {'query': '배포 스크립트 수정한 거'}); check(c, 'CategoryAssignment'); t('classify', s == 200)
        s, an = call(U + '/v1/answer', 'POST', dict({'query': a.question, 'caller': 'test'}, **({'scope': a.scope} if a.scope else {})))
        if s == 200: check(an, 'AnswerResponse')
        t('answer 200 + schema', s == 200 and an['status'] in ('found', 'multiple', 'not_found', 'partial_only'))
        t('answer null iff not answered', s == 200 and (an['answer'] is None) == (an['status'] in ('not_found', 'partial_only')))
        s, bad = call(U + '/v1/answer', 'POST', {'query': 'x', 'scope': 'no-such-repo'}); t('answer unknown scope 400', s == 400)
    print(f'{sum(ok)}/{len(ok)} passed'); sys.exit(0 if all(ok) else 1)

if __name__ == '__main__':
    main()
