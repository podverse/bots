#!/usr/bin/env python3
"""Shared reconciler for one Element bot space's rooms.

Each space has a small entry script and source-of-truth manifest. The reconciler
creates missing rooms or selected rooms, updates only fields that differ (title,
description/topic, avatar, space membership, Hermes membership, and profile
routes), and never deletes rooms. On Matrix rate limiting it reports the
server-requested wait and stops instead of retrying in a loop.
"""

from __future__ import annotations

import argparse
import copy
import getpass
import hashlib
import json
import os
import re
import shutil
import socket
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

DEFAULT_ASSETS = Path(__file__).resolve().parents[1] / "docs" / "room-avatars"


class RateLimitError(RuntimeError):
    def __init__(self, message, retry_after=None):
        super().__init__(message)
        self.retry_after = retry_after


def read_env(path):
    values = {}
    for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#") or "=" not in stripped:
            continue
        key, value = stripped.split("=", 1)
        values[key.strip()] = value.strip().strip('"').strip("'")
    return values


def scalar(value):
    value = value.strip()
    if len(value) >= 2 and value[0] == value[-1] and value[0] in "'\"":
        return value[1:-1]
    return value


def parse_routes(lines):
    start = None
    for index, line in enumerate(lines):
        if line.rstrip() == "  profile_routes:":
            start = index
            break
    if start is None:
        raise RuntimeError("gateway.profile_routes was not found in config.yaml")
    end = len(lines)
    for index in range(start + 1, len(lines)):
        line = lines[index]
        if line.strip() and not line.startswith("    "):
            end = index
            break
    routes = []
    current = None
    for line in lines[start + 1 : end]:
        match = re.match(r"^    - name:\s*(.+?)\s*$", line)
        if match:
            current = {"name": scalar(match.group(1))}
            routes.append(current)
            continue
        if current is not None:
            item = re.match(r"^      ([A-Za-z0-9_]+):\s*(.*?)\s*$", line)
            if item:
                current[item.group(1)] = scalar(item.group(2))
    return start, end, routes


def render_route_block(routes):
    block = ["  profile_routes:"]
    for route in routes:
        block.append(f"    - name: {route['name']}")
        block.append(f"      platform: {route.get('platform', 'matrix')}")
        chat_id = str(route.get("chat_id", ""))
        if chat_id.startswith("!"):
            block.append(f"      chat_id: '{chat_id}'")
        else:
            block.append(f"      chat_id: {chat_id}")
        block.append(f"      profile: {route.get('profile', route['name'])}")
    return block


def upsert_routes(config_path, route_map):
    lines = config_path.read_text(encoding="utf-8", errors="replace").splitlines()
    start, end, routes = parse_routes(lines)
    by_name = {route["name"]: route for route in routes}
    added = 0
    updated = 0
    for name, chat_id in route_map.items():
        if name in by_name:
            route = by_name[name]
            if route.get("chat_id") != chat_id or route.get("platform", "matrix") != "matrix" or route.get("profile") != name:
                route["chat_id"] = chat_id
                route["platform"] = "matrix"
                route["profile"] = name
                updated += 1
        else:
            route = {
                "name": name,
                "platform": "matrix",
                "chat_id": chat_id,
                "profile": name,
            }
            routes.append(route)
            by_name[name] = route
            added += 1
    if not added and not updated:
        return 0, 0
    backup = config_path.with_name(
        config_path.name + ".bak-bot-rooms-" + time.strftime("%Y%m%dT%H%M%S")
    )
    shutil.copy2(config_path, backup)
    os.chmod(backup, 0o600)
    new_lines = lines[:start] + render_route_block(routes) + lines[end:]
    tmp = config_path.with_name(config_path.name + ".tmp-bot-rooms")
    tmp.write_text("\n".join(new_lines) + "\n", encoding="utf-8")
    os.chmod(tmp, 0o600)
    tmp.replace(config_path)
    return added, updated


