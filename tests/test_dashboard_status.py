from datetime import datetime, timezone
import unittest

from rendash_node.dashboard_status import render_state


class DashboardStatusTests(unittest.TestCase):
    def job(self, **updates):
        return {
            "status": "Rendering",
            "started_at": "2026-01-01T12:00:00+00:00",
            "saved_frames": 0,
            "total_frames": 1,
            **updates,
        }

    def setUp(self):
        self.now = datetime(2026, 1, 1, 12, 0, 20, tzinfo=timezone.utc)

    def test_still_uses_blender_estimate(self):
        job = self.job(detail="Time:00:20.00 Remaining:01:04.25 | Sample 16/64")
        self.assertEqual(render_state(job, self.now), (0.25, 20, 64.25))

    def test_animation_uses_observed_frame_rate_after_first_saved_frame(self):
        job = self.job(total_frames=5, saved_frames=2, detail="Rendering frame 3")
        self.assertEqual(render_state(job, self.now), (0.4, 20, 30))

    def test_final_frame_uses_its_own_estimate(self):
        job = self.job(total_frames=5, saved_frames=4, detail="Remaining:00:06.50 | Sample 2/4")
        self.assertEqual(render_state(job, self.now), (0.9, 20, 6.5))

    def test_queued_and_insufficient_data_do_not_show_estimates(self):
        self.assertEqual(render_state(self.job(status="Queued"), self.now), (None, None, None))
        first_frame = self.job(total_frames=5, detail="Remaining:00:30 | Sample 1/4")
        self.assertEqual(render_state(first_frame, self.now), (0.05, 20, None))
        self.assertEqual(render_state(self.job(status="Completed"), self.now), (1.0, None, None))

    def test_recovered_frames_do_not_inflate_speed(self):
        job=self.job(total_frames=12,saved_frames=9,resumed_saved=9)
        self.assertEqual(render_state(job,self.now),(.75,20,None))
        job['saved_frames']=10
        self.assertEqual(render_state(job,self.now)[2],40)
