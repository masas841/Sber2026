"""Offline tests. Run python -B tests/test_panel.py in the Z102 folder."""

import json
from pathlib import Path
import sys
import unittest
from unittest.mock import Mock, patch


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from tools import panel


def status(**fields):
    device = dict(build=4, pending=False, scene=2, dimmer=200, zoom=140, focus=157,
                  mode="qr", cooldown=3000, triggers=27, last="none", input=False)
    device.update(fields)
    return dict(online=True, device=device, busy=None, scans=4, applied=3)


class CliTests(unittest.TestCase):
    @patch.object(panel.subprocess, "run")
    def test_errors_are_translated_and_output_is_private(self, run):
        for reason in ("wrong_mode", "cooldown", "unsupported"):
            for key in ("error", "reason"):
                run.return_value = Mock(returncode=1, stdout=json.dumps({key: reason}))
                _, message = panel.invoke("demo.env", "mode", "--source", "all", "--cooldown", "3000")
                self.assertEqual(message, panel.ERRORS[reason])
        run.return_value = Mock(returncode=1, stdout='{"error": "private value"}')
        self.assertNotIn("private", panel.invoke("demo.env", "status")[1])
        args, kwargs = run.call_args
        self.assertEqual(args[0], [sys.executable, "-B", str(panel.CLI), "--env", "demo.env", "status"])
        self.assertIs(kwargs["shell"], False)


class PanelTests(unittest.TestCase):
    def setUp(self):
        try:
            self.root = panel.tk.Tk()
        except panel.tk.TclError as exc:
            self.skipTest(f"Tk недоступен: {exc}")
        self.root.withdraw()
        self.addCleanup(self.root.destroy)
        self.confirm = self.enterContext(patch.object(panel.messagebox, "askyesno", return_value=True))
        self.work = self.enterContext(patch.object(panel.Panel, "worker"))
        self.ui = panel.Panel(self.root, ROOT / "dummy.env")
        self.ui.report(status(), "")

    def test_mode_arguments_and_save_lock(self):
        for source, pause in zip(("qr", "sensor", "camera", "all"), ("1000", "60000", "3000", "2000")):
            self.ui.sources[source].invoke()
            self.ui.pause.set(pause)
            self.work.reset_mock()
            self.ui.save.invoke()
            self.work.assert_called_once_with("mode", ["--source", source, "--cooldown", pause], None)
            self.assertIn("disabled", self.ui.save.state())
            self.ui.save.invoke()
            self.ui.reboot()
            self.assertEqual(self.work.call_count, 1)
            self.ui.result("mode", 0, {"ok": True}, "", [], None)
            self.ui.report(status(mode=source, cooldown=int(pause)), "")
            self.assertIn(panel.SOURCES[source], self.ui.mode_now["text"])
            self.assertIn(pause, self.ui.mode_now["text"])

    def test_invalid_or_cancelled_never_sends(self):
        for pause in ("", "999", "60001", "-1000", "2.5", "1e04", "3 000", "0" * 100):
            self.ui.pause.set(pause)
            self.ui.save_mode()
        self.confirm.assert_not_called()
        self.confirm.return_value = False
        self.ui.pause.set("1000")
        self.ui.save_mode()
        self.confirm.assert_called_once()
        self.work.assert_not_called()

    def test_legacy_qr_manual_control_and_upgrade(self):
        legacy = status(build=3)
        for key in ("mode", "cooldown", "triggers", "last", "input"):
            del legacy["device"][key]
        self.ui.report(legacy, "")
        self.assertIn("QR", self.ui.mode_now["text"])
        for widget in (*self.ui.sources.values(), self.ui.delay, self.ui.save):
            self.assertIn("disabled", widget.state())
        self.ui.save_mode()
        self.work.assert_not_called()
        self.ui.inputs["scene"].insert(0, "4")
        self.ui.apply()
        self.work.assert_called_once_with("set", ["--scene", "4"], None)
        self.ui.result("set", 0, {"ok": True}, "", [], None)
        self.ui.report(status(mode="sensor", cooldown=1500), "")
        self.assertEqual((self.ui.selected, self.ui.pause.get()), ("sensor", "1500"))
        self.assertNotIn("disabled", self.ui.save.state())

    def test_manual_set_in_every_mode(self):
        self.ui.inputs["dimmer"].insert(0, "100")
        for source in panel.SOURCES:
            self.ui.report(status(mode=source), "")
            self.work.reset_mock()
            self.ui.apply()
            self.work.assert_called_once_with("set", ["--dimmer", "100"], None)
            self.ui.result("set", 0, {"ok": True}, "", [], None)

    def test_camera_relay_attributes_source_to_board_report(self):
        self.ui.report(status(mode="camera", last="camera", input=True), "")
        self.assertIn("сеть или реле", self.ui.mode_now["text"])
        self.assertIn("Камера", self.ui.trigger_stats["text"])
        self.assertIn("замкнут", self.ui.trigger_stats["text"])
        self.ui.report(status(mode="all", last="sensor", input=True), "")
        self.assertIn("Контакт IO13", self.ui.trigger_stats["text"])

    def test_draft_survives_poll_and_disconnect(self):
        self.ui.sources["all"].invoke()
        self.ui.pause.set("4")
        self.ui.report(status(mode="camera", last="sensor", input=True, triggers=119), "")
        for part in ("119", "Контакт IO13", "замкнут"):
            self.assertIn(part, self.ui.trigger_stats["text"])
        self.assertIn("Камера", self.ui.mode_now["text"])
        self.ui.report({"online": False}, "")
        self.assertIn("disabled", self.ui.save.state())
        self.ui.report(status(mode="camera", last="qr"), "")
        self.assertEqual((self.ui.selected, self.ui.pause.get()), ("all", "4"))
        self.assertIn("разомкнут", self.ui.trigger_stats["text"])
        self.assertIn("QR", self.ui.trigger_stats["text"])
        self.root.update_idletasks()
        self.assertFalse(self.root.winfo_viewable())

    def test_ota_needs_right_build_and_confirmation(self):
        self.ui.result("ota", 0, {"ok": True}, "", [], 5)
        for report in (status(), status(build=5, pending=True), {**status(build=5), "busy": "ota"}):
            self.ui.report(report, "")
            self.assertIn("disabled", self.ui.save.state())
            self.assertEqual(self.ui.target, 5)
        self.ui.report(status(build=5), "")
        self.assertIsNone(self.ui.target)
        self.assertNotIn("disabled", self.ui.save.state())

    def test_stale_poll_cannot_reenable_actions(self):
        self.ui.result("mode", 0, {"ok": True}, "", [], None)
        self.ui.result("status", 0, status(), "", [], None)
        self.assertFalse(self.ui.enable())
        self.ui.result("status", 1, status(mode="all"), "", [], None)
        self.assertTrue(self.ui.enable())


if __name__ == "__main__":
    unittest.main()