def load_manifest(path):
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    spaces = data.get("spaces")
    rooms = data.get("rooms")
    if not isinstance(spaces, dict) or not isinstance(rooms, list):
        raise RuntimeError("manifest must have spaces and rooms")
    seen = set()
    for key, spec in spaces.items():
        if not isinstance(spec, dict) or not all(
            isinstance(spec.get(field), str) and spec.get(field)
            for field in ("title", "route", "avatar")
        ):
            raise RuntimeError("invalid space in manifest: " + str(key))
    for room in rooms:
        if not isinstance(room, dict):
            raise RuntimeError("invalid room in manifest")
        required = ("space", "profile", "title", "topic", "avatar")
        if any(not isinstance(room.get(field), str) for field in required):
            raise RuntimeError("room entry needs " + ", ".join(required))
        if room["space"] not in spaces:
            raise RuntimeError("unknown room space: " + room["space"])
        if room["profile"] in seen:
            raise RuntimeError("duplicate room profile: " + room["profile"])
        seen.add(room["profile"])
    return data


def select_rooms(manifest_rooms, requested):
    if not requested:
        return list(manifest_rooms)
    names = []
    for item in requested:
        for part in str(item).split(","):
            part = part.strip()
            if part:
                names.append(part.casefold())
    if not names:
        return list(manifest_rooms)
    selected = []
    matched = set()
    for room in manifest_rooms:
        candidates = {room["profile"].casefold(), room["title"].casefold()}
        if candidates & set(names):
            selected.append(room)
            matched |= candidates & set(names)
    missing = [name for name in names if name not in matched]
    if missing:
        raise RuntimeError("unknown room: " + ", ".join(sorted(set(missing))))
    return selected


class Matrix:
    def __init__(self, homeserver):
        self.homeserver = homeserver.rstrip("/")
        self._state_cache = {}

    def request(self, method, path, token, body=None, raw=None, content_type=None, return_raw=False):
        cache_key = None
        if method == "GET" and "/state" in path:
            cache_key = (token, path)
            if cache_key in self._state_cache:
                return copy.deepcopy(self._state_cache[cache_key])
        headers = {"Authorization": "Bearer " + token}
        data = None
        if raw is not None:
            data = raw
            headers["Content-Type"] = content_type or "application/octet-stream"
        elif body is not None:
            data = json.dumps(body).encode("utf-8")
            headers["Content-Type"] = "application/json"
        req = urllib.request.Request(
            self.homeserver + path, data=data, headers=headers, method=method
        )
        attempts = 0
        while True:
            attempts += 1
            try:
                with urllib.request.urlopen(req, timeout=60) as response:
                    payload = response.read()
                    if return_raw:
                        return payload
                    text = payload.decode("utf-8", errors="replace")
                    result = json.loads(text) if text else {}
                    if cache_key is not None:
                        self._state_cache[cache_key] = copy.deepcopy(result)
                    if method in {"PUT", "POST", "DELETE"}:
                        self._state_cache.clear()
                    return result
            except urllib.error.HTTPError as exc:
                detail = ""
                retry_after = None
                header_retry = exc.headers.get("Retry-After") if exc.headers else None
                if header_retry:
                    try:
                        retry_after = float(header_retry)
                    except ValueError:
                        retry_after = None
                try:
                    parsed = json.loads(exc.read().decode("utf-8", errors="replace"))
                    detail = parsed.get("error", "") or parsed.get("errcode", "")
                    if retry_after is None:
                        body_retry = parsed.get("retry_after_ms")
                        if isinstance(body_retry, (int, float)) and body_retry > 0:
                            retry_after = body_retry / 1000.0
                except Exception:
                    pass
                if exc.code == 429:
                    wait_text = (
                        f"retry after {retry_after:g}s" if retry_after is not None else "wait longer"
                    )
                    raise RateLimitError(
                        f"Matrix rate limited ({wait_text}); no automatic retry",
                        retry_after=retry_after,
                    ) from None
                if exc.code in {500, 502, 503, 504} and attempts < 3 and method in {"GET", "PUT"}:
                    time.sleep(2.0 * attempts)
                    continue
                safe_path = re.sub(r"/rooms/[^/]+", "/rooms/<id>", path.split("?")[0])
                raise RuntimeError(
                    f"Matrix {method} {safe_path} failed ({exc.code}) {detail}".strip()
                ) from None
            except (urllib.error.URLError, TimeoutError, socket.timeout) as exc:
                if attempts < 3 and method in {"GET", "PUT"}:
                    time.sleep(2.0 * attempts)
                    continue
                reason = getattr(exc, "reason", str(exc))
                raise RuntimeError("Matrix request failed: " + str(reason)) from None


