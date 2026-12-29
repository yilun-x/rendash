"""Per-user login preference and migration of the old Rendash batch entry."""
import os
from pathlib import Path
import subprocess
import sys

from .config import default_root

APP = Path(__file__).resolve().parent.parent / "Rendash.exe"
RUN = r"Software\Microsoft\Windows\CurrentVersion\Run"
NAME = "Rendash"


def legacy_path():
    return Path(os.environ["APPDATA"]) / "Microsoft/Windows/Start Menu/Programs/Startup/Rendash.cmd"


def _legacy_matches(config_path):
    # Never delete a user's own batch file or an entry belonging to another config.
    old = legacy_path()
    if not old.is_file() or old.is_symlink():
        return False
    lines = old.read_text(encoding="utf-8-sig", errors="replace").splitlines()
    if len(lines) != 3 or lines[0] != "@echo off" or not lines[1].startswith('cd /d "'):
        return False
    command = lines[2].replace("%%", "%")
    config = subprocess.list2cmdline([str(config_path)])
    return (f' -m rendash_node serve --config {config} >> "' in command
            and command.endswith('launcher.log" 2>&1'))


def _read():
    import winreg
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN) as key:
            return winreg.QueryValueEx(key, NAME)[0]
    except FileNotFoundError:
        return None


def _write(value):
    import winreg
    with winreg.CreateKeyEx(winreg.HKEY_CURRENT_USER, RUN, 0, winreg.KEY_SET_VALUE) as key:
        if value is None:
            winreg.DeleteValue(key, NAME)
        else:
            winreg.SetValueEx(key, NAME, 0, winreg.REG_SZ, value)


def _suffix(config_path):
    if Path(config_path) == default_root() / "config.json":
        return ' --login'
    return ' --login "' + str(config_path) + '"'


def _ours(value, config_path):
    return isinstance(value, str) and value.startswith('"') and value.lower().endswith(
        (os.sep + 'Rendash.exe"' + _suffix(config_path)).lower())


def enabled(config_path):
    return _ours(_read(), config_path) or _legacy_matches(config_path)


def set_enabled(config_path, enable, *, migrate_only=False):
    old = _legacy_matches(config_path)
    current = _read()
    owned = _ours(current, config_path)
    if migrate_only and not (old or owned):
        return
    if current is not None and not owned:
        raise OSError("A different startup entry already uses the name Rendash. Check Windows Startup Apps.")
    if enable:
        if not APP.is_file():
            raise OSError("Extract the full Windows ZIP. Keep Rendash.exe next to the rendash_node folder.")
        command = f'"{APP}"' + _suffix(config_path)
        if len(command) > 260:
            raise OSError("Move the Rendash folder to a shorter path and try again.")
        if current != command:
            _write(command)
    # Retire only a recognized batch file, and only after its replacement was saved.
    if old:
        legacy_path().unlink(missing_ok=True)
    if not enable and owned:
        _write(None)


def migrate(config_path):
    if sys.platform == "win32" and "APPDATA" in os.environ:
        set_enabled(config_path, True, migrate_only=True)
