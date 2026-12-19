from __future__ import annotations

import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import MagicMock, Mock, patch

import deskbar
from deskbar.startup import (
    BOOT_TASK_NAME,
    StartupManager,
    apply_boot_lighting,
    boot_light_command,
    resolve_pythonw,
    startup_command,
)

TEST_TEMP = Path(__file__).resolve().parent.parent / "artifacts" / "test-tmp"
TEST_TEMP.mkdir(parents=True, exist_ok=True)


class StartupTests(unittest.TestCase):
    def test_resolve_pythonw_prefers_sibling_when_present(self):
        with tempfile.TemporaryDirectory(dir=TEST_TEMP) as tmp:
            py = Path(tmp) / "python.exe"
            pyw = Path(tmp) / "pythonw.exe"
            py.write_text("")
            self.assertEqual(resolve_pythonw(py), py)
            pyw.write_text("")
            self.assertEqual(resolve_pythonw(py), pyw)
            self.assertEqual(startup_command(py), f'"{pyw}" -B -m deskbar --startup')
            self.assertEqual(boot_light_command(py), f'"{pyw}" -B -m deskbar --boot-light')

    def test_frozen_executable_commands_omit_module_flags(self):
        frozen_exe = str(TEST_TEMP / "Deskbar" / "Deskbar.exe")
        with (
            patch.object(sys, "frozen", True, create=True),
            patch.object(sys, "executable", frozen_exe),
        ):
            self.assertEqual(startup_command(), f'"{Path(frozen_exe).resolve()}" --startup')
            self.assertEqual(boot_light_command(), f'"{Path(frozen_exe).resolve()}" --boot-light')
            ps_script = StartupManager().boot_task_powershell_script(True)
            self.assertIn(str(Path(frozen_exe).resolve()), ps_script)
            self.assertIn("-Argument '--boot-light'", ps_script)

    @unittest.skipUnless(sys.platform == "win32", "Windows Run registry startup")
    def test_startup_manager_sets_and_removes_run_value(self):
        store: dict[str, str] = {}
        key_ctx = MagicMock()
        key_ctx.__enter__.return_value = key_ctx

        def query_value(key, name):
            if name not in store:
                raise FileNotFoundError(name)
            return store[name], 1

        def set_value(key, name, reserved, typ, value):
            store[name] = value

        def delete_value(key, name):
            if name not in store:
                raise FileNotFoundError(name)
            del store[name]

        mgr = StartupManager()
        with (
            patch("deskbar.startup.winreg.CreateKeyEx", return_value=key_ctx),
            patch("deskbar.startup.winreg.OpenKey", return_value=key_ctx),
            patch("deskbar.startup.winreg.QueryValueEx", side_effect=query_value),
            patch("deskbar.startup.winreg.SetValueEx", side_effect=set_value),
            patch("deskbar.startup.winreg.DeleteValue", side_effect=delete_value),
        ):
            self.assertFalse(mgr.is_startup_enabled())
            self.assertTrue(mgr.set_startup_enabled(True))
            self.assertTrue(mgr.is_startup_enabled())
            self.assertIn("--startup", store["Deskbar"])
            self.assertTrue(mgr.set_startup_enabled(False))
            self.assertFalse(mgr.is_startup_enabled())

            store["Deskbar"] = '"C:\\Python\\pythonw.exe" -B -m deskbar --startup'
            self.assertTrue(mgr.is_startup_enabled())

    @unittest.skipUnless(sys.platform == "win32", "Windows scheduled task registry ACL")
    def test_is_boot_light_enabled_handles_system_acl_permission_error(self):
        mgr = StartupManager()
        ctx = MagicMock()
        ctx.__enter__.return_value = ctx
        with patch("deskbar.startup.winreg.OpenKey", return_value=ctx):
            self.assertTrue(mgr.is_boot_light_enabled())
        with patch("deskbar.startup.winreg.OpenKey", side_effect=PermissionError("Access is denied")):
            self.assertTrue(mgr.is_boot_light_enabled())
        with patch("deskbar.startup.winreg.OpenKey", side_effect=FileNotFoundError("Not found")):
            self.assertFalse(mgr.is_boot_light_enabled())

    @unittest.skipUnless(sys.platform == "win32", "Windows PowerShell scheduled task script")
    def test_boot_task_powershell_script_contains_system_startup_and_escapes_quotes(self):
        mgr = StartupManager()
        with tempfile.TemporaryDirectory(dir=TEST_TEMP) as tmp:
            exe = Path(tmp) / "o'hai" / "pythonw.exe"
            exe.parent.mkdir(parents=True)
            exe.write_text("")
            enable_script = mgr.boot_task_powershell_script(True, exe)
            self.assertIn("o''hai\\pythonw.exe", enable_script)
            self.assertIn("-B -m deskbar --boot-light", enable_script)
            self.assertIn("NT AUTHORITY\\SYSTEM", enable_script)
            self.assertIn("New-ScheduledTaskTrigger -AtStartup", enable_script)
            self.assertIn(BOOT_TASK_NAME, enable_script)
            disable_script = mgr.boot_task_powershell_script(False)
            self.assertIn("Unregister-ScheduledTask", disable_script)
            self.assertIn(BOOT_TASK_NAME, disable_script)

    def test_apply_boot_lighting_bumps_low_brightness_and_sets_spectrum(self):
        kb_dev = Mock()
        mouse_dev = Mock()
        requests: list[bytes] = []

        def kb_send(data):
            requests.append(bytes(data))
            return len(data)

        def kb_recv(*unused):
            resp = bytearray(requests[-1])
            resp[1] = 2
            if resp[7:9] == bytes((0x0F, 0x84)):
                resp[11] = 0
            return bytes(resp)

        kb_dev.send_feature_report.side_effect = kb_send
        kb_dev.get_feature_report.side_effect = kb_recv
        mouse_dev.send_feature_report.side_effect = len

        def enumerate_side_effect(vid, pid):
            if (vid, pid) == (0x1532, 0x02B9):
                return [{"interface_number": 3, "path": b"kb"}]
            if (vid, pid) == (0x1532, 0x00CD):
                return [{"interface_number": 0, "path": b"mouse"}]
            return []

        with (
            patch("deskbar.startup.hid.enumerate", side_effect=enumerate_side_effect),
            patch("deskbar.startup.hid.device", side_effect=[kb_dev, mouse_dev]),
            patch("deskbar.razer.time.sleep"),
        ):
            self.assertTrue(apply_boot_lighting(timeout=0))

        cmds = [(r[7], r[8], list(r[9:12])) for r in requests]
        self.assertIn((0x0F, 0x04, [0, 5, 200]), cmds)
        self.assertIn((0x0F, 0x02, [0, 5, 3]), cmds)
        kb_dev.close.assert_called_once()
        mouse_dev.send_feature_report.assert_called_once()
        mouse_dev.close.assert_called_once()

    def test_apply_boot_lighting_falls_back_to_white_when_release_rejected(self):
        kb_dev = Mock()
        requests: list[bytes] = []

        def kb_send(data):
            requests.append(bytes(data))
            return len(data)

        def kb_recv(*unused):
            resp = bytearray(requests[-1])
            resp[1] = 2
            if resp[7:9] == bytes((0x0F, 0x84)):
                resp[11] = 200
            elif resp[7:12] == bytes((0x0F, 0x02, 0, 5, 3)):
                resp[1] = 5
            return bytes(resp)

        kb_dev.send_feature_report.side_effect = kb_send
        kb_dev.get_feature_report.side_effect = kb_recv

        def enumerate_side_effect(vid, pid):
            if (vid, pid) == (0x1532, 0x02B9):
                return [{"interface_number": 3, "path": b"kb"}]
            return []

        with (
            patch("deskbar.startup.hid.enumerate", side_effect=enumerate_side_effect),
            patch("deskbar.startup.hid.device", return_value=kb_dev),
            patch("deskbar.razer.time.sleep"),
        ):
            self.assertTrue(apply_boot_lighting(timeout=0))

        row_cmds = [r[6:14] for r in requests if r[7:9] == bytes((0x0F, 0x03))]
        self.assertEqual(len(row_cmds), 5)
        self.assertEqual(row_cmds[0], bytes((0x47, 0x0F, 0x03, 0, 0, 0, 0, 15)))
        self.assertIn(bytes((12, 0x0F, 0x02, 0, 0, 8)), [r[6:12] for r in requests])
        self.assertNotIn((0x0F, 0x04), [(r[7], r[8]) for r in requests])
        kb_dev.close.assert_called_once()

    def test_apply_boot_lighting_returns_false_when_keyboard_missing(self):
        with patch("deskbar.startup.hid.enumerate", return_value=[]):
            self.assertFalse(apply_boot_lighting(timeout=0))

    def test_apply_boot_lighting_supports_generic_lamparray_keyboard(self):
        generic_dev = Mock()
        fake_lamp = Mock(count=88)
        enumerated = [
            {"vendor_id": 0x1532, "product_id": 0x00CD, "usage_page": 0x59, "usage": 1, "path": b"phantom"},
            {"vendor_id": 0x046D, "product_id": 0xC33F, "usage_page": 0x59, "usage": 1, "path": b"generic_kb"},
        ]

        def enumerate_side_effect(vid, pid):
            if (vid, pid) == (0, 0):
                return enumerated
            return []

        with (
            patch("deskbar.startup.hid.enumerate", side_effect=enumerate_side_effect),
            patch("deskbar.startup.hid.device", return_value=generic_dev),
            patch("deskbar.startup.LampArray", return_value=fake_lamp) as lamp_cls,
        ):
            self.assertTrue(apply_boot_lighting(timeout=0))

        generic_dev.open_path.assert_called_once_with(b"generic_kb")
        lamp_cls.assert_called_once_with(generic_dev, 1)
        fake_lamp.send.assert_called_once_with([(255, 255, 255)] * 88)
        fake_lamp.close.assert_not_called()
        generic_dev.close.assert_called_once()

    def test_main_boot_light_skips_qt_import(self):
        with tempfile.TemporaryDirectory(dir=TEST_TEMP) as tmp:
            with (
                patch.object(sys, "argv", ["deskbar", "--boot-light"]),
                patch.dict(os.environ, {"ProgramData": tmp}),
                patch("deskbar.startup.apply_boot_lighting", return_value=True) as boot_fn,
            ):
                deskbar.main()
            boot_fn.assert_called_once_with()
            self.assertTrue((Path(tmp) / "Deskbar" / "boot_light.log").exists())


if __name__ == "__main__":
    unittest.main()
