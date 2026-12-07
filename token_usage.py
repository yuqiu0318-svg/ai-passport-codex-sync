"""Prepare account totals and recent Token counts for the Passport."""

import datetime as dt
import json
import os
import struct
from pathlib import Path

TOKEN_WIRE = struct.Struct("<BBhIQQQ")
TOKEN_UNAVAILABLE = (1 << 64) - 1


def count(value):
    return value if type(value) is int and 0 <= value < TOKEN_UNAVAILABLE else None


def reported_periods(buckets, today, monday):
    if not isinstance(buckets, list):
        return None
    days = {}
    for row in buckets:
        if not isinstance(row, dict):
            continue
        try:
            day = dt.date.fromisoformat(row.get("startDate") or "")
        except (TypeError, ValueError):
            continue
        tokens = count(row.get("tokens"))
        if tokens is not None and monday <= day <= today:
            days[day] = tokens
    # The account feed can lag. A missing current bucket is not a reliable zero.
    if today in days:
        return sum(days.values()), days[today]
    return None


def recent_local_usage(codex_home, now, monday):
    start = dt.datetime.combine(monday, dt.time.min, now.tzinfo).timestamp()
    week = today = 0
    found_counter = False
    seen = set()
    for directory in ("sessions", "archived_sessions"):
        for path in (codex_home / directory).rglob("rollout-*.jsonl"):
            try:
                if path.stat().st_mtime < start:
                    continue
                with path.open("rb") as stream:
                    previous = None
                    for line in stream:
                        if b'"token_count"' not in line:
                            continue
                        try:
                            row = json.loads(line)
                            payload = row.get("payload") or {}
                            if row.get("type") != "event_msg" or payload.get("type") != "token_count":
                                continue
                            info = payload.get("info") or {}
                            total = count((info.get("total_token_usage") or {}).get("total_tokens"))
                            if total is None:
                                continue
                            stamp = dt.datetime.fromisoformat(row["timestamp"])
                            if stamp.tzinfo is None:
                                continue
                            day = stamp.astimezone(now.tzinfo).date()
                        except (AttributeError, KeyError, TypeError, ValueError):
                            continue
                        found_counter = True
                        # Repeated rate-limit events have the same cumulative
                        # count. On a new/reset counter, only use its last event.
                        if previous is not None and total >= previous:
                            used = total - previous
                        else:
                            last = count((info.get("last_token_usage") or {}).get("total_tokens"))
                            used = min(total, last) if last is not None else 0
                        previous = total
                        if not used or not monday <= day <= now.date():
                            continue
                        event_key = (stamp, total, used)
                        if event_key in seen:
                            continue
                        seen.add(event_key)
                        week += used
                        if day == now.date():
                            today += used
            except OSError:
                continue
    return (week, today) if found_counter else (None, None)


def encode_token_snapshot(account, now):
    account = account or {}
    today = now.date()
    monday = today - dt.timedelta(days=today.weekday())
    lifetime = count((account.get("summary") or {}).get("lifetimeTokens"))
    periods = reported_periods(account.get("dailyUsageBuckets"), today, monday)
    local_periods = periods is None
    if local_periods:
        codex_home = Path(os.environ.get("CODEX_HOME") or (Path.home() / ".codex"))
        periods = recent_local_usage(codex_home, now, monday)
    week, day = periods
    offset = int(now.utcoffset().total_seconds() / 60)
    values = tuple(value if count(value) is not None else TOKEN_UNAVAILABLE
                   for value in (lifetime, week, day))
    return TOKEN_WIRE.pack(1, local_periods, offset, int(now.timestamp()), *values)
