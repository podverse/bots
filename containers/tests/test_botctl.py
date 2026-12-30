"""Unit tests for the hardened per-profile bot container slice."""

from __future__ import annotations

import copy
import importlib.machinery
import importlib.util
import json
import os
import stat
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parents[2]
CONTAINERS = REPO_ROOT / "containers"
sys.path.insert(0, str(CONTAINERS))

import botctl  # noqa: E402


def load_script(name, path):
    loader = importlib.machinery.SourceFileLoader(name, str(path))
    spec = importlib.util.spec_from_loader(name, loader)
    module = importlib.util.module_from_spec(spec)
    loader.exec_module(module)
    return module


model_hermes = load_script("model_hermes", CONTAINERS / "bin" / "model-hermes")
publisher_run = load_script("publisher_run", CONTAINERS / "bin" / "publisher-run")
PRIVATE_MARKER = "-----BEGIN " + "PRIVATE KEY-----\ntest-only\n"


class ManifestTests(unittest.TestCase):
    def setUp(self):
        self.manifest = botctl.load_manifest()

    def test_manifest_covers_every_documented_bot_room_profile(self):
        documented = set()
        for name in ("podverse.json", "metaboost.json"):
            data = json.loads(
                (REPO_ROOT / "docs" / "bot-rooms" / name).read_text(encoding="utf-8")
            )
            documented.update(room["profile"] for room in data["rooms"])
        self.assertEqual(set(self.manifest["profiles"]), documented)
        self.assertEqual(len(self.manifest["profiles"]), 22)

    def test_allowlist_validation_rejects_wildcards_ips_and_arbitrary_input(self):
        for bad in (
            "*.example.com",
            "https://example.com",
            "example.com:443",
            "example.com/path",
            "127.0.0.1",
            "localhost",
            "bad host.example",
            "singlelabel",
        ):
            with self.subTest(bad=bad):
                with self.assertRaises(botctl.ConfigError):
                    botctl.validate_domain(bad)
        self.assertEqual(botctl.validate_domain("API.GitHub.com"), "api.github.com")
        self.assertEqual(
            botctl.validate_domain("xn--bcher-kva.example"), "xn--bcher-kva.example"
        )

    def test_profile_allowlists_are_strict_and_group_scoped(self):
        general = botctl.allowlist_for("podverse-general", manifest=self.manifest)
        self.assertIn("matrix.org", general["domains"])
        self.assertIn("opencode.ai", general["domains"])
        self.assertNotIn("github.com", general["domains"])
        self.assertNotIn("registry.npmjs.org", general["domains"])

        passive = botctl.allowlist_for(
            "podverse-code-cleaner", manifest=self.manifest
        )
        self.assertIn("api.github.com", passive["domains"])
        self.assertIn("registry.npmjs.org", passive["domains"])
        self.assertNotIn("example.com", passive["domains"])
        self.assertFalse(any("*" in item for item in passive["domains"]))

        testing = botctl.allowlist_for(
            "podverse-user-testing", manifest=self.manifest
        )
        self.assertEqual(testing["domains"], ["matrix.org"])

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            extra = root / "extra-allowlist"
            extra.mkdir()
            (extra / "podverse-user-testing.txt").write_text(
                "alpha.example.com\n# comment\n", encoding="utf-8"
            )
            with_extra = botctl.allowlist_for(
                "podverse-user-testing",
                manifest=self.manifest,
                state=root,
            )
            self.assertIn("alpha.example.com", with_extra["domains"])
            (extra / "podverse-user-testing.txt").write_text(
                "*.example.com\n", encoding="utf-8"
            )
            with self.assertRaises(botctl.ConfigError):
                botctl.allowlist_for(
                    "podverse-user-testing", manifest=self.manifest, state=root
                )

        overridden = botctl.allowlist_for(
            "podverse-general",
            manifest=self.manifest,
            matrix_homeserver="matrix.example.org",
        )
        self.assertIn("matrix.example.org", overridden["domains"])

    def test_manifest_rejects_missing_matrix_or_duplicate_groups(self):
        bad = copy.deepcopy(self.manifest)
        bad["profiles"]["podverse-general"]["groups"] = ["llm"]
        with self.assertRaises(botctl.ConfigError):
            botctl.validate_manifest(bad)

        duplicate = copy.deepcopy(self.manifest)
        duplicate["profiles"]["podverse-general"]["groups"] = ["matrix", "matrix"]
        with self.assertRaises(botctl.ConfigError):
            botctl.validate_manifest(duplicate)

        unknown = copy.deepcopy(self.manifest)
        unknown["profiles"]["podverse-general"]["groups"] = ["matrix", "secret"]
        with self.assertRaises(botctl.ConfigError):
            botctl.validate_manifest(unknown)


