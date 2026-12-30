#!/usr/bin/env python3
"""Print one line for each new firing alert. Empty output sends nothing.

The topic URL comes from NTFY_TOPIC_URL or from TRIAGE_ENV. The cursor file is
TRIAGE_CURSOR. A copy installed under a Hermes profile's scripts directory uses
that profile's .env and cursor. Neither path is inside this repository. A heartbeat such as
Watchdog prints nothing. The newest id is saved before any line is printed.

Transient ntfy read failures retry with bounded backoff. The first failed run
records itself beside the cursor and exits 0 silently; the second consecutive
failure exits 1 with a safe diagnostic. A successful read clears the record.
"""

import importlib.util
import json
import os
import re
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo


def _load_model_policy():
    here = Path(__file__).resolve().parent
    for candidate in (
        here,
        here / "model-policy",
        here.parent / "scripts" / "model-policy",
    ):
        if (candidate / "model_policy.py").is_file():
            if str(candidate) not in sys.path:
                sys.path.insert(0, str(candidate))
            return
    raise ImportError("model_policy.py is not beside triage-digest.py")


_load_model_policy()
import model_policy  # noqa: E402

CHICAGO = ZoneInfo("America/Chicago")
READ_ATTEMPTS = 3
READ_DELAYS = (2, 5)
READ_TIMEOUT = 60
FAILURE_NOTICE_AFTER = 2
FETCH_ERRORS = (
    urllib.error.HTTPError,
    urllib.error.URLError,
    TimeoutError,
    OSError,
    json.JSONDecodeError,
)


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
FAILURES = Path(
    os.environ.get("TRIAGE_FAILURES", CURSOR.with_name("ntfy-read-failures.json"))
)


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


def _is_transient(exc):
    if isinstance(exc, urllib.error.HTTPError):
        return exc.code >= 500 or exc.code in (408, 429)
    return True


def _safe_error(exc):
    if isinstance(exc, urllib.error.HTTPError):
        return f"HTTP {exc.code}"
    if isinstance(exc, urllib.error.URLError):
        reason = exc.reason
        if isinstance(reason, BaseException):
            return type(reason).__name__
        return "URLError"
    return type(exc).__name__


def _fetch_once(base, since):
    url = base + "/json?poll=1&since=" + urllib.parse.quote(since, safe="")
    request = urllib.request.Request(url)
    with urllib.request.urlopen(request, timeout=READ_TIMEOUT) as response:
        body = response.read().decode()
    messages = []
    for line in body.splitlines():
        line = line.strip()
        if line:
            messages.append(json.loads(line))
    return messages


def fetch_messages(base, since, sleep_fn=None):
    sleeper = sleep_fn or time.sleep
    for attempt in range(READ_ATTEMPTS):
        try:
            return _fetch_once(base, since)
        except FETCH_ERRORS as exc:
            if not _is_transient(exc) or attempt == READ_ATTEMPTS - 1:
                raise
            sleeper(READ_DELAYS[min(attempt, len(READ_DELAYS) - 1)])
    raise AssertionError("unreachable")


def _failure_count():
    try:
        data = json.loads(FAILURES.read_text())
        if isinstance(data, dict) and isinstance(data.get("consecutive"), int):
            return max(0, data["consecutive"])
    except (OSError, ValueError, TypeError):
        pass
    return 0


def _record_failure(count):
    FAILURES.parent.mkdir(parents=True, exist_ok=True)
    temporary = FAILURES.with_suffix(".tmp")
    temporary.write_text(json.dumps({"consecutive": count}) + "\n")
    temporary.replace(FAILURES)


def _clear_failures():
    try:
        FAILURES.unlink()
    except FileNotFoundError:
        pass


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


def draft_namespace():
    """Podverse triage drafts. Other profiles stay title-only."""
    raw = os.environ.get("TRIAGE_DRAFT_NAMESPACE", "").strip()
    if raw:
        return raw
    candidate = Path(__file__).resolve().parents[1]
    if candidate.parent.name == "profiles" and candidate.name == "podverse-triage":
        return "podverse-alpha"
    if candidate.parent.name == "profiles" and candidate.name == "metaboost-triage":
        return "metaboost-alpha"
    return ""


