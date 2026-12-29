#!/usr/bin/env python3
"""Shared helpers for passive PR-authoring maintenance bots.

This module is deterministic: it validates the operator's site and state files,
enforces path guardrails and public-text redaction, checks the open-PR cap, and
mints short-lived GitHub App installation tokens. It never logs secret values.
"""

from __future__ import annotations

import base64
import fnmatch
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

_MODEL_POLICY_DIR = Path(__file__).resolve().parent.parent / "model-policy"
if str(_MODEL_POLICY_DIR) not in sys.path:
    sys.path.insert(0, str(_MODEL_POLICY_DIR))

import model_policy  # noqa: E402


_DEFAULT_MODEL_ID = model_policy.ROLE_MODEL_POLICY["default"][0]
PROVIDER = model_policy.PROVIDER
MODEL = model_policy.model_ref(_DEFAULT_MODEL_ID)
MODEL_LABEL = model_policy.APPROVED_MODELS[_DEFAULT_MODEL_ID]["display_name"]
APPROVED_SITE_MODELS = model_policy.approved_model_refs()
APP_PROFILE = "podverse-pr-bot"
PR_BOT_LABEL = "pr-bot"
PR_BOT_ROLE_LABEL_PREFIX = "pr-bot:"
OPEN_PR_CAP_PER_REPO = 3
OPEN_PR_CAP_PER_ROLE = 3
OPEN_PR_CAP = OPEN_PR_CAP_PER_ROLE
SITE_CAP_MIN = 1
SITE_CAP_MAX = 20
DEFAULT_API_URL = "https://api.github.com"
DEFAULT_OPENBAO_PATH = "secret/bots/runner"
DEFAULT_SLICE_SIZE = 25
COOLDOWN_SECONDS = 7 * 24 * 60 * 60

ROLES = (
    "code-cleaner",
    "security-scanner",
    "guidance-auditor",
    "docs-sync",
    "ci-optimizer",
    "dep-hygiene",
    "test-gaps",
    "architecture-drift",
)

# The architecture-drift bot publishes focused docs PRs on bot/docs/<slug>
# with the pr-bot:docs label, as specified by its plan.
PUBLISH_ROLE_ALIASES = {"architecture-drift": "docs"}
BRANCH_ROLE_TO_ROLE = {"docs": "architecture-drift"}

ROLE_MODEL_POLICY = {
    role: (
        model_policy.model_ref(model_policy.ROLE_MODEL_POLICY[role][0]),
        model_policy.ROLE_MODEL_POLICY[role][1],
    )
    for role in ROLES
}

ROOM_TITLES = {
    "code-cleaner": "Code Cleaner",
    "security-scanner": "Security Scanner",
    "guidance-auditor": "Guidance Auditor",
    "docs-sync": "Docs Sync",
    "ci-optimizer": "CI Optimizer",
    "dep-hygiene": "Dep Hygiene",
    "test-gaps": "Test Gaps",
    "architecture-drift": "Architecture Drift",
}

SPACES = {
    "podverse": {
        "title": "Podverse bots",
        "profile_prefix": "podverse-",
        "repos": (
            "podverse/podverse",
            "podverse/org-shared",
            "podverse/bots",
            "podverse/partytime",
            "podverse/renovate-config",
            "podverse/k.podcastdj.com",
            "podverse/pv-nixos-flake",
        ),
    },
    "metaboost": {
        "title": "MetaBoost bots",
        "profile_prefix": "metaboost-",
        "repos": (
            "podverse/metaboost",
            "podverse/metaboost-registry",
        ),
    },
}

REPO_SPACE = {
    repo: space for space, details in SPACES.items() for repo in details["repos"]
}

PROTECTED_BRANCHES = frozenset({"main", "master", "develop", "staging"})
REPO_RE = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")
ROLE_RE = re.compile(r"^[a-z0-9][a-z0-9-]*$")
SLUG_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,39}$")
BRANCH_RE = re.compile(r"^bot/([a-z0-9][a-z0-9-]*)/([a-z0-9][a-z0-9-]{0,39})$")
FINGERPRINT_RE = re.compile(r"^[A-Za-z0-9_.:/-]{1,160}$")
BRANCH_NAME_RE = re.compile(r"^[A-Za-z0-9._/-]+$")
PROFILE_RE = re.compile(r"^[a-z0-9][a-z0-9-]*$")

ALWAYS_DENY_PATTERNS = (
    ".env",
    ".env.*",
    "*.pem",
    "*.p8",
    "*.key",
    "*.pfx",
    "*.p12",
    "state.json",
    "site.json",
    "decision.json",
    "decisions.json",
    "test-triage-site.json",
    "test-triage-decision.json",
    "test-triage-decisions.json",
    "private-findings.md",
    "handoffs.md",
    "*.sops.*",
    "*.sql",
)
ALWAYS_DENY_SEGMENTS = {
    ".git",
    ".llm",
    "sops",
    "secrets",
    "migrations",
    "linear-migrations",
}
LOCKFILE_NAMES = {
    "package-lock.json",
    "npm-shrinkwrap.json",
    "pnpm-lock.yaml",
    "yarn.lock",
    "Cargo.lock",
    "Gemfile.lock",
    "poetry.lock",
    "uv.lock",
    "flake.lock",
}

