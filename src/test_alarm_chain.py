"""Who tells when a part of the alarm chain itself stops: every set of stopped parts, gone through with the two real programs.

The same rule as in the TLA+ model of 2027-01-01. Prometheus (P) works the alarms out, Alertmanager (A) hands them on, the sender (N,
scripts/alert_notifier.py) writes to the phone, container-watch (C, scripts/container_watch.py) looks at the containers.
"""

import itertools
import json
from datetime import datetime, timedelta, timezone

import pytest

from src.test_container_watch import watch

import alert_notifier as notifier  # noqa: E402 - scripts/ is on the path since the line above

PARTS = {"P": "Prometheus", "A": "Alertmanager", "N": "The sender of the alarms", "C": "container-watch"}


class Answer:
    status = 200

    def __init__(self, body) -> None:
        self.body = body

    def read(self):
        return json.dumps(self.body).encode()

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


@pytest.fixture
def server(monkeypatch, tmp_path):
    """A server whose parts can be stopped; minute() lets one go by. Returns (down, phone, minute)."""
    down: set[str] = set()
    phone: list[str] = []
    at = [datetime(2027, 1, 1, 12, tzinfo=timezone.utc)]

    def urlopen(request, timeout):
        url = request if isinstance(request, str) else request.full_url
        if url.startswith(notifier.NTFY_URL):
            phone.append(json.loads(request.data)["message"])
            return Answer({})
        if ("prometheus" in url and "P" in down) or ("alertmanager" in url and "A" in down):
            raise ConnectionError("nobody there")
        return Answer({"data": {"result": [{"value": [0, str(at[0].timestamp())]}]}})

    def docker(path):
        if path.startswith("/containers/json"):
            return [{"Id": "n"}]
        if "/stats" in path:
            return {}
        return {"Name": f"/{watch.SENDER}", "State": {"Running": "N" not in down, "Health": {"Status": "healthy"}}}

    monkeypatch.setattr(notifier, "NTFY_TOPIC", "a-test-channel")
    monkeypatch.setattr(notifier.urllib.request, "urlopen", urlopen)
    monkeypatch.setattr(notifier.time, "time", lambda: at[0].timestamp())
    monkeypatch.setattr(watch, "docker_get", docker)
    monkeypatch.setattr(watch, "OUT", str(tmp_path / "containers.prom"))
    for outage in (watch.sender, *(outage for _, outage in notifier.CHAIN)):
        monkeypatch.setattr(outage, "since", None)
        monkeypatch.setattr(outage, "told", None)

    def minute():
        at[0] += timedelta(minutes=1)
        if "C" not in down:
            watch.write_once()
        elif not down & {"P", "A", "N"}:
            phone.append("container-watch: the alarm ContainerWatchStale, by the ordinary way")
        if "N" not in down:
            notifier._every_minute(at[0].date(), at[0])

    return down, phone, minute


@pytest.mark.parametrize("stopped", [x for n in range(1, 5) for x in itertools.combinations(PARTS, n)], ids="".join)
def test_no_part_of_the_alarm_chain_stops_unheard(server, stopped):
    (down, phone, minute), stopped = server, set(stopped)
    for _ in range(5):
        minute()
    assert phone == []
    down |= stopped
    for _ in range(7):
        minute()
    if {"N", "C"} <= stopped:  # the two that look at each other, both gone: then no morning message comes
        assert phone == []
    else:
        assert any(PARTS[part] in text for part in stopped for text in phone), phone


def test_a_stop_is_told_once_and_so_is_its_end(server):
    down, phone, minute = server
    down.add("A")
    for _ in range(60):
        minute()
    assert len(phone) == 1 and "Alertmanager has not answered for 5 minutes" in phone[0] and "do not reach you" in phone[0]
    down.clear()
    minute()
    assert phone[1:] == ["Alertmanager works again."]
    for _ in range(4):  # a release starts things anew: that is no news
        down.add("P")
        minute()
    down.clear()
    minute()
    assert len(phone) == 2


def test_a_morning_message_that_was_not_sent_is_tried_again(monkeypatch):
    sent = iter([False, True])
    monkeypatch.setattr(notifier, "send", lambda msg: next(sent))
    monkeypatch.setattr(notifier, "daily_summary", dict)
    monkeypatch.setattr(notifier, "CHAIN", [])
    at = datetime(2027, 1, 1, notifier.DAILY_HOUR_UTC, 0, tzinfo=timezone.utc)
    assert notifier._every_minute(None, at) is None
    assert notifier._every_minute(None, at) == at.date() == notifier._every_minute(at.date(), at)
