#!/usr/bin/env python3
"""Hermes CI test-triage digest, decisions, and GitHub API helpers.

The job reads normalized ``test-run-summary.json`` artifacts for watched
workflow runs through a short-lived GitHub App installation token. It prints a
compact digest for the model, applies the model's decision file, and keeps its
cursor and pending work beside the state file on the operator's computer.

Nothing here commits state or secret values. All report text is untrusted data
and is redacted and bounded before it is printed or published.
"""

from __future__ import annotations

import base64
import copy
import hashlib
import io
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
import zipfile
from datetime import datetime, timedelta, timezone
from pathlib import Path

PROFILE = "podverse-ci-triage"
_CANDIDATE_ROOT = Path(__file__).resolve().parents[1]
REPO_ROOT = (
    _CANDIDATE_ROOT if (_CANDIDATE_ROOT / "docs" / "test-triage.md").is_file() else None
)
API_BASE = os.environ.get("TEST_TRIAGE_GITHUB_API_URL", "https://api.github.com").rstrip("/")
REDACTED = "[REDACTED]"
MAX_SUMMARY_BYTES = 5 * 1024 * 1024
MAX_ARTIFACT_BYTES = 100 * 1024 * 1024
MAX_DECISION_BYTES = 1024 * 1024
INITIAL_LOOKBACK_HOURS = 48
DEPLOY_FAILURE_CONCLUSIONS = {"failure", "timed_out", "startup_failure"}
SUCCESS_CONCLUSION = "success"
CLASSIFICATIONS = ("bad-test", "flaky", "product-bug", "infra", "unknown")
PRIORITIES = ("high", "medium", "low")
COMMENT_REASONS = ("changed", "recovered", "still-broken")
STILL_BROKEN_HIGH_SECONDS = 3600
STILL_BROKEN_DEFAULT_SECONDS = 86400
FINGERPRINT_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_./-]{0,199}$")
REPO_RE = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")
BRANCH_RE = re.compile(r"^[A-Za-z0-9._/-]+$")
WORKFLOW_FILE_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*\.ya?ml$")
ARTIFACT_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,99}$")
COMMIT_SHA_RE = re.compile(r"^[0-9a-f]{40}$")
CODE_PATH_RE = re.compile(r"^[A-Za-z0-9._@+-]+(?:/[A-Za-z0-9._@+-]+)*$")
MAX_CODE_LINKS = 5
MAX_CODE_LINE = 1_000_000
MAX_CODE_NOTE = 200
MARKER_PREFIX = "ci-test-fingerprint"
MARKER_PARSE_RE = re.compile(r"<!--\s*ci-test-fingerprint:\s*([^\s>]+)\s*-->")

HEADER_PATTERNS = [
    (
        re.compile(r"\b((?:Proxy-)?Authorization\s*:\s*)[^\r\n]+", re.I),
        r"\1" + REDACTED,
    ),
    (
        re.compile(r"\b((?:Set-)?Cookie\s*:\s*)[^\r\n]+", re.I),
        r"\1" + REDACTED,
    ),
]
QUERY_PATTERN = re.compile(
    r"([?&](?:password|passwd|pwd|token|access_token|refresh_token|id_token|"
    r"api[_-]?key|apikey|secret|client_secret|auth|authorization|session|"
    r"sessionid|cookie|key)=)([^&#\s\"'<>]+)",
    re.I,
)
URL_CREDENTIALS_PATTERN = re.compile(r"\b([a-z][a-z0-9+.-]*://)([^/\s:@]+):([^/\s@]+)@", re.I)
BEARER_PATTERN = re.compile(r"\b(Bearer|Basic)\s+[A-Za-z0-9._~+/=-]+", re.I)
SECRET_WORD = (
    r"SECRET|TOKEN|PASSWORD|PASSWD|PWD|API[_-]?KEY|APIKEY|ACCESS[_-]?KEY|"
    r"PRIVATE[_-]?KEY|AUTHORIZATION|AUTH|CREDENTIAL|COOKIE|SESSION"
)
SECRET_KEY_SOURCE = rf"[A-Za-z0-9_.-]*(?:{SECRET_WORD})[A-Za-z0-9_.-]*"
ENV_ASSIGNMENT_PATTERN = re.compile(
    rf"""(^|[\s;,{{"'])({SECRET_KEY_SOURCE})(\s*=\s*)(?:"([^"\r\n]*)"|'([^'\r\n]*)'|([^\s"'&,;]+))""",
    re.I,
)
JSON_ASSIGNMENT_PATTERN = re.compile(
    rf'("(?:[^"\\]|\\.)*?(?:{SECRET_WORD})(?:[^"\\]|\\.)*?"\s*:\s*)"(?:[^"\\]|\\.)*"',
    re.I,
)
TOKEN_SHAPE_PATTERNS = [
    re.compile(r"\bgh[pousr]_[A-Za-z0-9]{20,}\b"),
    re.compile(r"\bgithub_pat_[A-Za-z0-9_]{20,}\b"),
    re.compile(r"\bAKIA[0-9A-Z]{16}\b"),
    re.compile(r"\beyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\b"),
]
PRIVATE_KEY_BLOCK = re.compile(
    r"-----BEGIN [A-Z ]*PRIVATE KEY-----[\s\S]*?-----END [A-Z ]*PRIVATE KEY-----"
)

NON_PUBLIC_PATTERNS = [
    re.compile(r"tskey-[A-Za-z0-9-]+", re.I),
    re.compile(r"gh[pousr]_[A-Za-z0-9]{20,}", re.I),
    re.compile(r"github_pat_[A-Za-z0-9_]{20,}", re.I),
    re.compile(r"eyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.", re.I),
    re.compile(r"BEGIN [A-Z ]*PRIVATE KEY", re.I),
    re.compile(r"[a-z]+://[^ /:@]+:[^ /@]+@", re.I),
    re.compile(r"(password|passwd|secret|token|api[_-]?key|authorization)[^A-Za-z0-9]{0,3}[:=]", re.I),
    re.compile(r"ntfy\.sh/", re.I),
    re.compile(r"\.ts\.net", re.I),
    re.compile(r"100\.(6[4-9]|[7-9][0-9]|1[01][0-9]|12[0-7])\.[0-9]+\.[0-9]+"),
    re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}"),
]


class Refuse(Exception):
    """A safe, value-free refusal the caller may print."""


def _real(path):
    return Path(os.path.realpath(str(path)))


def is_inside_repo(path):
    if REPO_ROOT is None:
        return False
    try:
        _real(path).relative_to(_real(REPO_ROOT))
        return True
    except ValueError:
        return False


def require_outside_repo(path, label):
    if is_inside_repo(path):
        raise Refuse(f"{label} is inside this repository")
    return Path(path)


def _setting(name):
    value = os.environ.get(name, "").strip()
    if value:
        return value
    env_file = os.environ.get("TEST_TRIAGE_ENV_FILE", "").strip()
    path = Path(env_file) if env_file else Path.home() / ".hermes" / "profiles" / PROFILE / ".env"
    try:
        if not path.is_file():
            return ""
        for line in path.read_text(encoding="utf-8").splitlines():
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, raw = line.split("=", 1)
            if key.strip() == name:
                return raw.strip().strip('"').strip("'")
    except OSError:
        return ""
    return ""


