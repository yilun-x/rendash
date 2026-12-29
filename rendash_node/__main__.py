import argparse
from dataclasses import replace
import logging
import os
from logging.handlers import RotatingFileHandler
from pathlib import Path
import signal
import socket
import time
import sys
import threading

from .api import Server
from .config import Config, default_root, new_config, probe, suggested_host
from .control import LocalControl
from .discovery import Discovery, lan_subnet
from .jobs import JobStore


class AlreadyRunning(RuntimeError):
    pass


class NodeLock:
    """OS lock is released even after an unexpected process exit."""
    def __init__(self, path):
        self.file = Path(path).open("a+b")
        self.file.seek(0)
        try:
            if sys.platform == "win32":
                import msvcrt
                if not os.fstat(self.file.fileno()).st_size:
                    self.file.write(b"0")
                    self.file.flush()
                self.file.seek(0)
                msvcrt.locking(self.file.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(self.file.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            self.file.close()
            raise AlreadyRunning("A Rendash node is already using this data directory.") from exc

    def close(self):
        self.file.close()


def wait_for_network(config, timeout=60):
    """Give Windows time to attach the saved LAN/VPN address after sign-in."""
    deadline = time.monotonic() + timeout
    while True:
        try:
            with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as check:
                check.bind((config.host, 0))
            if config.trust_lan:
                lan_subnet(config.lan_host or suggested_host(prefer_lan=True))
            return
        except (OSError, ValueError) as exc:
            if time.monotonic() >= deadline:
                raise RuntimeError("The saved network is not ready. Connect to the LAN or Tailscale "
                                   "and check Listen on IP in Advanced settings.") from exc
            time.sleep(2)


def serve(config, config_path=None, *, login=False):
    config.validate()
    root = Path(config.data_dir)
    root.mkdir(parents=True, exist_ok=True)
    lock = NodeLock(root / "node.lock")
    store = None
    server = None
    lan_server = None
    lan_thread = None
    discovery = None
    control = None
    tray = None
    stopped = threading.Event()
    try:
        handler = RotatingFileHandler(root / "server.log", maxBytes=2 * 1024 ** 2,
                                      backupCount=3, encoding="utf-8")
        logging.basicConfig(level=logging.INFO, handlers=[handler] + ([logging.StreamHandler()] if sys.stderr else []),
                            format="%(asctime)s %(levelname)s %(message)s")
        def stop(*_):
            threading.Thread(target=server.shutdown, daemon=True).start()

        if sys.platform == "win32" and config_path is not None:
            from .windows_tray import Tray

            def quit_if_idle():
                if not store.stop_if_idle():
                    return False
                stop()
                return True

            tray = Tray(config_path, quit_if_idle)
            tray.start()
            if not tray.started.wait(20) or not tray.visible:
                raise RuntimeError("The tray icon could not be added. Wait for the Windows taskbar, "
                                   "then reopen Rendash.exe. Check that both ICO files were extracted.")
        if login:
            wait_for_network(config)
        info = probe(config.blender)
        if config.gpu_backend == "AUTO":
            config.gpu_backend = next((device["backend"] for device in info["devices"]), "NONE")
        store = JobStore(config)
        lan_host = (config.lan_host or suggested_host(prefer_lan=True)) if config.trust_lan else ""
        network = lan_subnet(lan_host) if config.trust_lan else None
        server = Server(config, store, info, lan_network=network if config.host == lan_host else None)
        if network:
            if config.host != lan_host:
                lan_server = Server(replace(config, host=lan_host), store, info, lan_network=network)
                lan_thread = threading.Thread(target=lan_server.serve_forever, name="Rendash LAN", daemon=True)
                lan_thread.start()
            try:
                discovery = Discovery(lan_host, (lan_server or server).server_port, network)
            except OSError as exc:
                logging.warning("Automatic discovery could not start. Use the pairing code or allow local UDP 9486. %s", exc)
                info["discovery_error"] = "Automatic discovery could not start. Use Copy pairing code, or check local UDP port 9486."
        store.start()
        control = LocalControl(root)
        def watch_local_stop():
            while not stopped.wait(0.4):
                if control.stop_requested():
                    server.shutdown()
                    return
        threading.Thread(target=watch_local_stop, name="Rendash local control", daemon=True).start()
        signal.signal(signal.SIGINT, stop)
        signal.signal(signal.SIGTERM, stop)
        if tray:
            tray.mark_ready()
            from .windows_startup import migrate
            try:
                migrate(config_path)
            except OSError as exc:
                logging.exception("Login settings could not be updated.")
                threading.Thread(target=alert, args=("Rendash is running. Sign-in settings could not be updated. "
                                 "Check Settings and Windows Startup Apps.\n\n" + str(exc),), daemon=True).start()
        logging.info("Rendash listening on %s:%s (authenticated API)", config.host, config.port)
        server.serve_forever(poll_interval=0.5)
    finally:
        stopped.set()
        if tray:
            tray.close()
        if discovery:
            discovery.close()
        if lan_thread:
            lan_server.shutdown()
            lan_thread.join()
        if lan_server:
            lan_server.server_close()
        if store:
            store.stop()
        if server:
            server.server_close()
        if control:
            control.close()
        lock.close()


def alert(message):
    import ctypes
    ctypes.windll.user32.MessageBoxW(None, message, "Rendash", 0x10030)


def launch_tray(path, *, login=False):
    if not path.is_file():
        from .setup_ui import launch
        launch(path)
        return
    try:
        config = Config.load(path, validate=False)
        serve(config, path, login=login)
    except AlreadyRunning:
        if login:
            return
        from .setup_ui import health
        reply = health(config)
        if not reply:
            alert("Rendash is already starting. Look for its icon near the clock and try again shortly.")
            return
        from . import __version__
        if reply.get("version") != __version__:
            alert("An older Rendash node is running. Wait for any jobs to finish, choose Exit Rendash "
                  "from the old tray icon, then reopen this Rendash.exe to complete the upgrade.")
            return
        from .windows_tray import Tray
        Tray(path, lambda: False).open_view("dashboard")
    except Exception as exc:
        logging.exception("Windows launch failed")
        alert(f"Rendash could not start. Check the saved settings and click Start node.\n\n{exc}")
        from .setup_ui import launch
        launch(path, start_existing=False)


def main():
    parser = argparse.ArgumentParser(description="Rendash render node")
    parser.add_argument("command", choices=["setup", "dashboard", "init", "serve", "probe", "tray", "login"], nargs="?", default="setup")
    parser.add_argument("--config", type=Path, default=default_root() / "config.json")
    parser.add_argument("--blender", help="Blender executable (init/probe)")
    parser.add_argument("--check-only", action="store_true", help="Open Setup without starting an existing node")
    args = parser.parse_args()
    try:
        if args.command in ("tray", "login"):
            launch_tray(args.config.resolve(), login=args.command == "login")
        elif args.command == "setup":
            from .setup_ui import launch
            launch(args.config, start_existing=not args.check_only)
        elif args.command == "dashboard":
            from .dashboard import launch
            launch(args.config)
        elif args.command == "init":
            if args.config.exists():
                parser.error("Configuration exists. Use setup to edit it.")
            config = new_config(args.config.parent)
            if args.blender:
                config.blender = str(Path(args.blender).resolve())
            config.validate()
            config.save(args.config)
            print("Configuration created:", args.config)
            print("Open setup to view the token and configure the listening IP.")
        elif args.command == "probe":
            config = Config.load(args.config) if args.config.exists() else new_config()
            print(probe(args.blender or config.blender))
        else:
            serve(Config.load(args.config), args.config)
    except Exception as exc:
        if sys.platform == "win32" and args.command in ("setup", "dashboard", "tray", "login"):
            alert(f"Could not open Rendash. Check Python with Tcl/Tk and extract the complete ZIP.\n\n{exc}")
            return 42
        print("Rendash:", str(exc), file=sys.stderr)
        if args.command == "serve":
            print("Open Rendash Setup to check the Blender executable, network address and port.", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