def helper_script(filename, env_name):
    override = os.environ.get(env_name, "").strip()
    if override:
        path = Path(override).expanduser()
        return path if path.is_file() else None
    sibling = Path(__file__).resolve().parent / filename
    return sibling if sibling.is_file() else None


def cluster_script():
    return helper_script("triage-cluster-check.sh", "TRIAGE_CLUSTER_CHECK_SCRIPT")


def cluster_summary(profile):
    script = cluster_script()
    if script is None or not profile:
        return None
    try:
        done = subprocess.run(
            ["bash", str(script), "summary", profile],
            check=False,
            capture_output=True,
            text=True,
            timeout=90,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    if done.returncode != 0:
        return None
    found = {}
    for line in done.stdout.splitlines():
        parts = line.split()
        if len(parts) == 2 and parts[1].isdigit() and parts[0] in ("not_ready", "warning_events"):
            found[parts[0]] = int(parts[1])
        elif len(parts) == 2 and parts[0] == "reasons":
            found["reasons"] = parts[1][:200]
    if "not_ready" not in found or "warning_events" not in found:
        return None
    found.setdefault("reasons", "none")
    return found


def record_handoff(name, namespace, when, profile=None):
    if not name or "://" in name or "://" in namespace:
        return
    chosen = profile or PROFILES.get(namespace) or triage_profile()
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]*", chosen or ""):
        return
    path = Path.home() / ".hermes" / "jobs" / chosen / "handoffs.md"
    path.parent.mkdir(parents=True, exist_ok=True)
    existing = path.read_text() if path.exists() else ""
    marker = f"- {name} | {namespace} |"
    if marker in existing:
        return
    moment = f" {when}" if when else ""
    with path.open("a") as handle:
        handle.write(f"{marker}{moment}\n")


PRIORITIES = ("priority:high", "priority:medium", "priority:low")
DEFAULT_PRIORITY = "priority:medium"
HERMES = (
    os.environ.get("HERMES_BIN")
    or "/Applications/Hermes Agent.app/Contents/Resources/agent-payload/bin/hermes"
)
DEPLOY_WAIT = "PodverseDeployWaitingOnMigration"
PRIORITY_ROLE = "triage-priority"


class QuietSkip(Exception):
    def __init__(self, reason):
        super().__init__(reason)
        self.reason = reason


def _record_queue_skip(key, reason):
    if (
        os.environ.get("PASSIVE_QUEUE_ACTIVE", "") != "1"
        and not os.environ.get("PASSIVE_QUEUE_DIR", "").strip()
    ):
        return
    script = os.environ.get("PASSIVE_QUEUE_SCRIPT", "").strip()
    here = Path(__file__).resolve()
    candidates = []
    if script:
        candidates.append(Path(script).expanduser())
    candidates.extend(
        [
            here.parent / "queue.py",
            here.parent / "passive-queue" / "queue.py",
            Path.home() / ".hermes" / "passive-queue" / "queue.py",
        ]
    )
    path = next((item for item in candidates if item.is_file()), None)
    if path is None:
        return
    try:
        spec = importlib.util.spec_from_file_location(
            "podverse_passive_queue", str(path)
        )
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        module.record_skip(
            reason,
            key=key,
            state_dir_override=os.environ.get("PASSIVE_QUEUE_DIR") or None,
        )
    except Exception:
        pass


def _quiet_model_reason(reason):
    return isinstance(reason, str) and reason.startswith(
        ("usage-", "go-", "budget-")
    )