class TopologyTests(unittest.TestCase):
    def setUp(self):
        self.manifest = botctl.load_manifest()
        self.tmp = tempfile.TemporaryDirectory()
        self.state = Path(self.tmp.name) / "state"
        self.state.mkdir(mode=0o700)

    def tearDown(self):
        self.tmp.cleanup()

    def test_every_spec_is_hardened_and_isolated_per_profile(self):
        names = {"container": set(), "volume": set(), "network": set(), "proxy": set()}
        for profile in self.manifest["profiles"]:
            with self.subTest(profile=profile):
                spec = botctl.container_spec(
                    profile,
                    manifest=self.manifest,
                    state=self.state,
                    prefix="testbots",
                )
                proxy = botctl.proxy_spec(
                    profile,
                    manifest=self.manifest,
                    state=self.state,
                    prefix="testbots",
                )
                self.assertTrue(spec["read_only"])
                self.assertEqual(spec["cap_drop"], ["ALL"])
                self.assertEqual(spec["security_opt"], ["no-new-privileges:true"])
                self.assertEqual(spec["user"], "bot")
                self.assertTrue(spec["memory"].endswith("m"))
                self.assertGreater(float(spec["cpus"]), 0)
                self.assertGreaterEqual(spec["pids_limit"], 32)
                self.assertEqual(len(spec["mounts"]), 1)
                mount = spec["mounts"][0]
                self.assertEqual(mount["type"], "volume")
                self.assertEqual(mount["target"], "/home/bot/.hermes")
                self.assertEqual(mount["source"], "testbots-data-" + profile)
                self.assertEqual(spec["networks"], ["testbots_" + profile + "_internal"])
                self.assertTrue(spec["network"].endswith("_internal"))
                self.assertEqual(proxy["networks"][0], "testbots_egress")
                self.assertEqual(proxy["networks"][1], spec["network"])
                self.assertTrue(proxy["read_only"])
                self.assertEqual(proxy["cap_drop"], ["ALL"])
                self.assertEqual(proxy["security_opt"], ["no-new-privileges:true"])
                self.assertEqual(proxy["mounts"][0]["type"], "bind")
                self.assertTrue(proxy["mounts"][0]["read_only"])
                self.assertEqual(
                    proxy["mounts"][0]["target"],
                    "/etc/egress-proxy/allowlist.base.txt",
                )
                self.assertIn(
                    "http://testbots-egress-" + profile + ":3128",
                    spec["environment"]["HTTPS_PROXY"],
                )
                for forbidden in (
                    "PR_BOT_",
                    "TEST_TRIAGE_",
                    "TRIAGE_APP",
                    "BAO_TOKEN",
                    "VAULT_TOKEN",
                    "GH_TOKEN",
                    "GITHUB_TOKEN",
                    "ALPHA_DEPLOY",
                ):
                    self.assertFalse(
                        any(forbidden in key for key in spec["environment"]),
                        forbidden,
                    )
                serialized = json.dumps(spec) + json.dumps(proxy)
                self.assertNotIn("docker.sock", serialized)
                self.assertNotIn("/Users", serialized)
                self.assertNotIn("~/.ssh", serialized)
                names["container"].add(spec["name"])
                names["volume"].add(spec["volume"])
                names["network"].add(spec["network"])
                names["proxy"].add(proxy["name"])
        allowed_count = len(self.manifest["profiles"])
        for group, values in names.items():
            self.assertEqual(len(values), allowed_count, group)

    def test_compose_render_has_isolation_and_restart_settings(self):
        profiles = ["podverse-general", "podverse-code-cleaner", "metaboost-triage"]
        written = botctl.write_allowlists(
            profiles, manifest=self.manifest, state=self.state
        )
        for path in written.values():
            self.assertTrue(path.is_file())
            self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)
        text = botctl.render_compose(
            profiles, manifest=self.manifest, state=self.state, prefix="testbots"
        )
        self.assertIn("internal: true", text)
        self.assertIn("read_only: true", text)
        self.assertIn("no-new-privileges:true", text)
        self.assertIn("mem_limit:", text)
        self.assertIn("pids_limit:", text)
        self.assertIn("restart: \"unless-stopped\"", text)
        self.assertNotIn("docker.sock", text)
        self.assertNotIn("/Users", text)
        for profile in profiles:
            self.assertIn("testbots-" + profile, text)
            self.assertIn("testbots-data-" + profile, text)
            self.assertIn("testbots-egress-" + profile, text)
            self.assertIn("testbots_" + profile + "_internal", text)

    def test_compose_command_override_and_no_secret_mounts(self):
        text = botctl.render_compose(
            ["podverse-general"],
            manifest=self.manifest,
            state=self.state,
            prefix="testbots",
            command=["sleep", "5"],
        )
        self.assertIn('- "sleep"', text)
        self.assertNotIn(".pem", text)
        self.assertNotIn(".key", text)
        self.assertNotIn("/run/secrets", text)


