import hashlib
import importlib.util
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import shutil
import tempfile
import threading
import time
import unittest
import zipfile

from rendash_node.api import Server
from rendash_node.config import Config, probe
from rendash_node.jobs import JobStore, TERMINAL

ROOT = Path(__file__).resolve().parents[1]
BLENDER = os.environ.get("RENDASH_BLENDER")
SPEC = importlib.util.spec_from_file_location("integration_client", ROOT / "addon/rendash/client.py")
CLIENT = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(CLIENT)


@unittest.skipUnless(BLENDER, "Set RENDASH_BLENDER to run actual Blender checks")
class BlenderIntegration(unittest.TestCase):
    def run_blender(self, script, *arguments):
        with tempfile.TemporaryDirectory(prefix="rendash-test-prefs-") as config:
            result = subprocess.run([BLENDER, "--background", "--factory-startup", "--disable-autoexec",
                                     "--python-exit-code", "20", "--python", str(script), "--", *map(str, arguments)],
                                    env={**os.environ, "BLENDER_USER_CONFIG": config},
                                    capture_output=True, text=True, timeout=240)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        return result.stdout

    def test_recovery_buttons_and_99_frames(self):
        from unittest.mock import patch
        from rendash_node.jobs import CHUNK_BYTES
        import secrets
        with tempfile.TemporaryDirectory(prefix="rendash-recovery-ui-") as directory:
            root=Path(directory)
            self.run_blender(ROOT/"tests/blender_fixture.py",root)
            config=Config(BLENDER,str(root/"node"),secrets.token_hex(20),port=0)
            def boot():
                store=JobStore(config)
                server=Server(config,store,{"blender_version":"test"})
                config.port=server.server_port
                thread=threading.Thread(target=server.serve_forever,daemon=True)
                thread.start()
                return store,server
            def session(phase):
                scripts=root/"prefs"
                scripts.mkdir(exist_ok=True)
                result=subprocess.run([BLENDER,"--background","--factory-startup","--disable-autoexec",
                    "--python-exit-code","20","--python",str(ROOT/"tests/blender_recovery_check.py"),"--",
                    str(root),str(config.port),config.token,phase],env={**os.environ,"BLENDER_USER_CONFIG":str(scripts)},
                    capture_output=True,text=True,timeout=300)
                self.assertIn("RECOVERY_OK "+phase,result.stdout,(result.stdout+result.stderr).replace(config.token,"<redacted>")[-1800:])
            store,server=boot()
            original=store.receive_chunk
            failures=[]
            def disconnect(key,stream,size,offset,*args):
                if offset>=79*CHUNK_BYTES:
                    failures.append(offset)
                    raise ConnectionResetError()
                return original(key,stream,size,offset,*args)
            try:
                with patch.object(store,"receive_chunk",disconnect):
                    session("submit")
                self.assertEqual(len(failures),6)
                self.assertEqual(store.list()[0]["upload_offset"],331350016)
            finally:
                server.shutdown()
                server.server_close()
                store.stop()
            store,server=boot()
            try:
                with patch.object(store,"receive_chunk",wraps=store.receive_chunk) as observed:
                    session("resume")
                    self.assertEqual(sum(call.args[2] for call in observed.call_args_list),19931886)
                    self.assertEqual(observed.call_count,5)
                    store.start()
                    def wait(count):
                        end=time.monotonic()+300
                        while time.monotonic()<end:
                            jobs=store.list()
                            if len(jobs)==count and all(j["status"] in TERMINAL for j in jobs):
                                for j in jobs:
                                    self.assertEqual(j["status"],"Completed",j["error"])
                                return jobs
                            time.sleep(.15)
                        self.fail("Timed out")
                    wait(1)
                    session("more")
                    jobs=wait(4)
                    self.assertEqual(sum(j["verified_frames"] for j in jobs),99)
                    self.assertEqual(observed.call_count,5)
                    print("Blender operator recovery: 79 + 5 chunks, 6 outages. Verified",[(Path(j["output_path"]).name,j["verified_frames"]) for j in reversed(jobs)])
            finally:
                server.shutdown()
                server.server_close()
                store.stop()

    def test_restore_missing_frames_real_blender(self):
        with tempfile.TemporaryDirectory(prefix="rendash-repair-") as directory:
            root=Path(directory)
            self.run_blender(ROOT/"tests/blender_fixture.py",root)
            archive=root/"demo.zip"
            self.run_blender(ROOT/"addon/rendash/scripts/prepare.py",root/"staging/snapshot.blend",archive)
            config=Config(BLENDER,str(root/"node"),"g"*43)
            store=JobStore(config)
            args=dict(device="CPU",kind="ANIMATION",frame_start=549,frame_end=560,output_location="default")
            key=store.create(args)["id"]
            blob=archive.read_bytes()
            store.receive(key,io.BytesIO(blob),len(blob),hashlib.sha256(blob).hexdigest())
            store.commit(key)
            def wait(key):
                end=time.monotonic()+150
                while time.monotonic()<end and store.get(key)["status"] not in TERMINAL:
                    time.sleep(.1)
                self.assertEqual(store.get(key)["status"],"Completed",store.get(key).get("error","")+"\n"+store.logs(key)[-800:])
            def image(n):
                return output/("frame_%06d.png"%n)
            def stamps():
                return {p:(p.stat().st_mtime_ns,hashlib.sha256(p.read_bytes()).hexdigest()) for p in output.glob("*.png")}
            try:
                # In the temporary copy only, stop after the ninth real publication.
                # This leaves the real node job.json and receipts untouched for recovery.
                fixture=root/"instrumented"/"rendash_node"
                shutil.copytree(ROOT/"rendash_node",fixture,ignore=shutil.ignore_patterns("__pycache__"))
                script=fixture/"scripts/render.py"
                hook="        event(progress=(index + 1) / total"
                script.write_text(script.read_text().replace(hook,
                    "        if index == 8:\n            import time\n            Path("+repr(str(root/"ninth"))+").touch()\n            time.sleep(60)\n"+hook))
                interrupted=subprocess.run([sys.executable,str(ROOT/"tests/node_crash_fixture.py"),str(root),BLENDER],
                                           timeout=150,capture_output=True,text=True)
                self.assertEqual(interrupted.returncode,29,interrupted.stderr[-600:])
                output=Path(store.get(key)["output_path"])
                keep=stamps()
                self.assertEqual(len(keep),9)
                self.assertEqual(json.loads((store.directory(key)/"job.json").read_text())["status"],"Rendering")
                store=JobStore(config)
                self.assertEqual(store.get(key)["status"],"Queued")
                store.start()
                wait(key)
                self.assertTrue(keep.items()<=stamps().items())
                self.assertEqual(json.loads((store.directory(key)/"plan.json").read_text())["missing"],[558,559,560])
                sid=store.get(key)["snapshot_id"]
                key=store.create(dict(args,frame_start=1,frame_end=11,frame_step=2,snapshot_id=sid))["id"]
                store.commit(key)
                wait(key)
                output=Path(store.get(key)["output_path"])
                image(5).unlink()
                image(9).write_bytes(image(9).read_bytes()[:32])
                image(22).write_bytes(b"unrelated")
                (output/".rendash-writing-temp").write_bytes(b"temporary")
                keep=stamps()
                del keep[image(9)]
                self.assertEqual(store.repair(key)["missing_frames"],[5,9])
                store.repair(key,True)
                wait(key)
                self.assertTrue(keep.items()<=stamps().items())
                self.assertEqual(len(store.files(key)),6)
                self.assertEqual(len(list(output.glob(".rendash-damaged-*"))),1)
                key=store.create(dict(args,kind="STILL",frame=-3,snapshot_id=sid))["id"]
                store.commit(key)
                wait(key)
                self.assertEqual(store.files(key)[0]["name"],"frame_-00003.png")
                print("Blender repair: Render 001 [558,559,560], Render 002 [5,9], Render 003 [-3]")
            finally:
                store.stop()

    def test_addon_register_unregister(self):
        self.assertIn("RENDASH_ADDON_CHECK_OK", self.run_blender(ROOT / "tests/blender_addon_check.py"))

    def test_distribution_zip_install(self):
        archive = ROOT / "dist/rendash-addon-0.4.1.zip"
        if not archive.exists():
            self.skipTest("Run python3 tools/build.py first")
        with tempfile.TemporaryDirectory(prefix="rendash-install-") as directory:
            root = Path(directory)
            (root / "scripts").mkdir()
            (root / "config").mkdir()
            (root / "extensions").mkdir()
            result = subprocess.run([BLENDER, "--background", "--factory-startup", "--disable-autoexec",
                                     "--python-exit-code", "20", "--python", str(ROOT / "tests/blender_install_check.py"),
                                     "--", str(archive)],
                                    env={**os.environ, "BLENDER_USER_CONFIG": str(root / "config"),
                                         "BLENDER_USER_SCRIPTS": str(root / "scripts"),
                                         "BLENDER_USER_EXTENSIONS": str(root / "extensions")},
                                    capture_output=True, text=True, timeout=240)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            self.assertIn("RENDASH_ZIP_INSTALL_OK", result.stdout)

    def test_actual_addon_connection_submit_results_and_logs_buttons(self):
        with tempfile.TemporaryDirectory(prefix="rendash-buttons-") as directory:
            root = Path(directory)
            self.run_blender(ROOT / "tests/blender_fixture.py", root)
            config = Config(BLENDER, str(root / "data"), "b" * 43, port=0)
            destination = (root / "Client Work").resolve()
            destination.mkdir()
            config.output_folders = (str(destination),)
            store = JobStore(config)
            server = Server(config, store, {"blender_version": "test", "devices": []})
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            store.start()
            try:
                output = self.run_blender(ROOT / "tests/blender_operator_check.py", root,
                                          server.server_address[1], config.token)
                self.assertIn("RENDASH_OPERATOR_CHECK_OK", output)
            finally:
                server.shutdown()
                server.server_close()
                thread.join(5)
                store.stop()

    def test_quit_blender_after_acceptance_and_reopen_for_finished_frames(self):
        with tempfile.TemporaryDirectory(prefix="rendash-exit-") as directory:
            root = Path(directory)
            self.run_blender(ROOT / "tests/blender_fixture.py", root)
            config = Config(BLENDER, str(root / "node"), "q" * 43, port=0)
            store = JobStore(config)
            server = Server(config, store, {"blender_version": "test"})
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                script = ROOT / "tests/blender_reconnect_check.py"
                args = (root, server.server_port, config.token)
                self.assertIn("RENDASH_RECONNECT_OK", self.run_blender(script, *args, "submit"))
                job_id = (root / "accepted-id").read_text()
                self.assertEqual(store.get(job_id)["status"], "Queued")
                # The submitting Blender process has exited before any frame starts.
                store.start()
                deadline = time.monotonic() + 90
                while store.get(job_id)["status"] not in TERMINAL and time.monotonic() < deadline:
                    time.sleep(0.1)
                self.assertEqual(store.get(job_id)["status"], "Completed", store.logs(job_id))
                self.assertIn("RENDASH_RECONNECT_OK", self.run_blender(script, *args, "reopen"))
            finally:
                server.shutdown()
                server.server_close()
                thread.join(5)
                store.stop()

    def test_real_pack_upload_render_download_animation_and_gpu_failure(self):
        with tempfile.TemporaryDirectory(prefix="rendash-blender-e2e-") as directory:
            root = Path(directory)
            self.run_blender(ROOT / "tests/blender_fixture.py", root)
            original = (root / "original.blend").read_bytes()
            archive = root / "package.zip"
            self.run_blender(ROOT / "addon/rendash/scripts/prepare.py", root / "staging/snapshot.blend", archive)
            self.assertEqual((root / "original.blend").read_bytes(), original)
            with zipfile.ZipFile(archive) as z:
                self.assertEqual(sorted(z.namelist()), ["manifest.json", "project.blend"])
            # Deleting the external texture proves rendering uses packed data.
            (root / "texture.png").unlink()
            config = Config(BLENDER, str(root / "data"), "x" * 43, port=0, render_timeout=90)
            store = JobStore(config)
            server = Server(config, store, probe(BLENDER))
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            store.start()
            client = CLIENT.Client("127.0.0.1", server.server_address[1], config.token)
            try:
                def submit(**options):
                    job = client.request("POST", "jobs", {"name": "Real Blender", **options})
                    client.upload(job["id"], archive)
                    client.request("POST", "jobs/" + job["id"] + "/commit", {})
                    return job["id"]
                def wait(job_id):
                    deadline = time.monotonic() + 100
                    while time.monotonic() < deadline:
                        job = client.request("GET", "jobs/" + job_id)
                        if job["status"] in TERMINAL:
                            return job
                        time.sleep(0.25)
                    self.fail("Render timed out: " + store.logs(job_id))
                job_id = submit(kind="STILL", device="CPU", frame=1)
                job = wait(job_id)
                self.assertEqual(job["status"], "Completed", job.get("error", "") + store.logs(job_id))
                self.assertEqual(job["devices"][0]["type"], "CPU")
                self.assertRegex(store.logs(job_id), r"Sample [0-9]+/[0-9]+")
                self.assertEqual(job["saved_frames"], 1)
                files = client.request("GET", "jobs/" + job_id + "/files")["files"]
                self.assertEqual(len(files), 1)
                downloaded = root / "download.png"
                client.download(job_id, files[0]["name"], downloaded)
                self.assertEqual(downloaded.read_bytes()[:8], b"\x89PNG\r\n\x1a\n")
                animation = submit(kind="ANIMATION", device="CPU", frame_start=1, frame_end=2)
                self.assertEqual(wait(animation)["status"], "Completed", store.logs(animation))
                self.assertEqual(len(store.files(animation)), 2)
                # OPTIX must not silently fall back on a Mac/CPU-only node.
                if not any(d["backend"] == "OPTIX" for d in server.info["devices"]):
                    gpu = submit(device="GPU")
                    failed = wait(gpu)
                    self.assertEqual(failed["status"], "Failed")
                    self.assertTrue(failed["error"])
                cancelled = submit(kind="ANIMATION", device="CPU", frame_start=1, frame_end=1000)
                deadline = time.monotonic() + 20
                while store.get(cancelled)["status"] != "Rendering" and time.monotonic() < deadline:
                    time.sleep(0.01)
                self.assertEqual(store.get(cancelled)["status"], "Rendering")
                client.request("POST", "jobs/" + cancelled + "/cancel", {})
                self.assertEqual(wait(cancelled)["status"], "Cancelled")
                self.assertIsNone(store.process)
                # A disconnected client does not own the render lifetime.
                disconnected = submit(device="CPU")
                del client
                deadline = time.monotonic() + 100
                while store.get(disconnected)["status"] not in TERMINAL and time.monotonic() < deadline:
                    time.sleep(0.25)
                self.assertEqual(store.get(disconnected)["status"], "Completed", store.logs(disconnected))
            finally:
                server.shutdown()
                server.server_close()
                thread.join(5)
                store.stop()

    def test_missing_resource_blocks_packaging(self):
        with tempfile.TemporaryDirectory(prefix="rendash-missing-") as directory:
            root = Path(directory)
            self.run_blender(ROOT / "tests/blender_fixture.py", root)
            (root / "texture.png").unlink()
            result = subprocess.run([BLENDER, "--background", "--factory-startup", "--disable-autoexec",
                                     "--python-exit-code", "20", "--python", str(ROOT / "addon/rendash/scripts/prepare.py"),
                                     "--", str(root / "staging/snapshot.blend"), str(root / "bad.zip")],
                                    capture_output=True, text=True, timeout=240)
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("Missing resources", result.stdout)
            self.assertFalse((root / "bad.zip").exists())

    def check_texture_media(self, kind):
        with tempfile.TemporaryDirectory(prefix="rendash-media-") as directory:
            root = Path(directory)
            if kind == "MOVIE":
                if not shutil.which("ffmpeg"):
                    self.skipTest("ffmpeg required to create the test movie")
                subprocess.run([shutil.which("ffmpeg"), "-v", "error", "-f", "lavfi", "-i",
                                "testsrc2=size=32x32:rate=3", "-frames:v", "3", "-c:v", "libx264",
                                "-pix_fmt", "yuv420p", str(root / "texture movie.mp4")], check=True, timeout=30)
            self.run_blender(ROOT / "tests/blender_media_fixture.py", root, kind)
            before = (root / "original.blend").read_bytes()
            archive = root / "media.zip"
            output = self.run_blender(ROOT / "addon/rendash/scripts/prepare.py", root / "staging/snapshot.blend", archive)
            self.assertIn("resource_count", output)
            self.assertEqual((root / "original.blend").read_bytes(), before)
            with zipfile.ZipFile(archive) as z:
                manifest = json.loads(z.read("manifest.json"))
                self.assertEqual(manifest["schema"], 2)
                self.assertEqual(len(manifest["assets"]), 3 if kind == "SEQUENCE" else 1)
                for asset in manifest["assets"]:
                    self.assertEqual(hashlib.sha256(z.read(asset["path"])).hexdigest(), asset["sha256"])
            # The render must work after the source media and snapshot disappear.
            if kind == "SEQUENCE":
                shutil.rmtree(root / "original media")
            else:
                (root / "texture movie.mp4").unlink()
            shutil.rmtree(root / "staging")
            config = Config(BLENDER, str(root / "node"), "m" * 43)
            store = JobStore(config)
            try:
                job = store.create({"device": "CPU", "kind": "ANIMATION", "frame_start": 1, "frame_end": 3})
                blob = archive.read_bytes()
                store.receive(job["id"], io.BytesIO(blob), len(blob), hashlib.sha256(blob).hexdigest())
                store.commit(job["id"])
                store.start()
                deadline = time.monotonic() + 100
                while store.get(job["id"])["status"] not in TERMINAL and time.monotonic() < deadline:
                    time.sleep(0.1)
                self.assertEqual(store.get(job["id"])["status"], "Completed", store.logs(job["id"]))
                files = [store.file(job["id"], entry["name"]) for entry in store.files(job["id"])]
                self.assertEqual(len(files), 3)
                # No pink fallback or a frozen first frame: the texture changes.
                self.assertIn("RENDASH_MEDIA_PIXELS_OK", self.run_blender(ROOT / "tests/blender_media_pixels.py", *files))
            finally:
                store.stop()

    def test_sequence_texture_and_unused_missing_images(self):
        self.check_texture_media("SEQUENCE")

    def test_movie_texture_and_unused_missing_images(self):
        self.check_texture_media("MOVIE")

    def test_missing_middle_sequence_frame_is_actionable(self):
        with tempfile.TemporaryDirectory(prefix="rendash-gap-") as directory:
            root = Path(directory)
            self.run_blender(ROOT / "tests/blender_media_fixture.py", root, "SEQUENCE")
            (root / "original media/sticker_0002.png").unlink()
            result = subprocess.run([BLENDER, "--background", "--factory-startup", "--disable-autoexec",
                                     "--python-exit-code", "20", "--python", str(ROOT / "addon/rendash/scripts/prepare.py"),
                                     "--", str(root / "staging/snapshot.blend"), str(root / "bad.zip")],
                                    capture_output=True, text=True, timeout=240)
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("missing frame 2", result.stdout)
            self.assertFalse((root / "bad.zip").exists())

    def test_missing_last_required_sequence_frame_is_actionable(self):
        with tempfile.TemporaryDirectory(prefix="rendash-tail-") as directory:
            root = Path(directory)
            self.run_blender(ROOT / "tests/blender_media_fixture.py", root, "SEQUENCE")
            (root / "original media/sticker_0003.png").unlink()
            result = subprocess.run([BLENDER, "--background", "--factory-startup", "--disable-autoexec",
                                     "--python-exit-code", "20", "--python", str(ROOT / "addon/rendash/scripts/prepare.py"),
                                     "--", str(root / "staging/snapshot.blend"), str(root / "bad.zip"),
                                     json.dumps({"kind": "ANIMATION", "frame_start": 1, "frame_end": 3})],
                                    capture_output=True, text=True, timeout=240)
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("sticker_0003.png for render frame 3", result.stdout)
            self.assertFalse((root / "bad.zip").exists())

    def test_appended_smooth_by_angle_keeps_nodes_and_renders_without_source_library(self):
        with tempfile.TemporaryDirectory(prefix="rendash-asset-") as directory:
            root = Path(directory)
            self.run_blender(ROOT / "tests/blender_asset_fixture.py", root)
            before = (root / "original.blend").read_bytes()
            archive = root / "package.zip"
            self.run_blender(ROOT / "addon/rendash/scripts/prepare.py", root / "staging/snapshot.blend", archive)
            self.assertEqual((root / "original.blend").read_bytes(), before)
            self.assertIn("RENDASH_ASSET_CHECK_OK", self.run_blender(ROOT / "tests/blender_asset_check.py", root / "staging/project.blend"))
            config = Config(BLENDER, str(root / "node"), "a" * 43)
            store = JobStore(config)
            try:
                job = store.create({"device": "CPU"})
                blob = archive.read_bytes()
                store.receive(job["id"], io.BytesIO(blob), len(blob), hashlib.sha256(blob).hexdigest())
                store.commit(job["id"])
                store.unpack(job["id"])
                store.render(job["id"])
                self.assertEqual(store.get(job["id"])["status"], "Completed", store.logs(job["id"]))
                self.assertEqual(len(store.files(job["id"])), 1)
            finally:
                store.stop()

    def test_actual_linked_geometry_library_is_still_rejected(self):
        with tempfile.TemporaryDirectory(prefix="rendash-linked-") as directory:
            root = Path(directory)
            self.run_blender(ROOT / "tests/blender_asset_fixture.py", root, "LINKED")
            result = subprocess.run([BLENDER, "--background", "--factory-startup", "--disable-autoexec",
                                     "--python-exit-code", "20", "--python", str(ROOT / "addon/rendash/scripts/prepare.py"),
                                     "--", str(root / "staging/snapshot.blend"), str(root / "bad.zip")],
                                    capture_output=True, text=True, timeout=240)
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("Linked libraries are not supported", result.stdout)
            self.assertFalse((root / "bad.zip").exists())


if __name__ == "__main__":
    unittest.main()