def _default_state_path():
    return Path.home() / ".hermes" / "jobs" / PROFILE / "state.json"


def site_path():
    raw = os.environ.get("TEST_TRIAGE_SITE", "").strip()
    if not raw:
        raise Refuse("set TEST_TRIAGE_SITE outside this repository")
    path = Path(raw)
    if not path.is_file():
        raise Refuse("TEST_TRIAGE_SITE file not found")
    return require_outside_repo(path, "site file")


def state_path():
    raw = os.environ.get("TEST_TRIAGE_STATE_FILE", "").strip()
    path = Path(raw) if raw else _default_state_path()
    return require_outside_repo(path, "state file")


def load_site():
    path = site_path()
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        raise Refuse("site file is not valid JSON")
    if not isinstance(data, dict):
        raise Refuse("site file must be a JSON object")
    product = data.get("product")
    repo = data.get("repo")
    branch = data.get("branch")
    workflows = data.get("workflows")
    if not isinstance(product, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}", product):
        raise Refuse("site product is invalid")
    if not isinstance(repo, str) or not REPO_RE.fullmatch(repo):
        raise Refuse("site repo is invalid")
    if not isinstance(branch, str) or not branch or not BRANCH_RE.fullmatch(branch) or ".." in branch:
        raise Refuse("site branch is invalid")
    if not isinstance(workflows, list) or not workflows or len(workflows) > 20:
        raise Refuse("site workflows are invalid")
    normalized = []
    seen = set()
    for entry in workflows:
        if not isinstance(entry, dict):
            raise Refuse("site workflow entry is invalid")
        workflow = entry.get("workflow")
        artifact = entry.get("artifact")
        summary = entry.get("summary")
        entry_branch = entry.get("branch", branch)
        if not isinstance(workflow, str) or not WORKFLOW_FILE_RE.fullmatch(workflow):
            raise Refuse("site workflow file is invalid")
        if not isinstance(artifact, str) or not ARTIFACT_RE.fullmatch(artifact):
            raise Refuse("site workflow artifact is invalid")
        if not isinstance(summary, str) or not summary:
            raise Refuse("site workflow summary path is invalid")
        summary_path = Path(summary)
        if summary_path.is_absolute() or ".." in summary_path.parts or "\\" in summary:
            raise Refuse("site workflow summary path is invalid")
        if not isinstance(entry_branch, str):
            raise Refuse("site workflow branch is invalid")
        if entry_branch != "*" and (
            not entry_branch or not BRANCH_RE.fullmatch(entry_branch) or ".." in entry_branch
        ):
            raise Refuse("site workflow branch is invalid")
        key = (workflow, entry_branch, artifact, summary)
        if key in seen:
            continue
        seen.add(key)
        normalized.append(
            {
                "workflow": workflow,
                "branch": entry_branch,
                "artifact": artifact,
                "summary": summary,
            }
        )
    return {"product": product, "repo": repo, "branch": branch, "workflows": normalized}


def new_state():
    return {
        "cursor": "",
        "seen_run_ids": [],
        "cursor_target": "",
        "target_run_ids": [],
        "pending": {},
        "issues": {},
        "comments": {},
    }


def load_state(path, allow_missing):
    if path.exists():
        require_outside_repo(path, "state file")
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            raise Refuse("state file is not valid JSON")
        if not isinstance(data, dict):
            raise Refuse("state file must be a JSON object")
        state = new_state()
        state.update(data)
        for key in ("cursor", "cursor_target"):
            if not isinstance(state.get(key), str):
                raise Refuse("state file is invalid")
        for key in ("seen_run_ids", "target_run_ids"):
            if not isinstance(state.get(key), list) or not all(
                isinstance(item, str) for item in state[key]
            ):
                raise Refuse("state file is invalid")
        for key in ("pending", "issues", "comments"):
            if not isinstance(state.get(key), dict):
                raise Refuse("state file is invalid")
        return state
    if not allow_missing:
        raise Refuse("state file does not exist; run the digest first")
    return new_state()