def q(value):
    return urllib.parse.quote(value, safe="")


def room_state(matrix, token, room_id):
    events = matrix.request("GET", "/_matrix/client/v3/rooms/" + q(room_id) + "/state", token)
    return events if isinstance(events, list) else []


def find_event(events, event_type):
    for event in events:
        if event.get("type") == event_type:
            return event
    return None


def room_name(events):
    event = find_event(events, "m.room.name")
    return (event or {}).get("content", {}).get("name", "")


def room_topic(events):
    event = find_event(events, "m.room.topic")
    return (event or {}).get("content", {}).get("topic", "")


def room_avatar(events):
    event = find_event(events, "m.room.avatar")
    return (event or {}).get("content", {}).get("url", "")


def parent_space(matrix, token, room_id):
    event = find_event(room_state(matrix, token, room_id), "m.space.parent")
    if not event:
        raise RuntimeError("could not determine the parent space for " + room_id)
    return event.get("state_key")


def space_children(matrix, token, space_id):
    result = {}
    for event in room_state(matrix, token, space_id):
        if event.get("type") == "m.space.child":
            result[event.get("state_key")] = event.get("content", {})
    return result


def find_room_by_title(matrix, token, space_id, title):
    for child in space_children(matrix, token, space_id):
        try:
            if room_name(room_state(matrix, token, child)) == title:
                return child
        except RuntimeError:
            continue
    return None


def find_orphan_room(matrix, token, title, topic, space_id):
    joined = matrix.request("GET", "/_matrix/client/v3/joined_rooms", token)
    for room_id in joined.get("joined_rooms", []):
        try:
            events = room_state(matrix, token, room_id)
        except RuntimeError:
            continue
        if room_name(events) != title or room_topic(events) != topic:
            continue
        parent = find_event(events, "m.space.parent")
        if parent is None or parent.get("state_key") == space_id:
            return room_id
    return None


def upload_avatar(matrix, token, path, content_type):
    result = matrix.request(
        "POST",
        "/_matrix/media/v3/upload?filename=" + urllib.parse.quote(path.name),
        token,
        raw=path.read_bytes(),
        content_type=content_type,
    )
    uri = result.get("content_uri")
    if not isinstance(uri, str) or not uri.startswith("mxc://"):
        raise RuntimeError("avatar upload did not return an mxc URI")
    return uri


def download_avatar(matrix, token, mxc_uri):
    if not mxc_uri.startswith("mxc://"):
        return b""
    rest = mxc_uri[len("mxc://") :]
    if "/" not in rest:
        return b""
    server, media_id = rest.split("/", 1)
    try:
        return matrix.request(
            "GET",
            "/_matrix/client/v1/media/download/" + q(server) + "/" + q(media_id) + "?allow_remote=true",
            token,
            return_raw=True,
        )
    except RuntimeError:
        return b""


def avatar_matches(matrix, token, current_url, desired_bytes):
    return bool(current_url) and hashlib.sha256(download_avatar(matrix, token, current_url)).digest() == hashlib.sha256(desired_bytes).digest()


