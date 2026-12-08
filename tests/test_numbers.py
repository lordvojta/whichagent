"""One number per waiting session, the same everywhere, kept until you answer."""

import unittest

from helpers import World, kinds, notification, prompt, stop

A = "aaaaaaaa-0000-4000-8000-000000000001"
B = "bbbbbbbb-0000-4000-8000-000000000002"
C = "cccccccc-0000-4000-8000-000000000003"


class Numbers(unittest.TestCase):
    def setUp(self):
        self.w = World()
        for sid in (A, B, C):
            self.w.start(sid)

    def tearDown(self):
        self.w.close()

    def finish(self, sid, text="Done."):
        self.w.hook(prompt(sid))
        return self.w.hook(stop(sid, text=text))

    def slots(self):
        return {r["sid"]: r["slot"] for r in self.w.board() if r["slot"]}

    def test_numbers_are_handed_out_in_order_and_kept(self):
        self.finish(A)
        self.w.advance(5)
        self.finish(B)
        self.assertEqual(self.slots(), {A: 1, B: 2})

        self.w.advance(5)
        self.w.hook(prompt(A, "thanks, now the docs"))   # you answered A
        self.assertEqual(self.slots(), {B: 2})           # B does not renumber

        self.w.advance(5)
        self.finish(C)
        self.assertEqual(self.slots(), {B: 2, C: 1})     # lowest free goes first

    def test_the_banner_carries_the_same_number_as_the_board(self):
        self.finish(A)
        actions = self.finish(B)
        banner = next(a for a in actions if a["op"] == "banner")
        self.assertEqual(banner["row"]["slot"], 2)

    def test_a_session_keeps_its_number_while_it_works_without_you(self):
        self.finish(A)
        self.w.advance(5)
        self.finish(B)
        self.w.advance(60)
        # A wakes on its own background result and stops again. You never
        # answered it, so it is still number 1 and still waiting since before.
        self.w.hook(prompt(A, "<task-notification>\n<task-id>t9</task-id>"))
        self.assertEqual(self.slots(), {B: 2})
        self.w.advance(30)
        self.w.hook(stop(A))
        self.assertEqual(self.slots(), {A: 1, B: 2})
        self.assertGreaterEqual(self.w.row(A)["waited"], 95)

    def test_a_finish_left_for_four_hours_is_parked_and_frees_its_number(self):
        self.finish(A)
        self.w.advance(4 * 3600 + 1)
        row = self.w.row(A)
        self.assertEqual(row["state"], "parked")
        self.assertIsNone(row["slot"])
        self.finish(B)
        self.assertEqual(self.slots(), {B: 1})

    def test_the_park_time_is_a_setting(self):
        self.w.conf["AGENT_PARK_HOURS"] = "1"
        self.finish(A)
        self.w.advance(3601)
        self.assertEqual(self.w.row(A)["state"], "parked")

    def test_a_session_that_died_leaves_the_board_and_frees_its_number(self):
        self.finish(A)
        self.w.kill(A)
        self.assertIsNone(self.w.row(A))
        self.finish(B)
        self.assertEqual(self.slots(), {B: 1})

    def test_waiting_sessions_come_first_in_number_order(self):
        self.w.hook(prompt(C))                 # C is working
        self.finish(A)
        self.w.advance(5)
        self.finish(B)
        order = [r["sid"] for r in self.w.board()]
        self.assertEqual(order, [A, B, C])


    def test_a_permission_granted_in_the_terminal_frees_its_number_and_banner(self):
        # Granting a permission inline fires no hook. Claude's status going
        # from waiting to busy is the only sign that it was answered.
        self.w.hook(prompt(A))
        self.w.hook(prompt(B))
        self.w.advance(1)
        self.w.claude_status(A, "waiting")
        self.w.hook(notification(A, "permission_prompt", "Bash: make build"))
        self.assertEqual(self.w.row(A)["slot"], 1)
        self.w.advance(2)
        self.w.claude_status(A, "busy")
        self.w.advance(1)
        acts = self.w.hook(stop(B))
        self.assertIn(("dismiss", A), kinds(acts))
        self.assertEqual((self.w.row(A)["state"], self.w.row(A)["slot"]), ("working", None))
        self.assertEqual(self.w.row(B)["slot"], 1)

    def test_a_fresh_finish_is_not_parked_because_an_older_one_went_unanswered(self):
        # A session woken every hour by a loop finishes again each time. Each
        # finish is new, so the parking clock starts again from it.
        self.w.hook(prompt(A))
        self.w.hook(stop(A))
        for _ in range(5):
            self.w.advance(3600)
            self.w.hook(prompt(A, "<<autonomous-loop-dynamic>>"))
            self.w.advance(60)
            self.w.hook(stop(A))
        r = self.w.row(A)
        self.assertEqual((r["state"], r["slot"]), ("needs_you", 1))


if __name__ == "__main__":
    unittest.main()