class ModelBridgeTests(unittest.TestCase):
    def setUp(self):
        self.manifest = botctl.load_manifest()
        self.tmp = tempfile.TemporaryDirectory()
        self.prompt = Path(self.tmp.name) / "prompt.txt"
        self.prompt.write_text("classify this alert\n", encoding="utf-8")

    def tearDown(self):
        self.tmp.cleanup()

    def test_build_command_strips_host_secrets_and_replaces_query_path(self):
        secret_env = {
            "PATH": "/usr/bin:/bin",
            "HOME": "/Users/example",
            "PR_BOT_APP_PRIVATE_KEY": PRIVATE_MARKER,
            "BAO_TOKEN": "host-token",
            "GH_TOKEN": "ghs_host",
            "OPENCODE_GO_API_KEY": "host-model-key",
            "BOT_PROFILE": "podverse-code-cleaner",
        }
        args = [
            "-p",
            "podverse-code-cleaner",
            "chat",
            "--query-file",
            str(self.prompt),
            "--oneshot",
        ]
        with mock.patch.dict(os.environ, secret_env, clear=True):
            command, content, env = model_hermes.build_command(
                args,
                "podverse-code-cleaner",
                self.manifest,
                prefix="testbots",
                docker_bin="/usr/bin/docker",
            )
        self.assertEqual(content, "classify this alert\n")
        self.assertEqual(
            command,
            [
                "/usr/bin/docker",
                "exec",
                "-i",
                "testbots-podverse-code-cleaner",
                "/usr/local/bin/bot-model-exec",
                "-p",
                "podverse-code-cleaner",
                "chat",
                "--query-file",
                "__stdin__",
                "--oneshot",
            ],
        )
        self.assertEqual(env["PATH"], "/usr/bin:/bin")
        self.assertIn("HOME", env)
        for forbidden in (
            "PR_BOT_APP_PRIVATE_KEY",
            "BAO_TOKEN",
            "GH_TOKEN",
            "OPENCODE_GO_API_KEY",
        ):
            self.assertNotIn(forbidden, env)
        self.assertNotIn("host-token", json.dumps(env))
        self.assertNotIn("host-model-key", json.dumps(env))

    def test_bridge_rejects_profile_mismatch_unknown_profile_and_bad_container(self):
        with mock.patch.dict(
            os.environ, {"BOT_PROFILE": "metaboost-triage"}, clear=True
        ):
            with self.assertRaises(model_hermes.Refuse):
                model_hermes.build_command(
                    ["-p", "podverse-general", "chat"],
                    "podverse-general",
                    self.manifest,
                    docker_bin="docker",
                )
        with mock.patch.dict(os.environ, {"BOT_MODEL_CONTAINER": "bad;name"}, clear=True):
            with self.assertRaises(model_hermes.Refuse):
                model_hermes.build_command(
                    ["-p", "podverse-general", "chat"],
                    "podverse-general",
                    self.manifest,
                    docker_bin="docker",
                )
        with self.assertRaises(model_hermes.Refuse):
            model_hermes.build_command(
                ["-p", "not-a-profile", "chat"],
                "not-a-profile",
                self.manifest,
                docker_bin="docker",
            )


