"""Does whichagent know when a session is waiting on you, and only then?"""

import unittest

from helpers import World, kinds, notification, post_tool, pre_tool, prompt, start, stop

A = "aaaaaaaa-0000-4000-8000-000000000001"
B = "bbbbbbbb-0000-4000-8000-000000000002"
C = "cccccccc-0000-4000-8000-000000000003"


class WaitingOnYou(unittest.TestCase):
    def setUp(self):
        self.w = World()

    def tearDown(self):
        self.w.close()

    def test_a_finished_turn_with_nothing_running_needs_you(self):
        self.w.start(A)
        self.w.hook(start(A))
        self.w.hook(prompt(A))
        actions = self.w.hook(stop(A, text="All 40 tests pass.\nDetails follow."))

        self.assertEqual(kinds(actions), [("sound", "done"), ("banner", "finished")])
        row = self.w.row(A)
        self.assertEqual(row["state"], "needs_you")
        self.assertEqual(row["reason"], "finished")
        self.assertEqual(row["slot"], 1)
        self.assertEqual(row["said"], "All 40 tests pass.")

    def test_a_turn_ending_while_subagents_run_is_silent(self):
        self.w.start(A)
        self.w.hook(prompt(A))
        actions = self.w.hook(stop(A, background=[
            {"id": "t1", "type": "subagent", "status": "running", "description": "Review auth"},
            {"id": "t2", "type": "subagent", "status": "running", "description": "Write tests"},
        ]))

        self.assertEqual(kinds(actions), [])
        row = self.w.row(A)
        self.assertEqual(row["state"], "background")
        self.assertIsNone(row["slot"])
        self.assertEqual([t["what"] for t in row["background"]], ["Review auth", "Write tests"])

    def test_when_the_subagents_report_back_and_it_stops_clean_it_alerts(self):
        self.w.start(A)
        self.w.hook(prompt(A, "fix the login bug"))
        self.w.hook(stop(A, background=[{"id": "t1", "type": "subagent", "status": "running"}]))
        self.w.advance(300)
        self.w.hook(prompt(A, "<task-notification>\n<task-id>t1</task-id>"))
        self.w.advance(30)
        actions = self.w.hook(stop(A, text="Fixed and verified."))

        self.assertEqual(kinds(actions), [("sound", "done"), ("banner", "finished")])
        self.assertEqual(self.w.row(A)["state"], "needs_you")

    def test_a_shell_left_running_waits_for_claudes_idle_signal(self):
        # A dev server never reports back. Claude's own idle_prompt, about a
        # minute later, is what says nothing is coming.
        self.w.start(A)
        self.w.hook(prompt(A, "start the dev server"))
        quiet = self.w.hook(stop(A, background=[
            {"id": "s1", "type": "shell", "status": "running", "command": "npm run dev"}]))
        self.assertEqual(kinds(quiet), [])
        self.assertEqual(self.w.row(A)["state"], "background")

        self.w.advance(60)
        actions = self.w.hook(notification(A, "idle_prompt"))
        self.assertEqual(kinds(actions), [("sound", "done"), ("banner", "finished")])
        self.assertEqual(self.w.row(A)["state"], "needs_you")

    def test_a_question_alerts_with_the_question_and_answering_takes_it_down(self):
        self.w.start(A)
        self.w.hook(prompt(A))
        actions = self.w.hook(pre_tool(A, "AskUserQuestion", {"questions": [
            {"question": "Which database should the cache use?", "options": []}]}))
        self.assertEqual(kinds(actions), [("sound", "input"), ("banner", "question")])
        row = self.w.row(A)
        self.assertEqual((row["state"], row["reason"]), ("needs_you", "question"))
        self.assertEqual(row["detail"], "Which database should the cache use?")

        self.w.advance(90)
        self.assertEqual(kinds(self.w.hook(post_tool(A, "AskUserQuestion"))), [("dismiss", A)])
        self.assertEqual(self.w.row(A)["state"], "working")

    def test_a_plan_alerts_with_its_title_and_a_stop_around_it_keeps_it(self):
        self.w.start(A)
        self.w.hook(prompt(A))
        actions = self.w.hook(pre_tool(A, "ExitPlanMode", {"plan": "# Split the billing module\n\n1. ..."}))
        self.assertEqual(kinds(actions), [("sound", "plan"), ("banner", "plan")])
        self.assertEqual(kinds(self.w.hook(stop(A))), [])
        row = self.w.row(A)
        self.assertEqual((row["reason"], row["detail"]), ("plan", "Split the billing module"))

    def test_esc_fires_no_hook_so_claudes_own_idle_status_ends_working(self):
        self.w.start(A, status="busy")
        self.w.hook(prompt(A))
        self.assertEqual(self.w.row(A)["state"], "working")
        self.w.advance(20)
        self.w.claude_status(A, "idle")   # Esc: no Stop hook, only this
        row = self.w.row(A)
        self.assertEqual(row["state"], "idle")
        self.assertIsNone(row["slot"])

    def test_a_permission_granted_in_the_terminal_ends_the_wait(self):
        self.w.start(A, status="busy")
        self.w.hook(prompt(A))
        self.w.advance(6)
        self.w.hook(notification(A, "permission_prompt", "Claude needs your permission to use Bash"))
        self.assertEqual(self.w.row(A)["reason"], "permission")
        self.w.advance(40)
        self.w.claude_status(A, "busy")   # you granted it; only Claude's status says so
        self.assertEqual(self.w.row(A)["state"], "working")

    def test_a_hook_that_lands_after_claudes_status_flip_still_wins(self):
        # Claude flips to idle a moment before the async Stop hook writes.
        self.w.start(A, status="busy")
        self.w.hook(prompt(A))
        self.w.advance(10)
        self.w.claude_status(A, "idle")
        self.w.advance(0.1)
        self.w.hook(stop(A))
        self.assertEqual(self.w.row(A)["state"], "needs_you")

    def test_idle_prompt_after_an_alerted_finish_does_not_alert_twice(self):
        self.w.start(A)
        self.w.hook(prompt(A))
        self.w.hook(stop(A))
        self.w.advance(60)
        self.assertEqual(kinds(self.w.hook(notification(A, "idle_prompt"))), [])


    def test_after_esc_claudes_idle_signal_does_not_alert(self):
        # Esc fires no Stop. You are at the terminal; a minute later Claude
        # reports the session idle, which is no news to you.
        self.w.start(A)
        self.w.hook(prompt(A))
        self.w.advance(5)
        self.w.claude_status(A, "idle")
        self.w.advance(60)
        self.assertEqual(kinds(self.w.hook(notification(A, "idle_prompt"))), [])
        self.assertEqual(self.w.row(A)["state"], "idle")

    def test_a_stop_that_lands_after_the_next_turn_began_does_not_alert(self):
        # Hooks run in the background, so a turn's Stop can be processed after
        # the UserPromptSubmit of the turn that followed it.
        self.w.start(A)
        self.w.hook(prompt(A))
        self.w.advance(30)
        stopped_at = self.w.t
        self.w.advance(0.02)
        self.w.hook(prompt(A, "<task-notification>agent done</task-notification>"))
        self.w.advance(0.02)
        self.assertEqual(kinds(self.w.hook(stop(A), at=stopped_at)), [])
        self.assertEqual(self.w.row(A)["state"], "working")


if __name__ == "__main__":
    unittest.main()
