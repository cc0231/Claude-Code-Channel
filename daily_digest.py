import logging
import time
from collections.abc import Callable
from datetime import date, datetime, timedelta
from datetime import time as clock_time
from pathlib import Path

CHECK_INTERVAL_SECONDS = 60
RETRY_DELAY = timedelta(minutes=30)
MAX_ATTEMPTS_PER_DAY = 3

logger = logging.getLogger(__name__)


def is_due(now: datetime, last_sent: date | None, send_time: clock_time) -> bool:
    return now.time() >= send_time and last_sent != now.date()


def load_last_sent(state_file: Path) -> date | None:
    try:
        return date.fromisoformat(state_file.read_text(encoding="utf-8").strip())
    except (FileNotFoundError, ValueError):
        return None


def save_last_sent(state_file: Path, sent_on: date) -> None:
    state_file.parent.mkdir(parents=True, exist_ok=True)
    state_file.write_text(sent_on.isoformat(), encoding="utf-8")


def split_markdown(text: str, limit: int = 11000) -> list[str]:
    chunks = []
    current = ""
    for paragraph in text.strip().split("\n\n"):
        candidate = f"{current}\n\n{paragraph}" if current else paragraph
        if len(candidate) <= limit:
            current = candidate
            continue
        if current:
            chunks.append(current)
        while len(paragraph) > limit:
            chunks.append(paragraph[:limit])
            paragraph = paragraph[limit:]
        current = paragraph
    if current:
        chunks.append(current)
    return chunks


class DigestScheduler:
    def __init__(self, send: Callable[[], None], send_time: clock_time, state_file: Path):
        self.send = send
        self.send_time = send_time
        self.state_file = state_file
        self.last_sent = load_last_sent(state_file)
        self.attempt_date: date | None = None
        self.attempts = 0
        self.retry_at: datetime | None = None

    def tick(self, now: datetime) -> None:
        if self.attempt_date != now.date():
            self.attempt_date = now.date()
            self.attempts = 0
            self.retry_at = None
        if not is_due(now, self.last_sent, self.send_time) or self.attempts >= MAX_ATTEMPTS_PER_DAY:
            return
        if self.retry_at and now < self.retry_at:
            return

        self.attempts += 1
        try:
            self.send()
        except Exception:
            logger.exception("Daily message failed (attempt %s of %s)", self.attempts, MAX_ATTEMPTS_PER_DAY)
            self.retry_at = now + RETRY_DELAY
            return
        self.last_sent = now.date()
        save_last_sent(self.state_file, self.last_sent)

    def run_forever(self) -> None:
        while True:
            try:
                self.tick(datetime.now())
            except Exception:
                logger.exception("Daily message check failed")
            time.sleep(CHECK_INTERVAL_SECONDS)
