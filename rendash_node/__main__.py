import argparse
from dataclasses import replace
import logging
from logging.handlers import RotatingFileHandler
from pathlib import Path
import signal
import sys
import threading

from .api import Server
from .config import Config, default_root, new_config, probe, suggested_host
from .control import LocalControl
from .discovery import Discovery, lan_subnet
from .jobs import JobStore


class NodeLock:
    """OS lock is released even after an unexpected process exit."""
    def __init__(self, path):
        self.file = Path(path).open("a+b")
        self.file.seek(0)
        try:
            if sys.platform == "win32":
                import msvcrt
                self.file.write(b"0")
                self.file.flush()
                self.file.seek(0)
                msvcrt.locking(self.file.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(self.file.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            self.file.close()
            raise RuntimeError("A Rendash node is already using this data directory.") from exc

    def close(self):
        self.file.close()


def serve(config, config_path=None):
    config.validate()
    root = Path(config.data_dir)
    root.mkdir(parents=True, exist_ok=True)
    lock = NodeLock(root / "node.lock")
    handler = RotatingFileHandler(root / "server.log", maxBytes=2 * 1024 ** 2, backupCount=3, encoding="utf-8")
    logging.basicConfig(level=logging.INFO, handlers=[handler, logging.StreamHandler()],
                        format="%(asctime)s %(levelname)s %(message)s")
    store = None
    server = None
    lan_server = None
    lan_thread = None
    discovery = None
    control = None
    tray = None
    stopped = threading.Event()
    try:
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
        def stop(*_):
            threading.Thread(target=server.shutdown, daemon=True).start()
        def watch_local_stop():
            while not stopped.wait(0.4):
                if control.stop_requested():
                    server.shutdown()
                    return
        threading.Thread(target=watch_local_stop, name="Rendash local control", daemon=True).start()
        signal.signal(signal.SIGINT, stop)
        signal.signal(signal.SIGTERM, stop)
        if sys.platform == "win32" and config_path is not None:
            try:
                from .windows_tray import Tray

                def quit_if_idle():
                    if not store.stop_if_idle():
                        return False
                    stop()
                    return True

                tray = Tray(config_path, quit_if_idle)
                tray.start()
            except Exception:
                logging.exception("Could not start the Rendash tray. Manage the node from Rendash Setup.")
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


def main():
    parser = argparse.ArgumentParser(description="Rendash render node")
    parser.add_argument("command", choices=["setup", "dashboard", "init", "serve", "probe"], nargs="?", default="setup")
    parser.add_argument("--config", type=Path, default=default_root() / "config.json")
    parser.add_argument("--blender", help="Blender executable (init/probe)")
    parser.add_argument("--check-only", action="store_true", help="Open Setup without starting an existing node")
    args = parser.parse_args()
    try:
        if args.command == "setup":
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
        print("Rendash:", str(exc), file=sys.stderr)
        if args.command == "serve":
            print("Open Rendash Setup to check the Blender executable, network address and port.", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
