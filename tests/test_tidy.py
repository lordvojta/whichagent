"""Housekeeping: which sessions are set aside and can be closed, on request."""

import unittest

from helpers import World, prompt, stop

A = "aaaaaaaa-0000-4000-8000-000000000001"
B = "bbbbbbbb-0000-4000-8000-000000000002"
C = "cccccccc-0000-4000-8000-000000000003"
D = "dddddddd-0000-4000-8000-000000000004"
E = "eeeeeeee-0000-4000-8000-000000000005"


class Tidy(unittest.TestCase):
    def setUp(self):
        self.w = World()

    def tearDown(self):
        self.w.close()

    def test_only_sessions_left_alone_are_offered_for_closing(self):
        self.w.start(A, status="idle")          # never used, opened long ago
        self.w.start(B)                          # finished, then left alone
        self.w.hook(prompt(B))
        self.w.hook(stop(B))
        self.w.advance(5 * 3600)

        self.w.start(C)                          # finished just now: waiting on you
        self.w.hook(prompt(C))
        self.w.hook(stop(C))
        self.w.start(D, status="busy")           # working
        self.w.hook(prompt(D))
        self.w.start(E, status="idle")           # opened a minute ago

        self.assertEqual(sorted(r["sid"] for r in self.w.tidy()), [A, B])

    def test_closing_keeps_what_is_needed_to_resume(self):
        self.w.start(A, cwd="/work/acme-api", name="api-rate-limits", status="idle")
        self.w.advance(5 * 3600)
        rows = self.w.tidy()
        self.w.mark_closed(rows)
        self.w.kill(A)
        t = self.w.focus(sid=A)
        self.assertEqual((t["kind"], t["cwd"], t["name"]), ("ended", "/work/acme-api", "api-rate-limits"))


if __name__ == "__main__":
    unittest.main()
