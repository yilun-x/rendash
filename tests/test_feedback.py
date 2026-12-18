import importlib
from pathlib import Path
import sys
import tempfile
import types
import unittest
import zipfile
from unittest.mock import Mock, patch

# Load bpy-free add-on modules without executing the bpy package entrypoint.
package = types.ModuleType("rendash_protocol")
package.__path__ = [str(Path(__file__).resolve().parents[1] / "addon/rendash")]
sys.modules[package.__name__] = package
feedback = importlib.import_module("rendash_protocol.feedback")
workflow = importlib.import_module("rendash_protocol.submission")


class FeedbackTests(unittest.TestCase):
    def test_rate_eta_and_throttle_are_based_on_actual_bytes(self):
        clock = Mock(return_value=0)
        events = []
        transfer = feedback.TransferFeedback("UPLOADING", "Upload", 1000, events.append, clock=clock)
        self.assertIsNone(events[0]["remaining"])
        clock.return_value = 0.1
        transfer.update(100)
        self.assertEqual(len(events), 1)
        clock.return_value = 2
        transfer.update(400)
        self.assertEqual(events[-1]["rate"], 200)
        self.assertEqual(events[-1]["remaining"], 3)
        self.assertEqual(events[-1]["fraction"], 0.4)
        clock.return_value = 2.01
        transfer.update(1000)
        self.assertEqual(events[-1]["fraction"], 1)
        self.assertEqual(events[-1]["remaining"], 0)

    def test_animation_sample_progress_is_relative_to_the_entire_job(self):
        progress, label, _ = feedback.render_feedback({"status": "Rendering", "kind": "ANIMATION",
            "current_frame": 13, "detail": "Sample 32/64", "saved_frames": 1, "total_frames": 4})
        self.assertEqual(progress, 0.375)
        self.assertIn("frame 13", label)

    def test_render_feedback_uses_blenders_samples_and_frame_estimate(self):
        result = feedback.render_feedback({"status": "Rendering", "kind": "STILL", "progress": 0,
                                           "detail": "Time:00:02.50 | Remaining: 00:00.65 | Sample 144/256"})
        self.assertEqual(result[0], 144 / 256)
        self.assertIn("current frame", result[2])
        self.assertIsNone(feedback.render_feedback({"status": "Rendering", "kind": "STILL", "detail": "Starting Blender"})[0])


class ConfirmationTests(unittest.TestCase):
    def test_incompatible_node_blocks_an_upload_before_preparing_the_scene(self):
        client = Mock()
        client.request.return_value = {"api_version": 1, "blender_version": "4.4.3"}
        with patch.object(workflow, "prepare_project") as prepare:
            with self.assertRaisesRegex(workflow.ClientError, "select Blender 5.3 or newer"):
                workflow.submit_snapshot(client, "blender", "snapshot.blend", {"blender_version": "5.3.0"},
                                         lambda _: None, lambda: False)
        prepare.assert_not_called()
        client.upload.assert_not_called()

    def test_pairing_code_roundtrip_and_invalid_code(self):
        from urllib.parse import quote
        token = "test-token " * 4
        code = f"rendash://{quote(token, safe='')}@192.168.1.10:9486"
        parse = importlib.import_module("rendash_protocol.client").parse_pairing_code
        self.assertEqual(parse(code), ("192.168.1.10", 9486, token))
        with self.assertRaisesRegex(workflow.ClientError, "Copy the full pairing code"):
            parse("rendash://missing-port")

    def test_external_media_requires_a_capable_node_before_task_creation(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            client = Mock()
            client.request.return_value = {"api_version": 1, "max_upload_bytes": 1000}
            def prepare(*_):
                with zipfile.ZipFile(root / "project.zip", "w") as archive:
                    archive.writestr("manifest.json", '{"schema":2,"assets":[]}')
            with patch.object(workflow, "prepare_project", side_effect=prepare):
                with self.assertRaisesRegex(workflow.ClientError, "Update the Windows"):
                    workflow.submit_snapshot(client, "blender", root / "snapshot.blend", {}, lambda _: None, lambda: False)
            self.assertEqual(client.request.call_count, 1)
            client.upload.assert_not_called()

    def run_workflow(self, committed, readback_fails=False, upload_fails=False):
        with tempfile.TemporaryDirectory() as directory:
            snapshot = Path(directory) / "snapshot.blend"
            client = Mock()
            job = {"id": "a" * 32, "committed": committed, "status": "Queued" if committed else "Preparing"}
            def request(method, path, body=None):
                if path == "health":
                    return {"api_version": 1, "max_upload_bytes": 1000}
                if path == "jobs":
                    return {"id": job["id"]}
                if path.endswith("/commit"):
                    raise workflow.ClientError("Lost HTTP response")
                if path == "jobs/" + job["id"]:
                    if readback_fails:
                        raise workflow.ClientError("Offline")
                    return job
                return {}
            client.request.side_effect = request
            if upload_fails:
                client.upload.side_effect = workflow.ClientError("Upload disconnected")
            def prepare(*_):
                with zipfile.ZipFile(Path(directory) / "project.zip", "w") as archive:
                    archive.writestr("manifest.json", '{"schema":1}')
            with patch.object(workflow, "prepare_project", side_effect=prepare):
                try:
                    result = workflow.submit_snapshot(client, "blender", snapshot, {}, lambda _: None, lambda: False)
                except Exception as exc:
                    return client, exc
                return client, result

    def test_lost_commit_response_is_confirmed_by_readback(self):
        client, result = self.run_workflow(committed=True)
        self.assertIsInstance(result, dict)
        self.assertTrue(result["committed"])
        self.assertFalse(any(c.args[1].endswith("/cancel") for c in client.request.call_args_list))

    def test_unconfirmed_commit_does_not_claim_failure_or_cancel_a_possible_render(self):
        client, result = self.run_workflow(committed=False, readback_fails=True)
        self.assertIsInstance(result, workflow.SubmissionUnconfirmed)
        self.assertIn("Refresh Jobs", str(result))
        self.assertFalse(any(c.args[1].endswith("/cancel") for c in client.request.call_args_list))

    def test_upload_failure_never_cancels_uncommitted_job(self):
        client, result = self.run_workflow(committed=False, upload_fails=True)
        self.assertIsInstance(result, workflow.ClientError)
        self.assertFalse(any(c.args[1].endswith("/cancel") for c in client.request.call_args_list))


if __name__ == "__main__":
    unittest.main()
