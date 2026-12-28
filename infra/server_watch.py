#!/usr/bin/env python3
"""Runs on the server every 5 minutes: tells CloudWatch whether the reader works and how full the
disks are, and copies the new log lines there. `--dry-run` prints instead of sending.

Everything stays inside CloudWatch's free allowance, because this is the only sender:
- 2 custom metrics of the 10 free ones;
- at most LIMIT bytes of logs a run, under 2 GB in the longest month, of the 5 GB free. When a
  program writes more than that, the newest lines are sent; all of them are still in the journal here.

The alarms are in stack.py. If this script fails, its metrics stop, and that is an alarm too.
"""
import json
import re
import shutil
import subprocess
import sys
import urllib.request
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

GROUP = "/tech-reader"
CONTAINERS = {"reader-web-1": "web", "reader-worker-1": "worker"}
LIMIT = 200_000                                              # bytes a run, counted as AWS does
PER_LINE = 26                                                # what AWS adds to each line
LINES = 5000
KEEP_DAYS = 21                                               # CloudWatch itself only offers 14 or 30
CURSOR = Path("/var/lib/reader-watch/cursor")
HEALTH_CHECK = re.compile(r'127\.0\.0\.1:\d+ - "GET /api/counts HTTP/1\.1" 200')   # docker's own, every minute


def healthy() -> bool:
    try:
        with urllib.request.urlopen("http://127.0.0.1:8000/api/counts", timeout=10) as r:
            json.load(r)
        states = subprocess.run(["docker", "inspect", "-f", "{{.State.Status}}", *CONTAINERS],
                                capture_output=True, text=True, check=True, timeout=30).stdout.split()
        return states == ["running"] * len(CONTAINERS)
    except (OSError, ValueError, subprocess.SubprocessError):
        return False


def disk_used() -> float:
    """Percent, of the fuller disk."""
    disks = [shutil.disk_usage(p) for p in ("/", "/data")]
    return max(100 * d.used / (d.used + d.free) for d in disks)


def journal(cursor: str) -> list[dict]:
    since = ["--after-cursor", cursor] if cursor else ["--since", "-1h"]
    out = subprocess.run(["journalctl", "-q", "-o", "json", "-n", str(LINES), *since,
                          *(f"CONTAINER_NAME={c}" for c in CONTAINERS)],
                         capture_output=True, check=True, timeout=60).stdout
    return [json.loads(line) for line in out.splitlines()]


def pick(entries: list[dict], now: datetime) -> dict[str, list[dict]]:
    """The newest lines that fit, oldest first, for each program."""
    oldest = (now - timedelta(hours=23)).timestamp() * 1000   # AWS refuses a batch that spans a day
    picked: dict[str, list[dict]] = {}
    size, cut = 0, len(entries) >= LINES
    for e in reversed(entries):
        text = e.get("MESSAGE") or ""
        if isinstance(text, list):                           # how journald shows bytes that are not text
            text = bytes(text).decode(errors="replace")
        text = text.rstrip().encode()[:8000].decode(errors="ignore")
        at = int(e["__REALTIME_TIMESTAMP"]) // 1000
        if not text or at < oldest or HEALTH_CHECK.search(text):
            continue
        size += len(text.encode()) + PER_LINE
        if size > LIMIT:
            cut = True
            break
        picked.setdefault(CONTAINERS[e["CONTAINER_NAME"]], []).append({"timestamp": at, "message": text})
    if cut:
        print("More log lines than are sent; the older ones are only in the journal")
    return {name: sorted(events, key=lambda e: e["timestamp"]) for name, events in picked.items()}


def send(logs, name: str, events: list[dict], today: date) -> None:
    """One stream a day for each program, so that old days can be deleted."""
    where = {"logGroupName": GROUP, "logStreamName": f"{name}-{today}"}
    try:
        logs.put_log_events(**where, logEvents=events)
    except logs.exceptions.ResourceNotFoundException:
        logs.create_log_stream(**where)
        logs.put_log_events(**where, logEvents=events)
        delete_old(logs, today)


def delete_old(logs, today: date) -> None:
    for page in logs.get_paginator("describe_log_streams").paginate(logGroupName=GROUP):
        for stream in page["logStreams"]:
            day = date.fromisoformat(stream["logStreamName"][-10:])
            if day < today - timedelta(days=KEEP_DAYS):
                logs.delete_log_stream(logGroupName=GROUP, logStreamName=stream["logStreamName"])


def main(dry: bool) -> None:
    now = datetime.now(timezone.utc)
    ok, disk = healthy(), disk_used()
    entries = journal(CURSOR.read_text() if CURSOR.exists() else "")
    logs = pick(entries, now)
    if dry:
        print(json.dumps({"healthy": ok, "disk": round(disk, 1), "lines": {k: len(v) for k, v in logs.items()}}))
        return
    import boto3
    boto3.client("cloudwatch", "us-west-2").put_metric_data(Namespace="TechReader", MetricData=[
        {"MetricName": "Healthy", "Value": int(ok)}, {"MetricName": "DiskUsed", "Value": disk, "Unit": "Percent"}])
    client = boto3.client("logs", "us-west-2")
    for name, events in logs.items():
        send(client, name, events, now.date())
    if entries:
        CURSOR.parent.mkdir(exist_ok=True)
        CURSOR.write_text(entries[-1]["__CURSOR"])


if __name__ == "__main__":
    main("--dry-run" in sys.argv)