def ensure_bot_member(matrix, personal_token, bot_token, room_id, bot_mxid, dry_run, changes):
    events = room_state(matrix, personal_token, room_id)
    membership = None
    for event in events:
        if event.get("type") == "m.room.member" and event.get("state_key") == bot_mxid:
            membership = event.get("content", {}).get("membership")
            break
    if membership == "join":
        return
    changes.append("bot-membership")
    if dry_run:
        return
    try:
        matrix.request(
            "POST",
            "/_matrix/client/v3/rooms/" + q(room_id) + "/invite",
            personal_token,
            body={"user_id": bot_mxid},
        )
    except RuntimeError:
        pass
    matrix.request(
        "POST",
        "/_matrix/client/v3/rooms/" + q(room_id) + "/join",
        bot_token,
        body={},
    )


def reconcile_space(matrix, token, space_id, spec, assets_dir, dry_run):
    changes = []
    events = room_state(matrix, token, space_id)
    if room_name(events) != spec["title"]:
        changes.append("title")
        if not dry_run:
            matrix.request(
                "PUT",
                "/_matrix/client/v3/rooms/" + q(space_id) + "/state/m.room.name/",
                token,
                body={"name": spec["title"]},
            )
    avatar_path = assets_dir / spec["avatar"]
    desired = avatar_path.read_bytes()
    current_uri = room_avatar(events)
    if not avatar_matches(matrix, token, current_uri, desired):
        changes.append("avatar")
        if not dry_run:
            content_type = "image/jpeg" if avatar_path.suffix.lower() in {".jpg", ".jpeg"} else "image/png"
            uri = upload_avatar(matrix, token, avatar_path, content_type)
            matrix.request(
                "PUT",
                "/_matrix/client/v3/rooms/" + q(space_id) + "/state/m.room.avatar/",
                token,
                body={"url": uri},
            )
    return changes


def create_room(matrix, token, room, bot_mxid):
    payload = {
        "name": room["title"],
        "preset": "private_chat",
        "invite": [bot_mxid],
        "initial_state": [
            {"type": "m.room.topic", "state_key": "", "content": {"topic": room["topic"]}}
        ],
    }
    result = matrix.request("POST", "/_matrix/client/v3/createRoom", token, body=payload)
    room_id = result.get("room_id")
    if not isinstance(room_id, str) or not room_id.startswith("!"):
        raise RuntimeError("createRoom did not return a room id")
    return room_id


