#!/usr/bin/env python3
"""Push a bot branch and open a ready-for-review GitHub pull request.

The model never calls this module directly. The deterministic runner applies a
validated patch, runs the verification gate, then calls this publish layer with
a short-lived GitHub App installation token.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import pr_bot_common as common  # noqa: E402


PR_BOT_LABEL_COLOR = "1f883d"
PR_BOT_ROLE_LABEL_COLOR = "0e8a16"


def changed_paths(repo_dir):
    tracked = common.run_git(
        ["diff", "--name-only", "-z"], cwd=repo_dir
    ).stdout
    untracked = common.run_git(
        ["ls-files", "--others", "--exclude-standard", "-z"], cwd=repo_dir
    ).stdout
    paths = []
    for part in (tracked + untracked).split("\0"):
        if part:
            paths.append(part)
    return sorted(set(paths))


def compose_pr_body(body, role, checks):
    common.validate_role(role)
    text = (body or "").strip()
    if not text:
        raise common.BotRefusal("PR body is empty")
    if not checks or not all(isinstance(item, str) and item.strip() for item in checks):
        raise common.BotRefusal("PR checks are required")
    lines = [
        text,
        "",
        "---",
        "Automated PR from `" + role + "` using " + common.MODEL_LABEL + ".",
        "",
        "## Checks",
        "",
    ]
    lines.extend("- `" + item.strip() + "`" for item in checks)
    return "\n".join(lines).rstrip() + "\n"


def list_repo_labels(repo, token, api_url=common.DEFAULT_API_URL):
    common.validate_repo(repo)
    common.assert_installation_token(token)
    names = set()
    for page in range(1, 11):
        path = "/repos/" + repo + "/labels?per_page=100"
        if page > 1:
            path += "&page=" + str(page)
        labels = common.github_request(
            "GET", path, token=token, api_url=api_url
        )
        if not isinstance(labels, list):
            raise common.BotRefusal("github api returned invalid label list")
        for item in labels:
            name = item.get("name") if isinstance(item, dict) else item
            if isinstance(name, str) and name:
                names.add(name)
        if len(labels) < 100:
            break
    return names


def ensure_pr_labels(repo, role, token, api_url=common.DEFAULT_API_URL):
    common.validate_repo(repo)
    common.validate_role(role)
    common.assert_installation_token(token)
    labels = common.pr_bot_labels(role)
    existing = list_repo_labels(repo, token, api_url=api_url)
    for label in labels:
        if label in existing:
            continue
        if label == common.PR_BOT_LABEL:
            color = PR_BOT_LABEL_COLOR
            description = "Pull request opened by a passive Podverse PR bot"
        else:
            color = PR_BOT_ROLE_LABEL_COLOR
            description = "Pull request opened by the " + role + " PR bot"
        try:
            common.github_request(
                "POST",
                "/repos/" + repo + "/labels",
                token=token,
                body={
                    "name": label,
                    "color": color,
                    "description": description,
                },
                api_url=api_url,
            )
        except common.BotRefusal:
            # Another run may have created the label between list and create.
            existing = list_repo_labels(repo, token, api_url=api_url)
            if label in existing:
                continue
            raise common.BotRefusal(
                "could not ensure PR labels for " + repo
            ) from None
        existing.add(label)
    return labels


def apply_pr_labels(repo, number, role, token, api_url=common.DEFAULT_API_URL):
    common.validate_repo(repo)
    common.validate_role(role)
    common.assert_installation_token(token)
    if isinstance(number, bool) or not isinstance(number, int) or number < 1:
        raise common.BotRefusal("invalid pull request number for labels")
    labels = common.pr_bot_labels(role)
    common.github_request(
        "POST",
        "/repos/" + repo + "/issues/" + str(number) + "/labels",
        token=token,
        body={"labels": labels},
        api_url=api_url,
    )
    return labels


def create_ready_pr(
    repo, head_branch, base_branch, title, body, token, api_url=common.DEFAULT_API_URL
):
    common.validate_repo(repo)
    common.validate_bot_branch(head_branch)
    common.assert_installation_token(token)
    if not isinstance(base_branch, str) or not common.BRANCH_NAME_RE.match(base_branch):
        raise common.BotRefusal("invalid base branch")
    if base_branch == head_branch or base_branch.startswith("bot/"):
        raise common.BotRefusal("invalid base branch")
    common.assert_public_text(title, "PR title")
    common.assert_public_text(body, "PR body")
    result = common.github_request(
        "POST",
        "/repos/" + repo + "/pulls",
        token=token,
        body={
            "title": title,
            "head": head_branch,
            "base": base_branch,
            "body": body,
            "draft": False,
        },
        api_url=api_url,
    )
    if not isinstance(result, dict):
        raise common.BotRefusal("github api returned invalid PR response")
    url = result.get("html_url")
    if not isinstance(url, str) or not url.startswith("https://github.com/"):
        raise common.BotRefusal("github api returned no PR URL")
    return {"url": url, "number": result.get("number")}


def publish_pull_request(
    repo_dir,
    repo,
    role,
    slug,
    title,
    body,
    token,
    checks,
    base_branch,
    gitleaks=False,
    api_url=common.DEFAULT_API_URL,
    repo_cap=common.OPEN_PR_CAP_PER_REPO,
    role_cap=common.OPEN_PR_CAP_PER_ROLE,
):
    common.validate_repo(repo)
    common.validate_role(role)
    common.validate_slug(slug)
    common.assert_installation_token(token)
    branch = common.pr_bot_branch(role, slug)
    common.validate_bot_branch(branch, role)
    if not isinstance(title, str) or not title.strip():
        raise common.BotRefusal("PR title is empty")
    title = title.strip()
    if len(title) > 160:
        raise common.BotRefusal("PR title is too long")
    composed_body = compose_pr_body(body, role, checks)
    common.assert_public_text(title, "PR title", gitleaks=gitleaks)
    common.assert_public_text(composed_body, "PR body", gitleaks=gitleaks)

    paths = changed_paths(repo_dir)
    common.validate_changed_paths(paths, role)
    common.assert_branch_protection(repo, base_branch, token, api_url=api_url)
    cap = common.check_pr_caps(
        repo,
        role,
        token,
        repo_cap=repo_cap,
        role_cap=role_cap,
        api_url=api_url,
    )
    if not cap["ok"]:
        raise common.BotCapReached(
            cap["reason"], cap["repo_open"], cap["role_open"]
        )
    if common.remote_branch_exists(repo_dir, repo, branch, token):
        raise common.BotBranchExists("bot branch already exists")
    ensure_pr_labels(repo, role, token, api_url=api_url)

    common.run_git(["checkout", "-b", branch], cwd=repo_dir)
    common.run_git(["add", "-A"], cwd=repo_dir)
    common.run_git(
        ["commit", "-m", role + ": " + title[:120]], cwd=repo_dir
    )
    common.push_branch(repo_dir, repo, branch, token)
    created = create_ready_pr(
        repo,
        branch,
        base_branch,
        title,
        composed_body,
        token,
        api_url=api_url,
    )
    try:
        apply_pr_labels(
            repo,
            created.get("number"),
            role,
            token,
            api_url=api_url,
        )
    except common.BotRefusal as exc:
        raise common.BotRefusal(
            "PR opened at "
            + created["url"]
            + " but labels could not be applied: "
            + str(exc)
        ) from None
    return {
        "status": "PR_OPENED",
        "url": created["url"],
        "number": created.get("number"),
        "branch": branch,
        "title": title,
    }


def parse_args(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--site", required=True)
    parser.add_argument("--role", required=True, choices=common.ROLES)
    parser.add_argument("--repo", required=True)
    parser.add_argument("--slug", required=True)
    parser.add_argument("--repo-dir", required=True)
    parser.add_argument("--title", required=True)
    parser.add_argument("--body-file", required=True)
    parser.add_argument("--gitleaks", action="store_true")
    return parser.parse_args(argv)


def main(argv=None):
    args = parse_args(argv)
    try:
        repo_root = Path(__file__).resolve().parents[2]
        site = common.load_site(args.site, repo_root=repo_root, enforce_outside=True)
        entry = common.get_repo_entry(site, args.repo)
        body_path = Path(args.body_file)
        if not body_path.is_file():
            raise common.BotRefusal("body file does not exist")
        body = body_path.read_text(encoding="utf-8")
        credentials = common.load_app_credentials(entry["space"])
        token = common.mint_github_token(credentials)
        result = publish_pull_request(
            repo_dir=args.repo_dir,
            repo=entry["repo"],
            role=args.role,
            slug=args.slug,
            title=args.title,
            body=body,
            token=token,
            checks=entry["checks"],
            base_branch=entry["default_branch"],
            gitleaks=args.gitleaks,
            repo_cap=entry["max_open_prs"],
            role_cap=entry["max_open_prs_per_role"],
        )
        print("PR_OPENED: " + result["url"])
        return 0
    except common.BotRefusal as exc:
        print("REFUSED: " + str(exc), file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
