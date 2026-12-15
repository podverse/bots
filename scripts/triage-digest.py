#!/usr/bin/env python3
"""Print one line for each new firing alert. Empty output sends nothing.

The topic URL comes from NTFY_TOPIC_URL or from TRIAGE_ENV. The cursor file is
TRIAGE_CURSOR. A copy installed under a Hermes profile's scripts directory uses
that profile's .env and cursor. Neither path is inside this repository. A heartbeat such as
Watchdog prints nothing. The newest id is saved before any line is printed.
"""

import json
import os
import re
import sys
import urllib.parse
import urllib.request
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

CHICAGO = ZoneInfo("America/Chicago")


def _defaults():
    """A copy under ~/.hermes/profiles/<name>/scripts uses that profile."""
    candidate = Path(__file__).resolve().parents[1]
    if candidate.parent.name == "profiles":
        env = candidate / ".env"
        cursor = Path.home() / ".hermes" / "jobs" / candidate.name / "ntfy-cursor.json"
        return env, cursor
    env = Path.home() / ".hermes" / "profiles" / "podverse-triage" / ".env"
    cursor = Path.home() / ".hermes" / "jobs" / "podverse-triage" / "ntfy-cursor.json"
    return env, cursor


_DEFAULT_ENV, _DEFAULT_CURSOR = _defaults()
ENV_FILE = Path(os.environ.get("TRIAGE_ENV", _DEFAULT_ENV))
CURSOR = Path(os.environ.get("TRIAGE_CURSOR", _DEFAULT_CURSOR))


def topic_url():
    raw = os.environ.get("NTFY_TOPIC_URL", "").strip()
    if raw:
        return raw
    if not ENV_FILE.exists():
        return ""
    for line in ENV_FILE.read_text().splitlines():
        if line.startswith("NTFY_TOPIC_URL="):
            return line.split("=", 1)[1].strip().strip('"').strip("'")
    return ""


def topic_base(url):
    parts = urllib.parse.urlsplit(url.strip())
    path = parts.path.rstrip("/")
    if parts.scheme != "https" or not parts.netloc or not path:
        raise ValueError("unusable")
    return urllib.parse.urlunsplit((parts.scheme, parts.netloc, path, "", ""))


def fetch_messages(base, since):
    url = base + "/json?poll=1&since=" + urllib.parse.quote(since, safe="")
    request = urllib.request.Request(url)
    with urllib.request.urlopen(request, timeout=60) as response:
        body = response.read().decode()
    messages = []
    for line in body.splitlines():
        line = line.strip()
        if line:
            messages.append(json.loads(line))
    return messages


def status_of(message, title):
    found = re.search(r"^Status:\s*(\S+)", message or "", re.M)
    if found:
        return found.group(1).lower()
    title = title or ""
    if "Resolved:" in title:
        return "resolved"
    if "Alert:" in title:
        return "firing"
    return ""


def namespace_of(text):
    dest = re.search(r"destination namespace (\S+)", text or "")
    if dest:
        return dest.group(1).strip(".,);")
    kube = re.search(r"kubectl -n (\S+)", text or "")
    if kube:
        return kube.group(1).strip(".,);")
    contained = re.search(r"\bin (\S+) last terminated", text or "")
    if contained:
        return contained.group(1).strip(".,);")
    kind = re.search(r"\b(?:CronJob|Job|Deployment|Pod|Container) (\S+?)/", text or "")
    if kind:
        return kind.group(1).strip(".,);")
    return "unknown"


def when_of(block, published):
    found = re.search(r"^Starts at:\s*(\S+)", block or "", re.M)
    moment = None
    if found:
        raw = found.group(1).replace("Z", "+00:00")
        try:
            moment = datetime.fromisoformat(raw)
        except ValueError:
            moment = None
    if moment is None and published:
        moment = datetime.fromtimestamp(int(published), tz=ZoneInfo("UTC"))
    if moment is None:
        return ""
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=ZoneInfo("UTC"))
    return moment.astimezone(CHICAGO).strftime("%Y-%m-%d %H:%M")


def alert_blocks(message, title):
    text = message or ""
    parts = re.split(r"\n(?=Alert: )", text)
    blocks = []
    for part in parts:
        found = re.search(r"^Alert:\s*(.+)", part, re.M)
        if found:
            blocks.append((found.group(1).strip(), part))
    if blocks:
        return blocks
    found = re.search(r"(?:Alert|Resolved):\s*(.+)", title or "")
    if found:
        return [(found.group(1).strip(), text)]
    return []


def digest(messages, state):
    """Return the next cursor and the lines to print.

    state is None before the first saved cursor. A repeat of a firing alert
    that is still open prints nothing. Resolved alerts print nothing.
    """
    previous = "" if state is None else (state.get("last_id") or "")
    open_alerts = set() if state is None else set(state.get("open") or [])
    rows = [item for item in messages if item.get("id") and item.get("event", "message") == "message"]
    rows.sort(key=lambda item: (item.get("time") or 0, item["id"]))
    lines = []
    newest = previous
    for item in rows:
        if item["id"] == previous:
            continue
        newest = item["id"]
        title = item.get("title") or ""
        body = item.get("message") or ""
        status = status_of(body, title)
        if status not in ("firing", "resolved"):
            continue
        for name, block in alert_blocks(body, title):
            if not name or name == "Watchdog":
                continue
            namespace = namespace_of(block)
            key = name + "\t" + namespace
            if status == "resolved":
                open_alerts.discard(key)
                continue
            if key in open_alerts:
                continue
            line = f"{name}  {namespace}  {when_of(block, item.get('time'))}".rstrip()
            if "://" in line or "ntfy" in line.lower():
                continue
            open_alerts.add(key)
            lines.append(line)
    return {"last_id": newest, "open": sorted(open_alerts)}, lines


def save_cursor(state):
    CURSOR.parent.mkdir(parents=True, exist_ok=True)
    temporary = CURSOR.with_suffix(".tmp")
    temporary.write_text(json.dumps(state, indent=1) + "\n")
    temporary.replace(CURSOR)


def main():
    raw = topic_url()
    if not raw:
        print("NTFY_TOPIC_URL is not set", file=sys.stderr)
        return 1
    try:
        base = topic_base(raw)
    except Exception:
        print("ntfy topic URL is not usable", file=sys.stderr)
        return 1
    existed = CURSOR.exists()
    state = json.loads(CURSOR.read_text()) if existed else None
    since = (state or {}).get("last_id") or "12h"
    try:
        messages = fetch_messages(base, since)
    except Exception:
        print("ntfy read failed", file=sys.stderr)
        return 1
    new_state, lines = digest(messages, state)
    save_cursor(new_state)
    if lines:
        print("\n".join(lines))
    return 0


if __name__ == "__main__":
    sys.exit(main())