def reconcile_room(matrix, personal_token, bot_token, bot_mxid, space_id, domain, room, room_id, assets_dir, dry_run):
    changes = []
    created = False
    if room_id is None:
        created = True
        changes = ["created", "title", "topic", "avatar", "space", "bot-membership"]
        if dry_run:
            return None, changes, created
        room_id = create_room(matrix, personal_token, room, bot_mxid)
        matrix.request(
            "PUT",
            "/_matrix/client/v3/rooms/" + q(space_id) + "/state/m.space.child/" + q(room_id),
            personal_token,
            body={"via": [domain], "suggested": True},
        )
        matrix.request(
            "PUT",
            "/_matrix/client/v3/rooms/" + q(room_id) + "/state/m.space.parent/" + q(space_id),
            personal_token,
            body={"via": [domain], "canonical": True},
        )
        avatar_path = assets_dir / room["avatar"]
        content_type = "image/jpeg" if avatar_path.suffix.lower() in {".jpg", ".jpeg"} else "image/png"
        uri = upload_avatar(matrix, personal_token, avatar_path, content_type)
        matrix.request(
            "PUT",
            "/_matrix/client/v3/rooms/" + q(room_id) + "/state/m.room.avatar/",
            personal_token,
            body={"url": uri},
        )
        matrix.request(
            "POST",
            "/_matrix/client/v3/rooms/" + q(room_id) + "/join",
            bot_token,
            body={},
        )
        return room_id, changes, created

    events = room_state(matrix, personal_token, room_id)
    if room_name(events) != room["title"]:
        changes.append("title")
        if not dry_run:
            matrix.request(
                "PUT",
                "/_matrix/client/v3/rooms/" + q(room_id) + "/state/m.room.name/",
                personal_token,
                body={"name": room["title"]},
            )
    if room_topic(events) != room["topic"]:
        changes.append("topic")
        if not dry_run:
            matrix.request(
                "PUT",
                "/_matrix/client/v3/rooms/" + q(room_id) + "/state/m.room.topic/",
                personal_token,
                body={"topic": room["topic"]},
            )
    avatar_path = assets_dir / room["avatar"]
    desired = avatar_path.read_bytes()
    current_uri = room_avatar(events)
    if not avatar_matches(matrix, personal_token, current_uri, desired):
        changes.append("avatar")
        if not dry_run:
            content_type = "image/jpeg" if avatar_path.suffix.lower() in {".jpg", ".jpeg"} else "image/png"
            uri = upload_avatar(matrix, personal_token, avatar_path, content_type)
            matrix.request(
                "PUT",
                "/_matrix/client/v3/rooms/" + q(room_id) + "/state/m.room.avatar/",
                personal_token,
                body={"url": uri},
            )
    parent = find_event(events, "m.space.parent")
    if not parent or parent.get("state_key") != space_id:
        changes.append("space-parent")
        if not dry_run:
            matrix.request(
                "PUT",
                "/_matrix/client/v3/rooms/" + q(room_id) + "/state/m.space.parent/" + q(space_id),
                personal_token,
                body={"via": [domain], "canonical": True},
            )
    if room_id not in space_children(matrix, personal_token, space_id):
        changes.append("space-child")
        if not dry_run:
            matrix.request(
                "PUT",
                "/_matrix/client/v3/rooms/" + q(space_id) + "/state/m.space.child/" + q(room_id),
                personal_token,
                body={"via": [domain], "suggested": True},
            )
    ensure_bot_member(matrix, personal_token, bot_token, room_id, bot_mxid, dry_run, changes)
    return room_id, changes, created


