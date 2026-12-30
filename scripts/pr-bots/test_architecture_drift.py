"""Tests for the Architecture Drift role plugin."""

import importlib.util
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

HERE = Path(__file__).resolve().parent
ROLE_PATH = HERE / "roles" / "architecture_drift.py"
SPEC = importlib.util.spec_from_file_location("architecture_drift_role", ROLE_PATH)
role = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(role)
common = role.common

MODEL_TEXT = """model {
  this = system 'Podverse platform' {
    api = container 'Podverse API'
    web = container 'Web app'
  }
  user = person 'Listener'
  user -> this.web 'listens'
  this.web -> this.api 'calls'
}
views {
  view index of this
}
"""


class GuardrailTest(unittest.TestCase):
    def test_allows_only_architecture_models_and_config(self):
        for path in (
            "docs/architecture/level1.c4",
            "docs/architecture/level2/containers.c4",
            "docs/architecture/model.likec4",
            "docs/architecture/likec4.config.json",
        ):
            self.assertTrue(role.is_allowed_path(path), path)

    def test_rejects_code_docs_outside_architecture_and_secrets(self):
        for path in (
            "docs/architecture/README.md",
            "docs/other/model.c4",
            "src/index.ts",
            "package.json",
            "package-lock.json",
            ".env",
            "db/migrations/001.sql",
            "private-findings.md",
            ".git/config",
        ):
            self.assertFalse(role.is_allowed_path(path), path)

    def test_validate_patch_accepts_model_changes_and_rejects_bad_paths(self):
        patch = (
            "diff --git a/docs/architecture/model.c4 b/docs/architecture/model.c4\n"
            "--- a/docs/architecture/model.c4\n"
            "+++ b/docs/architecture/model.c4\n"
            "@@ -1 +1 @@\n"
            "+api = container 'API'\n"
        )
        self.assertTrue(
            role.validate_patch(
                {"patch": patch},
                ["docs/architecture/model.c4"],
                repo="podverse/org-shared",
            )
        )
        for path in (
            "src/index.ts",
            "docs/other/model.c4",
            ".env",
            "package-lock.json",
            "db/migrations/001.sql",
        ):
            with self.assertRaises(common.BotRefusal):
                role.validate_patch({"patch": patch}, [path])
        with self.assertRaises(common.BotRefusal):
            role.validate_patch({"patch": patch}, [])
        with self.assertRaises(common.BotRefusal):
            role.validate_patch({"patch": "   "}, ["docs/architecture/model.c4"])
        too_many = ["docs/architecture/m" + str(index) + ".c4" for index in range(9)]
        with self.assertRaises(common.BotRefusal):
            role.validate_patch({"patch": patch}, too_many)

    def test_org_shared_patch_rejects_private_infra_details(self):
        for added in (
            "+// host 100.64.12.4",
            "+// host db.prod.internal",
            "+// api token=abc",
        ):
            patch = (
                "diff --git a/docs/architecture/model.c4 "
                "b/docs/architecture/model.c4\n"
                "+" + added + "\n"
            )
            with self.assertRaises(common.BotRefusal):
                role.validate_patch(
                    {"patch": patch},
                    ["docs/architecture/model.c4"],
                    repo="podverse/org-shared",
                )
        # Private infrastructure diagrams may describe private hosts only if
        # they do not contain secret-shaped values.
        safe_private_patch = (
            "diff --git a/docs/architecture/private.c4 "
            "b/docs/architecture/private.c4\n"
            "+// private diagram update\n"
        )
        self.assertTrue(
            role.validate_patch(
                {"patch": safe_private_patch},
                ["docs/architecture/private.c4"],
                repo="podverse/k.podcastdj.com",
            )
        )
        # Unknown or public repositories stay on the strict public path.
        for repo in ("podverse/podverse", "podverse/bots", "podverse/org-shared"):
            with self.assertRaises(common.BotRefusal):
                role.validate_patch(
                    {"patch": "+// host db.prod.internal\n"},
                    ["docs/architecture/model.c4"],
                    repo=repo,
                )
        for field in ("title", "body"):
            with self.assertRaises(common.BotRefusal):
                role.validate_patch(
                    {
                        field: "See db.prod.internal and infra/k8s/base",
                        "patch": "+// safe public model\n",
                    },
                    ["docs/architecture/model.c4"],
                    repo="podverse/org-shared",
                )
        with self.assertRaises(common.BotRefusal):
            role.validate_patch(
                {"patch": "+// internal path infra/k8s/base/deploy.yaml\n"},
                ["docs/architecture/model.c4"],
                repo="podverse/org-shared",
            )
        for secret_line in (
            "+// token=abc",
            "+// ntfy.sh/example-topic",
            "+// " + "ghs_" + "a" * 30,
        ):
            with self.assertRaises(common.BotRefusal):
                role.validate_patch(
                    {"patch": secret_line + "\n"},
                    ["docs/architecture/private.c4"],
                    repo="podverse/k.podcastdj.com",
                )
        self.assertTrue(
            role.validate_patch(
                {"patch": "+// host 100.64.12.4\n"},
                ["docs/architecture/private.c4"],
                repo="podverse/k.podcastdj.com",
            )
        )
        # Added model content that begins with ++ must still be inspected.
        with self.assertRaises(common.BotRefusal):
            role.validate_patch(
                {
                    "patch": (
                        "diff --git a/docs/architecture/model.c4 "
                        "b/docs/architecture/model.c4\n"
                        "@@ -1 +1 @@\n"
                        "+++// db.prod.internal\n"
                    )
                },
                ["docs/architecture/model.c4"],
                repo="podverse/org-shared",
            )


