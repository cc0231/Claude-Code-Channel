from datetime import date, datetime, time, timedelta

from daily_digest import (
    MAX_ATTEMPTS_PER_DAY,
    RETRY_DELAY,
    DigestScheduler,
    is_due,
    load_last_sent,
    save_last_sent,
    split_markdown,
)

SEND_TIME = time(7, 0)
TODAY = date(2026, 12, 21)
SEVEN = datetime(2026, 12, 21, 7, 0)


class FakeSender:
    def __init__(self, failures=0):
        self.calls = 0
        self.failures = failures

    def __call__(self):
        self.calls += 1
        if self.calls <= self.failures:
            raise RuntimeError("send failed")


def test_not_due_before_send_time():
    assert not is_due(SEVEN - timedelta(minutes=1), None, SEND_TIME)


def test_due_at_send_time_and_later_the_same_day():
    assert is_due(SEVEN, TODAY - timedelta(days=1), SEND_TIME)
    assert is_due(SEVEN + timedelta(hours=9), None, SEND_TIME)


def test_not_due_when_already_sent_today():
    assert not is_due(SEVEN + timedelta(hours=1), TODAY, SEND_TIME)


def test_last_sent_round_trip(tmp_path):
    state_file = tmp_path / "logs" / "last_digest.txt"
    assert load_last_sent(state_file) is None
    save_last_sent(state_file, TODAY)
    assert load_last_sent(state_file) == TODAY


def test_corrupt_state_is_ignored(tmp_path):
    state_file = tmp_path / "last_digest.txt"
    state_file.write_text("not a date", encoding="utf-8")
    assert load_last_sent(state_file) is None


def test_sends_once_per_day_even_after_restart(tmp_path):
    state_file = tmp_path / "last_digest.txt"
    sender = FakeSender()
    scheduler = DigestScheduler(sender, SEND_TIME, state_file)
    scheduler.tick(SEVEN)
    scheduler.tick(SEVEN + timedelta(minutes=1))
    DigestScheduler(sender, SEND_TIME, state_file).tick(SEVEN + timedelta(hours=2))
    assert sender.calls == 1
    scheduler.tick(SEVEN + timedelta(days=1))
    assert sender.calls == 2


def test_failure_waits_before_retrying(tmp_path):
    state_file = tmp_path / "last_digest.txt"
    sender = FakeSender(failures=1)
    scheduler = DigestScheduler(sender, SEND_TIME, state_file)
    scheduler.tick(SEVEN)
    assert load_last_sent(state_file) is None
    scheduler.tick(SEVEN + RETRY_DELAY - timedelta(minutes=1))
    assert sender.calls == 1
    scheduler.tick(SEVEN + RETRY_DELAY)
    assert sender.calls == 2
    assert load_last_sent(state_file) == TODAY


def test_retry_limit_resets_the_next_day(tmp_path):
    sender = FakeSender(failures=100)
    scheduler = DigestScheduler(sender, SEND_TIME, tmp_path / "last_digest.txt")
    for hour in range(12):
        scheduler.tick(SEVEN + timedelta(hours=hour))
    assert sender.calls == MAX_ATTEMPTS_PER_DAY
    scheduler.tick(SEVEN + timedelta(days=1))
    assert sender.calls == MAX_ATTEMPTS_PER_DAY + 1


def test_short_text_is_one_chunk():
    assert split_markdown("a\n\nb") == ["a\n\nb"]


def test_split_keeps_paragraphs_whole():
    assert split_markdown("aaaa\n\nbbbb\n\ncccc", limit=10) == ["aaaa\n\nbbbb", "cccc"]


def test_oversize_paragraph_is_hard_split():
    chunks = split_markdown("intro\n\n" + "x" * 25, limit=10)
    assert chunks == ["intro", "x" * 10, "x" * 10, "x" * 5]


def test_empty_text_has_no_chunks():
    assert split_markdown("  \n") == []
