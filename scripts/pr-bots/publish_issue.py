#!/usr/bin/env python3
"""Open or comment on a deduplicated GitHub issue for a passive PR bot."""

from __future__ import annotations

import argparse
import sys
import urllib.parse
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import pr_bot_common as common  # noqa: E402


def issue_marker(role, fingerprint):
    common.validate_role(role)
    common.validate_fingerprint(fingerprint)
    return "<!-- pr-bot: " + role + " fingerprint: " + fingerprint + " -->"


def format_issue_body(body, role, fingerprint):
    text = (body or "").strip()
    if not text:
        raise common.BotRefusal("issue body is empty")
    return text + "\n\n" + issue_marker(role, fingerprint) + "\n"


def find_existing_issue(repo, role, fingerprint, token, api_url=common.DEFAULT_API_URL):
    common.validate_repo(repo)
    marker = issue_marker(role, fingerprint)
    marker_text = marker[len("<!-- ") : -len(" -->")]
    query = 'repo:' + repo + ' is:issue in:body "' + marker_text + '"'
    path = "/search/issues?q=" + urllib.parse.quote(query)
    result = common.github_request("GET", path, token=token, api_url=api_url)
    items = result.get("items") if isinstance(result, dict) else None
    if not isinstance(items, list):
        raise common.BotRefusal("github api returned invalid issue search")
    matches = []
    for item in items:
        if not isinstance(item, dict):
            continue
        if item.get("pull_request"):
            continue
        body = item.get("body")
        if not isinstance(body, str) or marker not in body:
            continue
        number = item.get("number")
        if not isinstance(number, int):
            continue
        matches.append(
            {
                "number": number,
                "state": item.get("state") or "",
                "url": item.get("html_url") or "",
            }
        )
    for item in matches:
        if item["state"] == "open":
            return item
    return matches[0] if matches else None


def publish_issue(
    repo,
    role,
    title,
    body,
    fingerprint,
    token,
    comment_body=None,
    labels=None,
    state=None,
    gitleaks=False,
    api_url=common.DEFAULT_API_URL,
):
    common.validate_repo(repo)
    common.validate_role(role)
    common.validate_fingerprint(fingerprint)
    common.assert_installation_token(token)
    if state is not None and common.fingerprint_cooling(state, repo, role, fingerprint):
        return {"status": "COOLDOWN", "fingerprint": fingerprint}
    if not isinstance(title, str) or not title.strip():
        raise common.BotRefusal("issue title is empty")
    title = title.strip()
    if len(title) > 160:
        raise common.BotRefusal("issue title is too long")
    common.assert_public_text(title, "issue title", gitleaks=gitleaks)
    composed_body = None
    if body is not None:
        composed_body = format_issue_body(body, role, fingerprint)
        common.assert_public_text(composed_body, "issue body", gitleaks=gitleaks)
    comment = None
    if comment_body is not None:
        comment = str(comment_body).strip()
        if not comment:
            raise common.BotRefusal("comment body is empty")
        common.assert_public_text(comment, "issue comment", gitleaks=gitleaks)
    if composed_body is None and comment is None:
        raise common.BotRefusal("issue body is required")

    existing = find_existing_issue(
        repo, role, fingerprint, token, api_url=api_url
    )
    if existing is not None:
        if existing["state"] != "open":
            return {
                "status": "EXISTING_CLOSED",
                "number": existing["number"],
                "url": existing["url"],
            }
        if comment is None:
            return {
                "status": "ALREADY_OPEN",
                "number": existing["number"],
                "url": existing["url"],
            }
        result = common.github_request(
            "POST",
            "/repos/" + repo + "/issues/" + str(existing["number"]) + "/comments",
            token=token,
            body={"body": comment},
            api_url=api_url,
        )
        url = result.get("html_url") if isinstance(result, dict) else None
        if not isinstance(url, str) or not url.startswith("https://github.com/"):
            url = existing["url"]
        if state is not None:
            common.mark_fingerprint(
                state, repo, role, fingerprint, issue=existing["number"], url=url
            )
        return {
            "status": "COMMENTED",
            "number": existing["number"],
            "url": url,
        }

    if composed_body is None:
        raise common.BotRefusal("issue body is required when no existing issue is open")
    payload = {"title": title, "body": composed_body}
    if labels is not None:
        if not isinstance(labels, list) or not all(
            isinstance(item, str) and item.strip() for item in labels
        ):
            raise common.BotRefusal("issue labels are invalid")
        if labels:
            payload["labels"] = [item.strip() for item in labels]
    result = common.github_request(
        "POST",
        "/repos/" + repo + "/issues",
        token=token,
        body=payload,
        api_url=api_url,
    )
    if not isinstance(result, dict):
        raise common.BotRefusal("github api returned invalid issue response")
    url = result.get("html_url")
    number = result.get("number")
    if not isinstance(url, str) or not url.startswith("https://github.com/"):
        raise common.BotRefusal("github api returned no issue URL")
    if state is not None:
        common.mark_fingerprint(state, repo, role, fingerprint, issue=number, url=url)
    return {"status": "ISSUE_OPENED", "number": number, "url": url}


def parse_args(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--site", required=True)
    parser.add_argument("--state", required=True)
    parser.add_argument("--role", required=True, choices=common.ROLES)
    parser.add_argument("--repo", required=True)
    parser.add_argument("--fingerprint", required=True)
    parser.add_argument("--title", required=True)
    parser.add_argument("--body-file", required=True)
    parser.add_argument("--comment-file")
    parser.add_argument("--gitleaks", action="store_true")
    return parser.parse_args(argv)


def main(argv=None):
    args = parse_args(argv)
    try:
        repo_root = Path(__file__).resolve().parents[2]
        site = common.load_site(args.site, repo_root=repo_root, enforce_outside=True)
        entry = common.get_repo_entry(site, args.repo)
        state = common.load_state(
            args.state, repo_root=repo_root, enforce_outside=True
        )
        body_path = Path(args.body_file)
        if not body_path.is_file():
            raise common.BotRefusal("body file does not exist")
        body = body_path.read_text(encoding="utf-8")
        comment = None
        if args.comment_file:
            comment_path = Path(args.comment_file)
            if not comment_path.is_file():
                raise common.BotRefusal("comment file does not exist")
            comment = comment_path.read_text(encoding="utf-8")
        credentials = common.load_app_credentials(entry["space"])
        token = common.mint_github_token(credentials)
        result = publish_issue(
            repo=entry["repo"],
            role=args.role,
            title=args.title,
            body=body,
            fingerprint=args.fingerprint,
            token=token,
            comment_body=comment,
            state=state,
            gitleaks=args.gitleaks,
        )
        common.save_state(args.state, state, repo_root=repo_root, enforce_outside=True)
        if result.get("url"):
            print(result["status"] + ": " + result["url"])
        else:
            print(result["status"])
        return 0
    except common.BotRefusal as exc:
        print("REFUSED: " + str(exc), file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
