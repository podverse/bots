#!/usr/bin/env python3
"""Dependency-free model policy and fail-closed OpenCode Go guard.

Every passive bot entry point validates the role's pinned model, reasoning
level, profile configuration, live OpenCode Go model list, and Go usage
thresholds before it calls a model. Refusals use safe reason codes and never
include credentials, headers, or response bodies.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sqlite3
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

PROVIDER = "opencode-go"
GO_BASE_URL = "https://opencode.ai/inference/go/v1"
MODELS_URL = GO_BASE_URL + "/models"
USAGE_URL = GO_BASE_URL + "/usage"
PROFILE_BASE_URL_PREFIX = "https://opencode.ai/inference/go"
USER_AGENT = "podverse-bots/1.0 (https://github.com/podverse/bots)"
API_KEY_ENV = "OPENCODE_GO_API_KEY"
REQUEST_TIMEOUT = 15
CACHE_TTL_SECONDS = 3600
CACHE_FILENAME = "model-policy-models.json"

MAX_INPUT_COST = 0.15
MAX_OUTPUT_COST = 0.60

APPROVED_MODELS = {
    "deepseek-v4.1-flash": {
        "display_name": "DeepSeek V4.1 Flash 1214",
        "reasoning": ("low", "high", "max"),
    },
    "hy4-flash": {
        "display_name": "Hy4.1 Flash",
        "reasoning": ("none", "high"),
    },
}

ROLE_MODEL_POLICY = {
    "code-cleaner": ("deepseek-v4.1-flash", "low"),
    "docs-sync": ("deepseek-v4.1-flash", "low"),
    "guidance-auditor": ("deepseek-v4.1-flash", "low"),
    "dep-hygiene": ("deepseek-v4.1-flash", "high"),
    "ci-optimizer": ("deepseek-v4.1-flash", "high"),
    "test-gaps": ("deepseek-v4.1-flash", "high"),
    "security-scanner": ("deepseek-v4.1-flash", "high"),
    "architecture-drift": ("deepseek-v4.1-flash", "high"),
    "triage-priority": ("hy4-flash", "none"),
    "test-triage": ("deepseek-v4.1-flash", "high"),
    "default": ("deepseek-v4.1-flash", "low"),
}

DEFAULT_USAGE_THRESHOLDS = {
    "rolling": 50,
    "weekly": 75,
    "monthly": 85,
}
USAGE_ENV_KEYS = {
    "rolling": "BOT_USAGE_MAX_ROLLING_PERCENT",
    "weekly": "BOT_USAGE_MAX_WEEKLY_PERCENT",
    "monthly": "BOT_USAGE_MAX_MONTHLY_PERCENT",
}
USAGE_PERIODS = ("rolling", "weekly", "monthly")
ALLOW_LIMITED_REGIONS_ENV = "BOT_GO_ALLOW_LIMITED_REGIONS"

DEFAULT_MAX_CALLS_PER_HOUR = 4
DEFAULT_MAX_CALLS_PER_DAY = 40
BUDGET_HOUR_ENV = "PASSIVE_MAX_MODEL_CALLS_PER_HOUR"
BUDGET_DAY_ENV = "PASSIVE_MAX_MODEL_CALLS_PER_DAY"
MODEL_CALLS_RETENTION_SECONDS = 7 * 24 * 60 * 60
STALE_STARTED_SECONDS = 15 * 60

PROFILE_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]*$")
BANNED_VARIANT_RE = re.compile(r"(?:^|[-#])(?:ultra-)?fast(?:$|[-#])")
MODEL_CALL_KEY_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,63}$")


class ModelPolicyError(Exception):
    """A safe refusal code. Never carries secret values or response bodies."""

    def __init__(self, reason):
        self.reason = str(reason)
        super().__init__(self.reason)


class _HttpGetError(Exception):
    pass


def model_ref(model_id):
    return PROVIDER + "/" + model_id


def approved_model_refs():
    return {model_ref(model_id) for model_id in APPROVED_MODELS}


def _validate_profile_name(profile):
    if not isinstance(profile, str) or not PROFILE_NAME_RE.match(profile):
        raise ModelPolicyError("profile-invalid")
    if profile in (".", "..") or ".." in profile:
        raise ModelPolicyError("profile-invalid")
    return profile


def _profile_directory(profile, profile_dir=None):
    _validate_profile_name(profile)
    if profile_dir is None:
        return Path.home() / ".hermes" / "profiles" / profile
    root = Path(profile_dir).expanduser()
    if (root / "config.yaml").is_file():
        return root
    return root / profile


def _clean_scalar(value):
    text = value.strip()
    if len(text) >= 2 and text[0] == text[-1] and text[0] in ("'", '"'):
        text = text[1:-1]
    return text


def _strip_yaml_comment(line):
    quote = ""
    for index, char in enumerate(line):
        if quote:
            if char == quote:
                quote = ""
            continue
        if char in ("'", '"'):
            quote = char
            continue
        if char == "#" and (index == 0 or line[index - 1] in (" ", "\t")):
            return line[:index]
    return line


def _is_empty_yaml_value(value):
    lowered = value.strip().lower()
    return lowered in ("", "~", "null", "[]", "{}", "false", "none")


def parse_profile_config(text):
    """Parse the small profile YAML subset Hermes uses without PyYAML.

    Returns a flat mapping of dotted tuple paths to scalar values plus the set
    of paths that have non-empty scalar or list content.
    """
    values = {}
    nonempty = set()
    stack = []
    for raw_line in (text or "").splitlines():
        line = _strip_yaml_comment(raw_line).rstrip()
        if not line.strip() or line.strip() in ("---", "..."):
            continue
        indent = len(line) - len(line.lstrip(" "))
        content = line.strip()
        while stack and stack[-1][0] >= indent:
            stack.pop()
        current_path = tuple(key for _, key in stack)
        if content.startswith("-"):
            if current_path:
                nonempty.add(current_path)
            continue
        if ":" not in content:
            continue
        key, value = content.split(":", 1)
        key = _clean_scalar(key)
        if not key:
            continue
        path = current_path + (key,)
        scalar = _clean_scalar(value)
        values[path] = scalar
        if not _is_empty_yaml_value(scalar):
            nonempty.add(path)
        stack.append((indent, key))
    return values, nonempty


def _config_value(values, path):
    for key, value in values.items():
        if tuple(part.lower() for part in key) == tuple(part.lower() for part in path):
            return value
    return None


def _has_nonempty_fallback(values, nonempty):
    for path in values:
        for index, key in enumerate(path):
            if "fallback" not in key.lower():
                continue
            prefix = path[: index + 1]
            if prefix in nonempty:
                return True
            if any(
                len(other) > len(prefix) and other[: len(prefix)] == prefix
                for other in nonempty
            ):
                return True
    return any(
        any("fallback" in key.lower() for key in path) for path in nonempty
    )


def verify_profile(profile, profile_dir=None):
    """Validate a Hermes profile config and return only safe model settings."""
    config_path = _profile_directory(profile, profile_dir) / "config.yaml"
    if not config_path.is_file():
        raise ModelPolicyError("profile-missing")
    try:
        text = config_path.read_text(encoding="utf-8")
    except OSError:
        raise ModelPolicyError("profile-unreadable") from None
    values, nonempty = parse_profile_config(text)
    if _has_nonempty_fallback(values, nonempty):
        raise ModelPolicyError("profile-fallback")
    provider = _config_value(values, ("model", "provider"))
    if provider != PROVIDER:
        raise ModelPolicyError("profile-provider")
    model = _config_value(values, ("model", "default"))
    if not model or model not in APPROVED_MODELS:
        raise ModelPolicyError("profile-model")
    base_url = _config_value(values, ("model", "base_url"))
    if not isinstance(base_url, str) or not base_url:
        raise ModelPolicyError("profile-base-url")
    cleaned = base_url.rstrip("/")
    if not (
        cleaned == PROFILE_BASE_URL_PREFIX
        or cleaned.startswith(PROFILE_BASE_URL_PREFIX + "/")
    ):
        raise ModelPolicyError("profile-base-url")
    if "/zen/" in base_url:
        raise ModelPolicyError("profile-base-url")
    effort = _config_value(values, ("agent", "reasoning_effort"))
    if not effort or effort not in APPROVED_MODELS[model]["reasoning"]:
        raise ModelPolicyError("profile-reasoning")
    return {
        "profile": profile,
        "provider": PROVIDER,
        "model": model,
        "base_url": base_url,
        "reasoning_effort": effort,
    }


def _normalize_model(model, provider=PROVIDER):
    if not isinstance(provider, str) or provider != PROVIDER:
        raise ModelPolicyError("model-provider")
    if not isinstance(model, str) or not model.strip():
        raise ModelPolicyError("model-not-approved")
    candidate = model.strip()
    if "/" in candidate:
        given_provider, model_id = candidate.split("/", 1)
        if given_provider != PROVIDER:
            raise ModelPolicyError("model-provider")
    else:
        model_id = candidate
    if BANNED_VARIANT_RE.search(candidate.lower()) or BANNED_VARIANT_RE.search(
        model_id.lower()
    ):
        raise ModelPolicyError("model-banned")
    if model_id not in APPROVED_MODELS:
        raise ModelPolicyError("model-not-approved")
    return model_id


def validate_model_choice(provider, model, reasoning):
    """Validate a pinned standard model selection before any network call."""
    model_id = _normalize_model(model, provider=provider)
    if reasoning not in APPROVED_MODELS[model_id]["reasoning"]:
        raise ModelPolicyError("model-reasoning")
    return model_id, reasoning


def resolve_role_policy(role_key):
    if not isinstance(role_key, str) or role_key not in ROLE_MODEL_POLICY:
        raise ModelPolicyError("role-unknown")
    model_id, reasoning = ROLE_MODEL_POLICY[role_key]
    model_id, reasoning = validate_model_choice(PROVIDER, model_id, reasoning)
    return {
        "provider": PROVIDER,
        "model": model_ref(model_id),
        "model_id": model_id,
        "reasoning": reasoning,
        "role": role_key,
    }


def validate_role_selection(role_key, provider, model, reasoning):
    expected = resolve_role_policy(role_key)
    actual_id = _normalize_model(model, provider=provider)
    if actual_id != expected["model_id"] or reasoning != expected["reasoning"]:
        raise ModelPolicyError("role-model-mismatch")
    if provider != PROVIDER:
        raise ModelPolicyError("model-provider")
    validated_id, _ = validate_model_choice(provider, model, reasoning)
    return validated_id, reasoning


def _profile_env_path(profile, profile_dir=None):
    return _profile_directory(profile, profile_dir) / ".env"


def _parse_env_file(path):
    values = {}
    try:
        text = path.read_text(encoding="utf-8")
    except OSError:
        return values
    for line in text.splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#") or "=" not in stripped:
            continue
        key, value = stripped.split("=", 1)
        key = key.strip()
        if key:
            values[key] = _clean_scalar(value)
    return values


def _load_api_key(profile, profile_dir=None, env=None):
    values = os.environ if env is None else env
    key = str(values.get(API_KEY_ENV) or "").strip()
    if not key:
        key = str(
            _parse_env_file(_profile_env_path(profile, profile_dir)).get(
                API_KEY_ENV, ""
            )
        ).strip()
    if not key:
        raise ModelPolicyError("go-key-missing")
    return key


def _default_http_get(url, headers, timeout):
    request = urllib.request.Request(url, headers=headers, method="GET")
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return response.read()
    except urllib.error.HTTPError:
        raise _HttpGetError("http") from None
    except (urllib.error.URLError, OSError, TimeoutError):
        raise _HttpGetError("network") from None


def _go_headers(api_key):
    return {
        "Authorization": "Bearer " + api_key,
        "User-Agent": USER_AGENT,
        "Accept": "application/json",
    }


def _request_json(url, api_key, getter, timeout, failure_reason, malformed_reason=None):
    parse_reason = malformed_reason or failure_reason
    fetch = getter or _default_http_get
    try:
        raw = fetch(url, headers=_go_headers(api_key), timeout=timeout)
    except Exception:
        raise ModelPolicyError(failure_reason) from None
    if isinstance(raw, dict):
        return raw
    if isinstance(raw, bytes):
        try:
            raw = raw.decode("utf-8")
        except UnicodeDecodeError:
            raise ModelPolicyError(parse_reason) from None
    if isinstance(raw, str):
        try:
            return json.loads(raw)
        except ValueError:
            raise ModelPolicyError(parse_reason) from None
    raise ModelPolicyError(parse_reason)


def _cache_path(profile, state_dir=None):
    _validate_profile_name(profile)
    if state_dir is None:
        base = Path.home() / ".hermes" / "jobs" / profile
    else:
        base = Path(state_dir).expanduser()
    return base / CACHE_FILENAME


def _read_cache(path, now):
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict):
        return None
    fetched_at = data.get("fetched_at")
    models = data.get("data")
    if (
        isinstance(fetched_at, bool)
        or not isinstance(fetched_at, (int, float))
        or not isinstance(models, list)
        or not models
    ):
        return None
    age = now - fetched_at
    if age < 0 or age >= CACHE_TTL_SECONDS:
        return None
    return models


def _write_cache(path, data, now):
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        temporary = path.with_name(path.name + ".tmp")
        temporary.write_text(
            json.dumps({"fetched_at": int(now), "data": data}, separators=(",", ":"))
            + "\n",
            encoding="utf-8",
        )
        try:
            os.chmod(temporary, 0o600)
        except OSError:
            pass
        temporary.replace(path)
        try:
            os.chmod(path, 0o600)
        except OSError:
            pass
    except OSError:
        pass


def fetch_go_models(
    profile,
    profile_dir=None,
    env=None,
    getter=None,
    state_dir=None,
    now=None,
    timeout=REQUEST_TIMEOUT,
):
    """Return the live OpenCode Go model list, with a one-hour safe cache."""
    api_key = _load_api_key(profile, profile_dir=profile_dir, env=env)
    moment = time.time() if now is None else now
    cache_path = _cache_path(profile, state_dir=state_dir)
    cached = _read_cache(cache_path, moment)
    if cached is not None:
        return cached
    payload = _request_json(
        MODELS_URL,
        api_key,
        getter,
        timeout,
        "go-models-unavailable",
        malformed_reason="go-models-malformed",
    )
    data = payload.get("data") if isinstance(payload, dict) else None
    if (
        not isinstance(data, list)
        or not data
        or not all(isinstance(item, dict) for item in data)
    ):
        raise ModelPolicyError("go-models-malformed")
    _write_cache(cache_path, data, moment)
    return data


def _go_usage_value(item):
    go = item.get("go") if isinstance(item, dict) else None
    if not isinstance(go, dict):
        return None
    usage = go.get("monthly_usage")
    if not isinstance(usage, dict):
        return None
    return usage.get("go")


def _reasoning_efforts(item):
    capabilities = item.get("capabilities")
    if not isinstance(capabilities, dict):
        return None
    reasoning = capabilities.get("reasoning")
    if not isinstance(reasoning, dict):
        return None
    if reasoning.get("supported") is False:
        return None
    efforts = reasoning.get("effort")
    if isinstance(efforts, (list, tuple, set)):
        return {str(value).strip().lower() for value in efforts if str(value).strip()}
    if isinstance(efforts, str):
        return {part.strip().lower() for part in efforts.split(",") if part.strip()}
    if isinstance(efforts, dict):
        values = {str(key).strip().lower() for key in efforts}
        for key, value in efforts.items():
            if isinstance(value, str) and value.strip():
                values.add(value.strip().lower())
        return values or None
    return None


def _price(item, mode):
    cost = item.get("cost")
    text = cost.get("text") if isinstance(cost, dict) else None
    section = text.get(mode) if isinstance(text, dict) else None
    price = section.get("price") if isinstance(section, dict) else None
    if isinstance(price, bool) or not isinstance(price, (int, float)):
        return None
    if price < 0:
        return None
    return float(price)


def _limited_regions(item):
    values = []
    if "limited_regions" in item:
        values.append(item.get("limited_regions"))
    go = item.get("go")
    if isinstance(go, dict) and "limited_regions" in go:
        values.append(go.get("limited_regions"))
    return any(bool(value) and value not in ("false", "none") for value in values)


def _allow_limited_regions(env):
    values = os.environ if env is None else env
    raw = str(values.get(ALLOW_LIMITED_REGIONS_ENV) or "").strip().lower()
    return raw in ("1", "true", "yes", "on")


def verify_go_model(
    provider,
    model,
    reasoning,
    profile,
    profile_dir=None,
    env=None,
    getter=None,
    state_dir=None,
    now=None,
    timeout=REQUEST_TIMEOUT,
    models=None,
):
    """Verify the selection against the live Go catalog and fail closed."""
    model_id, reasoning = validate_model_choice(provider, model, reasoning)
    data = (
        models
        if models is not None
        else fetch_go_models(
            profile,
            profile_dir=profile_dir,
            env=env,
            getter=getter,
            state_dir=state_dir,
            now=now,
            timeout=timeout,
        )
    )
    selected = None
    for item in data:
        if isinstance(item, dict) and item.get("id") in (
            model_id,
            model_ref(model_id),
        ):
            selected = item
            break
    if selected is None:
        raise ModelPolicyError("model-not-in-go")
    if selected.get("type") != "chat":
        raise ModelPolicyError("model-type")
    monthly_usage = _go_usage_value(selected)
    if (
        isinstance(monthly_usage, bool)
        or not isinstance(monthly_usage, (int, float))
        or monthly_usage <= 0
    ):
        raise ModelPolicyError("model-not-in-go")
    efforts = _reasoning_efforts(selected)
    if not efforts or reasoning.lower() not in efforts:
        raise ModelPolicyError("model-reasoning")
    input_price = _price(selected, "input")
    output_price = _price(selected, "output")
    if (
        input_price is None
        or output_price is None
        or input_price > MAX_INPUT_COST
        or output_price > MAX_OUTPUT_COST
    ):
        raise ModelPolicyError("model-cost")
    if _limited_regions(selected) and not _allow_limited_regions(env):
        raise ModelPolicyError("model-limited-regions")
    return {
        "provider": PROVIDER,
        "model": model_ref(model_id),
        "reasoning": reasoning,
    }


def _threshold_value(name, value):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ModelPolicyError("usage-config")
    if isinstance(value, float) and not value.is_integer():
        raise ModelPolicyError("usage-config")
    number = int(value)
    if number < 1 or number > 100:
        raise ModelPolicyError("usage-config")
    return number


def resolve_usage_thresholds(thresholds=None, env=None):
    resolved = dict(DEFAULT_USAGE_THRESHOLDS)
    if thresholds is not None:
        if not isinstance(thresholds, dict):
            raise ModelPolicyError("usage-config")
        for period in USAGE_PERIODS:
            if period in thresholds:
                resolved[period] = _threshold_value(period, thresholds[period])
        return resolved
    values = os.environ if env is None else env
    for period in USAGE_PERIODS:
        raw = values.get(USAGE_ENV_KEYS[period])
        if raw is None or str(raw).strip() == "":
            continue
        try:
            number = int(str(raw).strip())
        except (TypeError, ValueError):
            raise ModelPolicyError("usage-config") from None
        resolved[period] = _threshold_value(period, number)
    return resolved


def check_go_usage(
    profile,
    thresholds=None,
    getter=None,
    profile_dir=None,
    env=None,
    timeout=REQUEST_TIMEOUT,
):
    """Check rolling, weekly, and monthly Go usage against bounds."""
    limits = resolve_usage_thresholds(thresholds=thresholds, env=env)
    api_key = _load_api_key(profile, profile_dir=profile_dir, env=env)
    payload = _request_json(
        USAGE_URL,
        api_key,
        getter,
        timeout,
        "usage-unavailable",
        malformed_reason="usage-malformed",
    )
    if not isinstance(payload, dict):
        raise ModelPolicyError("usage-malformed")
    if isinstance(payload.get("usage"), dict):
        payload = payload["usage"]
    percents = {}
    for period in USAGE_PERIODS:
        section = payload.get(period)
        if not isinstance(section, dict):
            raise ModelPolicyError("usage-" + period)
        if section.get("status") != "ok":
            raise ModelPolicyError("usage-" + period)
        percent = section.get("percent")
        if (
            isinstance(percent, bool)
            or not isinstance(percent, (int, float))
            or percent < 0
            or percent > 100
        ):
            raise ModelPolicyError("usage-" + period)
        if percent >= limits[period]:
            raise ModelPolicyError("usage-" + period)
        percents[period] = percent
    return {
        "rolling": percents["rolling"],
        "weekly": percents["weekly"],
        "monthly": percents["monthly"],
        "thresholds": limits,
    }


def queue_state_dir(override=None):
    if override is not None:
        raw = str(override).strip()
    else:
        raw = os.environ.get("PASSIVE_QUEUE_DIR", "").strip()
    if raw:
        return Path(raw).expanduser()
    return Path.home() / ".hermes" / "passive-queue"


def _budget_positive_int(env, name, default, minimum=1):
    raw = env.get(name, "").strip()
    if not raw:
        return default
    try:
        value = int(raw)
    except ValueError:
        raise ModelPolicyError("budget-config") from None
    if value < minimum:
        raise ModelPolicyError("budget-config")
    return value


def budget_limits(env=None):
    values = os.environ if env is None else env
    return {
        "hour": _budget_positive_int(
            values, BUDGET_HOUR_ENV, DEFAULT_MAX_CALLS_PER_HOUR
        ),
        "day": _budget_positive_int(
            values, BUDGET_DAY_ENV, DEFAULT_MAX_CALLS_PER_DAY
        ),
    }


def _budget_db_path(state_dir_override=None):
    return queue_state_dir(state_dir_override) / "queue.sqlite3"


def _budget_connect(state_dir_override=None):
    directory = queue_state_dir(state_dir_override)
    directory.mkdir(parents=True, exist_ok=True, mode=0o700)
    try:
        os.chmod(directory, 0o700)
    except OSError:
        pass
    path = _budget_db_path(state_dir_override)
    last_error = None
    for _attempt in range(100):
        connection = None
        try:
            previous = os.umask(0o077)
            try:
                connection = sqlite3.connect(
                    str(path), timeout=10.0, isolation_level=None
                )
            finally:
                os.umask(previous)
            connection.row_factory = sqlite3.Row
            try:
                os.chmod(path, 0o600)
            except OSError:
                pass
            connection.execute("PRAGMA busy_timeout = 5000")
            try:
                mode_row = connection.execute(
                    "PRAGMA journal_mode"
                ).fetchone()
                mode = str(mode_row[0]).lower() if mode_row else ""
                if mode != "wal":
                    connection.execute("PRAGMA journal_mode = WAL").fetchone()
            except sqlite3.OperationalError as exc:
                text = str(exc).lower()
                if "locked" not in text and "busy" not in text:
                    raise
                connection.close()
                last_error = exc
                time.sleep(0.05)
                continue
            connection.execute(
                "CREATE TABLE IF NOT EXISTS model_calls ("
                "id INTEGER PRIMARY KEY AUTOINCREMENT, "
                "profile TEXT NOT NULL, "
                "role TEXT NOT NULL, "
                "called_at INTEGER NOT NULL, "
                "outcome TEXT NOT NULL)"
            )
            connection.execute(
                "CREATE INDEX IF NOT EXISTS model_calls_called_at "
                "ON model_calls(called_at)"
            )
            return connection
        except sqlite3.OperationalError as exc:
            if connection is not None:
                try:
                    connection.close()
                except Exception:
                    pass
            text = str(exc).lower()
            last_error = exc
            if "locked" not in text and "busy" not in text:
                raise
            time.sleep(0.05)
    if last_error is not None:
        raise last_error
    raise sqlite3.OperationalError("database is unavailable")


def _count_model_calls(connection, now):
    hour = connection.execute(
        "SELECT COUNT(*) FROM model_calls WHERE called_at > ?",
        (int(now) - 3600,),
    ).fetchone()[0]
    day = connection.execute(
        "SELECT COUNT(*) FROM model_calls WHERE called_at > ?",
        (int(now) - 86400,),
    ).fetchone()[0]
    return int(hour), int(day)


def count_model_calls(now=None, state_dir_override=None):
    moment = int(time.time() if now is None else now)
    connection = _budget_connect(state_dir_override)
    try:
        hour, day = _count_model_calls(connection, moment)
    finally:
        connection.close()
    return {"hour": hour, "day": day}


def reserve_model_call(
    profile,
    role,
    now=None,
    state_dir_override=None,
    env=None,
):
    """Atomically reserve one provider attempt against the local call budget."""
    if not isinstance(profile, str) or not MODEL_CALL_KEY_RE.match(profile):
        return {"ok": False, "reason": "budget-config"}
    if not isinstance(role, str) or not MODEL_CALL_KEY_RE.match(role):
        return {"ok": False, "reason": "budget-config"}
    try:
        limits = budget_limits(env)
    except ModelPolicyError:
        return {"ok": False, "reason": "budget-config"}
    moment = int(time.time() if now is None else now)
    connection = _budget_connect(state_dir_override)
    try:
        connection.execute("BEGIN IMMEDIATE")
        try:
            hour, day = _count_model_calls(connection, moment)
            if hour >= limits["hour"]:
                connection.execute("ROLLBACK")
                return {"ok": False, "reason": "budget-hour"}
            if day >= limits["day"]:
                connection.execute("ROLLBACK")
                return {"ok": False, "reason": "budget-day"}
            connection.execute(
                "UPDATE model_calls SET outcome = 'failed' "
                "WHERE outcome = 'started' AND called_at <= ?",
                (moment - STALE_STARTED_SECONDS,),
            )
            connection.execute(
                "DELETE FROM model_calls WHERE called_at <= ?",
                (moment - MODEL_CALLS_RETENTION_SECONDS,),
            )
            cursor = connection.execute(
                "INSERT INTO model_calls "
                "(profile, role, called_at, outcome) VALUES (?, ?, ?, 'started')",
                (profile, role, moment),
            )
            call_id = int(cursor.lastrowid)
            connection.execute("COMMIT")
        except Exception:
            try:
                connection.execute("ROLLBACK")
            except sqlite3.Error:
                pass
            raise
    except sqlite3.Error:
        return {"ok": False, "reason": "budget-unavailable"}
    finally:
        connection.close()
    return {"ok": True, "call_id": call_id, "outcome": "started"}


def finish_model_call(call_id, outcome, state_dir_override=None):
    """Finish a reservation. ``cancelled`` removes a row that was never attempted."""
    if not isinstance(call_id, int) or isinstance(call_id, bool) or call_id < 1:
        return False
    if outcome not in ("ok", "failed", "started", "cancelled"):
        raise ValueError("invalid model call outcome")
    connection = _budget_connect(state_dir_override)
    try:
        connection.execute("BEGIN IMMEDIATE")
        try:
            if outcome == "cancelled":
                cursor = connection.execute(
                    "DELETE FROM model_calls WHERE id = ?", (call_id,)
                )
            elif outcome == "started":
                cursor = connection.execute(
                    "UPDATE model_calls SET outcome = 'started' WHERE id = ?",
                    (call_id,),
                )
            else:
                cursor = connection.execute(
                    "UPDATE model_calls SET outcome = ? WHERE id = ?",
                    (outcome, call_id),
                )
            connection.execute("COMMIT")
            return bool(cursor.rowcount)
        except Exception:
            try:
                connection.execute("ROLLBACK")
            except sqlite3.Error:
                pass
            raise
    finally:
        connection.close()


def preflight(
    profile,
    role_key,
    profile_dir=None,
    env=None,
    getter=None,
    state_dir=None,
    now=None,
    timeout=REQUEST_TIMEOUT,
):
    """Run profile, role, live Go, reasoning, and usage checks in order."""
    try:
        verify_profile(profile, profile_dir=profile_dir)
        role_policy = resolve_role_policy(role_key)
        data = fetch_go_models(
            profile,
            profile_dir=profile_dir,
            env=env,
            getter=getter,
            state_dir=state_dir,
            now=now,
            timeout=timeout,
        )
        verified = verify_go_model(
            role_policy["provider"],
            role_policy["model"],
            role_policy["reasoning"],
            profile,
            profile_dir=profile_dir,
            env=env,
            getter=getter,
            state_dir=state_dir,
            now=now,
            timeout=timeout,
            models=data,
        )
        check_go_usage(
            profile,
            thresholds=None,
            getter=getter,
            profile_dir=profile_dir,
            env=env,
            timeout=timeout,
        )
        return {
            "ok": True,
            "model": verified["model"],
            "reasoning": verified["reasoning"],
            "provider": verified["provider"],
        }
    except ModelPolicyError as exc:
        return {"ok": False, "reason": exc.reason}
    except Exception:
        return {"ok": False, "reason": "policy-error"}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--profile", required=True)
    parser.add_argument("--role", required=True)
    parser.add_argument("--json", action="store_true", dest="as_json")
    args = parser.parse_args(argv)
    result = preflight(args.profile, args.role)
    if args.as_json:
        print(json.dumps(result, sort_keys=True))
    elif result["ok"]:
        print(
            "OK "
            + result["model"]
            + " provider="
            + result["provider"]
            + " reasoning="
            + result["reasoning"]
        )
    else:
        print("REFUSED: " + result["reason"], file=sys.stderr)
    return 0 if result["ok"] else 2


if __name__ == "__main__":
    sys.exit(main())