class RepositoryScopeTest(unittest.TestCase):
    def test_nextgen_and_legacy_v4_routing(self):
        for repo in role.NEXTGEN_REPOS:
            self.assertTrue(role.is_nextgen_repo(repo), repo)
        self.assertTrue(role.is_nextgen_repo("org-shared"))
        self.assertTrue(role.is_legacy_v4_repo("v4v-io/v4v.io"))
        self.assertTrue(role.is_legacy_v4_repo("v4v-io/metaboost-registry"))
        self.assertFalse(role.is_nextgen_repo("v4v-io/podverse"))
        self.assertFalse(role.is_legacy_v4_repo("podverse/podverse"))
        self.assertFalse(role.is_nextgen_repo("podverse/not-listed"))

    def test_owning_repo_separates_public_and_private_diagrams(self):
        self.assertEqual(
            role.owning_repo("podverse/podverse"), "podverse/org-shared"
        )
        self.assertEqual(
            role.owning_repo("podverse/k.podcastdj.com"),
            "podverse/k.podcastdj.com",
        )
        self.assertEqual(
            role.target_repo_for_pr(
                {
                    "repo": "podverse/pv-nixos-flake",
                    "files": [{"path": "nixos/hosts/alpha.nix"}],
                }
            ),
            "podverse/k.podcastdj.com",
        )
        self.assertEqual(
            role.target_repo_for_pr(
                {
                    "repo": "podverse/podverse",
                    "files": [{"path": "apps/api/src/service.ts"}],
                }
            ),
            "podverse/org-shared",
        )
        self.assertEqual(
            role.target_repo_for_pr(
                {
                    "repo": "podverse/podverse",
                    "files": [{"path": "infra/k8s/base/deployment.yaml"}],
                }
            ),
            "podverse/k.podcastdj.com",
        )


class LikeC4ValidationTest(unittest.TestCase):
    def test_runs_likec4_validate_in_architecture_directory(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "docs" / "architecture").mkdir(parents=True)
            (root / "docs" / "architecture" / "model.c4").write_text(
                MODEL_TEXT, encoding="utf-8"
            )
            runner = mock.Mock(
                return_value=SimpleNamespace(returncode=0, stdout="ok\n", stderr="")
            )
            result = role.validate_models(root, runner=runner, binary="likec4")
        self.assertTrue(result["ok"])
        self.assertTrue(result["available"])
        runner.assert_called_once()
        args, kwargs = runner.call_args
        self.assertEqual(args[0], ["likec4", "validate"])
        self.assertTrue(kwargs["cwd"].endswith("docs/architecture"))
        self.assertEqual(kwargs["timeout"], role.LIKE4_TIMEOUT_SECONDS)
        self.assertFalse(kwargs["check"])

    def test_unavailable_and_failing_validator_are_safe(self):
        with mock.patch.object(role.shutil, "which", return_value=None):
            result = role.run_likec4_validate("/tmp")
        self.assertTrue(result["available"] is False)
        self.assertTrue(result["skipped"])
        self.assertTrue(result["ok"])

        failing = mock.Mock(
            return_value=SimpleNamespace(
                returncode=1, stdout="", stderr="invalid model"
            )
        )
        result = role.run_likec4_validate(
            "/tmp", runner=failing, binary="likec4"
        )
        self.assertFalse(result["ok"])
        self.assertIn("invalid model", result["output"])

        timeout = mock.Mock(side_effect=role.subprocess.TimeoutExpired("likec4", 1))
        result = role.run_likec4_validate(
            "/tmp", runner=timeout, binary="likec4"
        )
        self.assertFalse(result["ok"])
        self.assertIn("failed to run", result["output"])


