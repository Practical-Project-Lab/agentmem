"""API backend without the network: a fake `anthropic` module stands in for the SDK.
Covers key order, setting aside rejected / exhausted keys, refusal (not retried), force_model, ledger, Haiku long-prompt price."""
import json, os, shutil, sys, tempfile, types, unittest
from agentmem import llm as L

class _E(Exception):
    def __init__(self, msg=''): super().__init__(msg)

def fake_sdk():
    m = types.ModuleType('anthropic')
    for n in ('AuthenticationError', 'PermissionDeniedError', 'BadRequestError', 'NotFoundError', 'APIConnectionError'):
        setattr(m, n, type(n, (_E,), {}))
    m.APIStatusError = type('APIStatusError', (_E,), {}); m.RateLimitError = type('RateLimitError', (m.APIStatusError,), {})
    return m

class Usage:
    def __init__(self, i, o): self.input_tokens, self.output_tokens, self.cache_creation_input_tokens, self.cache_read_input_tokens = i, o, 0, 0
class Block:
    def __init__(self, t): self.type, self.text = 'text', t
class Msg:
    def __init__(self, text, stop='end_turn', usage=(1000, 100)):
        self.content, self.stop_reason, self.usage, self.stop_details = [Block(text)], stop, Usage(*usage), None

class FakeClient:
    """behaviour per key: 'ok' | 'auth' | 'credit' | 'refuse' | 'badreq'"""
    calls = []
    def __init__(self, sdk, label, mode): self.sdk, self.label, self.mode = sdk, label, mode; self.messages = self
    def with_options(self, **kw): return self
    def create(self, **kw):
        FakeClient.calls.append((self.label, kw['model'], kw.get('output_config')))
        if self.mode == 'auth': raise self.sdk.AuthenticationError('invalid x-api-key')
        if self.mode == 'credit': raise self.sdk.BadRequestError('Your credit balance is too low to access the Anthropic API')
        if self.mode == 'limit': raise self.sdk.BadRequestError('You have reached your specified workspace API usage limits.')
        if self.mode == 'badreq': raise self.sdk.BadRequestError('messages: field required')
        if self.mode == 'refuse': return Msg('', stop='refusal')
        return Msg('{"ok": true, "key": "%s"}' % self.label, usage=(150_000, 100) if 'long' in kw['messages'][0]['content'] else (1000, 100))

class ApiBackend(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(); self.sdk = fake_sdk(); sys.modules['anthropic'] = self.sdk
        self.keys = os.path.join(self.tmp, 'keys'); FakeClient.calls = []
        self.env = {k: os.environ.pop(k) for k in ('ANTHROPIC_API_KEY', 'AGENTMEM_FORCE_MODEL', 'AGENTMEM_BACKEND') if k in os.environ}
        self._client, self._sec = L._client, os.path.exists
    def tearDown(self):
        sys.modules.pop('anthropic', None); L._client = self._client; os.environ.update(self.env); shutil.rmtree(self.tmp)
        L.configure(backend='cli', api_keys_file=None, force_model=None, effort=None)
        L.CFG.update(api_keys_file=None, force_model=None, effort=None)

    def setup(self, modes, **kw):
        open(self.keys, 'w').write('# comment\n' + ''.join(f'sk-test-{i}\n' for i in range(len(modes))))
        L.configure(backend='api', data_dir=self.tmp, api_keys_file=self.keys, budget=5.0, api_cap=1.0, **kw)
        L.CFG['ledger'] = os.path.join(self.tmp, 'ledger.jsonl')
        L._KEYS['list'] = [(f'file:{i + 1}', f'sk-test-{i}') for i in range(len(modes))]     # skip env / keychain lookups
        by = {f'file:{i + 1}': m for i, m in enumerate(modes)}
        L._client = lambda label, key: FakeClient(self.sdk, label, by[label])

    def test_key_file_parsing(self):
        open(self.keys, 'w').write('# keys\nsk-a\n\nsk-b\n  # x\nsk-a\n')
        L.configure(backend='api', data_dir=self.tmp, api_keys_file=self.keys)
        labels = [lab for lab, _ in L._keys() if lab.startswith('file:')]
        self.assertEqual(labels, ['file:1', 'file:2'])            # comments, blanks and duplicates dropped

    def test_rotation_past_rejected_and_exhausted_keys(self):
        self.setup(['auth', 'credit', 'limit', 'ok'])
        out, cost = L.llm('JSON', 'test')
        self.assertEqual(out, {'ok': True, 'key': 'file:4'})
        self.assertEqual(L._KEYS['dead'], {'file:1', 'file:2', 'file:3'})
        FakeClient.calls = []; L.llm('JSON', 'test')                 # set-aside keys are not tried again
        self.assertEqual([c[0] for c in FakeClient.calls], ['file:4'])
        led = [json.loads(l) for l in open(L.CFG['ledger'])]
        self.assertEqual(len(led), 2); self.assertNotIn('sk-test', json.dumps(led))   # labels only, never the key

    def test_all_keys_exhausted(self):
        self.setup(['auth', 'credit'])
        with self.assertRaises(L.LLMError) as e: L.llm('JSON', 'test')
        self.assertIn('every API key is set aside', str(e.exception))

    def test_refusal_and_bad_request_not_retried(self):
        for mode in ('refuse', 'badreq'):
            self.setup([mode]); FakeClient.calls = []
            with self.assertRaises(L.LLMError): L.llm('JSON', 'test', retries=4)
            self.assertEqual(len(FakeClient.calls), 1, mode)

    def test_force_model_and_effort(self):
        self.setup(['ok'], force_model='claude-haiku-5-5', effort='low')
        L.llm('JSON', 'test', model='claude-sonnet-5-5')
        self.assertEqual(FakeClient.calls[-1][1:], ('claude-haiku-5-5', {'effort': 'low'}))

    def test_cost_and_cap(self):
        self.setup(['ok'])
        _, c1 = L.llm('short JSON', 'test'); _, c2 = L.llm('long JSON', 'test')
        self.assertAlmostEqual(c1, (1000 * 0.10 + 100 * 0.50) / 1e6)
        self.assertAlmostEqual(c2, (150_000 * 0.50 + 100 * 2.50) / 1e6)     # Haiku 5.5 above 100K prompt tokens
        L.CFG['api_cap'] = 0.0
        with self.assertRaises(L.BudgetExceeded): L.llm('JSON', 'test')

if __name__ == '__main__':
    unittest.main()
