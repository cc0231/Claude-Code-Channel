import json
import logging
import os
import threading
from pathlib import Path

MAX_THREADS = 300

logger = logging.getLogger(__name__)


class SessionStore:
    def __init__(self, path: Path):
        self.path = path
        self.lock = threading.Lock()
        self.threads: dict[str, dict] = {}

    def load(self) -> int:
        try:
            threads = json.loads(self.path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            threads = {}
        except (OSError, ValueError):
            logger.exception("Could not read %s, starting without saved threads", self.path)
            threads = {}
        with self.lock:
            self.threads = threads if isinstance(threads, dict) else {}
            return len(self.threads)

    def get(self, thread_ts: str) -> dict:
        with self.lock:
            return dict(self.threads.get(thread_ts, {}))

    def put(self, thread_ts: str, info: dict) -> None:
        with self.lock:
            self.threads.pop(thread_ts, None)
            self.threads[thread_ts] = dict(info)
            for oldest in list(self.threads)[:-MAX_THREADS]:
                del self.threads[oldest]
            self._save()

    def update(self, thread_ts: str, **changes) -> None:
        with self.lock:
            if thread_ts in self.threads:
                self.threads[thread_ts].update(changes)
                self._save()

    def remove(self, thread_ts: str) -> None:
        with self.lock:
            if self.threads.pop(thread_ts, None) is not None:
                self._save()

    def claim_plan(self, thread_ts: str, new_status: str, plan_msg_ts: str | None = None) -> dict | None:
        with self.lock:
            info = self.threads.get(thread_ts)
            if not info or info.get("plan_status") != "pending":
                return None
            if plan_msg_ts is not None and info.get("plan_msg_ts") != plan_msg_ts:
                return None
            info["plan_status"] = new_status
            self._save()
            return dict(info)

    def _save(self) -> None:
        temporary = self.path.with_suffix(".tmp")
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            temporary.write_text(json.dumps(self.threads, ensure_ascii=False, indent=1), encoding="utf-8")
            os.replace(temporary, self.path)
        except OSError:
            logger.exception("Could not save %s", self.path)
