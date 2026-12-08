"""A jump lands on the right session, or says plainly that it cannot."""

import unittest

from helpers import World, prompt, start, stop

A = "aaaaaaaa-0000-4000-8000-000000000001"
B = "bbbbbbbb-0000-4000-8000-000000000002"

VSCODE = {"__CFBundleIdentifier": "com.microsoft.VSCode", "TERM_PROGRAM": "vscode",
          "VSCODE_IPC_HOOK_CLI": "/tmp/vscode-ipc-1.sock",
          "VSCODE_GIT_ASKPASS_NODE": "/Applications/Visual Studio Code.app/Contents/"
                                     "Frameworks/Code Helper (Plugin).app/Contents/MacOS/x"}
TERMINAL = {"__CFBundleIdentifier": "com.apple.Terminal", "TERM_PROGRAM": "Apple_Terminal"}


class Focus(unittest.TestCase):
    def setUp(self):
        self.w = World()

    def tearDown(self):
        self.w.close()

    def finish(self, sid, env):
        self.w.hook(start(sid), env)
        self.w.hook(prompt(sid), env)
        self.w.hook(stop(sid), env)

    def test_a_number_resolves_to_that_sessions_terminal_tab(self):
        self.w.start(A, cwd="/work/acme-api")
        self.w.start(B, cwd="/work/acme-web")
        self.finish(A, TERMINAL)
        self.w.advance(5)
        self.finish(B, TERMINAL)

        t = self.w.focus(slot=2)
        self.assertEqual((t["kind"], t["sid"], t["tty"]), ("terminal", B, self.w.tty(B)))

    def test_a_vscode_session_resolves_to_the_window_that_owns_its_terminal(self):
        self.w.start(A, cwd="/work/acme-web/packages/api")
        self.finish(A, VSCODE)
        # Two windows; the session's terminal is in the second one, whose root
        # is not the folder the session was started in.
        self.w.vscode_window(9001, ["/work/acme-shop"], ["/dev/ttys900"])
        self.w.vscode_window(9002, ["/work/acme-web"], [self.w.tty(A)])

        t = self.w.focus(sid=A)
        self.assertEqual(t["kind"], "vscode")
        self.assertEqual(t["tty"], self.w.tty(A))
        self.assertEqual(t["window"]["pid"], 9002)
        self.assertEqual(t["window"]["open"], "/work/acme-web")
        self.assertEqual(t["app"], "/Applications/Visual Studio Code.app")

    def test_a_window_that_closed_is_not_trusted(self):
        self.w.start(A)
        self.finish(A, VSCODE)
        self.w.vscode_window(9002, ["/work/acme-web"], [self.w.tty(A)])
        self.w.alive.discard(9002)
        t = self.w.focus(sid=A)
        self.assertEqual(t["kind"], "vscode")
        self.assertIsNone(t["window"])

    def test_latest_is_the_session_that_asked_most_recently(self):
        self.w.start(A)
        self.w.start(B)
        self.finish(A, TERMINAL)
        self.w.advance(5)
        self.finish(B, TERMINAL)
        self.assertEqual(self.w.focus(latest=True)["sid"], B)
        self.w.hook(prompt(B), TERMINAL)
        self.assertEqual(self.w.focus(latest=True)["sid"], A)

    def test_a_session_that_ended_is_reported_with_how_to_resume_it(self):
        self.w.start(A, cwd="/work/acme-api", name="api-rate-limits")
        self.finish(A, VSCODE)
        self.w.hook({"hook_event_name": "SessionEnd", "session_id": A,
                     "cwd": "/work/acme-api", "reason": "prompt_input_exit"}, VSCODE)
        self.w.kill(A)

        t = self.w.focus(sid=A)
        self.assertEqual(t["kind"], "ended")
        self.assertEqual(t["sid"], A)
        self.assertEqual(t["cwd"], "/work/acme-api")
        self.assertEqual(t["name"], "api-rate-limits")
        self.assertEqual(t["host"], "vscode")

    def test_an_ended_session_is_never_swapped_for_another_one(self):
        self.w.start(A)
        self.w.start(B)
        self.finish(A, TERMINAL)
        self.finish(B, TERMINAL)
        self.w.kill(A)
        t = self.w.focus(sid=A)
        self.assertEqual(t["kind"], "ended")
        self.assertEqual(t["sid"], A)

    def test_clear_keeps_the_terminal_so_the_old_id_still_finds_it(self):
        self.w.start(A)
        self.finish(A, TERMINAL)
        tty = self.w.tty(A)
        self.w.hook({"hook_event_name": "SessionEnd", "session_id": A,
                     "cwd": "/work/acme-web", "reason": "clear"}, TERMINAL)
        # Same Claude process, new session id, same terminal.
        t = self.w.focus(sid=A)
        self.assertEqual((t["kind"], t["tty"]), ("terminal", tty))

    def test_a_session_with_no_record_yet_is_placed_by_its_process_tree(self):
        # Started before whichagent was installed: no hook has run for it, so
        # nothing was recorded. Its own process ancestry still says where it is.
        pid = self.w.start(A)
        self.w.apps[pid] = "/Applications/Visual Studio Code.app/Contents/MacOS/Electron"
        self.w.vscode_window(9002, ["/work/acme-web"], [self.w.tty(A)])
        t = self.w.focus(sid=A)
        self.assertEqual((t["kind"], t["window"]["pid"]), ("vscode", 9002))

    def test_a_crashed_session_whose_pid_was_reused_is_reported_ended(self):
        self.w.start(A)
        self.w.hook(prompt(A))
        self.w.hook(stop(A))
        self.w.kill(A)
        self.w.reuse(A)
        self.assertIsNone(self.w.row(A))
        self.assertEqual(self.w.focus(sid=A)["kind"], "ended")

    def test_an_empty_slot_resolves_to_nothing(self):
        self.assertEqual(self.w.focus(slot=3)["kind"], "none")


if __name__ == "__main__":
    unittest.main()
