import hashlib
import http.client
import ipaddress
import importlib.util
import io
import json
import socket
import tempfile
import threading
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch

from rendash_node.api import Server
from rendash_node.config import Config
from rendash_node.jobs import JobError, JobStore, validate_options

CLIENT_PATH = Path(__file__).resolve().parents[1] / "addon/rendash/client.py"
SPEC = importlib.util.spec_from_file_location("rendash_client", CLIENT_PATH)
CLIENT = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(CLIENT)


def package(project=b"BLENDER-v440" + b"x" * 1024, members=None):
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        if members is not None:
            for name, data in members:
                archive.writestr(name, data)
        else:
            archive.writestr("project.blend", project)
            archive.writestr("manifest.json", json.dumps({"schema": 1}))
    return buffer.getvalue()


class StoreTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="rendash-test-")
        self.config = Config("unused", self.temp.name, "t" * 43)
        self.store = JobStore(self.config)

    def tearDown(self):
        self.store.stop()
        self.temp.cleanup()

    def upload(self, job, blob=None):
        blob = package() if blob is None else blob
        self.store.receive(job["id"], io.BytesIO(blob), len(blob), hashlib.sha256(blob).hexdigest())

    def test_upload_needs_explicit_commit_and_commit_is_idempotent(self):
        job = self.store.create({"name": "Hello"})
        with self.assertRaises(JobError):
            self.store.commit(job["id"])
        self.upload(job)
        self.assertEqual(self.store.get(job["id"])["status"], "Preparing")
        self.assertEqual(self.store.commit(job["id"])["status"], "Queued")
        self.assertEqual(self.store.commit(job["id"])["status"], "Queued")
        with self.assertRaises(JobError):
            self.upload(job)

    def test_checksum_failure_does_not_publish_partial_data(self):
        job = self.store.create({})
        blob = package()
        with self.assertRaisesRegex(JobError, "checksum"):
            self.store.receive(job["id"], io.BytesIO(blob), len(blob), "0" * 64)
        self.assertFalse(self.store.get(job["id"])["uploaded"])
        self.assertFalse((self.store.directory(job["id"]) / "upload.part").exists())
        self.upload(job)
        self.assertTrue(self.store.get(job["id"])["uploaded"])

    def test_truncated_upload_is_retryable(self):
        job = self.store.create({})
        with self.assertRaisesRegex(JobError, "disconnected"):
            self.store.receive(job["id"], io.BytesIO(b"short"), 100, "0" * 64)
        self.upload(job)
        self.assertTrue(self.store.get(job["id"])["uploaded"])

    def test_upload_limit_is_enforced(self):
        job = self.store.create({})
        with self.assertRaises(JobError) as error:
            self.store.receive(job["id"], io.BytesIO(), self.config.max_upload_bytes + 1, "0" * 64)
        self.assertEqual(error.exception.status, 413)

    def test_archive_whitelist_rejects_traversal_duplicates_and_extra_files(self):
        for name in ("../outside", "/absolute", "a\\b", "project.blend"):
            with self.subTest(name=name):
                job = self.store.create({})
                blob = package(members=[("project.blend", b"BLENDER-v440xxx"), ("manifest.json", b'{"schema":1}'), (name, b"bad")])
                self.upload(job, blob)
                with self.assertRaisesRegex(JobError, "only project"):
                    self.store.unpack(job["id"])
        self.assertFalse((Path(self.temp.name) / "outside").exists())

    def test_zip_bomb_size_is_checked_before_extracting(self):
        job = self.store.create({})
        self.upload(job)
        self.config.max_project_bytes = 10
        with self.assertRaisesRegex(JobError, "size limit"):
            self.store.unpack(job["id"])

    def test_invalid_project_and_manifest(self):
        for blob in (b"not-a-zip", package(b"not Blender data"),
                     package(members=[("project.blend", b"BLENDER-v440xxx"), ("manifest.json", b'{"schema":99}')])):
            job = self.store.create({})
            self.upload(job, blob)
            with self.assertRaises(JobError):
                self.store.unpack(job["id"])

    def test_successful_unpack(self):
        job = self.store.create({})
        self.upload(job)
        self.store.unpack(job["id"])
        self.assertTrue((self.store.directory(job["id"]) / "project.blend").is_file())
        self.assertFalse((self.store.directory(job["id"]) / "project.zip").exists())

    def media_package(self, name="assets/image000000/frame0001.png", digest=None, extra=()):
        data = b"texture bytes"
        manifest = {"schema": 2, "assets": [{"path": name, "size": len(data),
                    "sha256": digest or hashlib.sha256(data).hexdigest()}]}
        return package(members=[("project.blend", b"BLENDER-v440xxx"),
                                ("manifest.json", json.dumps(manifest)), (name, data), *extra])

    def test_declared_texture_is_verified_and_extracted(self):
        job = self.store.create({})
        self.upload(job, self.media_package())
        self.store.unpack(job["id"])
        folder = self.store.directory(job["id"])
        self.assertEqual((folder / "assets/image000000/frame0001.png").read_bytes(), b"texture bytes")
        self.assertEqual(json.loads((folder / "resources.json").read_text())["schema"], 2)

    def test_media_paths_undeclared_files_duplicates_and_checksums_are_rejected(self):
        invalid = [self.media_package(name) for name in (
            "../escape", "assets/../options.json", "assets/image000000/C:movie.mp4",
            "assets/image000000/frame0001.png:stream", "assets\\image000000\\movie.mp4",
            "assets/image000000/CON", "assets/image000000/movie.mp4/evil")]
        invalid += [self.media_package(digest="0" * 64),
                    self.media_package(extra=[("assets/image000001/movie.mp4", b"undeclared")]),
                    self.media_package(extra=[("assets/image000000/frame0001.png", b"duplicate")])]
        for blob in invalid:
            job = self.store.create({})
            self.upload(job, blob)
            with self.assertRaises(JobError):
                self.store.unpack(job["id"])
            self.assertFalse((self.store.directory(job["id"]) / "project.blend").exists())
            self.assertFalse((self.store.directory(job["id"]) / "assets").exists())

    def test_media_symlinks_and_size_mismatches_are_rejected(self):
        for symlink in (True, False):
            blob = io.BytesIO(self.media_package())
            with zipfile.ZipFile(blob) as original:
                entries = [(i, original.read(i)) for i in original.infolist()]
            changed = io.BytesIO()
            with zipfile.ZipFile(changed, "w") as archive:
                for info, data in entries:
                    if info.filename.startswith("assets/"):
                        if symlink:
                            info.external_attr = 0o120777 << 16
                        else:
                            data += b"changed"
                    archive.writestr(info, data)
            job = self.store.create({})
            self.upload(job, changed.getvalue())
            with self.assertRaises(JobError):
                self.store.unpack(job["id"])

    def test_download_traversal_and_symlinks_are_blocked(self):
        job = self.store.create({})
        self.store.update(job["id"], status="Completed")
        output = self.store.directory(job["id"]) / "output"
        (output / "image.png").write_bytes(b"image")
        for name in ("../job.json", "..", "a/b", "a\\b", "C:boot.ini", "bad\x00"):
            with self.assertRaises(JobError):
                self.store.file(job["id"], name)
        try:
            (output / "escape").symlink_to(self.store.directory(job["id"]) / "job.json")
        except OSError:
            pass
        else:
            with self.assertRaises(JobError):
                self.store.file(job["id"], "escape")
        self.assertEqual([f["name"] for f in self.store.files(job["id"])], ["image.png"])

    def test_running_output_cannot_be_downloaded(self):
        job = self.store.create({})
        self.store.update(job["id"], status="Rendering")
        (self.store.directory(job["id"]) / "output/image.png").write_bytes(b"partial")
        self.assertEqual(self.store.files(job["id"]), [])
        with self.assertRaises(JobError) as error:
            self.store.file(job["id"], "image.png")
        self.assertEqual(error.exception.status, 409)
        self.store.cancel(job["id"])
        self.assertEqual(self.store.get(job["id"])["status"], "Rendering")
        self.assertTrue(self.store.get(job["id"])["cancel_requested"])

    def test_cancelled_job_cannot_be_committed_or_resurrected(self):
        job = self.store.create({})
        self.upload(job)
        self.store.cancel(job["id"])
        self.store.update(job["id"], status="Rendering")
        self.assertEqual(self.store.get(job["id"])["status"], "Cancelled")
        with self.assertRaises(JobError):
            self.store.commit(job["id"])

    def test_restart_recovery(self):
        queued, active, uncommitted = [self.store.create({}) for _ in range(3)]
        for job in (queued, active, uncommitted):
            self.upload(job)
        self.store.commit(queued["id"])
        self.store.commit(active["id"])
        self.store.update(active["id"], status="Rendering")
        (self.store.directory(uncommitted["id"]) / "upload.part").write_bytes(b"partial")
        restored = JobStore(self.config)
        self.assertEqual(restored.get(queued["id"])["status"], "Queued")
        self.assertEqual(restored.get(active["id"])["status"], "Failed")
        self.assertIn("restarted", restored.get(active["id"])["error"])
        self.assertTrue(restored.get(uncommitted["id"])["uploaded"])
        self.assertFalse((restored.directory(uncommitted["id"]) / "upload.part").exists())

    def test_serial_queue_and_bad_package_does_not_block_next_job(self):
        bad, good = [self.store.create({}) for _ in range(2)]
        self.upload(bad, b"invalid archive")
        self.upload(good)
        for job in (bad, good):
            self.store.commit(job["id"])
        finished = threading.Event()
        def render(job_id):
            self.store.update(job_id, status="Completed")
            finished.set()
        with patch.object(self.store, "render", render):
            self.store.start()
            self.assertTrue(finished.wait(5))
        self.assertEqual(self.store.get(bad["id"])["status"], "Failed")
        self.assertEqual(self.store.get(good["id"])["status"], "Completed")

    def test_options_reject_bad_frames_and_commands(self):
        for body in ([], {"frame": True}, {"frame_step": 0}, {"frame_end": -1},
                     {"device": "run.exe"}, {"kind": "SHELL"}, {"name": " "}):
            with self.subTest(body=body), self.assertRaises(JobError):
                validate_options(body)
        options = validate_options({"command": "evil", "gpu_backend": "evil"})
        self.assertNotIn("command", options)
        self.assertNotIn("gpu_backend", options)