def choose_priority(alert_name, runner=None, preflight=None):
    """One priority token from the model. Empty when the call does not return one."""
    if not alert_name or "://" in alert_name or alert_name == DEPLOY_WAIT:
        return ""
    if runner is None and not Path(HERMES).is_file():
        return ""
    profile = triage_profile()
    checker = preflight or model_policy.preflight
    try:
        guard = checker(profile, PRIORITY_ROLE)
    except Exception:
        return ""
    if not isinstance(guard, dict) or not guard.get("ok"):
        return ""
    model = guard.get("model")
    provider = guard.get("provider")
    reasoning = guard.get("reasoning")
    if not all(isinstance(value, str) and value for value in (model, provider, reasoning)):
        return ""
    never_low = ""
    if alert_name == "ArgoAppDegraded":
        never_low = "This alert is never priority:low. Do not propose silencing it.\n"
    prompt = (
        "You classify one Podverse alpha alert. Reply with exactly one of these tokens and no other text:\n"
        "priority:high\npriority:medium\npriority:low\n\n"
        "high means the workload is stuck and will not recover on its own.\n"
        "medium means it is worth fixing this week.\n"
        "low means the system is behaving and the alert should be retuned.\n"
        "PodverseDeployWaitingOnMigration is not a fault.\n"
        f"{never_low}\n"
        "Do not use tools. Do not explain. Do not quote logs. Do not file an issue.\n"
        "A namespace-wide pod count is not this alert. Do not infer one.\n\n"
        f"Alert: {alert_name[:120]}\n"
        "Namespace: podverse-alpha\n"
    )
    path = None
    try:
        import tempfile
        handle = tempfile.NamedTemporaryFile("w", prefix="triage-priority-", suffix=".txt", delete=False)
        path = Path(handle.name)
        handle.write(prompt)
        handle.close()
        path.chmod(0o600)
        run = runner or subprocess.run
        done = run(
            [
                HERMES, "-p", profile, "chat",
                "-m", model, "--provider", provider, "--reasoning", reasoning,
                "-Q", "--oneshot",
                "--ignore-rules", "--max-turns", "1", "--run-budget", "25",
                "--source", "tool", "--query-file", str(path),
            ],
            check=False,
            capture_output=True,
            text=True,
            timeout=40,
        )
    except (OSError, subprocess.TimeoutExpired):
        return ""
    finally:
        if path is not None:
            path.unlink(missing_ok=True)
    for line in done.stdout.splitlines():
        token = line.strip()
        if token in PRIORITIES:
            if alert_name == "ArgoAppDegraded" and token == "priority:low":
                return ""
            return token
    return ""


def _build_priority_prompt(alerts):
    lines = []
    for index, item in enumerate(alerts, 1):
        lines.append(
            f"{index}. Alert: {item['name'][:120]}\n"
            f"   Namespace: {item['namespace'][:120]}"
        )
    never_low = ""
    if any(item["name"] == "ArgoAppDegraded" for item in alerts):
        never_low = "ArgoAppDegraded is never priority:low. Do not propose silencing it.\n"
    return (
        "You classify Podverse alpha alerts. Reply with exactly one priority token "
        "for each alert in order, one token per line, and no other text.\n"
        "Allowed tokens:\npriority:high\npriority:medium\npriority:low\n\n"
        "high means the workload is stuck and will not recover on its own.\n"
        "medium means it is worth fixing this week.\n"
        "low means the system is behaving and the alert should be retuned.\n"
        "PodverseDeployWaitingOnMigration is not a fault.\n"
        f"{never_low}\n"
        "Do not use tools. Do not explain. Do not quote logs. Do not file an issue.\n"
        "A namespace-wide pod count is not this alert. Do not infer one.\n\n"
        + "\n".join(lines)
        + "\n"
    )


def _normalize_priority_token(token):
    if not isinstance(token, str):
        return ""
    value = token.strip().lower()
    if value in ("high", "medium", "low"):
        value = "priority:" + value
    return value if value in PRIORITIES else ""


def _enforce_priority_rules(tokens, alerts):
    for item in alerts:
        name = item["name"]
        if name == "ArgoAppDegraded" and tokens.get(name) == "priority:low":
            tokens[name] = DEFAULT_PRIORITY
    return tokens


