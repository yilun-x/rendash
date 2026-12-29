"""Launcher packaging, sign-in migration and startup paths (no user registry required)."""
import ctypes
import importlib.util
from pathlib import Path
import struct
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch
import zipfile

from rendash_node import __main__ as app, __version__, windows_startup as login
from tools import build


class Startup(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix="node 100% 渲染 ")
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.path = self.root / "config.json"
        self.exe = self.root / "New build" / "Rendash.exe"
        self.exe.parent.mkdir()
        self.exe.touch()
        self.old = self.root / "Startup" / "Rendash.cmd"
        self.old.parent.mkdir()
        self.registry = None
        self.write = Mock(side_effect=lambda command: setattr(self, "registry", command))
        for p in [patch.object(login, "APP", self.exe),
                  patch.object(login, "legacy_path", return_value=self.old),
                  patch.object(login, "default_root", return_value=self.root),
                  patch.object(login, "_read", side_effect=lambda: self.registry),
                  patch.object(login, "_write", self.write)]:
            p.start()
            self.addCleanup(p.stop)

    def legacy(self, config):
        args = ["C:\\Program Files\\Python\\python.exe", "-m", "rendash_node", "serve", "--config", str(config)]
        cmd = subprocess.list2cmdline([a.replace("%", "%%") for a in args])
        self.old.write_bytes(('@echo off\r\ncd /d "C:\\old"\r\n' + cmd + ' >> "C:\\logs\\launcher.log" 2>&1\r\n').encode())

    def test_login_opt_in_and_moved_package(self):
        login.set_enabled(self.path, True, migrate_only=True)
        self.write.assert_not_called()
        self.assertFalse(login.enabled(self.path))
        login.set_enabled(self.path, True)
        self.assertEqual(self.registry, f'"{self.exe}" --login')
        self.assertTrue(login.enabled(self.path))
        self.registry = f'"{self.root / "old" / "Rendash.exe"}" --login'
        login.set_enabled(self.path, True, migrate_only=True)
        self.assertEqual(self.registry, f'"{self.exe}" --login')
        login.set_enabled(self.path, False)
        self.assertIsNone(self.registry)

    def test_update_preserves_existing_login(self):
        self.legacy(self.path)
        self.assertTrue(login.enabled(self.path))
        login.set_enabled(self.path, True, migrate_only=True)
        self.assertFalse(self.old.exists())
        self.assertEqual(self.registry, f'"{self.exe}" --login')
        login.set_enabled(self.path, True, migrate_only=True)
        self.write.assert_called_once()

    def test_preserve_if_write_fails(self):
        self.legacy(self.path)
        self.write.side_effect = PermissionError()
        with self.assertRaises(PermissionError):
            login.set_enabled(self.path, True, migrate_only=True)
        self.assertTrue(self.old.exists())

    def test_leave_unrelated_entries_intact(self):
        self.old.write_text("@echo off\necho Personal script\n")
        login.set_enabled(self.path, True, migrate_only=True)
        self.write.assert_not_called()
        self.assertTrue(self.old.exists())
        self.legacy(self.path.with_name("second.json"))
        login.set_enabled(self.path, True, migrate_only=True)
        self.write.assert_not_called()
        self.assertTrue(self.old.exists())
        self.registry = 'other.exe'
        with self.assertRaises(OSError):
            login.set_enabled(self.path, True)
        self.write.assert_not_called()

    def test_network_not_ready(self):
        with patch.object(app.socket, "socket") as sock, patch.object(app.time, "sleep") as sleep:
            bind = sock.return_value.__enter__.return_value.bind
            bind.side_effect = [OSError("Not ready"), None, OSError("Offline")]
            cfg = SimpleNamespace(host="127.0.0.1", trust_lan=False)
            app.wait_for_network(cfg)
            sleep.assert_called_once_with(2)
            self.assertEqual(bind.call_count, 2)
            with self.assertRaisesRegex(RuntimeError, "Tailscale"):
                app.wait_for_network(cfg, timeout=0)

    def test_first_use_existing_and_repeat_launch(self):
        setup = Mock()
        tray = Mock()
        with patch.dict(sys.modules, {"rendash_node.setup_ui": setup, "rendash_node.windows_tray": tray}), \
                patch.object(app.Config, "load") as load, patch.object(app, "serve") as serve, \
                patch.object(app, "alert") as alert:
            app.launch_tray(self.path)
            setup.launch.assert_called_once_with(self.path)
            self.path.touch()
            app.launch_tray(self.path, login=True)
            serve.assert_called_once_with(load.return_value, self.path, login=True)
            serve.side_effect = app.AlreadyRunning()
            app.launch_tray(self.path, login=True)
            setup.health.assert_not_called()
            setup.health.return_value = {"version": "0.4.0"}
            app.launch_tray(self.path)
            alert.assert_called_once()
            tray.Tray.assert_not_called()
            setup.health.return_value = {"version": __version__}
            app.launch_tray(self.path)
            tray.Tray.return_value.open_view.assert_called_once_with("dashboard")
            setup.launch.assert_called_once_with(self.path)

    def test_tray_retries_after_explorer_restart(self):
        spec = importlib.util.spec_from_file_location("wintray_test", build.ROOT / "rendash_node/windows_tray.py")
        shell = importlib.util.module_from_spec(spec)
        with patch.object(ctypes, "WinDLL", create=True), patch.object(ctypes, "WINFUNCTYPE", ctypes.CFUNCTYPE, create=True):
            spec.loader.exec_module(shell)
        tray = shell.Tray(self.path, lambda: False)
        tray.window = 7
        tray.icon_data = shell.NotifyIconData()
        tray.taskbar_created = 999
        with patch.object(tray.closing, "wait", return_value=False), patch.object(shell, "notify") as notify:
            notify.side_effect = [False, False, True, True]
            tray.add_icon()
            self.assertTrue(tray.visible)
            self.assertEqual(tray.icon_version, 4)
            notify.side_effect = [False, True, True]
            tray.window_proc(7, 999, 0, 0)
            self.assertTrue(tray.visible)
            tray.ready.set()
            with patch.object(tray, "open_view") as launch:
                tray.window_proc(7, shell.TRAY_EVENT, 0, shell.NIN_SELECT)
                launch.assert_called_once_with("dashboard")

    def test_renderer_lock_is_never_bypassed(self):
        from rendash_node.jobs import JobError, JobStore
        from rendash_node.scripts.integrity import exclusive
        store = JobStore(app.Config("unused", str(self.root), "t" * 43))
        with exclusive(store.root / "renderer.lock"):
            with self.assertRaisesRegex(JobError, "still writing"):
                store.renderer_lease(timeout=0)
        lease = Mock()
        with patch("rendash_node.jobs.exclusive", side_effect=[BlockingIOError(), lease]):
            self.assertIs(store.renderer_lease(), lease)

    def test_gui_binary_with_embedded_icon(self):
        with patch.object(build, "DIST", self.root):
            build.main()
        with zipfile.ZipFile(self.root / f"rendash-node-{__version__}.zip") as z:
            self.assertFalse(any(i.endswith((".cmd", ".bat")) for i in z.namelist()))
            exe = z.read("Rendash-Node/Rendash.exe")
            icon = z.read("Rendash-Node/rendash_node/rendash.ico")
            pe = struct.unpack_from("<I", exe, 60)[0]
            self.assertEqual(exe[pe:pe+4], b"PE\0\0")
            self.assertEqual(struct.unpack_from("<H", exe, pe+24+68)[0], 2)  # WINDOWS_GUI
            for i in range(struct.unpack_from("<H",icon,4)[0]):
                size, start = struct.unpack_from("<II", icon, 6 + i*16 + 8)
                self.assertTrue(icon[start:start+size] in exe)
            self.assertIn(b"set_CreateNoWindow", exe)
            self.assertNotIn("pythonw.exe".encode("utf-16-le"), exe)
            self.assertIn("python.exe".encode("utf-16-le"), exe)
