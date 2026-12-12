"""Node shutdown is requested locally through the job storage directory."""
import json
from pathlib import Path
import uuid

from .config import atomic_json


class LocalControl:
    def __init__(self, root):
        self.path = Path(root) / "local-control.json"
        self.instance = uuid.uuid4().hex
        atomic_json(self.path, {"instance": self.instance, "stop": False})

    def stop_requested(self):
        try:
            state = json.loads(self.path.read_text(encoding="utf-8"))
            return state.get("instance") == self.instance and state.get("stop") is True
        except (OSError, ValueError, AttributeError):
            return False

    def close(self):
        self.path.unlink(missing_ok=True)


def request_stop(root):
    path = Path(root) / "local-control.json"
    state = json.loads(path.read_text(encoding="utf-8"))
    atomic_json(path, {"instance": state["instance"], "stop": True})