class PublisherWrapperTests(unittest.TestCase):
    def setUp(self):
        self.manifest = botctl.load_manifest()
        self.pem = PRIVATE_MARKER

    def test_loads_only_the_profile_openbao_path(self):
        calls = []

        def fake_runner(args, **kwargs):
            calls.append((args, kwargs))
            payload = {
                "data": {
                    "data": {
                        "env": "OPENCODE_GO_API_KEY=model-key\nPR_BOT_APP_ID=123\n",
                        "github_app_pem": self.pem,
                    }
                }
            }
            return mock.Mock(returncode=0, stdout=json.dumps(payload), stderr="")

        fields = publisher_run.load_openbao_fields(
            "podverse-code-cleaner",
            runner=fake_runner,
            bao_bin="/usr/bin/bao",
        )
        self.assertEqual(calls[0][0][-1], "secret/bots/podverse-code-cleaner/runner")
        self.assertIn("OPENCODE_GO_API_KEY=model-key", fields["env"])
        self.assertEqual(fields["github_app_pem"], self.pem)
        self.assertNotIn("secret", json.dumps(calls[0][1]))

        with self.assertRaises(publisher_run.Refuse):
            publisher_run.load_openbao_fields(
                "podverse-code-cleaner",
                runner=lambda *a, **k: mock.Mock(returncode=2, stdout="", stderr=""),
                bao_bin="/usr/bin/bao",
            )
        with self.assertRaises(publisher_run.Refuse):
            publisher_run.load_openbao_fields(
                "podverse-code-cleaner",
                runner=lambda *a, **k: mock.Mock(returncode=0, stdout="not json", stderr=""),
                bao_bin="/usr/bin/bao",
            )

    def test_builds_safe_publisher_env_and_keeps_host_secrets_out(self):
        fields = {
            "env": "\n".join(
                [
                    "OPENCODE_GO_API_KEY=model-key",
                    "PR_BOT_APP_ID=123",
                    "PR_BOT_INSTALLATION_ID=456",
                    "PASSIVE_QUEUE_SCRIPT=/opt/queue.py",
                ]
            ),
            "github_app_pem": self.pem,
        }
        base = {
            "PATH": "/usr/bin:/bin",
            "HOME": "/Users/example",
            "BAO_TOKEN": "host-bao",
            "VAULT_TOKEN": "host-vault",
            "GITHUB_TOKEN": "host-github",
            "GH_TOKEN": "host-gh",
            "OPENCODE_GO_API_KEY": "host-model",
            "ALPHA_DEPLOY_TOKEN": "host-alpha",
        }
        env = publisher_run.build_publisher_env(
            "podverse-code-cleaner",
            fields,
            manifest=self.manifest,
            base_env=base,
        )
        self.assertEqual(env["PR_BOT_APP_ID"], "123")
        self.assertEqual(env["PR_BOT_INSTALLATION_ID"], "456")
        self.assertEqual(env["PR_BOT_APP_PRIVATE_KEY"], self.pem)
        self.assertEqual(env["OPENCODE_GO_API_KEY"], "model-key")
        self.assertEqual(env["HERMES_BIN"], str(publisher_run.MODEL_HERMES))
        self.assertEqual(env["BOT_PROFILE"], "podverse-code-cleaner")
        self.assertEqual(env["BOT_MODEL_CONTAINER"], "bots-podverse-code-cleaner")
        self.assertEqual(
            env["PR_BOT_OPENBAO_PATH"],
            "secret/bots/podverse-code-cleaner/runner",
        )
        for forbidden in (
            "BAO_TOKEN",
            "VAULT_TOKEN",
            "GITHUB_TOKEN",
            "GH_TOKEN",
            "ALPHA_DEPLOY_TOKEN",
        ):
            self.assertNotIn(forbidden, env)
        self.assertNotIn("host-bao", json.dumps(env))
        self.assertNotIn("host-github", json.dumps(env))

    def test_rejects_forbidden_keys_personal_tokens_and_missing_pem(self):
        with self.assertRaises(publisher_run.Refuse):
            publisher_run.build_publisher_env(
                "podverse-code-cleaner",
                {"env": "BAO_TOKEN=x\n", "github_app_pem": self.pem},
                manifest=self.manifest,
            )
        with self.assertRaises(publisher_run.Refuse):
            publisher_run.build_publisher_env(
                "podverse-code-cleaner",
                {"env": "ALPHA_DEPLOY_TOKEN=x\n", "github_app_pem": self.pem},
                manifest=self.manifest,
            )
        with self.assertRaises(publisher_run.Refuse):
            publisher_run.build_publisher_env(
                "podverse-code-cleaner",
                {"env": "PR_BOT_APP_PRIVATE_KEY=x\n", "github_app_pem": self.pem},
                manifest=self.manifest,
            )
        with self.assertRaises(publisher_run.Refuse):
            publisher_run.build_publisher_env(
                "podverse-code-cleaner",
                {"env": "PR_BOT_APP_ID=1\n", "github_app_pem": ""},
                manifest=self.manifest,
            )
        personal = "github_" + "pat_" + "A" * 30
        with self.assertRaises(publisher_run.Refuse):
            publisher_run.build_publisher_env(
                "podverse-triage",
                {"env": "GH_TOKEN=" + personal + "\n", "github_app_pem": self.pem},
                manifest=self.manifest,
            )
        triage = publisher_run.build_publisher_env(
            "podverse-triage",
            {"env": "GH_TOKEN=ghs_short\nTRIAGE_SITE=/state/site.json\n", "github_app_pem": self.pem},
            manifest=self.manifest,
        )
        self.assertEqual(triage["GH_TOKEN"], "ghs_short")
        self.assertEqual(triage["TRIAGE_APP_PRIVATE_KEY"], self.pem)
        with self.assertRaises(publisher_run.Refuse):
            publisher_run.build_publisher_env(
                "podverse-general",
                {"env": "OPENCODE_GO_API_KEY=x\n", "github_app_pem": ""},
                manifest=self.manifest,
            )
        ci = publisher_run.build_publisher_env(
            "podverse-ci-triage",
            {"env": "TEST_TRIAGE_SITE=/state/site.json\n", "github_app_pem": self.pem},
            manifest=self.manifest,
        )
        self.assertEqual(ci["TEST_TRIAGE_APP_PRIVATE_KEY"], self.pem)

    def test_parse_args_requires_profile_and_command_separator(self):
        self.assertEqual(
            publisher_run.parse_args(["--profile", "podverse-triage", "--", "echo", "ok"]),
            ("podverse-triage", ["echo", "ok"]),
        )
        for bad in ([], ["--profile"], ["--profile", "podverse-triage"], ["--bad", "x"]):
            with self.subTest(bad=bad):
                with self.assertRaises(publisher_run.Refuse):
                    publisher_run.parse_args(bad)


class GuardAndImageTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.home = self.root / ".hermes"
        self.profile = self.home / "profiles" / "podverse-general"
        self.profile.mkdir(parents=True)

    def tearDown(self):
        self.tmp.cleanup()

    def run_guard(self, env):
        base = {"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "HERMES_HOME": str(self.home)}
        base.update(env)
        return subprocess.run(
            ["bash", str(CONTAINERS / "image" / "guard-model-home.sh")],
            env=base,
            capture_output=True,
            text=True,
            check=False,
        )

    def test_guard_allows_clean_model_profile_and_refuses_publisher_material(self):
        (self.profile / ".env").write_text(
            "OPENCODE_GO_API_KEY=model-key\nMATRIX_HOMESERVER=matrix.org\n",
            encoding="utf-8",
        )
        done = self.run_guard({})
        self.assertEqual(done.returncode, 0, done.stderr)

        (self.profile / ".env").write_text("PR_BOT_APP_ID=123\n", encoding="utf-8")
        done = self.run_guard({})
        self.assertNotEqual(done.returncode, 0)
        self.assertIn("REFUSED", done.stderr)

        (self.profile / ".env").write_text("OPENCODE_GO_API_KEY=ok\n", encoding="utf-8")
        (self.profile / "github-app.pem").write_text("test", encoding="utf-8")
        done = self.run_guard({})
        self.assertNotEqual(done.returncode, 0)
        (self.profile / "github-app.pem").unlink()

        done = self.run_guard({"BAO_TOKEN": "x"})
        self.assertNotEqual(done.returncode, 0)
        done = self.run_guard({"SOME_TOKEN": "ghs_example"})
        self.assertNotEqual(done.returncode, 0)
        (self.profile / ".env").write_text(PRIVATE_MARKER, encoding="utf-8")
        done = self.run_guard({})
        self.assertNotEqual(done.returncode, 0)

    def test_image_and_policy_files_keep_the_boundary(self):
        dockerfile = (CONTAINERS / "image" / "Dockerfile").read_text(encoding="utf-8")
        self.assertIn("FROM ${BOT_BASE_IMAGE}", dockerfile)
        self.assertIn("hermes-agent==${HERMES_AGENT_VERSION}", dockerfile)
        self.assertIn("USER bot", dockerfile)
        self.assertIn("bot-entrypoint.sh", dockerfile)
        self.assertNotIn("--privileged", dockerfile)

        policy = (
            CONTAINERS / "openbao" / "bot-profile-policy.hcl.template"
        ).read_text(encoding="utf-8")
        path_lines = [line.strip() for line in policy.splitlines() if line.strip().startswith("path ")]
        self.assertEqual(path_lines, ['path "secret/data/bots/PROFILE/*" {'])
        self.assertNotIn("alpha-deploy", "\n".join(path_lines))

        plist = (
            CONTAINERS / "launchd" / "com.podverse.bots.plist.template"
        ).read_text(encoding="utf-8")
        self.assertIn("up", plist)
        self.assertIn("--all", plist)
        self.assertNotIn("pw", plist.lower())
        self.assertNotIn("token", plist.lower())


if __name__ == "__main__":
    unittest.main()