class ModelAndDriftTest(unittest.TestCase):
    def test_parses_model_elements_and_relationships(self):
        parsed = role.parse_likec4_model(MODEL_TEXT)
        ids = {item["id"] for item in parsed["elements"]}
        self.assertEqual(ids, {"this", "api", "web", "user"})
        self.assertEqual(
            [(item["source"], item["target"]) for item in parsed["relationships"]],
            [("user", "this.web"), ("this.web", "this.api")],
        )
        self.assertIn("api", role.model_element_names(MODEL_TEXT))

    def test_ignores_legacy_v4_and_minor_code_prs(self):
        self.assertIsNone(
            role.analyze_architecture_pr(
                {
                    "repo": "v4v-io/v4v.io",
                    "merged": True,
                    "title": "Add billing service",
                    "files": ["services/billing/index.ts"],
                }
            )
        )
        for pr in (
            {
                "repo": "podverse/podverse",
                "merged": True,
                "title": "Fix typo in docs",
                "files": ["README.md", "docs/guide.md"],
            },
            {
                "repo": "podverse/podverse",
                "merged": True,
                "title": "Refactor helper",
                "files": ["src/format.ts"],
            },
            {
                "repo": "podverse/org-shared",
                "merged": True,
                "title": "Update diagram",
                "files": ["docs/architecture/model.c4"],
            },
        ):
            self.assertIsNone(role.analyze_architecture_pr(pr), pr)

    def test_detects_missing_service_auth_environment_and_broker_flow(self):
        prs = [
            {
                "repo": "podverse/podverse",
                "number": 10,
                "merged": True,
                "title": "Add billing service",
                "files": [
                    {"path": "services/billing/src/index.ts", "status": "added"}
                ],
            },
            {
                "repo": "podverse/podverse",
                "number": 11,
                "merged": True,
                "title": "Add OIDC authentication boundary",
                "files": [{"path": "services/auth/oidc.ts", "status": "added"}],
            },
            {
                "repo": "podverse/podverse",
                "number": 12,
                "merged": True,
                "title": "Add staging environment",
                "files": [{"path": "environments/staging.yaml", "status": "added"}],
            },
            {
                "repo": "podverse/bots",
                "number": 13,
                "merged": True,
                "title": "Add NATS broker flow for sandbox jobs",
                "files": [{"path": "sandbox/broker/nats.ts", "status": "added"}],
            },
        ]
        findings = role.detect_architecture_drift({"model.c4": MODEL_TEXT}, prs)
        kinds = {(item["pr"], item["kind"]) for item in findings}
        self.assertIn((10, "new-or-removed-service"), kinds)
        self.assertIn((11, "auth-boundary"), kinds)
        self.assertIn((12, "new-domain-or-environment"), kinds)
        self.assertIn((13, "sandbox-broker-flow"), kinds)
        self.assertTrue(all(item["target_repo"] == "podverse/org-shared" for item in findings))

    def test_documented_service_and_auth_produce_no_drift(self):
        model = """
        model {
          billing = system 'Billing service'
          auth = container 'OIDC auth boundary'
          prod = environment 'Production environment'
          queue = container 'NATS broker'
          billing -> auth 'checks'
        }
        """
        prs = [
            {
                "repo": "podverse/podverse",
                "number": 21,
                "merged": True,
                "title": "Update billing service",
                "files": ["services/billing/src/index.ts"],
            },
            {
                "repo": "podverse/podverse",
                "number": 22,
                "merged": True,
                "title": "Change authentication boundary",
                "files": ["services/auth/oidc.ts"],
            },
            {
                "repo": "podverse/podverse",
                "number": 23,
                "merged": True,
                "title": "Update broker flow",
                "files": ["sandbox/broker/nats.ts"],
            },
        ]
        findings = role.detect_architecture_drift({"model.c4": model}, prs)
        self.assertEqual(findings, [])

    def test_accepts_closed_merged_pr_with_merged_at_without_merged_flag(self):
        pr = {
            "repo": "podverse/podverse",
            "number": 44,
            "state": "closed",
            "merged_at": "2026-01-05T00:00:00Z",
            "title": "Add billing service",
            "files": ["services/billing/index.ts"],
        }
        self.assertTrue(role.is_merged_pr(pr))
        self.assertIsNotNone(role.analyze_architecture_pr(pr))
        self.assertFalse(
            role.is_merged_pr(
                {
                    "state": "closed",
                    "merged_at": None,
                    "merged": False,
                }
            )
        )

    def test_private_infra_pr_routes_only_to_private_diagram_repo(self):
        prs = [
            {
                "repo": "podverse/pv-nixos-flake",
                "number": 30,
                "merged": True,
                "title": "Add sandbox broker host service",
                "files": ["nixos/services/broker.nix"],
            }
        ]
        public = role.detect_architecture_drift(
            {"model.c4": MODEL_TEXT},
            prs,
            target_repo="podverse/org-shared",
        )
        private = role.detect_architecture_drift(
            {"model.c4": MODEL_TEXT},
            prs,
            target_repo="podverse/k.podcastdj.com",
        )
        self.assertEqual(public, [])
        self.assertTrue(private)
        self.assertEqual(private[0]["target_repo"], "podverse/k.podcastdj.com")


