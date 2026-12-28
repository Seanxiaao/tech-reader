"""What is sent to CloudWatch, and that it stays free."""
from datetime import date, datetime, timedelta, timezone

import server_watch as watch

NOW = datetime(2027, 1, 30, 12, tzinfo=timezone.utc)


def line(text, minutes=1, container="reader-web-1"):
    at = int((NOW - timedelta(minutes=minutes)).timestamp() * 1_000_000)
    return {"MESSAGE": text, "__REALTIME_TIMESTAMP": str(at), "CONTAINER_NAME": container}


def test_lines_go_to_their_program_without_the_health_checks():
    got = watch.pick([line("a", 3), line('INFO: 127.0.0.1:5000 - "GET /api/counts HTTP/1.1" 200 OK', 2),
                      line("b", 1, "reader-worker-1"), line([104, 105], 1), line("", 1), line("old", 60 * 24)], NOW)
    assert {k: [e["message"] for e in v] for k, v in got.items()} == {"web": ["a", "hi"], "worker": ["b"]}


def test_failed_health_checks_are_kept():
    assert watch.pick([line('INFO: 127.0.0.1:5000 - "GET /api/counts HTTP/1.1" 500 Internal Server Error')], NOW)


def test_a_flood_of_logs_stays_in_the_free_allowance():
    flood = [line("é" * 9000, 2) for _ in range(watch.LINES - 1)] + [line("newest", 1)]
    events = watch.pick(flood, NOW)["web"]
    size = sum(len(e["message"].encode()) + watch.PER_LINE for e in events)
    assert events[-1]["message"] == "newest" and size <= watch.LIMIT
    runs_a_month = 31 * 24 * 12
    assert watch.LIMIT * runs_a_month < 2 * 1024**3


class Logs:
    class exceptions:
        class ResourceNotFoundException(Exception):
            pass

    def __init__(self, *streams):
        self.streams = {s: [] for s in streams}

    def put_log_events(self, logGroupName, logStreamName, logEvents):
        if logStreamName not in self.streams:
            raise self.exceptions.ResourceNotFoundException
        self.streams[logStreamName] += logEvents

    def create_log_stream(self, logGroupName, logStreamName):
        self.streams[logStreamName] = []

    def delete_log_stream(self, logGroupName, logStreamName):
        del self.streams[logStreamName]

    def get_paginator(self, _):
        return self

    def paginate(self, logGroupName):
        return [{"logStreams": [{"logStreamName": s} for s in self.streams]}]


def test_logs_are_kept_for_21_days():
    logs = Logs("web-2027-01-08", "web-2027-01-09", "worker-2026-12-01", "web-2027-01-29")
    watch.send(logs, "web", [{"timestamp": 1, "message": "x"}], date(2027, 1, 30))
    assert set(logs.streams) == {"web-2027-01-09", "web-2027-01-29", "web-2027-01-30"}
    assert logs.streams["web-2027-01-30"]
