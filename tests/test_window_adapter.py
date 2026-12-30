"""Win32 and ImageGrab doubles only. Does not interact with any real desktop."""

import ctypes
from pathlib import Path
import sys
import tempfile
import types
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import flow_driver as driver


class WindowAdapter(unittest.TestCase):
    def test_window_messages(self):
        user32 = Mock()
        user32.FindWindowW.return_value = 66
        user32.GetForegroundWindow.return_value = 66

        def bounds(hwnd, rect):
            rect._obj.left = 20
            rect._obj.top = 30
            rect._obj.right = 300
            rect._obj.bottom = 200
            return 1

        user32.GetWindowRect.side_effect = bounds
        grab = Mock()
        with (
            tempfile.TemporaryDirectory() as name,
            patch.object(
                ctypes, "windll", types.SimpleNamespace(user32=user32), create=True
            ),
            patch.dict(sys.modules, {"PIL": types.SimpleNamespace(ImageGrab=grab)}),
        ):
            case = {"adapter": "window", "title": "synthetic", "clicks": [[120, 80]]}
            driver.adapter(case, Path(name))
            self.assertEqual(
                [call.args[1:] for call in user32.PostMessageW.call_args_list],
                [(513, 1, 120 | (80 << 16)), (514, 0, 120 | (80 << 16))],
            )
            grab.grab.assert_called_once_with((20, 30, 300, 200), all_screens=True)
            grab.grab.return_value.save.assert_called_once_with(
                Path(name) / "screen.png"
            )
            user32.GetForegroundWindow.return_value = 123
            with self.assertRaises(ValueError):
                driver.adapter(case, Path(name))
            self.assertEqual(user32.PostMessageW.call_count, 2)