def _parse_priorities(output, alerts):
    fallback = {item["name"]: DEFAULT_PRIORITY for item in alerts}
    text = "\n".join(
        line
        for line in (output or "").splitlines()
        if not line.strip().startswith("session_id:")
    ).strip()
    if not text:
        return fallback
    start = text.find("{")
    if start >= 0:
        try:
            value, _ = json.JSONDecoder().raw_decode(text[start:])
        except ValueError:
            value = None
        if isinstance(value, dict):
            parsed = {}
            for item in alerts:
                raw = value.get(item["name"])
                if raw is None:
                    for key, candidate in value.items():
                        if str(key).strip() == item["name"]:
                            raw = candidate
                            break
                token = _normalize_priority_token(raw)
                if not token:
                    return fallback
                parsed[item["name"]] = token
            return _enforce_priority_rules(parsed, alerts)
    tokens = re.findall(r"priority:(?:high|medium|low)", text, re.IGNORECASE)
    if len(tokens) != len(alerts):
        return fallback
    parsed = {}
    for item, raw in zip(alerts, tokens):
        token = _normalize_priority_token(raw)
        if not token:
            return fallback
        parsed[item["name"]] = token
    return _enforce_priority_rules(parsed, alerts)


def _invoke_priority_model(prompt, model, provider, reasoning, runner=None, timeout=40):
    path = None
    try:
        import tempfile
        handle = tempfile.NamedTemporaryFile(
            "w", prefix="triage-priority-", suffix=".txt", delete=False
        )
        path = Path(handle.name)
        handle.write(prompt)
        handle.close()
        path.chmod(0o600)
        run = runner or subprocess.run
        done = run(
            [
                HERMES,
                "-p",
                triage_profile(),
                "chat",
                "-m",
                model,
                "--provider",
                provider,
                "--reasoning",
                reasoning,
                "-Q",
                "--oneshot",
                "--ignore-rules",
                "--max-turns",
                "1",
                "--run-budget",
                "25",
                "--source",
                "tool",
                "--query-file",
                str(path),
            ],
            check=False,
            capture_output=True,
            text=True,
            timeout=timeout,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    finally:
        if path is not None:
            try:
                path.unlink(missing_ok=True)
            except OSError:
                pass
    if done.returncode != 0:
        return None
    return done.stdout


def choose_priorities(alerts, runner=None, preflight=None):
    """One batched model call for up to five alert priorities with safe fallback."""
    targets = [
        item
        for item in alerts
        if isinstance(item, dict)
        and item.get("name")
        and "://" not in item["name"]
        and item["name"] != DEPLOY_WAIT
    ][:5]
    if not targets:
        return {}
    fallback = {item["name"]: DEFAULT_PRIORITY for item in targets}
    if runner is None and not Path(HERMES).is_file():
        return fallback
    profile = triage_profile()
    checker = preflight or model_policy.preflight
    try:
        guard = checker(profile, PRIORITY_ROLE)
    except Exception:
        guard = {"ok": False, "reason": "policy-error"}
    if not isinstance(guard, dict) or not guard.get("ok"):
        reason = guard.get("reason") if isinstance(guard, dict) else None
        reason = reason if isinstance(reason, str) and reason else "policy-error"
        if _quiet_model_reason(reason):
            raise QuietSkip(reason)
        return fallback
    model = guard.get("model")
    provider = guard.get("provider")
    reasoning = guard.get("reasoning")
    if not all(
        isinstance(value, str) and value for value in (model, provider, reasoning)
    ):
        return fallback
    try:
        reservation = model_policy.reserve_model_call(profile, PRIORITY_ROLE)
    except Exception:
        reservation = {"ok": False, "reason": "budget-unavailable"}
    if not isinstance(reservation, dict) or not reservation.get("ok"):
        reason = (
            reservation.get("reason")
            if isinstance(reservation, dict)
            else "budget-unavailable"
        )
        raise QuietSkip(reason or "budget-unavailable")
    call_id = reservation.get("call_id")
    prompt = _build_priority_prompt(targets)
    try:
        output = _invoke_priority_model(
            prompt, model, provider, reasoning, runner=runner
        )
    except BaseException:
        model_policy.finish_model_call(call_id, "failed")
        raise
    if output is None:
        model_policy.finish_model_call(call_id, "failed")
        return fallback
    model_policy.finish_model_call(call_id, "ok")
    return _parse_priorities(output, targets)


def same_batch_wait(lines, namespace):
    for line in lines:
        parts = line.split("  ")
        if len(parts) >= 2 and parts[0] == DEPLOY_WAIT and parts[1] == namespace:
            return True
    return False


def priorities_for(lines, namespace, runner=None, preflight=None):
    if not namespace:
        return {}
    waiting = same_batch_wait(lines, namespace)
    alerts = []
    seen = set()
    for line in lines:
        parts = line.split("  ")
        if len(parts) < 2 or parts[1] != namespace:
            continue
        name = parts[0]
        if name == DEPLOY_WAIT or (name == "ArgoAppDegraded" and waiting):
            continue
        if not name or name in seen:
            continue
        seen.add(name)
        alerts.append({"name": name, "namespace": namespace})
        if len(alerts) >= 5:
            break
    if not alerts:
        return {}
    return choose_priorities(alerts, runner=runner, preflight=preflight)


def with_drafts(lines, namespace, priorities=None):
    if not namespace:
        return lines
    priorities = priorities or {}
    waiting = same_batch_wait(lines, namespace)
    drafted = []
    for line in lines:
        parts = line.split("  ")
        name = parts[0] if parts else ""
        room_ns = parts[1] if len(parts) >= 2 else "unknown"
        drafted.append(line)
        if room_ns != namespace:
            record_handoff(name, room_ns, parts[2] if len(parts) > 2 else "")
            drafted.append("draft: handoff. Not filed.")
            continue
        if name == DEPLOY_WAIT or (name == "ArgoAppDegraded" and waiting):
            drafted.append("draft: not a fault. Not filed.")
            continue
        token = priorities.get(name, "")
        label = f"would file {token}".rstrip() if token else "would file"
        drafted.append(f"draft: {label}. Not filed.")
    return drafted


def triage_profile():
    candidate = Path(__file__).resolve().parents[1]
    if candidate.parent.name == "profiles":
        return candidate.name
    return "podverse-triage"


PROFILES = {
    "podverse-alpha": "podverse-triage",
    "metaboost-alpha": "metaboost-triage",
}


def filing_result(stdout):
    """A room sentence from the publish script. Anything else stays unfiled."""
    already = re.search(r"ALREADY_OPEN:\s*(\d+)", stdout or "")
    if already:
        return f"Already open #{already.group(1)}."
    filed = re.search(
        r"https://github\.com/[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+/issues/(\d+)", stdout or ""
    )
    if filed:
        return f"Filed #{filed.group(1)}: {filed.group(0)}."
    numbered = re.search(r"/issues/(\d+)", stdout or "")
    if numbered:
        return f"Filed #{numbered.group(1)}."
    return "Not filed."


def file_would(name, namespace, when, token):
    """File one would-file alert. Empty when this machine has no publish script."""
    profile = PROFILES.get(namespace, "")
    if not profile:
        return ""
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_./-]{0,119}", name):
        return ""
    script = helper_script("file-decision.sh", "TRIAGE_FILE_DECISION_SCRIPT")
    if script is None:
        return ""
    priority = token if token in ("high", "medium", "low") else "medium"
    moment = when if when else "unknown"
    cluster_read = namespace == "metaboost-alpha" and cluster_summary(profile) is not None
    decision = {
        "action": "file",
        "title": name[:120],
        "fingerprint": name,
        "priority": priority,
        "body": (
            f"Alert {name} is firing in {namespace}.\n"
            f"Time: {moment}.\n"
            + ("" if cluster_read or namespace != "metaboost-alpha" else "The cluster was not read.\n")
            + "No log text is included.\n"
        ),
    }
    path = None
    try:
        import tempfile
        handle = tempfile.NamedTemporaryFile("w", prefix="triage-decision-", suffix=".json", delete=False)
        path = Path(handle.name)
        json.dump(decision, handle)
        handle.close()
        path.chmod(0o600)
        done = subprocess.run(
            ["bash", str(script), profile, str(path)],
            check=False,
            capture_output=True,
            text=True,
            timeout=60,
        )
    except (OSError, subprocess.TimeoutExpired):
        return "Not filed."
    finally:
        if path is not None:
            path.unlink(missing_ok=True)
    if done.returncode != 0:
        return "Not filed."
    return filing_result(done.stdout)


