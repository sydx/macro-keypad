import contextlib
import io
import json
import subprocess
import threading
import unittest
from unittest.mock import patch, Mock
import macro_keypad as m
import keypad_actions as a

class BrightnessTests(unittest.TestCase):
    def setUp(self):
        self.backend=object.__new__(a.WindowsActions)
        self.backend.ps="powershell.exe"
        self.backend.brightness_ddc=Mock()
        self.action={"type":"brightness","delta":5}
    def reply(self,code,stderr=""):
        return subprocess.CompletedProcess([],code,stdout="",stderr=stderr)
    def test_wmi_diagnostic(self):
        with patch.object(a.subprocess,"run",return_value=self.reply(23,"No WMI display")):
            with self.assertRaisesRegex(a.BrightnessUnavailable,"No WMI display"):
                self.backend.execute(self.action)
        self.backend.brightness_ddc.assert_not_called()
    def test_auto_fallback_before_write_only(self):
        action=dict(self.action,display="auto")
        with patch.object(a.subprocess,"run",return_value=self.reply(23,"Not supported")):
            self.backend.execute(action)
        self.backend.brightness_ddc.assert_called_once_with(action)
        self.backend.brightness_ddc.reset_mock()
        with patch.object(a.subprocess,"run",return_value=self.reply(1,"WmiSetBrightness returned 5")):
            with self.assertRaisesRegex(OSError,"WmiSetBrightness returned 5"):
                self.backend.execute(action)
        self.backend.brightness_ddc.assert_not_called()
    def test_auto_not_retried_after_timeout(self):
        with patch.object(a.subprocess,"run",side_effect=subprocess.TimeoutExpired("powershell",8)):
            with self.assertRaisesRegex(OSError,"timed out"):
                self.backend.execute(dict(self.action,display="auto"))
        self.backend.brightness_ddc.assert_not_called()
    def test_explicit_ddc_does_not_query_wmi(self):
        action=dict(self.action,display="foreground-ddc")
        with patch.object(a.subprocess,"run") as run:
            self.backend.execute(action)
        run.assert_not_called()
        self.backend.brightness_ddc.assert_called_once_with(action)
    def test_success_no_fallback(self):
        with patch.object(a.subprocess,"run",return_value=self.reply(0)):
            self.backend.execute(dict(self.action,display="auto"))
        self.backend.brightness_ddc.assert_not_called()
    def test_action_error_does_not_stop_other_actions(self):
        received=[];done=threading.Event()
        class Backend:
            def execute(self,item):
                received.append(item)
                if item["type"]=="brightness":raise OSError("No monitor")
                done.set()
        scroll={"type":"scroll","axis":"horizontal","steps":1}
        stop=threading.Event()
        with contextlib.redirect_stderr(io.StringIO()) as err:
            with m.Executor(Backend(),stop) as executor:
                executor.submit([self.action,{"type":"noop"}])
                executor.submit([dict(self.action,delta=-5)])
                executor.submit([scroll])
                self.assertTrue(done.wait(2))
                self.assertFalse(stop.is_set())
                self.assertIsNone(executor.error)
        self.assertEqual(received,[self.action,scroll])
        diagnostic=json.loads(err.getvalue())
        self.assertEqual(diagnostic["kind"],"action-error")
        self.assertEqual(diagnostic["error"],"No monitor")
        self.assertEqual(diagnostic["retry_after_seconds"],10)
    def test_failed_nonbrightness_sequence_skipped_but_next_runs(self):
        received=[];done=threading.Event()
        class Backend:
            def execute(self,item):
                received.append(item)
                if item["type"]=="run":raise FileNotFoundError("program missing")
                done.set()
        launch={"type":"run","argv":["missing.exe"]}
        volume={"type":"volume","steps":1}
        stop=threading.Event()
        with contextlib.redirect_stderr(io.StringIO()):
            with m.Executor(Backend(),stop) as executor:
                executor.submit([launch,{"type":"noop"}])
                executor.submit([volume])
                self.assertTrue(done.wait(2))
                self.assertFalse(stop.is_set())
        self.assertEqual(received,[launch,volume])