def main(default_manifest, argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--manifest", default=str(default_manifest))
    parser.add_argument("--assets-dir", default=str(DEFAULT_ASSETS), help="directory containing manifest avatar files")
    parser.add_argument("--hermes-home", default=str(Path.home() / ".hermes"))
    parser.add_argument("--dry-run", action="store_true", help="report planned changes without changing Matrix or config")
    parser.add_argument(
        "--room",
        action="append",
        metavar="PROFILE_OR_TITLE",
        help="only process this room (repeatable; comma-separated values accepted)",
    )
    args = parser.parse_args(argv)

    manifest = load_manifest(args.manifest)
    selected_rooms = select_rooms(manifest["rooms"], args.room)
    targeted = bool(args.room)
    assets_dir = Path(args.assets_dir).expanduser()
    if not assets_dir.is_dir():
        raise RuntimeError("assets directory not found")
    for spec in manifest["spaces"].values():
        avatar = assets_dir / spec["avatar"]
        if not avatar.is_file():
            raise RuntimeError("missing space avatar: " + str(avatar))
    for room in selected_rooms:
        avatar = assets_dir / room["avatar"]
        if not avatar.is_file():
            raise RuntimeError("missing avatar: " + str(avatar))

    hermes_home = Path(args.hermes_home).expanduser()
    env_path = hermes_home / ".env"
    config_path = hermes_home / "config.yaml"
    if not env_path.is_file() or not config_path.is_file():
        raise RuntimeError("Hermes env or config is missing")
    env = read_env(env_path)
    homeserver = env.get("MATRIX_HOMESERVER")
    bot_mxid = env.get("MATRIX_USER_ID")
    bot_token = env.get("MATRIX_ACCESS_TOKEN")
    if not homeserver or not bot_mxid or not bot_token:
        raise RuntimeError("Hermes Matrix login is missing from .env")

    lines = config_path.read_text(encoding="utf-8", errors="replace").splitlines()
    _, _, routes = parse_routes(lines)
    by_name = {route["name"]: route for route in routes}
    matrix = Matrix(homeserver)
    for key, spec in manifest["spaces"].items():
        route = by_name.get(spec["route"])
        if not route or not route.get("chat_id"):
            raise RuntimeError("missing route for space: " + spec["route"])

    token = getpass.getpass("Personal Matrix access token (hidden): ").strip()
    if not token:
        raise RuntimeError("no token entered")
    matrix.request("GET", "/_matrix/client/v3/account/whoami", token)

    space_ids = {}
    domains = {}
    for key, spec in manifest["spaces"].items():
        route = by_name[spec["route"]]
        space_id = parent_space(matrix, token, route["chat_id"])
        state = room_state(matrix, token, space_id)
        create = find_event(state, "m.room.create")
        if (create or {}).get("content", {}).get("type") != "m.space":
            raise RuntimeError(f"route {spec['route']} is not in a space")
        if not targeted:
            changes = reconcile_space(matrix, token, space_id, spec, assets_dir, args.dry_run)
            if changes:
                print(
                    f"space {spec['title']}: "
                    + ("would update" if args.dry_run else "updated")
                    + f": {', '.join(changes)}"
                )
            else:
                print(f"space {spec['title']}: unchanged")
        space_ids[key] = space_id
        domains[key] = space_id.split(":", 1)[1] if ":" in space_id else "matrix.org"

    route_map = {}
    created_count = 0
    updated_count = 0
    unchanged_count = 0
    added_routes = 0
    updated_routes = 0
    try:
        for room in selected_rooms:
            space_id = space_ids[room["space"]]
            route = by_name.get(room["profile"])
            room_id = route.get("chat_id") if route else None
            if not room_id:
                room_id = find_room_by_title(matrix, token, space_id, room["title"])
            if not room_id:
                room_id = find_orphan_room(
                    matrix, token, room["title"], room["topic"], space_id
                )
            room_id, changes, created = reconcile_room(
                matrix,
                token,
                bot_token,
                bot_mxid,
                space_id,
                domains[room["space"]],
                room,
                room_id,
                assets_dir,
                args.dry_run,
            )
            if room_id is None:
                print(f"{room['space']} / {room['title']}: would create", flush=True)
                created_count += 1
                continue
            route_map[room["profile"]] = room_id
            if created:
                created_count += 1
                print(f"{room['space']} / {room['title']}: created", flush=True)
            elif changes:
                updated_count += 1
                print(
                    f"{room['space']} / {room['title']}: "
                    f"{'would update' if args.dry_run else 'updated'}: {', '.join(changes)}",
                    flush=True,
                )
            else:
                unchanged_count += 1
                print(f"{room['space']} / {room['title']}: unchanged", flush=True)
    finally:
        if not args.dry_run and route_map:
            added_routes, updated_routes = upsert_routes(config_path, route_map)
            print(
                f"routes saved: added={added_routes} updated={updated_routes}",
                flush=True,
            )

    if args.dry_run:
        print(f"dry run: {created_count} to create, {updated_count} to update, {unchanged_count} unchanged")
        return 0

    print(
        f"done: created={created_count} updated={updated_count} unchanged={unchanged_count} "
        f"routes_added={added_routes} routes_updated={updated_routes}"
    )
    print("No rooms were deleted.")
    return 0


def run_cli(default_manifest):
    try:
        return main(default_manifest)
    except RateLimitError as exc:
        print("RATE LIMITED: " + str(exc), file=sys.stderr)
        print("Stop and rerun after the wait above; no automatic retry was attempted.", file=sys.stderr)
        return 2
    except RuntimeError as exc:
        print("ERROR: " + str(exc), file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit("Use sync-podverse-rooms.py or sync-metaboost-rooms.py.")