class HistoryEvidenceTest(unittest.TestCase):
    def test_fetch_recent_merged_prs_filters_unmerged_and_old(self):
        calls = []

        def request(method, path, **kwargs):
            calls.append(path)
            if path.startswith("/repos/podverse/podverse/pulls?"):
                return [
                    {
                        "number": 1,
                        "title": "Add billing service",
                        "merged_at": "2026-01-05T00:00:00Z",
                        "state": "closed",
                    },
                    {
                        "number": 2,
                        "title": "Old change",
                        "merged_at": "2025-12-01T00:00:00Z",
                        "state": "closed",
                    },
                    {
                        "number": 3,
                        "title": "Closed unmerged",
                        "merged_at": None,
                        "state": "closed",
                    },
                ]
            if "/pulls/1/files" in path:
                return [{"filename": "services/billing/index.ts", "status": "added"}]
            return []

        prs = role.fetch_recent_merged_prs(
            "podverse/podverse",
            "ghs_" + "a" * 30,
            since_days=7,
            now=1767657600,
            request=request,
        )
        self.assertEqual([pr["number"] for pr in prs], [1])
        self.assertEqual(prs[0]["files"][0]["path"], "services/billing/index.ts")
        self.assertTrue(
            any("/pulls/1/files" in path for path in calls)
        )
        self.assertFalse(any("/pulls/2/files" in path for path in calls))

    def test_collect_evidence_compares_owned_repo_and_ignores_v4(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "docs" / "architecture").mkdir(parents=True)
            (root / "docs" / "architecture" / "model.c4").write_text(
                MODEL_TEXT, encoding="utf-8"
            )
            request = mock.Mock(
                side_effect=lambda method, path, **kwargs: (
                    [
                        {
                            "number": 7,
                            "title": "Add billing service",
                            "merged_at": "2026-01-05T00:00:00Z",
                        }
                    ]
                    if path.startswith("/repos/podverse/podverse/pulls?")
                    else [
                        {"filename": "services/billing/index.ts", "status": "added"}
                    ]
                    if "/pulls/7/files" in path
                    else []
                )
            )
            evidence = role.collect_evidence(
                repo_dir=root,
                repo="podverse/org-shared",
                token="ghs_" + "a" * 30,
                files=["docs/architecture/model.c4"],
                now=1767657600,
                request=request,
                repos=(
                    "podverse/org-shared",
                    "podverse/podverse",
                    "v4v-io/v4v.io",
                ),
                likec4_binary=None,
                likec4_runner=mock.Mock(
                    return_value=SimpleNamespace(returncode=0, stdout="", stderr="")
                ),
            )
        kinds = [item["kind"] for item in evidence]
        self.assertIn("likec4-validate", kinds)
        self.assertIn("architecture-pr-scan", kinds)
        self.assertIn("architecture-drift", kinds)
        scan = next(item for item in evidence if item["kind"] == "architecture-pr-scan")
        self.assertEqual(scan["target_repo"], "podverse/org-shared")
        self.assertGreaterEqual(scan["ignored_v4"], 1)
        drift = next(item for item in evidence if item["kind"] == "architecture-drift")
        self.assertEqual(drift["drift"], "new-or-removed-service")
        self.assertEqual(drift["source_repo"], "podverse/podverse")

    def test_collect_evidence_fails_closed_when_all_repos_fail(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "docs" / "architecture").mkdir(parents=True)
            (root / "docs" / "architecture" / "model.c4").write_text(
                MODEL_TEXT, encoding="utf-8"
            )

            def failing_request(method, path, **kwargs):
                raise RuntimeError("network down")

            with self.assertRaises(common.BotRefusal):
                role.collect_evidence(
                    repo_dir=root,
                    repo="podverse/org-shared",
                    token="ghs_" + "a" * 30,
                    files=["docs/architecture/model.c4"],
                    now=1767657600,
                    request=failing_request,
                    repos=("org-shared", "podverse"),
                    likec4_binary=None,
                    likec4_runner=mock.Mock(
                        return_value=SimpleNamespace(
                            returncode=0, stdout="", stderr=""
                        )
                    ),
                )

    def test_prefilter_returns_architecture_files_only(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "docs" / "architecture").mkdir(parents=True)
            (root / "docs" / "architecture" / "model.c4").write_text(
                MODEL_TEXT, encoding="utf-8"
            )
            (root / "src").mkdir()
            (root / "src" / "index.ts").write_text("export {};\n", encoding="utf-8")
            with mock.patch.object(role.shutil, "which", return_value=None):
                result = role.prefilter(
                    root,
                    [
                        "docs/architecture/model.c4",
                        "src/index.ts",
                        "README.md",
                    ],
                )
                empty = role.prefilter(root, ["src/index.ts", "README.md"])
        self.assertEqual(result["paths"], ["docs/architecture/model.c4"])
        self.assertEqual(empty, {"paths": [], "evidence": []})


