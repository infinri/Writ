from types import SimpleNamespace
import unittest
from unittest.mock import MagicMock, patch

import desktop_x11


class X11GrantTest(unittest.TestCase):
    def test_revokes_the_grant_if_agent_measurement_fails(self):
        desktop = SimpleNamespace(pw_name="human", pw_uid=1001, pw_gid=1001)
        agent = SimpleNamespace(pw_name="agent")
        process = MagicMock()
        process.poll.return_value = None
        process.__enter__.return_value = process
        with (patch("desktop_x11.os.access", return_value=True),
              patch("desktop_x11.os.path.lexists", return_value=False),
              patch("desktop_x11.os.chown"),
              patch("desktop_x11.owned_display", return_value=True),
              patch("desktop_x11.subprocess.Popen", return_value=process),
              patch("desktop_x11.run_on_display", side_effect=[0, 0, 1, 0, OSError("probe failed"), 0])
              as invoke):
            with self.assertRaisesRegex(OSError, "probe failed"):
                desktop_x11.x11_grant_control(desktop, agent)
        self.assertEqual(invoke.call_args.args[-2:], (desktop_x11.XHOST, "-si:localuser:agent"))
        process.terminate.assert_called_once()
