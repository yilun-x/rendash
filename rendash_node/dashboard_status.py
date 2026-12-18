"""Translate node job state into dashboard progress and time estimates."""
from datetime import datetime, timezone
import math
import re


def duration(seconds):
    minutes, seconds = divmod(math.ceil(max(0, seconds)), 60)
    if minutes < 60:
        return f"{minutes}m {seconds:02d}s" if minutes else f"{seconds}s"
    hours, minutes = divmod(minutes, 60)
    return f"{hours}h {minutes:02d}m"


def render_state(job, now=None):
    """Return progress, elapsed seconds and estimated remaining seconds."""
    status = job["status"]
    saved = job.get("saved_frames", 0)
    total = job.get("total_frames") or 1
    if status == "Completed":
        return 1.0, None, None
    if status != "Rendering":
        fraction = saved / total if status in {"Failed", "Cancelled"} else None
        return fraction, None, None

    detail = job.get("detail", "")
    samples = re.search(r"\bSample (\d+)/(\d+)", detail)
    partial = min(1.0, int(samples[1]) / int(samples[2])) if samples and int(samples[2]) else 0
    progress = min(1.0, (saved + partial) / total) if saved or partial else None

    elapsed = None
    if job.get("started_at"):
        try:
            elapsed = max(0, ((now or datetime.now(timezone.utc)) -
                              datetime.fromisoformat(job["started_at"])).total_seconds())
        except (ValueError, TypeError):
            pass
    if saved >= total or job.get("cancel_requested"):
        return progress, elapsed, None
    remaining_match = re.search(r"\bRemaining:\s*(\d+(?::\d+){1,2}(?:\.\d+)?)", detail)
    frame_eta = None
    if remaining_match:
        frame_eta = 0.0
        for component in remaining_match[1].split(":"):
            frame_eta = 60 * frame_eta + float(component)
        if not math.isfinite(frame_eta):
            frame_eta = None
        elif job.get("updated_at"):
            try:
                age = ((now or datetime.now(timezone.utc)) -
                       datetime.fromisoformat(job["updated_at"])).total_seconds()
                frame_eta = frame_eta - max(0, age) if age < frame_eta else None
            except (ValueError, TypeError):
                pass

    if total - saved == 1 and frame_eta is not None:
        estimate = frame_eta
    elif total > 1 and saved > job.get('resumed_saved',0) and elapsed is not None:
        # Estimate an animation from work completed. Sample progress is a fraction of the current frame.
        completed = saved + partial - job.get('resumed_saved',0)
        estimate = elapsed / completed * (total - saved - partial)
        if frame_eta is not None:
            estimate = frame_eta + elapsed / completed * (total - saved - 1)
    else:
        estimate = None
    return progress, elapsed, estimate
