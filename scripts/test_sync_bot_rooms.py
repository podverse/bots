"""Tests for the bot room reconciler."""

import copy
import importlib.util
import json
import tempfile
import unittest
import urllib.parse
from pathlib import Path

SCRIPT = Path(__file__).with_name("room_sync.py")
SPEC = importlib.util.spec_from_file_location("room_sync", SCRIPT)
rooms = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(rooms)

ROOM_ID = "!room:example.org"
SPACE_ID = "!space:example.org"
BOT = "@bot:example.org"


class FakeMatrix:
    def __init__(self, state, media):
        self.state = state
        self.media = media
        self.calls = []

    def request(self, method, path, token, body=None, raw=None, content_type=None, return_raw=False):
        self.calls.append((method, path, body, raw))
        if method == "GET" and path.endswith("/state"):
            room = urllib.parse.unquote(path.split("/rooms/")[1].split("/")[0])
            return copy.deepcopy(self.state.get(room, []))
        if method == "GET" and "/media/download/" in path:
            return self.media
        if method == "POST" and "/upload" in path:
            return {"content_uri": "mxc://example.org/new"}
        return {}


class BotRoomTests(unittest.TestCase):
    def test_manifests_are_split_and_valid(self):
        root = Path(__file__).resolve().parents[1] / "docs" / "bot-rooms"
        assets = rooms.DEFAULT_ASSETS
        counts = {}
        for space in ("podverse", "metaboost"):
            manifest = rooms.load_manifest(root / f"{space}.json")
            self.assertEqual(set(manifest["spaces"]), {space})
            counts[space] = len(manifest["rooms"])
            self.assertTrue((assets / manifest["spaces"][space]["avatar"]).is_file())
            for room in manifest["rooms"]:
                self.assertTrue((assets / room["avatar"]).is_file(), room["avatar"])
        self.assertEqual(counts, {"podverse": 12, "metaboost": 10})

    def test_select_rooms_filters_by_profile_or_title(self):
        manifest = rooms.load_manifest(
            Path(__file__).resolve().parents[1] / "docs" / "bot-rooms" / "metaboost.json"
        )
        self.assertEqual(len(rooms.select_rooms(manifest["rooms"], [])), 10)
        self.assertEqual(
            [room["profile"] for room in rooms.select_rooms(manifest["rooms"], ["Docs Sync"])],
            ["metaboost-docs-sync"],
        )
        self.assertEqual(
            [room["profile"] for room in rooms.select_rooms(manifest["rooms"], ["metaboost-ci-optimizer,metaboost-test-gaps"])],
            ["metaboost-ci-optimizer", "metaboost-test-gaps"],
        )
        with self.assertRaises(RuntimeError):
            rooms.select_rooms(manifest["rooms"], ["does-not-exist"])

    def test_upsert_routes_adds_and_updates_without_touching_other_lines(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "config.yaml"
            path.write_text(
                "gateway:\n"
                "  profile_routes:\n"
                "    - name: podverse-general\n"
                "      platform: matrix\n"
                "      chat_id: '!old:example.org'\n"
                "      profile: podverse-general\n"
                "group_sessions_per_user: true\n",
                encoding="utf-8",
            )
            added, updated = rooms.upsert_routes(
                path,
                {
                    "podverse-general": "!new:example.org",
                    "podverse-code-cleaner": "!cleaner:example.org",
                },
            )
            self.assertEqual((added, updated), (1, 1))
            text = path.read_text(encoding="utf-8")
            self.assertIn("chat_id: '!new:example.org'", text)
            self.assertIn("chat_id: '!cleaner:example.org'", text)
            self.assertIn("group_sessions_per_user: true", text)
            self.assertFalse(any(p.name.startswith("config.yaml.tmp") for p in Path(tmp).iterdir()))

            self.assertEqual(rooms.upsert_routes(path, {"podverse-code-cleaner": "!cleaner:example.org"}), (0, 0))

    def _room(self):
        avatar = b"desired-avatar"
        state = {
            ROOM_ID: [
                {"type": "m.room.name", "state_key": "", "content": {"name": "General"}},
                {"type": "m.room.topic", "state_key": "", "content": {"topic": "Topic"}},
                {"type": "m.room.avatar", "state_key": "", "content": {"url": "mxc://example.org/a"}},
                {"type": "m.space.parent", "state_key": SPACE_ID, "content": {"via": ["example.org"]}},
                {"type": "m.room.member", "state_key": BOT, "content": {"membership": "join"}},
            ],
            SPACE_ID: [
                {"type": "m.space.child", "state_key": ROOM_ID, "content": {"via": ["example.org"]}}
            ],
        }
        return state, avatar

    def test_space_title_and_avatar_update_only_changed_fields(self):
        avatar = b"space-avatar"
        state = {
            SPACE_ID: [
                {"type": "m.room.name", "state_key": "", "content": {"name": "Metaboost bots"}},
                {"type": "m.room.avatar", "state_key": "", "content": {"url": "mxc://example.org/space"}},
            ]
        }
        matrix = FakeMatrix(state, avatar)
        spec = {"title": "MetaBoost bots", "avatar": "metaboost-bots.jpg"}
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "metaboost-bots.jpg").write_bytes(avatar)
            changes = rooms.reconcile_space(matrix, "personal", SPACE_ID, spec, Path(tmp), False)
        self.assertEqual(changes, ["title"])
        writes = [urllib.parse.unquote(call[1]) for call in matrix.calls if call[0] in {"PUT", "POST"}]
        self.assertEqual(len(writes), 1)
        self.assertTrue(writes[0].endswith("/state/m.room.name/"))

    def test_matching_room_has_no_changes(self):
        state, avatar = self._room()
        matrix = FakeMatrix(state, avatar)
        desired = {
            "title": "General",
            "topic": "Topic",
            "avatar": "general.jpg",
        }
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "general.jpg").write_bytes(avatar)
            room_id, changes, created = rooms.reconcile_room(
                matrix, "personal", "bot", BOT, SPACE_ID, "example.org", desired, ROOM_ID, Path(tmp), False
            )
        self.assertEqual((room_id, changes, created), (ROOM_ID, [], False))
        self.assertTrue(all(call[0] == "GET" for call in matrix.calls))

    def test_only_different_fields_are_updated(self):
        state, avatar = self._room()
        state[ROOM_ID][0]["content"]["name"] = "Old"
        state[ROOM_ID][1]["content"]["topic"] = "Old topic"
        matrix = FakeMatrix(state, b"other-avatar")
        desired = {
            "title": "General",
            "topic": "Topic",
            "avatar": "general.jpg",
        }
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "general.jpg").write_bytes(avatar)
            room_id, changes, created = rooms.reconcile_room(
                matrix, "personal", "bot", BOT, SPACE_ID, "example.org", desired, ROOM_ID, Path(tmp), False
            )
        self.assertEqual((room_id, created), (ROOM_ID, False))
        self.assertEqual(changes, ["title", "topic", "avatar"])
        paths = [urllib.parse.unquote(call[1]) for call in matrix.calls if call[0] in {"PUT", "POST"}]
        self.assertTrue(any(p.endswith("/state/m.room.name/") for p in paths))
        self.assertTrue(any(p.endswith("/state/m.room.topic/") for p in paths))
        self.assertTrue(any(p.endswith("/state/m.room.avatar/") for p in paths))
        self.assertFalse(any("m.space.child" in p or "m.space.parent" in p for p in paths))
        self.assertFalse(any("delete" in p for p in paths))

    def test_dry_run_does_not_mutate(self):
        state, avatar = self._room()
        state[ROOM_ID][0]["content"]["name"] = "Old"
        matrix = FakeMatrix(state, avatar)
        desired = {"title": "General", "topic": "Topic", "avatar": "general.jpg"}
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "general.jpg").write_bytes(avatar)
            _, changes, _ = rooms.reconcile_room(
                matrix, "personal", "bot", BOT, SPACE_ID, "example.org", desired, ROOM_ID, Path(tmp), True
            )
        self.assertEqual(changes, ["title"])
        self.assertTrue(all(call[0] == "GET" for call in matrix.calls))


if __name__ == "__main__":
    unittest.main()