class PromptAndHarnessTest(unittest.TestCase):
    def test_prompt_requires_plan_guardrails(self):
        for text in (
            "likec4 validate",
            "org-shared/docs/architecture",
            "k.podcastdj.com/docs/architecture",
            "Level 1-2",
            "legacy v4",
            "minor code changes",
            "pr-bot:docs",
            "never merge",
            "Never copy private infrastructure details",
        ):
            self.assertIn(text, role.PROMPT)

    def test_common_routes_architecture_drift_to_docs_branch_and_label(self):
        self.assertEqual(
            common.pr_bot_branch("architecture-drift", "update-flow"),
            "bot/docs/update-flow",
        )
        self.assertEqual(
            common.pr_bot_labels("architecture-drift"),
            ["pr-bot", "pr-bot:docs"],
        )
        self.assertEqual(
            common.validate_bot_branch(
                "bot/docs/update-flow", role="architecture-drift"
            ),
            ("docs", "update-flow"),
        )
        self.assertEqual(
            common.role_model_policy("architecture-drift"),
            ("opencode-go/deepseek-v4.1-flash", "high"),
        )
        with self.assertRaises(common.BotRefusal):
            common.validate_bot_branch(
                "bot/docs/update-flow", role="code-cleaner"
            )
        pulls = [
            {
                "number": 1,
                "head": {"ref": "bot/docs/update-flow"},
                "labels": [{"name": "pr-bot"}, {"name": "pr-bot:docs"}],
            },
            {"number": 2, "head": {"ref": "operator/two"}, "labels": []},
        ]
        with mock.patch.object(common, "github_request", return_value=pulls):
            caps = common.check_pr_caps(
                "podverse/org-shared",
                "architecture-drift",
                "ghs_" + "a" * 30,
                repo_cap=3,
                role_cap=3,
            )
        self.assertEqual(caps["repo_open"], 1)
        self.assertEqual(caps["role_open"], 1)


if __name__ == "__main__":
    unittest.main()