def save_state(path, state):
    path = require_outside_repo(path, "state file")
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + ".tmp")
    temporary.write_text(json.dumps(state, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    os.chmod(temporary, 0o600)
    temporary.replace(path)
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass


def redact_text(value):
    text = "" if value is None else str(value)
    if not text:
        return text
    for pattern, replacement in HEADER_PATTERNS:
        text = pattern.sub(replacement, text)
    text = PRIVATE_KEY_BLOCK.sub(REDACTED, text)
    text = BEARER_PATTERN.sub(r"\1 " + REDACTED, text)
    text = URL_CREDENTIALS_PATTERN.sub(r"\1" + REDACTED + "@", text)
    text = QUERY_PATTERN.sub(r"\1" + REDACTED, text)
    text = JSON_ASSIGNMENT_PATTERN.sub(r'\1"' + REDACTED + '"', text)

    def replace_assignment(match):
        leading, name, separator = match.group(1), match.group(2), match.group(3)
        if match.group(4) is not None:
            value = f'"{REDACTED}"'
        elif match.group(5) is not None:
            value = f"'{REDACTED}'"
        else:
            value = REDACTED
        return f"{leading}{name}{separator}{value}"

    text = ENV_ASSIGNMENT_PATTERN.sub(replace_assignment, text)
    for pattern in TOKEN_SHAPE_PATTERNS:
        text = pattern.sub(REDACTED, text)
    return text


def clean_field(value, limit):
    text = redact_text(value if isinstance(value, str) else "")
    text = re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]+", " ", text)
    text = re.sub(r"\s+", " ", text).strip()
    if len(text) > limit:
        text = text[: max(0, limit - 3)].rstrip() + "..."
    return text


def parse_iso(value):
    if not isinstance(value, str) or not value:
        raise Refuse("timestamp is invalid")
    try:
        moment = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        raise Refuse("timestamp is invalid")
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    return moment.astimezone(timezone.utc)


def normalize_iso(value):
    return parse_iso(value).strftime("%Y-%m-%dT%H:%M:%SZ")


def _b64(raw):
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def mint_jwt(app_id, key_text):
    if not str(app_id).isdigit():
        raise Refuse("TEST_TRIAGE_APP_ID is invalid")
    if not key_text or "PRIVATE KEY" not in key_text or "BEGIN" not in key_text:
        raise Refuse("GitHub App private key is missing or invalid")
    now = int(time.time())
    header = _b64(
        json.dumps({"alg": "RS256", "typ": "JWT"}, separators=(",", ":")).encode("utf-8")
    )
    payload = _b64(
        json.dumps(
            {"iat": now - 60, "exp": now + 540, "iss": str(app_id)},
            separators=(",", ":"),
        ).encode("utf-8")
    )
    key_path = None
    temp_path = None
    try:
        raw_key = _setting("TEST_TRIAGE_APP_PRIVATE_KEY")
        if raw_key:
            handle = tempfile.NamedTemporaryFile(
                "w", prefix="test-triage-key-", suffix=".pem", delete=False
            )
            temp_path = Path(handle.name)
            handle.write(raw_key if raw_key.endswith("\n") else raw_key + "\n")
            handle.close()
            os.chmod(temp_path, 0o600)
            key_path = temp_path
        else:
            raw_path = _setting("TEST_TRIAGE_APP_KEY_FILE")
            key_path = (
                Path(raw_path)
                if raw_path
                else Path.home() / ".hermes" / "profiles" / PROFILE / "github-app.pem"
            )
            require_outside_repo(key_path, "app key file")
        signed = subprocess.run(
            ["openssl", "dgst", "-sha256", "-sign", str(key_path)],
            input=f"{header}.{payload}".encode("ascii"),
            capture_output=True,
            check=False,
        )
    except OSError:
        raise Refuse("could not sign the GitHub App JWT")
    finally:
        if temp_path is not None:
            try:
                temp_path.unlink()
            except OSError:
                pass
    if signed.returncode != 0 or not signed.stdout:
        raise Refuse("could not sign the GitHub App JWT")
    return f"{header}.{payload}.{_b64(signed.stdout)}"


def _strip_authorization(request):
    for container in (request.headers, request.unredirected_hdrs):
        for key in list(container):
            if key.lower() == "authorization":
                del container[key]


class _SafeRedirectHandler(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        new_request = super().redirect_request(req, fp, code, msg, headers, newurl)
        if new_request is not None:
            old_host = urllib.parse.urlsplit(req.full_url).netloc
            new_host = urllib.parse.urlsplit(newurl).netloc
            if new_host != old_host:
                _strip_authorization(new_request)
        return new_request


def _api_request(method, path, bearer, body=None, raw=False):
    url = path if path.startswith("http") else API_BASE + path
    headers = {
        "Authorization": f"Bearer {bearer}",
        "Accept": "application/vnd.github+json",
        "User-Agent": "podverse-ci-triage",
        "X-GitHub-Api-Version": "2022-11-28",
    }
    data = None
    if body is not None:
        data = json.dumps(body, separators=(",", ":")).encode("utf-8")
        headers["Content-Type"] = "application/json"
    request = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(request, timeout=60) as response:
            payload = response.read()
    except urllib.error.HTTPError as exc:
        raise Refuse(f"GitHub API {exc.code} for {urllib.parse.urlsplit(url).path}")
    except (urllib.error.URLError, TimeoutError, OSError):
        raise Refuse("GitHub API is unavailable")
    if raw:
        return payload
    try:
        return json.loads(payload.decode("utf-8")) if payload else {}
    except (UnicodeDecodeError, ValueError):
        raise Refuse("GitHub API returned invalid JSON")


def api_list(bearer, path):
    items = []
    separator = "&" if "?" in path else "?"
    for page in range(1, 21):
        batch = _api_request("GET", f"{path}{separator}per_page=100&page={page}", bearer)
        if not isinstance(batch, list):
            raise Refuse("GitHub API list response is invalid")
        items.extend(batch)
        if len(batch) < 100:
            return items
    return items


def check_permissions(permissions, selection):
    if selection != "selected":
        raise Refuse("install the app on the one repository only")
    if not isinstance(permissions, dict):
        raise Refuse("app permissions are invalid")
    if permissions.get("actions") != "read":
        raise Refuse("app needs Actions read permission")
    if permissions.get("issues") != "write":
        raise Refuse("app needs Issues write permission")
    if permissions.get("metadata") != "read":
        raise Refuse("app needs Metadata read permission")
    for name, level in permissions.items():
        if level in ("read", "none"):
            continue
        if name == "issues" and level == "write":
            continue
        raise Refuse(f"app permission is too broad: {name}")


def _verify_repository(bearer, expected):
    data = _api_request("GET", "/installation/repositories?per_page=100", bearer)
    if not isinstance(data, dict):
        raise Refuse("installation repositories response is invalid")
    repos = data.get("repositories")
    names = []
    if isinstance(repos, list):
        for repo in repos:
            if isinstance(repo, dict) and isinstance(repo.get("full_name"), str):
                names.append(repo["full_name"])
    if data.get("total_count") != 1 or names != [expected]:
        raise Refuse("install the app on the one repository only")


def github_token(site):
    override = _setting("TEST_TRIAGE_GITHUB_TOKEN")
    if override:
        if not override.startswith("ghs_") or any(ch.isspace() for ch in override):
            raise Refuse("token must be a short-lived GitHub App installation token")
        _verify_repository(override, site["repo"])
        return override
    app_id = _setting("TEST_TRIAGE_APP_ID")
    key_text = _setting("TEST_TRIAGE_APP_PRIVATE_KEY")
    if not key_text:
        raw_path = _setting("TEST_TRIAGE_APP_KEY_FILE")
        key_path = (
            Path(raw_path)
            if raw_path
            else Path.home() / ".hermes" / "profiles" / PROFILE / "github-app.pem"
        )
        require_outside_repo(key_path, "app key file")
        try:
            key_text = key_path.read_text(encoding="utf-8")
        except OSError:
            raise Refuse("GitHub App private key is missing or unreadable")
    jwt = mint_jwt(app_id, key_text)
    installation_id = _setting("TEST_TRIAGE_INSTALLATION_ID")
    if installation_id:
        if not installation_id.isdigit():
            raise Refuse("TEST_TRIAGE_INSTALLATION_ID is invalid")
        install_id = installation_id
    else:
        installations = _api_request("GET", "/app/installations", jwt)
        if not isinstance(installations, list) or len(installations) != 1:
            raise Refuse("install the app once on the product repository")
        installation = installations[0] if isinstance(installations[0], dict) else {}
        owner = site["repo"].split("/", 1)[0]
        account = installation.get("account") if isinstance(installation.get("account"), dict) else {}
        if account.get("login") != owner:
            raise Refuse("install the app on the product organization only")
        install_id = installation.get("id")
        if not isinstance(install_id, int):
            raise Refuse("GitHub App installation id is invalid")
        install_id = str(install_id)
    issued = _api_request(
        "POST",
        f"/app/installations/{install_id}/access_tokens",
        jwt,
        body={},
    )
    if not isinstance(issued, dict):
        raise Refuse("GitHub App token response is invalid")
    check_permissions(issued.get("permissions"), issued.get("repository_selection"))
    token = issued.get("token")
    if not isinstance(token, str) or not token.startswith("ghs_") or any(ch.isspace() for ch in token):
        raise Refuse("GitHub App token is invalid")
    _verify_repository(token, site["repo"])
    return token


def _fetch_workflow_runs(token, site, entry, cutoff):
    workflow = entry["workflow"]
    branch = entry["branch"]
    params = {"status": "completed", "per_page": "100"}
    if branch != "*":
        params["branch"] = branch
    runs = []
    for page in range(1, 11):
        query = dict(params, page=str(page))
        path = (
            f"/repos/{site['repo']}/actions/workflows/"
            f"{urllib.parse.quote(workflow, safe='._-')}/runs?{urllib.parse.urlencode(query)}"
        )
        data = _api_request("GET", path, token)
        if not isinstance(data, dict) or not isinstance(data.get("workflow_runs"), list):
            raise Refuse("workflow runs response is invalid")
        batch = data["workflow_runs"]
        runs.extend(batch)
        if len(batch) < 100:
            break
        oldest = batch[-1] if isinstance(batch[-1], dict) else {}
        stamp = oldest.get("updated_at") or oldest.get("created_at")
        try:
            if stamp and parse_iso(stamp) < cutoff:
                break
        except Refuse:
            break
    return runs


def _fetch_artifacts(token, repo, run_id):
    path = f"/repos/{repo}/actions/runs/{run_id}/artifacts?per_page=100"
    data = _api_request("GET", path, token)
    if not isinstance(data, dict) or not isinstance(data.get("artifacts"), list):
        raise Refuse("workflow artifacts response is invalid")
    return [item for item in data["artifacts"] if isinstance(item, dict)]


def _select_artifact(artifacts, name):
    matches = [
        item
        for item in artifacts
        if item.get("name") == name and item.get("expired") is not True and isinstance(item.get("id"), int)
    ]
    if not matches:
        return None
    matches.sort(
        key=lambda item: (
            item.get("created_at") or "",
            item.get("id") or 0,
        )
    )
    return matches[-1]


def _download_artifact(token, repo, artifact_id):
    path = f"/repos/{repo}/actions/artifacts/{artifact_id}/zip"
    url = API_BASE + path
    request = urllib.request.Request(
        url,
        headers={
            "Authorization": f"Bearer {token}",
            "Accept": "application/vnd.github+json",
            "User-Agent": "podverse-ci-triage",
            "X-GitHub-Api-Version": "2022-11-28",
        },
    )
    opener = urllib.request.build_opener(_SafeRedirectHandler())
    try:
        with opener.open(request, timeout=60) as response:
            data = response.read(MAX_ARTIFACT_BYTES + 1)
    except urllib.error.HTTPError as exc:
        raise Refuse(f"GitHub API {exc.code} for {path}")
    except (urllib.error.URLError, TimeoutError, OSError):
        raise Refuse("GitHub API is unavailable")
    if len(data) > MAX_ARTIFACT_BYTES:
        raise Refuse("report artifact is too large")
    return data


def _summary_from_zip(raw, summary_path):
    try:
        with zipfile.ZipFile(io.BytesIO(raw)) as archive:
            names = set(archive.namelist())
            if summary_path not in names:
                return None
            info = archive.getinfo(summary_path)
            if info.file_size > MAX_SUMMARY_BYTES:
                raise Refuse("report summary is too large")
            payload = archive.read(info)
    except Refuse:
        raise
    except (zipfile.BadZipFile, OSError, KeyError):
        raise Refuse("report artifact is not a valid zip")
    if len(payload) > MAX_SUMMARY_BYTES:
        raise Refuse("report summary is too large")
    try:
        summary = json.loads(payload.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        raise Refuse("report summary is not valid JSON")
    if not isinstance(summary, dict):
        raise Refuse("report summary is invalid")
    return summary


def _load_run_summary(token, site, entry, artifact):
    raw = _download_artifact(token, site["repo"], artifact["id"])
    summary = _summary_from_zip(raw, entry["summary"])
    if summary is None:
        return None
    if not isinstance(summary.get("suites", []), list) or not isinstance(
        summary.get("failures", []), list
    ):
        raise Refuse("report summary is invalid")
    return summary


def _safe_fingerprint(value):
    return isinstance(value, str) and bool(FINGERPRINT_RE.fullmatch(value))


def _normalize_commit_sha(value):
    if not isinstance(value, str):
        return ""
    value = value.strip().lower()
    return value if COMMIT_SHA_RE.fullmatch(value) else ""


def _failure_pending_item(state, site, entry, run, failure, run_id, run_url):
    fingerprint = failure.get("fingerprint")
    if not _safe_fingerprint(fingerprint):
        return None
    suite = failure.get("suiteId") if isinstance(failure.get("suiteId"), str) else ""
    platform = failure.get("platform") if isinstance(failure.get("platform"), str) else ""
    test_name = failure.get("testName") if isinstance(failure.get("testName"), str) else ""
    file_name = failure.get("file") if isinstance(failure.get("file"), str) else ""
    message = failure.get("message") if isinstance(failure.get("message"), str) else ""
    item = {
        "kind": "failure",
        "fingerprint": fingerprint,
        "suite": clean_field(suite, 80),
        "platform": clean_field(platform, 40),
        "test": clean_field(test_name, 200),
        "file": clean_field(file_name, 300),
        "message": clean_field(message, 300),
        "run_id": run_id,
        "run_url": run_url,
        "workflow": entry["workflow"],
        "artifact": f"{entry['artifact']}/{entry['summary']}",
    }
    head_sha = _normalize_commit_sha(run.get("head_sha"))
    if head_sha:
        item["head_sha"] = head_sha
    existing = state["issues"].get(fingerprint)
    if isinstance(existing, dict) and isinstance(existing.get("issue"), int):
        item["existing_issue"] = existing["issue"]
    return item


def _recovery_items(state, entry, run_id, run_url, passed_suites, pending):
    existing_recoveries = {
        item.get("fingerprint")
        for item in pending.values()
        if isinstance(item, dict) and item.get("kind") == "recovered"
    }
    for fingerprint, issue in sorted(state["issues"].items()):
        if not _safe_fingerprint(fingerprint) or fingerprint in existing_recoveries:
            continue
        if not isinstance(issue, dict) or issue.get("recovered") is True:
            continue
        if issue.get("workflow") != entry["workflow"]:
            continue
        issue_number = issue.get("issue")
        if not isinstance(issue_number, int):
            continue
        suite = issue.get("suite")
        if not isinstance(suite, str) or not suite:
            parts = fingerprint.split("/")
            suite = parts[1] if len(parts) > 2 and parts[0] == "test-failure" else ""
        if suite not in passed_suites:
            continue
        key = f"{run_id}:recovered:{fingerprint}"
        pending[key] = {
            "kind": "recovered",
            "fingerprint": fingerprint,
            "issue": issue_number,
            "suite": clean_field(suite, 80),
            "platform": clean_field(issue.get("platform", ""), 40),
            "run_id": run_id,
            "run_url": run_url,
            "workflow": entry["workflow"],
            "artifact": f"{entry['artifact']}/{entry['summary']}",
        }
        existing_recoveries.add(fingerprint)


def _digest_lines(state, runs_examined):
    pending = state["pending"]
    if not pending:
        return []
    open_issues = []
    for fingerprint, issue in sorted(state["issues"].items()):
        if not isinstance(issue, dict) or issue.get("recovered") is True:
            continue
        open_issues.append(
            {
                "issue": issue.get("issue"),
                "url": issue.get("url", ""),
                "title": issue.get("title", ""),
                "fingerprint": fingerprint,
                "suite": issue.get("suite", ""),
                "classification": issue.get("classification", ""),
            }
        )
    header = {
        "kind": "sweep",
        "runs_examined": runs_examined,
        "pending": len(pending),
    }
    if open_issues:
        header["open_issues"] = open_issues[:100]
    lines = [json.dumps(header, separators=(",", ":"))]
    for key in sorted(pending):
        item = pending[key]
        if not isinstance(item, dict):
            continue
        if item.get("kind") == "recovered":
            line = {
                "kind": "recovered",
                "fingerprint": item.get("fingerprint", ""),
                "issue": item.get("issue"),
                "suite": item.get("suite", ""),
                "run_id": item.get("run_id", ""),
                "run_url": item.get("run_url", ""),
                "workflow": item.get("workflow", ""),
                "artifact": item.get("artifact", ""),
            }
        else:
            line = {
                "kind": "failure",
                "fingerprint": item.get("fingerprint", ""),
                "suite": item.get("suite", ""),
                "platform": item.get("platform", ""),
                "file": item.get("file", ""),
                "test": item.get("test", ""),
                "message": item.get("message", ""),
                "run_id": item.get("run_id", ""),
                "run_url": item.get("run_url", ""),
                "workflow": item.get("workflow", ""),
                "artifact": item.get("artifact", ""),
            }
            if isinstance(item.get("head_sha"), str):
                line["head_sha"] = item["head_sha"]
            if isinstance(item.get("existing_issue"), int):
                line["existing_issue"] = item["existing_issue"]
        lines.append(json.dumps(line, ensure_ascii=False, separators=(",", ":")))
    return lines


def run_digest(site, token, state, dry_run):
    working = copy.deepcopy(state) if dry_run else state
    for key in ("cursor", "seen_run_ids", "cursor_target", "target_run_ids"):
        if key not in working:
            working.update(new_state())
            break
    now = datetime.now(timezone.utc)
    cursor = working.get("cursor") or ""
    cursor_dt = parse_iso(cursor) if cursor else now - timedelta(hours=INITIAL_LOOKBACK_HOURS)
    target = working.get("cursor_target") or ""
    target_dt = parse_iso(target) if target else None
    target_ids = set(working.get("target_run_ids") or [])
    seen_ids = set(working.get("seen_run_ids") or [])
    runs = []
    seen_fetch = set()
    for entry in site["workflows"]:
        batch = _fetch_workflow_runs(token, site, entry, cursor_dt)
        for run in batch:
            if not isinstance(run, dict):
                continue
            if run.get("status") != "completed" or not isinstance(run.get("id"), int):
                continue
            run_id = str(run["id"])
            if run_id in seen_fetch:
                continue
            stamp = run.get("updated_at") or run.get("run_started_at") or run.get("created_at")
            try:
                updated = normalize_iso(stamp)
                updated_dt = parse_iso(updated)
            except Refuse:
                continue
            branch = run.get("head_branch")
            if entry["branch"] != "*" and branch != entry["branch"]:
                continue
            if updated_dt < cursor_dt:
                continue
            if cursor and updated == cursor and run_id in seen_ids:
                continue
            if target_dt is not None:
                if updated_dt < target_dt:
                    continue
                if updated == target and run_id in target_ids:
                    continue
            seen_fetch.add(run_id)
            runs.append((updated, run_id, entry, run))
    runs.sort(key=lambda item: (parse_iso(item[0]), item[1].zfill(20)))
    runs_examined = len(runs)
    pending = working["pending"]

    for updated, run_id, entry, run in runs:
        if not working.get("cursor_target") or parse_iso(updated) > parse_iso(working["cursor_target"]):
            working["cursor_target"] = updated
            working["target_run_ids"] = [run_id]
        elif updated == working["cursor_target"] and run_id not in working["target_run_ids"]:
            working["target_run_ids"].append(run_id)

        conclusion = run.get("conclusion")
        if conclusion not in DEPLOY_FAILURE_CONCLUSIONS and conclusion != SUCCESS_CONCLUSION:
            continue
        artifacts = _fetch_artifacts(token, site["repo"], run_id)
        artifact = _select_artifact(artifacts, entry["artifact"])
        if artifact is None:
            continue
        summary = _load_run_summary(token, site, entry, artifact)
        if summary is None:
            continue
        run_url = run.get("html_url")
        if not isinstance(run_url, str) or not run_url.startswith(
            f"https://github.com/{site['repo']}/actions/runs/"
        ):
            run_url = f"https://github.com/{site['repo']}/actions/runs/{run_id}"
        status = summary.get("status")
        suites = [item for item in summary.get("suites", []) if isinstance(item, dict)]
        failures = [item for item in summary.get("failures", []) if isinstance(item, dict)]
        if conclusion == SUCCESS_CONCLUSION and status == "passed":
            passed_suites = {
                item.get("id")
                for item in suites
                if item.get("status") == "passed" and isinstance(item.get("id"), str)
            }
            _recovery_items(working, entry, run_id, run_url, passed_suites, pending)
            continue
        if conclusion in DEPLOY_FAILURE_CONCLUSIONS or status == "failed":
            for failure in failures:
                if failure.get("quarantined") is True:
                    continue
                item = _failure_pending_item(working, site, entry, run, failure, run_id, run_url)
                if item is None:
                    continue
                key = f"{run_id}:failure:{item['fingerprint']}"
                if key in pending:
                    continue
                pending[key] = item

    if not pending:
        if working.get("cursor_target"):
            working["cursor"] = working["cursor_target"]
            working["seen_run_ids"] = list(working.get("target_run_ids") or [])
            working["cursor_target"] = ""
            working["target_run_ids"] = []
        working["last_sweep"] = {"runs_examined": runs_examined, "pending": 0}
        if not dry_run:
            save_state(state_path(), working)
        return []
    working["last_sweep"] = {"runs_examined": runs_examined, "pending": len(pending)}
    lines = _digest_lines(working, runs_examined)
    if not dry_run:
        save_state(state_path(), working)
    return lines


def _load_decisions(path_text):
    if not path_text:
        raise Refuse("decision file path is required")
    path = Path(path_text)
    if not path.is_file():
        raise Refuse("decision file not found")
    require_outside_repo(path, "decision file")
    if path.stat().st_size > MAX_DECISION_BYTES:
        raise Refuse("decision file is too large")
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        raise Refuse("decision file is not valid JSON")
    if isinstance(data, dict) and "decisions" in data:
        decisions = data.get("decisions")
    elif isinstance(data, dict) and "action" in data:
        decisions = [data]
    elif isinstance(data, list):
        decisions = data
    else:
        raise Refuse("decision file must be a JSON object or list")
    if not isinstance(decisions, list) or not decisions or len(decisions) > 200:
        raise Refuse("decision file must contain a bounded decisions list")
    if not all(isinstance(item, dict) for item in decisions):
        raise Refuse("each decision must be a JSON object")
    return decisions


def _scan_patterns(text):
    for pattern in NON_PUBLIC_PATTERNS:
        if pattern.search(text):
            raise Refuse("content looks non-public")


def scan_public_text(text):
    if not isinstance(text, str) or not text.strip():
        raise Refuse("content is empty")
    _scan_patterns(text)
    if "ci-test-fingerprint" in text:
        raise Refuse("content contains a reserved marker")
    if shutil.which("gitleaks"):
        handle = tempfile.NamedTemporaryFile(
            "w", prefix="test-triage-scan-", suffix=".txt", delete=False
        )
        path = Path(handle.name)
        try:
            handle.write(text)
            handle.close()
            os.chmod(path, 0o600)
            done = subprocess.run(
                ["gitleaks", "detect", "--no-git", "--source", str(path), "--no-banner", "--redact"],
                capture_output=True,
                check=False,
            )
            if done.returncode != 0:
                raise Refuse("content looks non-public")
        except OSError:
            raise Refuse("could not scan content")
        finally:
            try:
                path.unlink()
            except OSError:
                pass


def _required_text(decision, key, limit, multiline=False):
    value = decision.get(key)
    if not isinstance(value, str):
        raise Refuse(f"decision {key} is invalid")
    text = value.strip()
    if not text or len(text) > limit:
        raise Refuse(f"decision {key} is invalid")
    if "\x00" in text:
        raise Refuse(f"decision {key} is invalid")
    if not multiline and ("\n" in text or "\r" in text):
        raise Refuse(f"decision {key} is invalid")
    return text


def _match_pending(state, fingerprint, run_id=None):
    matches = []
    for key, item in state["pending"].items():
        if not isinstance(item, dict) or item.get("fingerprint") != fingerprint:
            continue
        if run_id is not None and str(item.get("run_id")) != str(run_id):
            continue
        matches.append((key, item))
    if not matches:
        return None
    matches.sort(
        key=lambda pair: (
            int(str(pair[1].get("run_id"))) if str(pair[1].get("run_id")).isdigit() else 0,
            pair[0],
        )
    )
    return matches[-1][1]


def complete_pending(state, fingerprint, run_id=None):
    removed = False
    for key in list(state["pending"]):
        item = state["pending"][key]
        if not isinstance(item, dict) or item.get("fingerprint") != fingerprint:
            continue
        if run_id is not None and str(item.get("run_id")) != str(run_id):
            continue
        del state["pending"][key]
        removed = True
    if not state["pending"] and state.get("cursor_target"):
        state["cursor"] = state["cursor_target"]
        state["seen_run_ids"] = list(state.get("target_run_ids") or [])
        state["cursor_target"] = ""
        state["target_run_ids"] = []
    return removed


def _marker(fingerprint):
    return f"<!-- {MARKER_PREFIX}: {fingerprint} -->"


def _append_state_file(state_file, name, text):
    path = state_file.parent / name
    require_outside_repo(path, name)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as handle:
        handle.write(text)
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass
    return path


def _required_labels(repo, token, labels):
    existing = set()
    for item in api_list(token, f"/repos/{repo}/labels"):
        if isinstance(item, dict) and isinstance(item.get("name"), str):
            existing.add(item["name"])
    missing = [name for name in labels if name not in existing]
    if missing:
        raise Refuse("missing repository labels: " + ", ".join(missing))


def _find_fingerprint_issue(token, repo, fingerprint):
    marker = _marker(fingerprint)
    issues = api_list(token, f"/repos/{repo}/issues?state=all&labels=ci-test-bot")
    found = []
    for issue in issues:
        if not isinstance(issue, dict) or issue.get("pull_request") is not None:
            continue
        body = issue.get("body")
        if not isinstance(body, str) or marker not in body:
            continue
        number = issue.get("number")
        if not isinstance(number, int):
            continue
        found.append({"number": number, "state": issue.get("state"), "url": issue.get("html_url")})
    if not found:
        return None
    open_issues = [item for item in found if item["state"] == "open"]
    if open_issues:
        return open_issues[0]
    return found[0]


def _issue_labels_names(issue):
    labels = issue.get("labels") if isinstance(issue, dict) else []
    names = []
    if isinstance(labels, list):
        for label in labels:
            if isinstance(label, dict) and isinstance(label.get("name"), str):
                names.append(label["name"])
            elif isinstance(label, str):
                names.append(label)
    return sorted(set(names))


def _validate_code_links(value):
    if not isinstance(value, list) or not 1 <= len(value) <= MAX_CODE_LINKS:
        raise Refuse("decision code_links is invalid")
    links = []
    for entry in value:
        if not isinstance(entry, dict):
            raise Refuse("decision code_links is invalid")
        path = entry.get("path")
        if (
            not isinstance(path, str)
            or not path
            or len(path) > 300
            or not CODE_PATH_RE.fullmatch(path)
            or any(part in (".", "..") for part in path.split("/"))
        ):
            raise Refuse("decision code_links path is invalid")
        line = entry.get("line")
        if line is not None and (
            isinstance(line, bool)
            or not isinstance(line, int)
            or not 1 <= line <= MAX_CODE_LINE
        ):
            raise Refuse("decision code_links line is invalid")
        end_line = entry.get("end_line")
        if end_line is not None and (
            isinstance(end_line, bool)
            or not isinstance(end_line, int)
            or line is None
            or not line <= end_line <= MAX_CODE_LINE
        ):
            raise Refuse("decision code_links end_line is invalid")
        note = entry.get("note", "")
        if note is None:
            note = ""
        if (
            not isinstance(note, str)
            or len(note) > MAX_CODE_NOTE
            or "\n" in note
            or "\r" in note
            or "\x00" in note
        ):
            raise Refuse("decision code_links note is invalid")
        links.append(
            {
                "path": path,
                "line": line,
                "end_line": end_line,
                "note": note.strip(),
            }
        )
    return links


def _code_link_url(repo, commit_sha, link):
    path = urllib.parse.quote(link["path"], safe="/@+")
    url = f"https://github.com/{repo}/blob/{commit_sha}/{path}"
    if link.get("line") is not None:
        url += f"#L{link['line']}"
        if link.get("end_line") is not None:
            url += f"-L{link['end_line']}"
    return url


def _code_link_line(repo, commit_sha, link):
    url = _code_link_url(repo, commit_sha, link)
    label = link["path"]
    if link.get("line") is not None:
        label += f"#L{link['line']}"
        if link.get("end_line") is not None:
            label += f"-L{link['end_line']}"
    text = f"- [{label}]({url})"
    if link.get("note"):
        text += f" — {link['note']}"
    return text


def _run_commit_sha(token, repo, pending, decision, run_url):
    pending_sha = pending.get("head_sha") if isinstance(pending, dict) else ""
    sha = _normalize_commit_sha(pending_sha)
    if sha:
        return sha
    run_id = ""
    if isinstance(pending, dict) and pending.get("run_id") is not None:
        run_id = str(pending.get("run_id"))
    if not run_id and decision.get("run_id") is not None:
        run_id = str(decision.get("run_id"))
    if not run_id.isdigit():
        match = re.search(r"/actions/runs/([0-9]+)$", run_url)
        run_id = match.group(1) if match else ""
    if not run_id.isdigit():
        raise Refuse("run commit is unknown")
    run = _api_request("GET", f"/repos/{repo}/actions/runs/{run_id}", token)
    sha = _normalize_commit_sha(run.get("head_sha") if isinstance(run, dict) else "")
    if not sha:
        raise Refuse("run commit is unknown")
    return sha


def _issue_body(decision, run_url, artifact, fingerprints, repo, commit_sha):
    classification = decision["classification"]
    priority = decision["priority"]
    lines = [
        "## Classification",
        "",
        f"`{classification}` / `priority:{priority}`",
        "",
        "## Run",
        "",
        run_url,
    ]
    if artifact:
        lines.extend(["", f"Artifact: `{artifact}`"])
    lines.extend(
        [
            "",
            "## Redacted excerpt",
            "",
            decision["excerpt"],
            "",
            "## Likely cause",
            "",
            decision["likely_cause"],
            "",
            "## Related code",
            "",
        ]
    )
    lines.extend(
        _code_link_line(repo, commit_sha, link) for link in decision["code_links"]
    )
    lines.extend(
        [
            "",
            "## Proposed fix",
            "",
            decision["proposed_fix"],
            "",
        ]
    )
    for fingerprint in fingerprints:
        lines.append(_marker(fingerprint))
    lines.append("")
    return "\n".join(lines)


def _group_fingerprints(decision, primary):
    related = decision.get("related_fingerprints", [])
    if related is None:
        related = []
    if not isinstance(related, list) or len(related) > 100:
        raise Refuse("decision related_fingerprints is invalid")
    fingerprints = [primary]
    for item in related:
        if not _safe_fingerprint(item):
            raise Refuse("decision related_fingerprints is invalid")
        if item not in fingerprints:
            fingerprints.append(item)
    return fingerprints


def _handle_file(site, token, state, state_file, decision):
    fingerprint = decision.get("fingerprint")
    if not _safe_fingerprint(fingerprint):
        raise Refuse("decision fingerprint is invalid")
    fingerprints = _group_fingerprints(decision, fingerprint)
    classification = decision.get("classification")
    if classification not in CLASSIFICATIONS:
        raise Refuse("decision classification is invalid")
    priority = decision.get("priority")
    if priority not in PRIORITIES:
        raise Refuse("decision priority is invalid")
    title = _required_text(decision, "title", 120)
    if "://" in title:
        raise Refuse("decision title is invalid")
    excerpt = _required_text(decision, "excerpt", 2000, multiline=True)
    likely_cause = _required_text(decision, "likely_cause", 2000, multiline=True)
    proposed_fix = _required_text(decision, "proposed_fix", 3000, multiline=True)
    code_links = _validate_code_links(decision.get("code_links"))
    decision = dict(
        decision,
        classification=classification,
        priority=priority,
        title=title,
        excerpt=excerpt,
        likely_cause=likely_cause,
        proposed_fix=proposed_fix,
        code_links=code_links,
    )
    pending_by_fp = {}
    for fp in fingerprints:
        found = _match_pending(state, fp, decision.get("run_id"))
        if isinstance(found, dict):
            pending_by_fp[fp] = found
    pending = pending_by_fp.get(fingerprint)
    if pending is None and pending_by_fp:
        pending = next(iter(pending_by_fp.values()))
    run_url = decision.get("run_url") or (pending or {}).get("run_url") or ""
    if not isinstance(run_url, str) or not re.fullmatch(
        rf"https://github\.com/{re.escape(site['repo'])}/actions/runs/[0-9]+", run_url
    ):
        raise Refuse("decision run_url is invalid")
    artifact = decision.get("artifact") or (pending or {}).get("artifact") or ""
    if not isinstance(artifact, str) or len(artifact) > 300 or "\n" in artifact:
        raise Refuse("decision artifact is invalid")
    public_text = "\n".join(
        [title, excerpt, likely_cause, proposed_fix, f"{run_url}\n{artifact}"]
        + [f"{link['path']}\n{link['note']}" for link in code_links]
    )
    scan_public_text(public_text)
    labels = ["ci-test-bot", f"priority:{priority}"]
    if classification == "flaky":
        labels.append("flaky-test")
    _required_labels(site["repo"], token, labels)
    existing = None
    existing_fp = ""
    for fp in fingerprints:
        found = _find_fingerprint_issue(token, site["repo"], fp)
        if not found:
            continue
        if existing is None or (found.get("state") == "open" and existing.get("state") != "open"):
            existing = found
            existing_fp = fp
        if found.get("state") == "open":
            break
    if existing:
        issue_url = existing.get("url") or f"https://github.com/{site['repo']}/issues/{existing['number']}"
        if existing["state"] == "open":
            for fp in fingerprints:
                issue_update = state["issues"].setdefault(fp, {})
                if isinstance(issue_update, dict):
                    issue_update.setdefault("issue", existing["number"])
                    issue_update.setdefault("url", issue_url)
                    issue_update["recovered"] = False
            for fp in fingerprints:
                complete_pending(state, fp, decision.get("run_id"))
            save_state(state_file, state)
            return f"ALREADY_OPEN: #{existing['number']} {issue_url} fingerprint={existing_fp}"
        complete_pending(state, existing_fp, decision.get("run_id"))
        save_state(state_file, state)
        return f"EXISTING_CLOSED: #{existing['number']} {issue_url} fingerprint={existing_fp}"
    commit_sha = _run_commit_sha(token, site["repo"], pending, decision, run_url)
    body = _issue_body(decision, run_url, artifact, fingerprints, site["repo"], commit_sha)
    created = _api_request(
        "POST",
        f"/repos/{site['repo']}/issues",
        token,
        body={"title": title, "body": body, "labels": labels},
    )
    if not isinstance(created, dict) or not isinstance(created.get("number"), int):
        raise Refuse("GitHub issue creation response is invalid")
    if "ci-test-bot" not in _issue_labels_names(created):
        raise Refuse("created issue is missing ci-test-bot label")
    issue_number = created["number"]
    issue_url = created.get("html_url")
    if not isinstance(issue_url, str) or not issue_url.startswith(
        f"https://github.com/{site['repo']}/issues/"
    ):
        issue_url = f"https://github.com/{site['repo']}/issues/{issue_number}"
    for fp in fingerprints:
        matched = pending_by_fp.get(fp)
        workflow = matched.get("workflow", "") if isinstance(matched, dict) else ""
        suite = matched.get("suite", "") if isinstance(matched, dict) else ""
        platform = matched.get("platform", "") if isinstance(matched, dict) else ""
        if not suite:
            parts = fp.split("/")
            if len(parts) > 2 and parts[0] == "test-failure":
                suite = parts[1]
        state["issues"][fp] = {
            "issue": issue_number,
            "url": issue_url,
            "title": title,
            "workflow": workflow,
            "suite": suite,
            "platform": platform,
            "classification": classification,
            "priority": priority,
            "opened_at": int(time.time()),
            "recovered": False,
        }
        complete_pending(state, fp, decision.get("run_id"))
    save_state(state_file, state)
    grouped = f" grouped={len(fingerprints)}" if len(fingerprints) > 1 else ""
    return (
        f"FILED: #{issue_number} {issue_url} fingerprint={fingerprint} "
        f"classification={classification}{grouped}"
    )


def _handle_private(state, state_file, decision):
    fingerprint = decision.get("fingerprint")
    if not _safe_fingerprint(fingerprint):
        raise Refuse("decision fingerprint is invalid")
    classification = decision.get("classification", "unknown")
    if classification not in CLASSIFICATIONS:
        raise Refuse("decision classification is invalid")
    note = _required_text(decision, "note", 4000, multiline=True)
    stamp = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    entry = (
        f"\n## {stamp} {fingerprint}\n\n"
        f"- Classification: `{classification}`\n"
        f"- Note: {redact_text(note)}\n"
    )
    _append_state_file(state_file, "private-findings.md", entry)
    complete_pending(state, fingerprint, decision.get("run_id"))
    save_state(state_file, state)
    return f"PRIVATE: fingerprint={fingerprint} classification={classification}"


def _handle_handoff(state, state_file, decision):
    fingerprint = decision.get("fingerprint")
    if not _safe_fingerprint(fingerprint):
        raise Refuse("decision fingerprint is invalid")
    classification = decision.get("classification", "infra")
    if classification not in CLASSIFICATIONS:
        raise Refuse("decision classification is invalid")
    title = _required_text(decision, "title", 120)
    note = decision.get("note", "")
    if note is None:
        note = ""
    if not isinstance(note, str) or len(note) > 4000:
        raise Refuse("decision note is invalid")
    scan_public_text(title)
    stamp = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    entry = (
        f"\n## {stamp} {fingerprint}\n\n"
        f"- Classification: `{classification}`\n"
        f"- Title: {redact_text(title)}\n"
        f"- Note: {redact_text(note)}\n"
    )
    _append_state_file(state_file, "handoffs.md", entry)
    complete_pending(state, fingerprint, decision.get("run_id"))
    save_state(state_file, state)
    return f"HANDOFF: fingerprint={fingerprint} title={title}"


def _handle_skip(state, state_file, decision):
    fingerprint = decision.get("fingerprint")
    if not _safe_fingerprint(fingerprint):
        raise Refuse("decision fingerprint is invalid")
    for item in state["pending"].values():
        if (
            isinstance(item, dict)
            and item.get("fingerprint") == fingerprint
            and item.get("kind") == "recovered"
        ):
            if fingerprint in state["issues"] and isinstance(state["issues"][fingerprint], dict):
                state["issues"][fingerprint]["recovered"] = True
    complete_pending(state, fingerprint, decision.get("run_id"))
    save_state(state_file, state)
    return f"SKIP: fingerprint={fingerprint}"


def _handle_comment(site, token, state, state_file, decision):
    fingerprint = decision.get("fingerprint")
    if not _safe_fingerprint(fingerprint):
        raise Refuse("decision fingerprint is invalid")
    reason = decision.get("reason")
    if reason not in COMMENT_REASONS:
        raise Refuse("decision reason is invalid")
    body = _required_text(decision, "body", 2000, multiline=True)
    scan_public_text(body)
    issue_number = decision.get("issue")
    if issue_number is None:
        existing = _find_fingerprint_issue(token, site["repo"], fingerprint)
        if not existing or existing["state"] != "open":
            complete_pending(state, fingerprint, decision.get("run_id"))
            save_state(state_file, state)
            return f"SKIP: fingerprint={fingerprint} reason=no-open-issue"
        issue_number = existing["number"]
    if isinstance(issue_number, bool) or not isinstance(issue_number, int) or issue_number <= 0:
        raise Refuse("decision issue is invalid")
    issue = _api_request("GET", f"/repos/{site['repo']}/issues/{issue_number}", token)
    if not isinstance(issue, dict):
        raise Refuse("GitHub issue response is invalid")
    if issue.get("pull_request") is not None:
        raise Refuse("refusing to comment on a pull request")
    labels = _issue_labels_names(issue)
    if "ci-test-bot" not in labels:
        raise Refuse("issue is not labeled ci-test-bot")
    issue_body = issue.get("body")
    if not isinstance(issue_body, str) or _marker(fingerprint) not in issue_body:
        raise Refuse("issue fingerprint marker does not match")
    if issue.get("state") != "open":
        if fingerprint in state["issues"] and isinstance(state["issues"][fingerprint], dict):
            state["issues"][fingerprint]["recovered"] = True
        complete_pending(state, fingerprint, decision.get("run_id"))
        save_state(state_file, state)
        issue_url = issue.get("html_url") or f"https://github.com/{site['repo']}/issues/{issue_number}"
        return f"SKIP: closed issue #{issue_number} {issue_url} fingerprint={fingerprint}"
    now = int(time.time())
    prior = state["comments"].get(fingerprint)
    if not isinstance(prior, dict):
        prior = {}
    body_hash = hashlib.sha256(body.encode("utf-8")).hexdigest()
    last_epoch = prior.get("last_comment_epoch")
    last_epoch = int(last_epoch) if isinstance(last_epoch, int) else 0
    last_reason = prior.get("last_reason") if isinstance(prior.get("last_reason"), str) else ""
    last_hash = prior.get("body_sha256") if isinstance(prior.get("body_sha256"), str) else ""
    if reason == "changed" and body_hash == last_hash:
        complete_pending(state, fingerprint, decision.get("run_id"))
        save_state(state_file, state)
        return f"SKIP: fingerprint={fingerprint} reason=unchanged-body"
    if reason == "recovered" and last_reason == "recovered":
        complete_pending(state, fingerprint, decision.get("run_id"))
        save_state(state_file, state)
        return f"SKIP: fingerprint={fingerprint} reason=already-recovered"
    if reason == "still-broken":
        limit = (
            STILL_BROKEN_HIGH_SECONDS
            if "priority:high" in labels
            else STILL_BROKEN_DEFAULT_SECONDS
        )
        if last_epoch and now - last_epoch < limit:
            complete_pending(state, fingerprint, decision.get("run_id"))
            save_state(state_file, state)
            return f"SKIP: fingerprint={fingerprint} reason=still-broken-limit"
    posted = _api_request(
        "POST",
        f"/repos/{site['repo']}/issues/{issue_number}/comments",
        token,
        body={"body": body},
    )
    if not isinstance(posted, dict) or not isinstance(posted.get("id"), int):
        raise Refuse("GitHub comment response is invalid")
    state["comments"][fingerprint] = {
        "issue": issue_number,
        "last_reason": reason,
        "last_comment_epoch": now,
        "body_sha256": body_hash,
    }
    issue_state = state["issues"].setdefault(fingerprint, {})
    if isinstance(issue_state, dict):
        issue_state["issue"] = issue_number
        issue_state["recovered"] = reason == "recovered"
    complete_pending(state, fingerprint, decision.get("run_id"))
    save_state(state_file, state)
    issue_url = issue.get("html_url") or f"https://github.com/{site['repo']}/issues/{issue_number}"
    return f"COMMENTED: #{issue_number} {issue_url} fingerprint={fingerprint} reason={reason}"


def process_decisions(mode, decision_path):
    site = load_site()
    path = state_path()
    state = load_state(path, allow_missing=False)
    decisions = _load_decisions(decision_path)
    token = None
    outputs = []
    for decision in decisions:
        action = decision.get("action")
        if mode == "publish" and action == "file":
            if token is None:
                token = github_token(site)
            outputs.append(_handle_file(site, token, state, path, decision))
        elif mode == "publish" and action == "private":
            outputs.append(_handle_private(state, path, decision))
        elif mode == "publish" and action == "handoff":
            outputs.append(_handle_handoff(state, path, decision))
        elif mode == "publish" and action == "skip":
            outputs.append(_handle_skip(state, path, decision))
        elif mode == "comment" and action == "comment":
            if token is None:
                token = github_token(site)
            outputs.append(_handle_comment(site, token, state, path, decision))
    return outputs


def run_publish(decision_path):
    return process_decisions("publish", decision_path)


def run_comment(decision_path):
    return process_decisions("comment", decision_path)


def main(argv=None):
    args = list(sys.argv[1:] if argv is None else argv)
    try:
        if "--mint-token" in args:
            site = load_site()
            print(github_token(site), end="")
            return 0
        if "--publish" in args:
            index = args.index("--publish")
            if index + 1 >= len(args):
                raise Refuse("--publish needs a decision file")
            for line in run_publish(args[index + 1]):
                print(line)
            return 0
        if "--comment" in args:
            index = args.index("--comment")
            if index + 1 >= len(args):
                raise Refuse("--comment needs a decision file")
            for line in run_comment(args[index + 1]):
                print(line)
            return 0
        dry_run = "--dry-run" in args
        allowed = {"--dry-run"}
        for arg in args:
            if arg not in allowed:
                raise Refuse("unknown argument")
        site = load_site()
        state_file = state_path()
        state = load_state(state_file, allow_missing=True)
        token = github_token(site)
        for line in run_digest(site, token, state, dry_run):
            print(line)
        return 0
    except Refuse as exc:
        print(f"REFUSED: {exc}", file=sys.stderr)
        return 2
    except Exception:
        print("REFUSED: unexpected error", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