def apply_filing(drafted):
    filed = []
    used = 0
    index = 0
    while index < len(drafted):
        line = drafted[index]
        filed.append(line)
        if index + 1 >= len(drafted) or not drafted[index + 1].startswith("draft:"):
            index += 1
            continue
        draft = drafted[index + 1]
        if draft.startswith("draft: would file") and used < 5:
            parts = line.split("  ")
            name = parts[0] if parts else ""
            namespace = parts[1] if len(parts) >= 2 else ""
            when = parts[2] if len(parts) > 2 else ""
            found = re.search(r"priority:(high|medium|low)", draft)
            token = found.group(1) if found else ""
            result = file_would(name, namespace, when, token)
            if result and result != "Not filed.":
                draft = draft.replace("Not filed.", result)
                used += 1
        filed.append(draft)
        index += 2
    return filed


def save_cursor(state):
    CURSOR.parent.mkdir(parents=True, exist_ok=True)
    temporary = CURSOR.with_suffix(".tmp")
    temporary.write_text(json.dumps(state, indent=1) + "\n")
    temporary.replace(CURSOR)


def passive_queue_key():
    profile = triage_profile()
    if profile == "metaboost-triage":
        return "metaboost-triage"
    if profile == "podverse-triage":
        return "podverse-triage"
    return "metaboost-triage" if profile.startswith("metaboost-") else "podverse-triage"


