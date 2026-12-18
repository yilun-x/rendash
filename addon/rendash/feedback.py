"""Measurable transfer feedback and display formatting, independent of bpy."""
import re
import time


def size_text(value):
    value = float(value)
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if value < 1024 or unit == "TB":
            return ("%.0f %s" if unit == "B" else "%.1f %s") % (value, unit)
        value /= 1024


def duration_text(seconds):
    seconds = max(0, int(seconds))
    if seconds < 60:
        return "%ds" % seconds
    if seconds < 3600:
        return "%dm %02ds" % divmod(seconds, 60)
    return "%dh %02dm" % (seconds // 3600, seconds % 3600 // 60)


class TransferFeedback:
    def __init__(self, stage, title, total, callback, clock=time.monotonic, initial=0):
        self.stage, self.title, self.total = stage, title, total
        self.callback, self.clock = callback, clock
        self.started = self.last = clock()
        self.initial = initial
        self.update(initial, force=True)

    def update(self, done, force=False):
        now = self.clock()
        if not force and done < self.total and now - self.last < 0.2:
            return
        elapsed = max(0, now - self.started)
        rate = (done - self.initial) / elapsed if elapsed >= 0.5 else 0
        self.callback({"stage": self.stage, "title": self.title,
                       "fraction": min(1, done / self.total) if self.total else 0,
                       "bytes_done": done, "bytes_total": self.total, "rate": rate,
                       "remaining": (self.total - done) / rate if rate else None})
        self.last = now


def render_feedback(job):
    """Samples/Remaining in Blender's own log refer to the current frame/layer."""
    detail = job.get("detail", "")
    samples = re.search(r"\bSample (\d+)/(\d+)", detail)
    remaining = re.search(r"\bRemaining:\s*([\d:.]+)", detail)
    if job["status"] == "Rendering" and job.get("kind") == "ANIMATION" and job.get("total_frames"):
        total = job["total_frames"]
        saved = job.get("saved_frames", 0)
        partial = min(1, int(samples[1]) / int(samples[2])) if samples and int(samples[2]) else 0
        factor = min(1, (saved + partial) / total)
        label = "Rendering frame %s" % job["current_frame"] if "current_frame" in job else "Starting render"
        return factor, f"{label} · {int(factor * 100)}%", ""
    if samples and int(samples[2]) > 0 and job["status"] == "Rendering":
        return (min(1, int(samples[1]) / int(samples[2])),
                "Current samples: %s / %s" % samples.groups(),
                "Blender estimate (current frame): " + remaining[1] if remaining else "")
    if job["status"] == "Rendering" and job.get("kind") == "STILL":
        return None, "Preparing scene or finishing image…", "Render time depends on the scene."
    return job.get("progress", 0), "Completed frames: %d%%" % (100 * job.get("progress", 0)), ""
