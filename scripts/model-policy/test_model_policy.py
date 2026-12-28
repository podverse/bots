"""Tests for the model policy and fail-closed OpenCode Go guard."""

import contextlib
import importlib.util
import io
import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

SCRIPT = Path(__file__).with_name("model_policy.py")
SPEC = importlib.util.spec_from_file_location("model_policy", SCRIPT)
policy = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(policy)

KEY = "test-secret-key-do-not-print"
USER_AGENT = "podverse-bots/1.0 (https://github.com/podverse/bots)"


def profile_text(
    provider="opencode-go",
    model="deepseek-v4.1-flash",
    base_url="https://opencode.ai/inference/go/v1",
    effort="low",
    extra="",
):
    return (
        "model:\n"
        f"  provider: {provider}\n"
        f"  default: {model}\n"
        f"  base_url: {base_url}\n"
        "agent:\n"
        f"  reasoning_effort: {effort}\n"
        + extra
    )


def model_entry(
    model_id="deepseek-v4.1-flash",
    model_type="chat",
    efforts=("low", "high", "max"),
    monthly_go=100,
    input_price=0.15,
    output_price=0.60,
    limited_regions=False,
):
    return {
        "id": model_id,
        "type": model_type,
        "capabilities": {"reasoning": {"effort": list(efforts)}},
        "cost": {
            "text": {
                "input": {"price": input_price},
                "output": {"price": output_price},
            }
        },
        "go": {"monthly_usage": {"go": monthly_go}},
        "limited_regions": limited_regions,
    }


def usage_payload(rolling=5, weekly=43, monthly=10, status="ok"):
    return {
        "rolling": {"status": status, "percent": rolling},
        "weekly": {"status": status, "percent": weekly},
        "monthly": {"status": status, "percent": monthly},
    }


class FakeGo:
    def __init__(
        self,
        models=None,
        usage=None,
        models_raw=None,
        usage_raw=None,
        models_error=None,
        usage_error=None,
    ):
        self.models = models if models is not None else [model_entry(), model_entry(
            "hy4-flash", efforts=("none", "high"), input_price=0.07,
            output_price=0.281, monthly_go=100,
        )]
        self.usage = usage if usage is not None else usage_payload()
        self.models_raw = models_raw
        self.usage_raw = usage_raw
        self.models_error = models_error
        self.usage_error = usage_error
        self.calls = []

    def __call__(self, url, headers, timeout):
        self.calls.append((url, dict(headers), timeout))
        if url == policy.MODELS_URL:
            if self.models_error is not None:
                raise self.models_error
            if self.models_raw is not None:
                return self.models_raw
            return json.dumps({"data": self.models}).encode("utf-8")
        if url == policy.USAGE_URL:
            if self.usage_error is not None:
                raise self.usage_error
            if self.usage_raw is not None:
                return self.usage_raw
            return json.dumps(self.usage).encode("utf-8")
        raise AssertionError("unexpected url " + url)


class ProfileTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.profile_dir = self.root / "profiles" / "podverse-test"
        self.profile_dir.mkdir(parents=True)

    def tearDown(self):
        self.tmp.cleanup()

    def write(self, text):
        (self.profile_dir / "config.yaml").write_text(text, encoding="utf-8")

    def test_accepts_valid_profile_and_returns_safe_values(self):
        self.write(profile_text(effort="high"))
        info = policy.verify_profile("podverse-test", profile_dir=self.root / "profiles")
        self.assertEqual(info["provider"], "opencode-go")
        self.assertEqual(info["model"], "deepseek-v4.1-flash")
        self.assertEqual(info["reasoning_effort"], "high")
        self.assertNotIn("Authorization", json.dumps(info))
        self.assertNotIn(KEY, json.dumps(info))

    def test_rejects_non_go_base_url_and_legacy_zen_endpoint(self):
        for url in (
            "https://opencode.ai/zen/go/v1",
            "https://opencode.ai/api/v1",
            "https://example.invalid/inference/go/v1",
        ):
            self.write(profile_text(base_url=url))
            with self.assertRaises(policy.ModelPolicyError) as caught:
                policy.verify_profile("podverse-test", profile_dir=self.root / "profiles")
            self.assertEqual(caught.exception.reason, "profile-base-url")

    def test_rejects_fast_model_unsupported_reasoning_and_fallback(self):
        self.write(profile_text(model="deepseek-v4.1-flash-fast"))
        with self.assertRaises(policy.ModelPolicyError) as caught:
            policy.verify_profile("podverse-test", profile_dir=self.root / "profiles")
        self.assertEqual(caught.exception.reason, "profile-model")

        self.write(profile_text(effort="medium"))
        with self.assertRaises(policy.ModelPolicyError) as caught:
            policy.verify_profile("podverse-test", profile_dir=self.root / "profiles")
        self.assertEqual(caught.exception.reason, "profile-reasoning")

        for extra in (
            "fallback:\n  provider: opencode\n",
            "fallback_providers:\n  - opencode\n",
            "model:\n  fallback: opencode/deepseek-v4.1-flash\n",
        ):
            self.write(profile_text(extra=extra))
            with self.assertRaises(policy.ModelPolicyError) as caught:
                policy.verify_profile("podverse-test", profile_dir=self.root / "profiles")
            self.assertEqual(caught.exception.reason, "profile-fallback")

    def test_empty_fallback_list_is_allowed(self):
        self.write(profile_text(extra="fallback_providers: []\n"))
        info = policy.verify_profile("podverse-test", profile_dir=self.root / "profiles")
        self.assertEqual(info["profile"], "podverse-test")

    def test_rejects_wrong_provider_and_missing_profile(self):
        self.write(profile_text(provider="opencode"))
        with self.assertRaises(policy.ModelPolicyError) as caught:
            policy.verify_profile("podverse-test", profile_dir=self.root / "profiles")
        self.assertEqual(caught.exception.reason, "profile-provider")
        with self.assertRaises(policy.ModelPolicyError) as caught:
            policy.verify_profile("missing", profile_dir=self.root / "profiles")
        self.assertEqual(caught.exception.reason, "profile-missing")


class ModelCatalogTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.state = Path(self.tmp.name) / "state"
        self.env = {"OPENCODE_GO_API_KEY": KEY}

    def tearDown(self):
        self.tmp.cleanup()

    def test_accepts_approved_models_with_supported_reasoning(self):
        fake = FakeGo()
        result = policy.verify_go_model(
            "opencode-go",
            "opencode-go/deepseek-v4.1-flash",
            "low",
            "podverse-test",
            env=self.env,
            getter=fake,
            state_dir=self.state,
        )
        self.assertEqual(result["provider"], "opencode-go")
        self.assertEqual(result["model"], "opencode-go/deepseek-v4.1-flash")
        self.assertEqual(result["reasoning"], "low")
        result = policy.verify_go_model(
            "opencode-go",
            "hy4-flash",
            "none",
            "podverse-test",
            env=self.env,
            getter=fake,
            state_dir=self.state,
        )
        self.assertEqual(result["model"], "opencode-go/hy4-flash")

    def test_rejects_banned_variants_and_other_providers(self):
        for model, reason in (
            ("opencode-go/deepseek-v4.1-flash-fast", "model-banned"),
            ("opencode-go/deepseek-v4.1-flash-ultra-fast", "model-banned"),
            ("opencode-go/deepseek-v4.1-flash#fast", "model-banned"),
            ("opencode/deepseek-v4.1-flash", "model-provider"),
        ):
            with self.assertRaises(policy.ModelPolicyError) as caught:
                policy.verify_go_model(
                    "opencode-go",
                    model,
                    "low",
                    "podverse-test",
                    models=[model_entry()],
                )
            self.assertEqual(caught.exception.reason, reason)

    def test_rejects_expensive_unknown_and_non_chat_models(self):
        with self.assertRaises(policy.ModelPolicyError) as caught:
            policy.verify_go_model(
                "opencode-go",
                "gpt-expensive",
                "low",
                "podverse-test",
                models=[model_entry("gpt-expensive")],
            )
        self.assertEqual(caught.exception.reason, "model-not-approved")

        expensive = [model_entry(input_price=0.16)]
        with self.assertRaises(policy.ModelPolicyError) as caught:
            policy.verify_go_model(
                "opencode-go",
                "deepseek-v4.1-flash",
                "low",
                "podverse-test",
                models=expensive,
            )
        self.assertEqual(caught.exception.reason, "model-cost")

        expensive_output = [model_entry(output_price=0.61)]
        with self.assertRaises(policy.ModelPolicyError) as caught:
            policy.verify_go_model(
                "opencode-go",
                "deepseek-v4.1-flash",
                "low",
                "podverse-test",
                models=expensive_output,
            )
        self.assertEqual(caught.exception.reason, "model-cost")

        for model_type in ("decision", "embedding"):
            with self.assertRaises(policy.ModelPolicyError) as caught:
                policy.verify_go_model(
                    "opencode-go",
                    "deepseek-v4.1-flash",
                    "low",
                    "podverse-test",
                    models=[model_entry(model_type=model_type)],
                )
            self.assertEqual(caught.exception.reason, "model-type")

    def test_rejects_missing_go_usage_and_unsupported_reasoning(self):
        for entry in (
            model_entry(monthly_go=0),
            {
                **model_entry(),
                "go": {},
            },
        ):
            with self.assertRaises(policy.ModelPolicyError) as caught:
                policy.verify_go_model(
                    "opencode-go",
                    "deepseek-v4.1-flash",
                    "low",
                    "podverse-test",
                    models=[entry],
                )
            self.assertEqual(caught.exception.reason, "model-not-in-go")

        with self.assertRaises(policy.ModelPolicyError) as caught:
            policy.verify_go_model(
                "opencode-go",
                "deepseek-v4.1-flash",
                "medium",
                "podverse-test",
                models=[model_entry()],
            )
        self.assertEqual(caught.exception.reason, "model-reasoning")

        with self.assertRaises(policy.ModelPolicyError) as caught:
            policy.verify_go_model(
                "opencode-go",
                "deepseek-v4.1-flash",
                "max",
                "podverse-test",
                models=[model_entry(efforts=("low", "high"))],
            )
        self.assertEqual(caught.exception.reason, "model-reasoning")

    def test_rejects_limited_regions_unless_operator_override_is_set(self):
        entry = model_entry(limited_regions=True)
        with self.assertRaises(policy.ModelPolicyError) as caught:
            policy.verify_go_model(
                "opencode-go",
                "deepseek-v4.1-flash",
                "low",
                "podverse-test",
                env=self.env,
                models=[entry],
            )
        self.assertEqual(caught.exception.reason, "model-limited-regions")
        env = dict(self.env)
        env["BOT_GO_ALLOW_LIMITED_REGIONS"] = "1"
        result = policy.verify_go_model(
            "opencode-go",
            "deepseek-v4.1-flash",
            "low",
            "podverse-test",
            env=env,
            models=[entry],
        )
        self.assertEqual(result["model"], "opencode-go/deepseek-v4.1-flash")

    def test_rejects_http_failure_malformed_json_and_missing_key(self):
        fake = FakeGo(models_error=OSError("network"))
        with self.assertRaises(policy.ModelPolicyError) as caught:
            policy.fetch_go_models(
                "podverse-test",
                env=self.env,
                getter=fake,
                state_dir=self.state,
            )
        self.assertEqual(caught.exception.reason, "go-models-unavailable")

        for raw in ("not json", b"{", json.dumps({"data": "nope"})):
            fake = FakeGo(models_raw=raw)
            with self.assertRaises(policy.ModelPolicyError) as caught:
                policy.fetch_go_models(
                    "podverse-test",
                    env=self.env,
                    getter=fake,
                    state_dir=self.state,
                )
            self.assertEqual(caught.exception.reason, "go-models-malformed")

        with self.assertRaises(policy.ModelPolicyError) as caught:
            policy.fetch_go_models(
                "podverse-test",
                env={},
                getter=FakeGo(),
                state_dir=self.state,
            )
        self.assertEqual(caught.exception.reason, "go-key-missing")

    def test_sends_explicit_user_agent_and_reads_key_from_profile_env(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            profile_dir = root / "podverse-test"
            profile_dir.mkdir()
            (profile_dir / ".env").write_text(
                "OPENCODE_GO_API_KEY=" + KEY + "\n", encoding="utf-8"
            )
            fake = FakeGo()
            policy.fetch_go_models(
                "podverse-test",
                profile_dir=root,
                env={},
                getter=fake,
                state_dir=self.state,
            )
        url, headers, timeout = fake.calls[0]
        self.assertEqual(url, policy.MODELS_URL)
        self.assertEqual(headers["User-Agent"], USER_AGENT)
        self.assertTrue(headers["Authorization"].startswith("Bearer "))
        self.assertLessEqual(timeout, 30)

    def test_cache_is_bounded_to_one_hour_and_does_not_cache_rejections(self):
        fake = FakeGo()
        first = policy.fetch_go_models(
            "podverse-test", env=self.env, getter=fake, state_dir=self.state, now=1000
        )
        self.assertEqual(len(first), 2)
        failing = FakeGo(models_error=OSError("should not be called"))
        second = policy.fetch_go_models(
            "podverse-test",
            env=self.env,
            getter=failing,
            state_dir=self.state,
            now=1000 + 3599,
        )
        self.assertEqual(len(second), 2)
        self.assertEqual(failing.calls, [])
        refreshed = FakeGo()
        policy.fetch_go_models(
            "podverse-test",
            env=self.env,
            getter=refreshed,
            state_dir=self.state,
            now=1000 + policy.CACHE_TTL_SECONDS,
        )
        self.assertEqual(len(refreshed.calls), 1)

        bad_state = Path(self.tmp.name) / "bad-state"
        bad = FakeGo(models_raw="not json")
        with self.assertRaises(policy.ModelPolicyError):
            policy.fetch_go_models(
                "podverse-test",
                env=self.env,
                getter=bad,
                state_dir=bad_state,
                now=2000,
            )
        self.assertFalse((bad_state / policy.CACHE_FILENAME).exists())
        good = FakeGo()
        policy.fetch_go_models(
            "podverse-test",
            env=self.env,
            getter=good,
            state_dir=bad_state,
            now=2000,
        )
        self.assertEqual(len(good.calls), 1)
        cache_text = (bad_state / policy.CACHE_FILENAME).read_text(encoding="utf-8")
        self.assertNotIn(KEY, cache_text)
        self.assertNotIn("Authorization", cache_text)


class UsageTest(unittest.TestCase):
    def setUp(self):
        self.env = {"OPENCODE_GO_API_KEY": KEY}

    def test_accepts_default_thresholds_and_sends_user_agent(self):
        fake = FakeGo()
        result = policy.check_go_usage("podverse-test", env=self.env, getter=fake)
        self.assertEqual(result["thresholds"], {"rolling": 50, "weekly": 75, "monthly": 85})
        self.assertEqual(result["rolling"], 5)
        url, headers, timeout = fake.calls[0]
        self.assertEqual(url, policy.USAGE_URL)
        self.assertEqual(headers["User-Agent"], USER_AGENT)
        self.assertTrue(headers["Authorization"].startswith("Bearer "))

    def test_accepts_live_usage_wrapped_in_usage_object(self):
        fake = FakeGo(
            usage={"usage": usage_payload(rolling=2, weekly=0, monthly=11)}
        )
        result = policy.check_go_usage("podverse-test", env=self.env, getter=fake)
        self.assertEqual(result["rolling"], 2)
        self.assertEqual(result["weekly"], 0)
        self.assertEqual(result["monthly"], 11)

    def test_rejects_each_threshold_status_percent_and_missing_data_case(self):
        cases = [
            (usage_payload(rolling=50), "usage-rolling"),
            (usage_payload(weekly=75), "usage-weekly"),
            (usage_payload(monthly=85), "usage-monthly"),
            (usage_payload(status="limited"), "usage-rolling"),
            ({"rolling": {"status": "ok"}, "weekly": {"status": "ok", "percent": 1},
              "monthly": {"status": "ok", "percent": 1}}, "usage-rolling"),
            ({"rolling": {"status": "ok", "percent": "5"},
              "weekly": {"status": "ok", "percent": 1},
              "monthly": {"status": "ok", "percent": 1}}, "usage-rolling"),
            ({"weekly": {"status": "ok", "percent": 1},
              "monthly": {"status": "ok", "percent": 1}}, "usage-rolling"),
            ({"rolling": {"status": "ok", "percent": 1},
              "monthly": {"status": "ok", "percent": 1}}, "usage-weekly"),
            ({"rolling": {"status": "ok", "percent": 1},
              "weekly": {"status": "ok", "percent": 1}}, "usage-monthly"),
        ]
        for payload, reason in cases:
            fake = FakeGo(usage=payload)
            with self.assertRaises(policy.ModelPolicyError) as caught:
                policy.check_go_usage("podverse-test", env=self.env, getter=fake)
            self.assertEqual(caught.exception.reason, reason)

        fake = FakeGo(usage_raw="not json")
        with self.assertRaises(policy.ModelPolicyError) as caught:
            policy.check_go_usage("podverse-test", env=self.env, getter=fake)
        self.assertEqual(caught.exception.reason, "usage-malformed")

        fake = FakeGo(usage_error=OSError("network"))
        with self.assertRaises(policy.ModelPolicyError) as caught:
            policy.check_go_usage("podverse-test", env=self.env, getter=fake)
        self.assertEqual(caught.exception.reason, "usage-unavailable")

        with self.assertRaises(policy.ModelPolicyError) as caught:
            policy.check_go_usage("podverse-test", env={}, getter=FakeGo())
        self.assertEqual(caught.exception.reason, "go-key-missing")

    def test_env_overrides_and_invalid_thresholds_fail_closed(self):
        env = dict(self.env)
        env["BOT_USAGE_MAX_ROLLING_PERCENT"] = "4"
        fake = FakeGo(usage=usage_payload(rolling=5))
        with self.assertRaises(policy.ModelPolicyError) as caught:
            policy.check_go_usage("podverse-test", env=env, getter=fake)
        self.assertEqual(caught.exception.reason, "usage-rolling")

        for name in (
            "BOT_USAGE_MAX_ROLLING_PERCENT",
            "BOT_USAGE_MAX_WEEKLY_PERCENT",
            "BOT_USAGE_MAX_MONTHLY_PERCENT",
        ):
            for raw in ("0", "101", "abc", "50.5"):
                env = dict(self.env)
                env[name] = raw
                with self.assertRaises(policy.ModelPolicyError) as caught:
                    policy.check_go_usage("podverse-test", env=env, getter=FakeGo())
                self.assertEqual(caught.exception.reason, "usage-config")

    def test_never_leaks_key_in_exception_or_output(self):
        fake = FakeGo(usage_error=OSError("network " + KEY))
        with self.assertRaises(policy.ModelPolicyError) as caught:
            policy.check_go_usage("podverse-test", env=self.env, getter=fake)
        self.assertNotIn(KEY, str(caught.exception))
        self.assertNotIn("Bearer", str(caught.exception))


class PreflightTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.profiles = self.root / "profiles"
        self.profile_dir = self.profiles / "podverse-test"
        self.profile_dir.mkdir(parents=True)
        (self.profile_dir / "config.yaml").write_text(profile_text(), encoding="utf-8")
        self.state = self.root / "state"
        self.env = {"OPENCODE_GO_API_KEY": KEY}

    def tearDown(self):
        self.tmp.cleanup()

    def test_preflight_success_and_order_short_circuits(self):
        fake = FakeGo()
        result = policy.preflight(
            "podverse-test",
            "code-cleaner",
            profile_dir=self.profiles,
            env=self.env,
            getter=fake,
            state_dir=self.state,
        )
        self.assertEqual(
            result,
            {
                "ok": True,
                "model": "opencode-go/deepseek-v4.1-flash",
                "reasoning": "low",
                "provider": "opencode-go",
            },
        )
        self.assertEqual([call[0] for call in fake.calls], [policy.MODELS_URL, policy.USAGE_URL])

        result = policy.preflight(
            "podverse-test",
            "triage-priority",
            profile_dir=self.profiles,
            env=self.env,
            getter=FakeGo(),
            state_dir=self.root / "state2",
        )
        self.assertEqual(result["model"], "opencode-go/hy4-flash")
        self.assertEqual(result["reasoning"], "none")

        broken_profile = self.profiles / "broken"
        broken_profile.mkdir()
        (broken_profile / "config.yaml").write_text(
            profile_text(effort="medium"), encoding="utf-8"
        )
        unused = FakeGo()
        result = policy.preflight(
            "broken",
            "code-cleaner",
            profile_dir=self.profiles,
            env=self.env,
            getter=unused,
            state_dir=self.root / "state3",
        )
        self.assertEqual(result, {"ok": False, "reason": "profile-reasoning"})
        self.assertEqual(unused.calls, [])

        result = policy.preflight(
            "podverse-test",
            "no-such-role",
            profile_dir=self.profiles,
            env=self.env,
            getter=unused,
            state_dir=self.root / "state3",
        )
        self.assertEqual(result, {"ok": False, "reason": "role-unknown"})
        self.assertEqual(unused.calls, [])

    def test_preflight_refuses_before_usage_and_never_leaks_key(self):
        fake = FakeGo(models_error=OSError("network " + KEY))
        result = policy.preflight(
            "podverse-test",
            "security-scanner",
            profile_dir=self.profiles,
            env=self.env,
            getter=fake,
            state_dir=self.state,
        )
        self.assertEqual(result, {"ok": False, "reason": "go-models-unavailable"})
        self.assertNotIn(KEY, json.dumps(result))

        usage_fake = FakeGo(usage=usage_payload(weekly=90))
        result = policy.preflight(
            "podverse-test",
            "security-scanner",
            profile_dir=self.profiles,
            env=self.env,
            getter=usage_fake,
            state_dir=self.root / "state2",
        )
        self.assertEqual(result, {"ok": False, "reason": "usage-weekly"})

    def test_cli_json_ok_and_refusal_are_safe(self):
        output = io.StringIO()
        with mock.patch.object(
            policy,
            "preflight",
            return_value={
                "ok": True,
                "model": "opencode-go/deepseek-v4.1-flash",
                "reasoning": "low",
                "provider": "opencode-go",
            },
        ), contextlib.redirect_stdout(output):
            code = policy.main(["--profile", "podverse-test", "--role", "docs-sync", "--json"])
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(output.getvalue())["provider"], "opencode-go")

        err = io.StringIO()
        out = io.StringIO()
        with mock.patch.object(
            policy,
            "preflight",
            return_value={"ok": False, "reason": "model-banned"},
        ), contextlib.redirect_stderr(err), contextlib.redirect_stdout(out):
            code = policy.main(["--profile", "podverse-test", "--role", "docs-sync"])
        self.assertEqual(code, 2)
        self.assertIn("REFUSED: model-banned", err.getvalue())
        self.assertNotIn(KEY, err.getvalue() + out.getvalue())



class BudgetTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.state = Path(self.tmp.name) / "queue"
        self.addCleanup(self.tmp.cleanup)

    def test_defaults_and_hour_day_limits(self):
        self.assertEqual(policy.DEFAULT_MAX_CALLS_PER_HOUR, 4)
        self.assertEqual(policy.DEFAULT_MAX_CALLS_PER_DAY, 40)
        env = {
            "PASSIVE_MAX_MODEL_CALLS_PER_HOUR": "2",
            "PASSIVE_MAX_MODEL_CALLS_PER_DAY": "10",
        }
        first = policy.reserve_model_call(
            "podverse-docs-sync", "docs-sync", now=1000,
            state_dir_override=self.state, env=env,
        )
        second = policy.reserve_model_call(
            "podverse-docs-sync", "docs-sync", now=1000,
            state_dir_override=self.state, env=env,
        )
        self.assertTrue(first["ok"])
        self.assertTrue(second["ok"])
        third = policy.reserve_model_call(
            "podverse-docs-sync", "docs-sync", now=1000,
            state_dir_override=self.state, env=env,
        )
        self.assertFalse(third["ok"])
        self.assertEqual(third["reason"], "budget-hour")
        counts = policy.count_model_calls(
            now=1000, state_dir_override=self.state
        )
        self.assertEqual(counts, {"hour": 2, "day": 2})

        other = Path(self.tmp.name) / "queue-day"
        env_day = {
            "PASSIVE_MAX_MODEL_CALLS_PER_HOUR": "10",
            "PASSIVE_MAX_MODEL_CALLS_PER_DAY": "3",
        }
        for index in range(3):
            result = policy.reserve_model_call(
                "podverse-triage", "triage-priority", now=2000 + index,
                state_dir_override=other, env=env_day,
            )
            self.assertTrue(result["ok"])
        blocked = policy.reserve_model_call(
            "podverse-triage", "triage-priority", now=2003,
            state_dir_override=other, env=env_day,
        )
        self.assertEqual(blocked["reason"], "budget-day")
        self.assertEqual(
            policy.count_model_calls(now=2003, state_dir_override=other)["day"],
            3,
        )

    def test_only_actual_attempts_consume_budget(self):
        env = {
            "PASSIVE_MAX_MODEL_CALLS_PER_HOUR": "5",
            "PASSIVE_MAX_MODEL_CALLS_PER_DAY": "10",
        }
        ok_call = policy.reserve_model_call(
            "podverse-docs-sync", "docs-sync", now=3000,
            state_dir_override=self.state, env=env,
        )
        self.assertTrue(
            policy.finish_model_call(
                ok_call["call_id"], "ok", state_dir_override=self.state
            )
        )
        failed = policy.reserve_model_call(
            "podverse-docs-sync", "docs-sync", now=3001,
            state_dir_override=self.state, env=env,
        )
        self.assertTrue(
            policy.finish_model_call(
                failed["call_id"], "failed", state_dir_override=self.state
            )
        )
        cancelled = policy.reserve_model_call(
            "podverse-docs-sync", "docs-sync", now=3002,
            state_dir_override=self.state, env=env,
        )
        self.assertTrue(
            policy.finish_model_call(
                cancelled["call_id"], "cancelled", state_dir_override=self.state
            )
        )
        counts = policy.count_model_calls(
            now=3002, state_dir_override=self.state
        )
        self.assertEqual(counts, {"hour": 2, "day": 2})

    def test_blocked_or_invalid_call_does_not_insert_row(self):
        env = {
            "PASSIVE_MAX_MODEL_CALLS_PER_HOUR": "1",
            "PASSIVE_MAX_MODEL_CALLS_PER_DAY": "1",
        }
        first = policy.reserve_model_call(
            "podverse-docs-sync", "docs-sync", now=4000,
            state_dir_override=self.state, env=env,
        )
        self.assertTrue(first["ok"])
        blocked = policy.reserve_model_call(
            "podverse-docs-sync", "docs-sync", now=4000,
            state_dir_override=self.state, env=env,
        )
        self.assertFalse(blocked["ok"])
        invalid = policy.reserve_model_call(
            "bad profile with secret", "docs-sync", now=4000,
            state_dir_override=self.state, env=env,
        )
        self.assertFalse(invalid["ok"])
        self.assertEqual(
            policy.count_model_calls(now=4000, state_dir_override=self.state),
            {"hour": 1, "day": 1},
        )
        bad_env = policy.reserve_model_call(
            "podverse-docs-sync", "docs-sync", now=4000,
            state_dir_override=self.state,
            env={"PASSIVE_MAX_MODEL_CALLS_PER_HOUR": "0"},
        )
        self.assertEqual(bad_env["reason"], "budget-config")

if __name__ == "__main__":
    unittest.main()
