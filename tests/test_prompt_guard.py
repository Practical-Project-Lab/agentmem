"""prompts that carry conversation text close it in tags and repeat the output rule after it: a conversation that ends
with a user question ("did you smoke test all the cases?") otherwise gets answered instead of analysed."""
import unittest
from agentmem import episodes as EP
from agentmem.decisions import extract as EX, why as WHY

Q = '[#86 user] Did you smoke test all the cases I indicated?'

class PromptGuard(unittest.TestCase):
    def check(self, p, tag, out):
        self.assertLess(p.index(f'<{tag}>'), p.index(Q)); self.assertLess(p.index(Q), p.index(f'</{tag}>'))
        tail = p[p.index(f'</{tag}>'):]
        self.assertIn('답하지 말고', tail); self.assertIn(out, tail)

    def test_extract(self):
        self.check(EX.PROMPT.format(wm=0, scope='x', active='(없음)', sid='s', span='#0~#86', transcript=Q), 'transcript', '"decisions"')

    def test_l1(self):
        self.check(EP.L1PROMPT.format(cats='feature', items='## e1\n요청: ' + Q), 'episodes', '"items"')

    def test_why(self):
        self.check(WHY.PROMPT.format(d='결정', ctx=Q), 'transcript', 'JSON')

if __name__ == '__main__': unittest.main()