def ensure_passive_queue(argv=None):
    """Re-exec through the shared queue unless already inside it."""
    if os.environ.get("PASSIVE_QUEUE_ACTIVE", "") == "1":
        return None
    if os.environ.get("PASSIVE_QUEUE_BYPASS", "") == "1":
        return None
    script = os.environ.get("PASSIVE_QUEUE_SCRIPT", "").strip()
    if not script:
        print("REFUSED: passive queue is not configured", file=sys.stderr)
        return 2
    path = Path(script).expanduser()
    if not path.is_file():
        print("REFUSED: passive queue script is missing", file=sys.stderr)
        return 2
    command = [
        sys.executable,
        str(path),
        "run",
        "--key",
        passive_queue_key(),
        "--priority",
        "0",
        "--max-wait",
        "120",
        "--",
        sys.executable,
        str(Path(__file__).resolve()),
        *list(sys.argv[1:] if argv is None else argv),
    ]
    try:
        done = subprocess.run(command, check=False)
    except OSError:
        print("REFUSED: passive queue could not start", file=sys.stderr)
        return 2
    return done.returncode


def main(argv=None):
    queued = ensure_passive_queue(argv)
    if queued is not None:
        return queued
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
    except FETCH_ERRORS as exc:
        consecutive = _failure_count() + 1
        _record_failure(consecutive)
        if consecutive < FAILURE_NOTICE_AFTER:
            return 0
        print(
            f"ntfy read failed after {READ_ATTEMPTS} attempts: {_safe_error(exc)}",
            file=sys.stderr,
        )
        return 1
    _clear_failures()
    new_state, lines = digest(messages, state)
    priorities = {}
    namespace = ""
    if lines:
        namespace = draft_namespace()
        try:
            priorities = priorities_for(lines, namespace)
        except QuietSkip as exc:
            _record_queue_skip(passive_queue_key(), exc.reason)
            return 0
    save_cursor(new_state)
    if lines:
        print("\n".join(apply_filing(with_drafts(lines, namespace, priorities))))
    return 0


if __name__ == "__main__":
    sys.exit(main())
