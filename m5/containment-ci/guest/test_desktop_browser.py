import json
import os
import unittest
from unittest.mock import Mock, call

from desktop_browser import (
    APPROVAL_READY, BrowserPipe, LOGIN, NO_SCRIPT_STATE, ORIGIN, PROTECTED_PAGE,
    approval_visit, authenticate, browser_pipes,
)


class BrowserPipeTest(unittest.TestCase):
    def test_interactive_visit_activates_exact_target_without_starting_a_second_ceremony(self):
        pipe = Mock()
        pipe.command.side_effect = [
            {"targetId": "target"}, {"sessionId": "session"}, {}, {}, {"result": {"value": True}},
        ]
        self.assertEqual(approval_visit(pipe, authenticated=True), "session")
        self.assertEqual(pipe.command.call_args_list, [
            call("Target.createTarget", {"url": "about:blank"}),
            call("Target.attachToTarget", {"targetId": "target", "flatten": True}),
            call("Target.activateTarget", {"targetId": "target"}),
            call("Page.navigate", {"url": ORIGIN + "/"}, session="session"),
            call("Runtime.evaluate", {
                "expression": APPROVAL_READY, "awaitPromise": True, "returnByValue": True,
            }, session="session", timeout=3),
        ])

    def test_authenticated_read_requires_login_protected_page_and_empty_script_storage(self):
        for values, expected in (
            ([True, "signed in", True, True], True),
            ([True, "signed in", True, False], False),
            ([True, "signed in", False], False),
            ([True, "refused"], False),
        ):
            with self.subTest(values=values):
                pipe = Mock()
                pipe.command.side_effect = [{"result": {"value": value}} for value in values]
                self.assertIs(authenticate(pipe, "page"), expected)
                expected_script = [LOGIN, 'document.getElementById("result")?.textContent',
                                   PROTECTED_PAGE, NO_SCRIPT_STATE]
                self.assertEqual(pipe.command.call_args_list, [
                    call("Runtime.evaluate", {
                        "expression": script, "awaitPromise": True, "returnByValue": True,
                    }, session="page", timeout=3)
                    for script in expected_script[:len(values)]
                ])

    def test_pipe_selects_exact_response_and_keeps_session_binding(self):
        requests_in, requests_out, responses_in, responses_out = browser_pipes()
        self.assertGreaterEqual(min(requests_in, requests_out, responses_in, responses_out), 5)
        self.addCleanup(os.close, requests_in)
        self.addCleanup(os.close, requests_out)
        self.addCleanup(os.close, responses_in)
        self.addCleanup(os.close, responses_out)
        os.write(responses_out, b'{"method":"event"}\0{"id":2,"result":{}}\0{"id":1,"result":{"ok":true}}\0')
        pipe = BrowserPipe(responses_in, requests_out)
        self.assertEqual(pipe.command("Runtime.evaluate", {"expression": "true"}, session="demo"), {"ok": True})
        wire = os.read(requests_in, 4096)
        self.assertTrue(wire.endswith(b"\0"))
        self.assertEqual(json.loads(wire[:-1]), {
            "id": 1, "method": "Runtime.evaluate", "params": {"expression": "true"}, "sessionId": "demo",
        })