class APITests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="rendash-http-test-")
        self.config = Config("unused", self.temp.name, "t" * 43, port=0)
        self.store = JobStore(self.config)
        self.server = Server(self.config, self.store, {"blender_version": "test"})
        self.port = self.server.server_address[1]
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.client = CLIENT.Client("127.0.0.1", self.port, self.config.token)

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(5)
        self.store.stop()
        self.temp.cleanup()

    def raw(self, method, path, body=None, headers=None):
        connection = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        connection.request(method, path, body=body, headers=headers or {})
        response = connection.getresponse()
        status, data = response.status, response.read()
        connection.close()
        return status, data

    def test_every_endpoint_requires_authentication(self):
        for path in ("/v1/health", "/v1/jobs", "/v1/jobs/" + "a" * 32 + "/files"):
            self.assertEqual(self.raw("GET", path)[0], 401)
        with self.assertRaisesRegex(CLIENT.ClientError, "token"):
            CLIENT.Client("127.0.0.1", self.port, "wrong").request("GET", "health")

    def test_trusted_lan_marker_is_accepted_only_when_source_matches_subnet(self):
        from rendash_node.discovery import LAN_PROOF
        headers = {"Authorization": "Bearer " + LAN_PROOF}
        self.assertEqual(self.raw("GET", "/v1/health", headers=headers)[0], 401)
        self.server.lan_network = ipaddress.ip_network("192.168.0.0/24")
        self.assertEqual(self.raw("GET", "/v1/health", headers=headers)[0], 401)
        self.server.lan_network = ipaddress.ip_network("127.0.0.0/8")
        self.assertEqual(self.raw("GET", "/v1/health", headers=headers)[0], 200)
        self.assertEqual(self.raw("GET", "/v1/jobs", headers={**headers, "Origin": "http://example.test"})[0], 403)
        self.assertEqual(self.raw("GET", "/v1/jobs")[0], 401)

    def test_browser_origin_is_rejected(self):
        headers = {**self.client.headers(), "Origin": "http://malicious.test"}
        self.assertEqual(self.raw("GET", "/v1/health", headers=headers)[0], 403)

    def test_health_and_upload_commit_download_roundtrip(self):
        self.assertEqual(self.client.request("GET", "health")["api_version"], 1)
        job = self.client.request("POST", "jobs", {"name": "HTTP render"})
        archive = Path(self.temp.name) / "upload.zip"
        archive.write_bytes(package())
        feedback = []
        self.client.upload(job["id"], archive, feedback=feedback.append)
        self.assertEqual(feedback[0]["stage"], "CHECKSUM")
        uploads = [f for f in feedback if f["stage"] == "UPLOADING"]
        self.assertEqual(uploads[0]["fraction"], 0)
        self.assertEqual(uploads[-1]["bytes_done"], archive.stat().st_size)
        self.assertEqual(uploads[-1]["fraction"], 1)
        self.assertEqual(feedback[-1]["stage"], "VERIFYING")
        self.client.request("POST", "jobs/" + job["id"] + "/commit", {})
        self.store.update(job["id"], status="Completed")
        content = b"test image data\x00" * 100000
        (self.store.directory(job["id"]) / "output/frame_000001.png").write_bytes(content)
        files = self.client.request("GET", "jobs/" + job["id"] + "/files")["files"]
        self.assertEqual(files[0]["size"], len(content))
        dest = Path(self.temp.name) / "download/image.png"
        self.client.download(job["id"], files[0]["name"], dest)
        self.assertEqual(dest.read_bytes(), content)
        self.assertFalse(dest.with_suffix(".png.part").exists())
        bundle = Path(self.temp.name) / "all.zip"
        self.client.download(job["id"], None, bundle)
        with zipfile.ZipFile(bundle) as z:
            self.assertEqual(z.read(files[0]["name"]), content)

    def test_malformed_json_and_invalid_paths(self):
        headers = self.client.headers()
        self.assertEqual(self.raw("POST", "/v1/jobs", b"{", headers)[0], 400)
        self.assertEqual(self.raw("GET", "/v1/health?token=oops", headers=headers)[0], 400)
        job = self.client.request("POST", "jobs", {})
        route = "/v1/jobs/" + job["id"] + "/files/..%2fjob.json"
        self.assertEqual(self.raw("GET", route, headers=headers)[0], 400)

    def test_oversize_control_body_and_upload(self):
        headers = self.client.headers()
        self.assertEqual(self.raw("POST", "/v1/jobs", b" " * 17000, headers)[0], 413)
        job = self.client.request("POST", "jobs", {})
        self.config.max_upload_bytes = 10
        self.assertEqual(self.raw("PUT", "/v1/jobs/" + job["id"] + "/upload", b"x" * 11, headers)[0], 413)

    def test_public_endpoint_and_unsafe_download_name_rejected(self):
        with self.assertRaisesRegex(CLIENT.ClientError, "Public"):
            CLIENT.Client("8.8.8.8", 9486, "token").request("GET", "health")
        with self.assertRaisesRegex(CLIENT.ClientError, "Unsafe"):
            self.client.download("a" * 32, "../secret", Path(self.temp.name) / "unsafe")


if __name__ == "__main__":
    unittest.main()
