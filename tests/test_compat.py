"""Cross-wire checks use original archives only if available next to the source copy."""
import hashlib
import importlib
import importlib.util
from pathlib import Path
import secrets
import sys
import tempfile
import threading
import unittest
import zipfile

from test_node import package, CLIENT
from rendash_node.api import Server
from rendash_node.config import Config
from rendash_node.jobs import JobStore


class Compat(unittest.TestCase):
    def test_previous_client_and_previous_node(self):
        packages = Path(__file__).resolve().parents[2] / "dist"
        addon = packages / "rendash-addon-0.3.1.zip"
        node = packages / "rendash-node-0.3.2.zip"
        if not (addon.exists() and node.exists()):
            self.skipTest("Original 0.3 archives not provided")
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            with zipfile.ZipFile(node) as z:
                z.extractall(root)
            with zipfile.ZipFile(addon) as z:
                z.extractall(root)
            (root/"Rendash-Node"/"rendash_node").rename(root/"previous_node")
            sys.path.insert(0,str(root))
            self.addCleanup(sys.path.remove,str(root))
            old_api = importlib.import_module("previous_node.api")
            old_jobs = importlib.import_module("previous_node.jobs")
            old_config = importlib.import_module("previous_node.config")
            spec = importlib.util.spec_from_file_location("old_wire",root/"rendash"/"client.py")
            old_wire = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(old_wire)
            for client_cls,server_cls,store_cls,settings in [
                (old_wire.Client,Server,JobStore,Config),
                (CLIENT.Client,old_api.Server,old_jobs.JobStore,old_config.Config)
            ]:
                with self.subTest(client=client_cls.__module__):
                    cfg=settings("unused", str(root/settings.__module__), secrets.token_hex(20),port=0)
                    store=store_cls(cfg)
                    server=server_cls(cfg,store)
                    thread=threading.Thread(target=server.serve_forever,daemon=True)
                    thread.start()
                    try:
                        c=client_cls(cfg.host,server.server_port,cfg.token)
                        health=c.request("GET","health")
                        key=c.request("POST","jobs",{"name":"Compatibility","output_location":"default"})["id"]
                        path=root/"example.zip"
                        path.write_bytes(package())
                        c.upload(key,path,chunk_size=health["upload_chunk_bytes"])
                        self.assertEqual(c.request("POST","jobs/"+key+"/commit",{})["status"],"Queued")
                        store.unpack(key)
                        self.assertTrue((store.directory(key)/"project.blend").is_file())
                    finally:
                        server.shutdown()
                        server.server_close()
                        store.stop()
                        thread.join()

    def test_node_zip_standalone(self):
        archive = Path(__file__).resolve().parents[1]/"dist"/"rendash-node-0.4.1.zip"
        if not archive.exists():
            self.skipTest("Build packages first")
        import subprocess
        with tempfile.TemporaryDirectory() as tmp:
            with zipfile.ZipFile(archive) as z:
                self.assertIsNone(z.testzip())
                z.extractall(tmp)
            node=Path(tmp)/'Rendash-Node'
            for name in ("Rendash.exe","rendash_node/rendash-tray.ico","rendash_node/rendash.ico",
                         "rendash_node/scripts/integrity.py","rendash_node/scripts/media.py"):
                self.assertTrue((node/name).is_file())
            subprocess.run([sys.executable,"-m","rendash_node","--help"],cwd=node,capture_output=True,check=True)