# Same baseline as publish-issue.sh/comment-issue.sh plus RFC1918 and bearer tokens.
REDACTION_PATTERNS = (
    ("tailscale-key", re.compile(r"tskey-[A-Za-z0-9-]+")),
    ("github-token", re.compile(r"gh[pousr]_[A-Za-z0-9]{20,}")),
    ("github-pat", re.compile(r"github_pat_[A-Za-z0-9_]{20,}")),
    ("jwt", re.compile(r"eyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.")),
    ("private-key", re.compile(r"BEGIN [A-Z ]*PRIVATE KEY")),
    ("url-credentials", re.compile(r"[a-z]+://[^ /:@]+:[^ /@]+@", re.IGNORECASE)),
    (
        "secret-assignment",
        re.compile(
            r"(password|passwd|secret|token|api[_-]?key|authorization)"
            r"[^A-Za-z0-9]{0,3}[:=]",
            re.IGNORECASE,
        ),
    ),
    ("bearer", re.compile(r"\bbearer\s+[A-Za-z0-9._~+/-]{10,}", re.IGNORECASE)),
    ("ntfy-topic", re.compile(r"ntfy\.sh/", re.IGNORECASE)),
    ("tailnet-name", re.compile(r"\.ts\.net", re.IGNORECASE)),
    (
        "private-ip",
        re.compile(
            r"\b(?:"
            r"10\.[0-9]{1,3}\.[0-9]{1,3}\.[0-9]{1,3}|"
            r"192\.168\.[0-9]{1,3}\.[0-9]{1,3}|"
            r"172\.(?:1[6-9]|2[0-9]|3[01])\.[0-9]{1,3}\.[0-9]{1,3}|"
            r"100\.(?:6[4-9]|[7-9][0-9]|1[01][0-9]|12[0-7])\.[0-9]{1,3}\.[0-9]{1,3}"
            r")\b"
        ),
    ),
    ("email", re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")),
)


class BotRefusal(Exception):
    """A safe, operator-readable refusal. Never include secret values."""


class BotCapReached(BotRefusal):
    """A quiet skip because the repository or per-role open PR cap is reached."""

    def __init__(self, reason="", repo_open=0, role_open=0):
        self.reason = reason or "cap"
        self.repo_open = int(repo_open)
        self.role_open = int(role_open)
        super().__init__("open PR cap reached: " + self.reason)


class BotBranchExists(BotRefusal):
    """A quiet skip because the target bot branch already exists."""


class RedactionError(BotRefusal):
    """Public text matched a secret or private-data shape."""


class VerificationFailure(BotRefusal):
    """A deterministic verification check failed."""

    def __init__(self, message, check_index=0, exit_code=None):
        super().__init__(message)
        self.check_index = check_index
        self.exit_code = exit_code


class AppCredentials(object):
    __slots__ = ("space", "app_id", "installation_id", "private_key")

    def __init__(self, space, app_id, installation_id, private_key):
        self.space = space
        self.app_id = str(app_id)
        self.installation_id = str(installation_id)
        self.private_key = private_key


def validate_role(role):
    if not isinstance(role, str) or role not in ROLES:
        raise BotRefusal("unknown bot role")
    return role


def role_model_policy(role):
    if role == "default":
        model_id, reasoning = model_policy.ROLE_MODEL_POLICY["default"]
        return model_policy.model_ref(model_id), reasoning
    validate_role(role)
    return ROLE_MODEL_POLICY[role]


def model_preflight(profile, role):
    return model_policy.preflight(profile, role)


def validate_space(space):
    if not isinstance(space, str) or space not in SPACES:
        raise BotRefusal("unknown bot space")
    return space


def validate_repo(repo):
    if not isinstance(repo, str) or not REPO_RE.match(repo):
        raise BotRefusal("invalid repository name")
    return repo


def validate_slug(slug):
    if not isinstance(slug, str) or not SLUG_RE.match(slug):
        raise BotRefusal("invalid branch slug")
    return slug


def publish_role(role):
    validate_role(role)
    return PUBLISH_ROLE_ALIASES.get(role, role)


def pr_bot_branch(role, slug):
    validate_role(role)
    validate_slug(slug)
    return "bot/" + publish_role(role) + "/" + slug


def pr_bot_labels(role):
    validate_role(role)
    return [PR_BOT_LABEL, PR_BOT_ROLE_LABEL_PREFIX + publish_role(role)]


def _validate_site_cap(raw, key, default, repo):
    if key not in raw:
        return default
    value = raw.get(key)
    if isinstance(value, bool) or not isinstance(value, int):
        raise BotRefusal(key + " must be an integer for " + repo)
    if value < SITE_CAP_MIN or value > SITE_CAP_MAX:
        raise BotRefusal(
            key
            + " must be between "
            + str(SITE_CAP_MIN)
            + " and "
            + str(SITE_CAP_MAX)
            + " for "
            + repo
        )
    return value


def validate_fingerprint(fingerprint):
    if not isinstance(fingerprint, str) or not FINGERPRINT_RE.match(fingerprint):
        raise BotRefusal("invalid fingerprint")
    return fingerprint


def profile_for(space, role):
    validate_space(space)
    validate_role(role)
    return SPACES[space]["profile_prefix"] + role


def room_for(space, role):
    return ROOM_TITLES[validate_role(role)]


def space_for_repo(repo):
    validate_repo(repo)
    space = REPO_SPACE.get(repo)
    if space is None:
        raise BotRefusal("repository is not in the org inventory")
    return space


def require_outside_repo(path, repo_root, label):
    if repo_root is None:
        return Path(path)
    root = Path(repo_root).resolve()
    resolved = Path(path).expanduser().resolve()
    try:
        resolved.relative_to(root)
    except ValueError:
        return resolved
    raise BotRefusal("refused " + label + ": path is inside the repository")


def find_redaction_match(text):
    value = text or ""
    for name, regex in REDACTION_PATTERNS:
        if regex.search(value):
            return name
    return ""


def _run_gitleaks(text, label, runner=None):
    if not text:
        return
    if shutil.which("gitleaks") is None:
        return
    run = runner or subprocess.run
    handle = tempfile.NamedTemporaryFile(
        "w", prefix="pr-bot-scan-", suffix=".txt", delete=False
    )
    path = Path(handle.name)
    try:
        handle.write(text)
        handle.close()
        os.chmod(path, 0o600)
        done = run(
            [
                "gitleaks",
                "detect",
                "--no-git",
                "--source",
                str(path),
                "--no-banner",
                "--redact",
            ],
            capture_output=True,
            text=True,
            check=False,
        )
    finally:
        try:
            path.unlink()
        except OSError:
            pass
    if done.returncode != 0:
        raise RedactionError("refused " + label + ": gitleaks finding")


def assert_public_text(text, label="text", gitleaks=False, runner=None):
    name = find_redaction_match(text)
    if name:
        raise RedactionError("refused " + label + ": matched " + name)
    if gitleaks:
        _run_gitleaks(text, label, runner=runner)


def safe_text(text, limit=240):
    """Collapse whitespace and bound a non-secret summary field."""
    value = " ".join(str(text or "").split())
    if len(value) > limit:
        return value[: limit - 3] + "..."
    return value


def _normalize_repo_path(path):
    if not isinstance(path, str) or not path:
        raise BotRefusal("invalid repository path")
    if "\\" in path or path.startswith("/") or path.startswith("./"):
        raise BotRefusal("invalid repository path")
    parts = path.split("/")
    if any(part in ("", ".", "..") for part in parts):
        raise BotRefusal("invalid repository path")
    return "/".join(parts)


def path_allowed(path, role="", extra_denylist=()):
    try:
        clean = _normalize_repo_path(path)
    except BotRefusal:
        return False
    parts = clean.split("/")
    base = parts[-1]
    if any(part in ALWAYS_DENY_SEGMENTS for part in parts[:-1]):
        return False
    if base in ALWAYS_DENY_SEGMENTS:
        return False
    allow_env_template = role == "docs-sync" and base in (
        ".env.example",
        ".env.template",
    )
    for pattern in ALWAYS_DENY_PATTERNS:
        if allow_env_template and pattern in (".env", ".env.*"):
            continue
        if fnmatch.fnmatch(base, pattern) or fnmatch.fnmatch(clean, pattern):
            return False
    for pattern in extra_denylist or ():
        if fnmatch.fnmatch(base, pattern) or fnmatch.fnmatch(clean, pattern):
            return False
    if base in LOCKFILE_NAMES and role != "dep-hygiene":
        return False
    return True


def assert_path_allowed(path, role="", extra_denylist=()):
    clean = _normalize_repo_path(path)
    if not path_allowed(clean, role=role, extra_denylist=extra_denylist):
        raise BotRefusal("refused path by guardrail: " + clean)
    return clean


def validate_changed_paths(paths, role, extra_denylist=()):
    validated = []
    for path in paths:
        validated.append(assert_path_allowed(path, role=role, extra_denylist=extra_denylist))
    if not validated:
        raise BotRefusal("no changed paths")
    return validated


def validate_site(data):
    if not isinstance(data, dict):
        raise BotRefusal("site file must be a JSON object")
    if "model" in data and data["model"] not in APPROVED_SITE_MODELS:
        raise BotRefusal("site model must be an approved model policy value")
    repos = data.get("repositories")
    if not isinstance(repos, list) or not repos:
        raise BotRefusal("site repositories must be a non-empty list")
    seen = set()
    cleaned = []
    for raw in repos:
        if not isinstance(raw, dict):
            raise BotRefusal("site repository entry must be an object")
        repo = validate_repo(raw.get("repo"))
        if repo in seen:
            raise BotRefusal("duplicate repository in site file")
        seen.add(repo)
        space = validate_space(raw.get("space"))
        expected = REPO_SPACE.get(repo)
        if expected is None:
            raise BotRefusal("repository is not in the PR-bot inventory: " + repo)
        if expected != space:
            raise BotRefusal("repository routed to wrong space: " + repo)
        branch = raw.get("default_branch")
        if (
            not isinstance(branch, str)
            or not BRANCH_NAME_RE.match(branch)
            or ".." in branch
            or branch.startswith("/")
            or branch.endswith("/")
        ):
            raise BotRefusal("invalid default branch for " + repo)
        public = raw.get("public")
        if not isinstance(public, bool):
            raise BotRefusal("public flag must be boolean for " + repo)
        checks = raw.get("checks")
        if (
            not isinstance(checks, list)
            or not checks
            or not all(isinstance(item, str) and item.strip() for item in checks)
        ):
            raise BotRefusal("checks must be a non-empty list for " + repo)
        exclude = raw.get("exclude_paths", [])
        if not isinstance(exclude, list) or not all(
            isinstance(item, str) and item.strip() for item in exclude
        ):
            raise BotRefusal("exclude_paths must be a list of strings for " + repo)
        max_open_prs = _validate_site_cap(
            raw, "max_open_prs", OPEN_PR_CAP_PER_REPO, repo
        )
        max_open_prs_per_role = _validate_site_cap(
            raw, "max_open_prs_per_role", OPEN_PR_CAP_PER_ROLE, repo
        )
        cleaned.append(
            {
                "repo": repo,
                "space": space,
                "default_branch": branch,
                "public": public,
                "checks": [item.strip() for item in checks],
                "exclude_paths": [item.strip() for item in exclude],
                "max_open_prs": max_open_prs,
                "max_open_prs_per_role": max_open_prs_per_role,
            }
        )
    result = {"repositories": cleaned}
    if "model" in data:
        result["model"] = data["model"]
    return result


def load_site(path, repo_root=None, enforce_outside=False):
    if enforce_outside:
        site_path = require_outside_repo(path, repo_root, "site file")
    else:
        site_path = Path(path).expanduser()
    if not site_path.is_file():
        raise BotRefusal("site file does not exist")
    try:
        with site_path.open(encoding="utf-8") as handle:
            data = json.load(handle)
    except (OSError, ValueError):
        raise BotRefusal("site file is not valid JSON") from None
    return validate_site(data)


def get_repo_entry(site, repo):
    validate_repo(repo)
    for entry in site["repositories"]:
        if entry["repo"] == repo:
            return entry
    raise BotRefusal("repository is not in the site inventory")


def default_state():
    return {
        "version": 1,
        "rotation": {"repo_index": 0, "slice": 0},
        "fingerprints": {},
        "last_failure": None,
        "last_skip": None,
        "last_model_skip": None,
    }


def _normalize_last_skip(skip):
    if skip is None:
        return None
    if not isinstance(skip, dict):
        raise BotRefusal("state last_skip is invalid")
    at = skip.get("at", 0)
    if isinstance(at, bool) or not isinstance(at, (int, float)) or at < 0:
        raise BotRefusal("state last_skip is invalid")
    result = {"at": int(at)}
    for key in ("repo", "role", "reason"):
        value = skip.get(key, "")
        if not isinstance(value, str):
            raise BotRefusal("state last_skip is invalid")
        result[key] = safe_text(value, 160)
    return result


def _normalize_state(data):
    if not isinstance(data, dict):
        raise BotRefusal("state file must be a JSON object")
    state = default_state()
    rotation = data.get("rotation")
    if rotation is not None:
        if not isinstance(rotation, dict):
            raise BotRefusal("state rotation is invalid")
        for key in ("repo_index", "slice"):
            value = rotation.get(key, 0)
            if not isinstance(value, int) or value < 0:
                raise BotRefusal("state rotation is invalid")
            state["rotation"][key] = value
    fingerprints = data.get("fingerprints")
    if fingerprints is not None:
        if not isinstance(fingerprints, dict):
            raise BotRefusal("state fingerprints is invalid")
        state["fingerprints"] = fingerprints
    if "last_failure" in data:
        state["last_failure"] = data.get("last_failure")
    if "last_skip" in data:
        state["last_skip"] = _normalize_last_skip(data.get("last_skip"))
    if "last_model_skip" in data:
        value = data.get("last_model_skip")
        if value is None or isinstance(value, dict):
            state["last_model_skip"] = value
    return state


def load_state(path, repo_root=None, enforce_outside=False):
    if enforce_outside:
        state_path = require_outside_repo(path, repo_root, "state file")
    else:
        state_path = Path(path).expanduser()
    if not state_path.exists():
        return default_state()
    try:
        data = json.loads(state_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        raise BotRefusal("state file is not valid JSON") from None
    return _normalize_state(data)


def save_state(path, state, repo_root=None, enforce_outside=False):
    if enforce_outside:
        state_path = require_outside_repo(path, repo_root, "state file")
    else:
        state_path = Path(path).expanduser()
    if not isinstance(state, dict):
        raise BotRefusal("state must be a JSON object")
    state_path.parent.mkdir(parents=True, exist_ok=True)
    temporary = state_path.with_name(state_path.name + ".tmp")
    temporary.write_text(json.dumps(state, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    try:
        os.chmod(temporary, 0o600)
    except OSError:
        pass
    temporary.replace(state_path)
    return state_path


def fingerprint_key(repo, role, fingerprint):
    validate_repo(repo)
    validate_role(role)
    validate_fingerprint(fingerprint)
    return repo + "|" + role + "|" + fingerprint


def fingerprint_cooling(state, repo, role, fingerprint, now=None, cooldown=COOLDOWN_SECONDS):
    key = fingerprint_key(repo, role, fingerprint)
    item = (state.get("fingerprints") or {}).get(key)
    if not isinstance(item, dict):
        return False
    seen = item.get("at")
    if not isinstance(seen, (int, float)):
        return False
    current = int(now if now is not None else time.time())
    return current - int(seen) < cooldown


def mark_fingerprint(state, repo, role, fingerprint, now=None, issue=None, url=None):
    key = fingerprint_key(repo, role, fingerprint)
    item = {"at": int(now if now is not None else time.time())}
    if issue is not None:
        item["issue"] = issue
    if url:
        item["url"] = url
    state.setdefault("fingerprints", {})[key] = item
    return item


def select_repo_slice(site, state):
    repos = site["repositories"]
    rotation = state.setdefault("rotation", {"repo_index": 0, "slice": 0})
    repo_index = int(rotation.get("repo_index", 0)) % len(repos)
    slice_index = max(0, int(rotation.get("slice", 0)))
    return repos[repo_index], slice_index


def advance_rotation_repo(site, state):
    repos = site["repositories"]
    if not repos:
        raise BotRefusal("site repositories must be non-empty")
    rotation = state.setdefault("rotation", {"repo_index": 0, "slice": 0})
    repo_index = int(rotation.get("repo_index", 0)) % len(repos)
    rotation["repo_index"] = (repo_index + 1) % len(repos)
    rotation["slice"] = 0
    return rotation


def advance_rotation(site, state, slice_count):
    repos = site["repositories"]
    rotation = state.setdefault("rotation", {"repo_index": 0, "slice": 0})
    repo_index = int(rotation.get("repo_index", 0)) % len(repos)
    slice_index = max(0, int(rotation.get("slice", 0)))
    if slice_count <= 0 or slice_index + 1 >= slice_count:
        rotation["repo_index"] = (repo_index + 1) % len(repos)
        rotation["slice"] = 0
    else:
        rotation["slice"] = slice_index + 1
    return rotation


def record_skip(state, repo, role, reason, now=None):
    validate_repo(repo)
    validate_role(role)
    skip = {
        "at": int(now if now is not None else time.time()),
        "repo": repo,
        "role": role,
        "reason": safe_text(reason, 160),
    }
    state["last_skip"] = skip
    return skip


def record_failure(state, repo, role, stage, check_index=None, exit_code=None, now=None):
    failure = {
        "at": int(now if now is not None else time.time()),
        "repo": repo,
        "role": role,
        "stage": stage,
    }
    if check_index is not None:
        failure["check_index"] = check_index
    if exit_code is not None:
        failure["exit_code"] = exit_code
    state["last_failure"] = failure
    return failure


def record_model_skip(state, repo, role, profile, reason, now=None):
    safe_reason = str(reason or "policy-error")
    if not re.fullmatch(r"[a-z0-9-]{1,80}", safe_reason):
        safe_reason = "policy-error"
    skip = {
        "at": int(now if now is not None else time.time()),
        "repo": repo,
        "role": role,
        "profile": profile,
        "reason": safe_reason,
    }
    state["last_model_skip"] = skip
    return skip


def github_request(
    method, path, token=None, body=None, api_url=DEFAULT_API_URL, timeout=60
):
    url = path if path.startswith("http") else api_url.rstrip("/") + path
    data = None
    if body is not None:
        data = json.dumps(body).encode("utf-8")
    headers = {
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
        "User-Agent": "podverse-pr-bot",
    }
    if token:
        headers["Authorization"] = "Bearer " + token
    if data is not None:
        headers["Content-Type"] = "application/json"
    request = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            payload = response.read().decode("utf-8")
    except urllib.error.HTTPError as exc:
        raise BotRefusal("github api error: " + str(exc.code)) from None
    except (urllib.error.URLError, OSError, TimeoutError):
        raise BotRefusal("github api unavailable") from None
    if not payload:
        return {}
    try:
        return json.loads(payload)
    except ValueError:
        raise BotRefusal("github api returned invalid JSON") from None


def open_bot_pr_records(repo, token, api_url=DEFAULT_API_URL):
    validate_repo(repo)
    assert_installation_token(token)
    records = []
    for page in range(1, 11):
        path = (
            "/repos/"
            + repo
            + "/pulls?state=open&per_page=100&page="
            + str(page)
        )
        pulls = github_request("GET", path, token=token, api_url=api_url)
        if not isinstance(pulls, list):
            raise BotRefusal("github api returned invalid pull list")
        for pull in pulls:
            if not isinstance(pull, dict):
                continue
            head = pull.get("head") or {}
            ref = head.get("ref") if isinstance(head, dict) else ""
            if not isinstance(ref, str):
                ref = ""
            labels = []
            raw_labels = pull.get("labels")
            if isinstance(raw_labels, list):
                for label in raw_labels:
                    if isinstance(label, dict):
                        name = label.get("name")
                    elif isinstance(label, str):
                        name = label
                    else:
                        name = None
                    if isinstance(name, str) and name:
                        labels.append(name)
            number = pull.get("number")
            if isinstance(number, bool) or not isinstance(number, int):
                number = None
            records.append(
                {"number": number, "head_ref": ref, "labels": labels}
            )
        if len(pulls) < 100:
            break
    return records


def open_bot_prs(repo, token, api_url=DEFAULT_API_URL):
    return open_bot_pr_records(repo, token, api_url=api_url)


def _role_pr_matches(record, role):
    label_role = publish_role(role)
    if PR_BOT_ROLE_LABEL_PREFIX + label_role in record.get("labels", ()):
        return True
    ref = record.get("head_ref", "")
    if not isinstance(ref, str):
        return False
    for name in {role, label_role}:
        if ref.startswith("bot/" + name + "/"):
            return True
    return False


def _repo_pr_matches(record):
    if PR_BOT_LABEL in record.get("labels", ()):
        return True
    ref = record.get("head_ref", "")
    if not isinstance(ref, str):
        return False
    match = BRANCH_RE.match(ref)
    if not match:
        return False
    branch_role = match.group(1)
    return branch_role in ROLES or branch_role in BRANCH_ROLE_TO_ROLE


def open_bot_pr_count(repo, role, token, api_url=DEFAULT_API_URL):
    validate_role(role)
    records = open_bot_pr_records(repo, token, api_url=api_url)
    return sum(1 for record in records if _role_pr_matches(record, role))


def check_pr_caps(
    repo,
    role,
    token,
    repo_cap=OPEN_PR_CAP_PER_REPO,
    role_cap=OPEN_PR_CAP_PER_ROLE,
    api_url=DEFAULT_API_URL,
):
    validate_repo(repo)
    validate_role(role)
    for name, cap in (("repo_cap", repo_cap), ("role_cap", role_cap)):
        if isinstance(cap, bool) or not isinstance(cap, int) or cap < 1:
            raise BotRefusal(name + " must be a positive integer")
    records = open_bot_pr_records(repo, token, api_url=api_url)
    role_open = sum(1 for record in records if _role_pr_matches(record, role))
    repo_open = sum(1 for record in records if _repo_pr_matches(record))
    reason = ""
    if repo_open >= repo_cap:
        reason = "repo-cap"
    elif role_open >= role_cap:
        reason = "role-cap"
    return {
        "ok": not reason,
        "reason": reason,
        "repo_open": repo_open,
        "role_open": role_open,
    }


def ensure_pr_cap(
    repo,
    role,
    token,
    cap=None,
    repo_cap=None,
    role_cap=None,
    api_url=DEFAULT_API_URL,
):
    effective_repo = OPEN_PR_CAP_PER_REPO if repo_cap is None else repo_cap
    effective_role = OPEN_PR_CAP_PER_ROLE if role_cap is None else role_cap
    if cap is not None:
        effective_role = cap
    result = check_pr_caps(
        repo,
        role,
        token,
        repo_cap=effective_repo,
        role_cap=effective_role,
        api_url=api_url,
    )
    if not result["ok"]:
        if result["reason"] == "role-cap":
            raise BotRefusal("open PR cap reached for " + role)
        raise BotRefusal("repository open PR cap reached")
    return result["role_open"]


def assert_branch_protection(repo, branch, token, api_url=DEFAULT_API_URL):
    validate_repo(repo)
    if (
        not isinstance(branch, str)
        or not BRANCH_NAME_RE.match(branch)
        or branch.startswith("bot/")
    ):
        raise BotRefusal("invalid protected branch")
    assert_installation_token(token)
    quoted_branch = urllib.parse.quote(branch, safe="")
    try:
        rules = github_request(
            "GET",
            "/repos/" + repo + "/rules/branches/" + quoted_branch,
            token=token,
            api_url=api_url,
        )
    except BotRefusal:
        raise BotRefusal(
            "required branch protection is unavailable for " + repo + "/" + branch
        ) from None
    if not isinstance(rules, list):
        raise BotRefusal("github api returned invalid branch rules")
    by_type = {}
    ruleset_ids = set()
    for rule in rules:
        if not isinstance(rule, dict):
            continue
        rule_type = rule.get("type")
        if isinstance(rule_type, str):
            by_type.setdefault(rule_type, []).append(rule)
        ruleset_id = rule.get("ruleset_id")
        if isinstance(ruleset_id, int) and not isinstance(ruleset_id, bool):
            ruleset_ids.add(ruleset_id)
    for required in ("deletion", "non_fast_forward", "pull_request"):
        if required not in by_type:
            raise BotRefusal(
                "repository branch protection is missing "
                + required
                + " for "
                + repo
                + "/"
                + branch
            )
    approvals = 0
    for rule in by_type["pull_request"]:
        parameters = rule.get("parameters")
        count = parameters.get("required_approving_review_count") if isinstance(parameters, dict) else None
        if isinstance(count, int) and not isinstance(count, bool) and count > approvals:
            approvals = count
    if approvals < 1:
        raise BotRefusal(
            "repository branch protection requires no approving review for "
            + repo
            + "/"
            + branch
        )
    if not ruleset_ids:
        raise BotRefusal(
            "repository branch protection ruleset is unknown for " + repo + "/" + branch
        )
    for ruleset_id in sorted(ruleset_ids):
        try:
            detail = github_request(
                "GET",
                "/repos/" + repo + "/rulesets/" + str(ruleset_id),
                token=token,
                api_url=api_url,
            )
        except BotRefusal:
            raise BotRefusal(
                "cannot verify branch protection bypass for " + repo + "/" + branch
            ) from None
        if not isinstance(detail, dict) or detail.get("current_user_can_bypass") != "never":
            raise BotRefusal(
                "repository branch protection is bypassable by the PR-bot App for "
                + repo
                + "/"
                + branch
            )
    return True


def validate_bot_branch(branch, role=None):
    if not isinstance(branch, str):
        raise BotRefusal("invalid bot branch")
    match = BRANCH_RE.match(branch)
    if not match:
        raise BotRefusal("branch must be bot/<role>/<slug>")
    branch_role, slug = match.group(1), match.group(2)
    canonical = (
        branch_role
        if branch_role in ROLES
        else BRANCH_ROLE_TO_ROLE.get(branch_role, "")
    )
    if not canonical:
        raise BotRefusal("unknown bot role")
    validate_role(canonical)
    validate_slug(slug)
    if branch in PROTECTED_BRANCHES:
        raise BotRefusal("refused protected branch")
    if role is not None:
        validate_role(role)
        if canonical != role:
            raise BotRefusal("branch role does not match")
    return branch_role, slug


def assert_installation_token(token):
    if not isinstance(token, str):
        raise BotRefusal("refusing missing GitHub App installation token")
    if token.startswith("github_pat_") or token.startswith("ghp_") or token.startswith("gho_"):
        raise BotRefusal("refusing personal GitHub token")
    if not token.startswith("ghs_") or len(token) < 12:
        raise BotRefusal("refusing non-installation GitHub token")
    return token


def _b64url_bytes(data):
    return base64.urlsafe_b64encode(data).rstrip(b"=")


def mint_app_jwt(app_id, private_key_pem, now=None, signer=None):
    if not isinstance(app_id, str) or not app_id.isdigit():
        raise BotRefusal("invalid GitHub App id")
    if not isinstance(private_key_pem, str) or "PRIVATE KEY" not in private_key_pem:
        raise BotRefusal("invalid GitHub App private key")
    issued = int(now if now is not None else time.time()) - 60
    header = {"alg": "RS256", "typ": "JWT"}
    payload = {"iat": issued, "exp": issued + 600, "iss": app_id}
    header_part = _b64url_bytes(
        json.dumps(header, separators=(",", ":")).encode("utf-8")
    )
    payload_part = _b64url_bytes(
        json.dumps(payload, separators=(",", ":")).encode("utf-8")
    )
    signing_input = header_part + b"." + payload_part
    signing = signer or _openssl_sign_rs256
    signature = signing(private_key_pem, signing_input)
    return signing_input.decode("ascii") + "." + _b64url_bytes(signature).decode("ascii")


def _openssl_sign_rs256(private_key_pem, signing_input):
    if shutil.which("openssl") is None:
        raise BotRefusal("openssl is required to sign the GitHub App assertion")
    handle = tempfile.NamedTemporaryFile(
        "w", prefix="pr-bot-app-key-", suffix=".pem", delete=False
    )
    path = Path(handle.name)
    try:
        handle.write(private_key_pem)
        handle.close()
        os.chmod(path, 0o600)
        done = subprocess.run(
            ["openssl", "dgst", "-sha256", "-sign", str(path)],
            input=signing_input,
            capture_output=True,
            timeout=30,
            check=False,
        )
    except OSError:
        raise BotRefusal("could not sign GitHub App assertion") from None
    finally:
        try:
            path.unlink()
        except OSError:
            pass
    if done.returncode != 0:
        raise BotRefusal("could not sign GitHub App assertion")
    return done.stdout


def _parse_env_text(text):
    values = {}
    for line in (text or "").splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#") or "=" not in stripped:
            continue
        key, value = stripped.split("=", 1)
        key = key.strip()
        value = value.strip().strip('"').strip("'")
        if key:
            values[key] = value
    return values


def openbao_get(path, key, runner=None):
    if runner is None:
        if shutil.which("bao") is None:
            raise BotRefusal("OpenBao CLI is unavailable")
        runner = subprocess.run
    done = runner(
        ["bao", "kv", "get", "-field", key, path],
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    if done.returncode != 0 or not done.stdout.strip():
        raise BotRefusal("OpenBao secret is unavailable")
    return done.stdout.strip()


def _env_first(env, keys):
    for key in keys:
        value = env.get(key)
        if value:
            return value
    return ""


def load_app_credentials(
    space, env=None, openbao_path=None, openbao_reader=None
):
    validate_space(space)
    values = os.environ if env is None else env
    if not openbao_path:
        openbao_path = values.get("PR_BOT_OPENBAO_PATH") or DEFAULT_OPENBAO_PATH
    upper = APP_PROFILE.replace("-pr-bot", "").replace("-", "_").upper()
    id_keys = ("PR_BOT_APP_ID", upper + "_PR_BOT_APP_ID")
    install_keys = ("PR_BOT_INSTALLATION_ID", upper + "_PR_BOT_INSTALLATION_ID")
    key_keys = ("PR_BOT_APP_PRIVATE_KEY", upper + "_PR_BOT_APP_PRIVATE_KEY")
    file_keys = ("PR_BOT_APP_KEY_FILE", upper + "_PR_BOT_APP_KEY_FILE")

    app_id = _env_first(values, id_keys)
    installation_id = _env_first(values, install_keys)
    private_key = _env_first(values, key_keys)
    key_file = _env_first(values, file_keys)

    if (not app_id or not (private_key or key_file)) and (
        openbao_reader is not None or shutil.which("bao") is not None
    ):
        reader = openbao_reader
        if reader is None:
            reader = lambda p, k: openbao_get(p, k)  # noqa: E731
        try:
            env_text = reader(openbao_path, APP_PROFILE + "_env")
            parsed = _parse_env_text(env_text)
            app_id = app_id or _env_first(parsed, id_keys)
            installation_id = installation_id or _env_first(parsed, install_keys)
            private_key = private_key or _env_first(parsed, key_keys)
            if not private_key and not key_file:
                private_key = reader(openbao_path, APP_PROFILE + "_github_app_pem")
        except BotRefusal:
            raise

    if private_key and "PRIVATE KEY" not in private_key and not private_key.startswith("-----"):
        key_file = private_key
        private_key = ""
    if not private_key and key_file:
        key_path = Path(key_file).expanduser()
        if not key_path.is_file():
            raise BotRefusal("GitHub App key file does not exist")
        try:
            private_key = key_path.read_text(encoding="utf-8")
        except OSError:
            raise BotRefusal("GitHub App key file cannot be read") from None

    if not app_id or not private_key:
        raise BotRefusal("GitHub App credentials are missing")
    return AppCredentials(space, app_id, installation_id, private_key)


def find_installation_id(jwt, api_url=DEFAULT_API_URL):
    result = github_request("GET", "/app/installations?per_page=100", token=jwt, api_url=api_url)
    if not isinstance(result, list) or len(result) != 1:
        raise BotRefusal("GitHub App installation id is required")
    installation_id = result[0].get("id") if isinstance(result[0], dict) else None
    if not isinstance(installation_id, int):
        raise BotRefusal("GitHub App installation id is unavailable")
    return str(installation_id)


def mint_installation_token(
    jwt, installation_id, api_url=DEFAULT_API_URL, request=None
):
    if not isinstance(installation_id, str) or not installation_id.isdigit():
        raise BotRefusal("invalid GitHub App installation id")
    api_call = request or github_request
    result = api_call(
        "POST",
        "/app/installations/" + installation_id + "/access_tokens",
        token=jwt,
        body={},
        api_url=api_url,
    )
    token = result.get("token") if isinstance(result, dict) else None
    if not isinstance(token, str) or not token.startswith("ghs_"):
        raise BotRefusal("GitHub App token response was not an installation token")
    return token


def mint_github_token(credentials, api_url=DEFAULT_API_URL, request=None):
    if not isinstance(credentials, AppCredentials):
        raise BotRefusal("GitHub App credentials are required")
    app_jwt = mint_app_jwt(credentials.app_id, credentials.private_key)
    installation_id = credentials.installation_id
    if not installation_id:
        installation_id = find_installation_id(app_jwt, api_url=api_url)
    return mint_installation_token(
        app_jwt, installation_id, api_url=api_url, request=request
    )


def git_auth_env(token, base_env=None):
    assert_installation_token(token)
    env = dict(os.environ if base_env is None else base_env)
    env["GIT_TERMINAL_PROMPT"] = "0"
    env["GIT_CONFIG_COUNT"] = "1"
    env["GIT_CONFIG_KEY_0"] = "http.extraHeader"
    credentials = base64.b64encode(
        ("x-access-token:" + token).encode("ascii")
    ).decode("ascii")
    env["GIT_CONFIG_VALUE_0"] = "Authorization: Basic " + credentials
    return env


def run_git(args, cwd, env=None, timeout=300):
    try:
        done = subprocess.run(
            ["git"] + list(args),
            cwd=str(cwd),
            env=env,
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        raise BotRefusal("git command failed") from None
    if done.returncode != 0:
        raise BotRefusal("git " + str(args[0] if args else "command") + " failed")
    return done


def remote_branch_exists(repo_dir, repo, branch, token):
    validate_repo(repo)
    validate_bot_branch(branch)
    env = git_auth_env(token)
    url = "https://github.com/" + repo + ".git"
    done = run_git(
        ["ls-remote", "--heads", url, "refs/heads/" + branch],
        cwd=repo_dir,
        env=env,
    )
    return bool(done.stdout.strip())


def push_branch(repo_dir, repo, branch, token):
    validate_repo(repo)
    validate_bot_branch(branch)
    env = git_auth_env(token)
    url = "https://github.com/" + repo + ".git"
    run_git(
        ["push", url, "refs/heads/" + branch + ":refs/heads/" + branch],
        cwd=repo_dir,
        env=env,
    )
    return branch
