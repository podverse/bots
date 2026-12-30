#!/usr/bin/env python3
"""Lifecycle wrapper for hardened per-profile Podverse bot containers.

The script renders and validates the container topology, writes per-profile
egress allowlists outside the repository, and starts/stops the per-profile
egress proxy plus bot container with the Plan 01 hardened OCI base image.
Runtime state and generated allowlists live in BOTS_STATE_DIR, never in this
repository.
"""

from __future__ import annotations

import argparse
import hashlib
import ipaddress
import json
import os
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO_ROOT = HERE.parent
MANIFEST_PATH = HERE / "manifest.json"
DEFAULT_STATE_DIR = Path.home() / ".local" / "state" / "podverse-bots"
PROFILE_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,63}$")
DOMAIN_RE = re.compile(
    r"^(?=.{1,253}$)(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,63}$"
)
CONTAINER_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,127}$")
MEMORY_RE = re.compile(r"^[1-9][0-9]*(?:m|g)$")
ALLOWED_GROUPS = ("matrix", "llm", "github", "registry")
ALLOWED_KINDS = ("general", "triage", "ci-triage", "user-testing", "passive-pr")
MANAGED_LABEL = "org.podverse.bots.managed=true"


class ConfigError(Exception):
    """A safe configuration error. It never includes secret values."""


def state_dir(explicit=None):
    raw = explicit or os.environ.get("BOTS_STATE_DIR") or str(DEFAULT_STATE_DIR)
    return Path(raw).expanduser()


def stack_prefix():
    raw = os.environ.get("BOTS_STACK_PREFIX", "bots").strip() or "bots"
    if not CONTAINER_RE.match(raw):
        raise ConfigError("BOTS_STACK_PREFIX must be a safe container name prefix")
    return raw


def load_manifest(path=MANIFEST_PATH):
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        raise ConfigError("container manifest is unreadable") from None
    validate_manifest(data)
    return data


def validate_domain(value):
    if not isinstance(value, str):
        raise ConfigError("allowlist domain must be a string")
    domain = value.strip().lower()
    if not domain:
        raise ConfigError("allowlist domain is empty")
    if (
        "*" in domain
        or "/" in domain
        or ":" in domain
        or "@" in domain
        or any(ch.isspace() for ch in domain)
    ):
        raise ConfigError("allowlist domain must be an exact hostname")
    try:
        ipaddress.ip_address(domain)
    except ValueError:
        pass
    else:
        raise ConfigError("allowlist domain must not be an IP address")
    if domain in ("localhost",) or domain.endswith(".localhost"):
        raise ConfigError("allowlist domain must not be localhost")
    if not DOMAIN_RE.fullmatch(domain):
        raise ConfigError("allowlist domain is not a valid exact FQDN")
    return domain


def validate_manifest(data):
    if not isinstance(data, dict) or data.get("schema") != 1:
        raise ConfigError("unsupported container manifest schema")
    image = data.get("image")
    if not isinstance(image, dict):
        raise ConfigError("manifest image block is missing")
    for key in ("base", "local_tag", "egress_proxy"):
        if not isinstance(image.get(key), str) or not image[key].strip():
            raise ConfigError("manifest image field is missing: " + key)
    groups = data.get("egress_groups")
    if not isinstance(groups, dict):
        raise ConfigError("manifest egress_groups is missing")
    if set(groups) != set(ALLOWED_GROUPS):
        raise ConfigError("manifest egress groups are not the approved set")
    for name, domains in groups.items():
        if not isinstance(domains, list) or not domains:
            raise ConfigError("egress group is empty: " + name)
        for domain in domains:
            validate_domain(domain)
    profiles = data.get("profiles")
    if not isinstance(profiles, dict) or not profiles:
        raise ConfigError("manifest profiles are missing")
    defaults = data.get("defaults")
    if not isinstance(defaults, dict):
        raise ConfigError("manifest defaults are missing")
    for name, profile in profiles.items():
        if not isinstance(name, str) or not PROFILE_RE.fullmatch(name):
            raise ConfigError("invalid profile name")
        if not isinstance(profile, dict):
            raise ConfigError("invalid profile entry: " + name)
        if profile.get("space") not in ("podverse", "metaboost"):
            raise ConfigError("invalid profile space: " + name)
        if profile.get("kind") not in ALLOWED_KINDS:
            raise ConfigError("invalid profile kind: " + name)
        groups_for = profile.get("groups")
        if not isinstance(groups_for, list) or not groups_for:
            raise ConfigError("profile has no egress groups: " + name)
        if len(set(groups_for)) != len(groups_for):
            raise ConfigError("profile has duplicate egress groups: " + name)
        for group in groups_for:
            if group not in ALLOWED_GROUPS:
                raise ConfigError("profile uses unknown egress group: " + name)
        if "matrix" not in groups_for:
            raise ConfigError("every bot profile requires matrix egress: " + name)
        if profile["kind"] != "user-testing" and "llm" not in groups_for:
            raise ConfigError("model profiles require llm egress: " + name)
        memory = profile.get("memory", defaults.get("memory"))
        if not isinstance(memory, str) or not MEMORY_RE.fullmatch(memory):
            raise ConfigError("invalid memory limit: " + name)
        cpus = profile.get("cpus", defaults.get("cpus"))
        try:
            cpu_value = float(cpus)
        except (TypeError, ValueError):
            raise ConfigError("invalid cpu limit: " + name) from None
        if cpu_value <= 0 or cpu_value > 2.0:
            raise ConfigError("invalid cpu limit: " + name)
        pids = profile.get("pids_limit", defaults.get("pids_limit"))
        if isinstance(pids, bool) or not isinstance(pids, int) or pids < 32:
            raise ConfigError("invalid pids limit: " + name)
    return True


def extra_allowlist_domains(profile, state):
    path = Path(state) / "extra-allowlist" / (profile + ".txt")
    if not path.is_file():
        return []
    domains = []
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except OSError:
        raise ConfigError("extra allowlist is unreadable for " + profile) from None
    for line in lines:
        cleaned = line.split("#", 1)[0].strip()
        if cleaned:
            domains.append(validate_domain(cleaned))
    return domains


def allowlist_for(profile, manifest=None, state=None, matrix_homeserver=None):
    manifest = manifest or load_manifest()
    validate_manifest(manifest)
    if profile not in manifest["profiles"]:
        raise ConfigError("unknown bot profile")
    entry = manifest["profiles"][profile]
    domains = set()
    for group in entry["groups"]:
        domains.update(validate_domain(item) for item in manifest["egress_groups"][group])
    if matrix_homeserver:
        domains.add(validate_domain(matrix_homeserver))
    if state is not None:
        domains.update(extra_allowlist_domains(profile, state))
    return {
        "profile": profile,
        "kind": entry["kind"],
        "space": entry["space"],
        "groups": list(entry["groups"]),
        "domains": sorted(domains),
    }


def render_allowlist(profile, manifest=None, state=None, matrix_homeserver=None):
    data = allowlist_for(profile, manifest=manifest, state=state, matrix_homeserver=matrix_homeserver)
    lines = [
        "# Generated per-profile egress allowlist for " + profile + ".",
        "# Exact hostnames only. Do not commit runtime state.",
    ]
    lines.extend(data["domains"])
    return "\n".join(lines) + "\n"


def profile_resource(profile, manifest, key):
    defaults = manifest["defaults"]
    entry = manifest["profiles"][profile]
    return entry.get(key, defaults.get(key))


def container_spec(profile, manifest=None, state=None, prefix=None, command=None):
    manifest = manifest or load_manifest()
    validate_manifest(manifest)
    if profile not in manifest["profiles"]:
        raise ConfigError("unknown bot profile")
    prefix = prefix or stack_prefix()
    entry = manifest["profiles"][profile]
    internal = prefix + "_" + profile + "_internal"
    proxy_name = prefix + "-egress-" + profile
    container_name = prefix + "-" + profile
    volume_name = prefix + "-data-" + profile
    proxy_url = "http://" + proxy_name + ":3128"
    tmpfs_size = manifest["defaults"]["tmpfs_size"]
    spec = {
        "profile": profile,
        "kind": entry["kind"],
        "space": entry["space"],
        "name": container_name,
        "image": manifest["image"]["local_tag"],
        "volume": volume_name,
        "mounts": [
            {
                "type": "volume",
                "source": volume_name,
                "target": "/home/bot/.hermes",
                "read_only": False,
            }
        ],
        "network": internal,
        "networks": [internal],
        "read_only": True,
        "cap_drop": ["ALL"],
        "security_opt": ["no-new-privileges:true"],
        "user": "bot",
        "tmpfs": [
            "/tmp:rw,noexec,nosuid,nodev,size=" + tmpfs_size,
            "/run:rw,noexec,nosuid,nodev,size=16m",
            "/home/bot/.cache:rw,noexec,nosuid,nodev,size=32m",
            "/home/bot/.config:rw,noexec,nosuid,nodev,size=16m",
            "/home/bot/.local:rw,noexec,nosuid,nodev,size=32m",
        ],
        "memory": profile_resource(profile, manifest, "memory"),
        "cpus": str(profile_resource(profile, manifest, "cpus")),
        "pids_limit": int(profile_resource(profile, manifest, "pids_limit")),
        "stop_timeout": int(manifest["defaults"]["stop_timeout"]),
        "restart": "unless-stopped",
        "command": list(command)
        if command
        else ["hermes", "-p", profile, "gateway", "run"],
        "environment": {
            "HOME": "/home/bot",
            "HERMES_HOME": "/home/bot/.hermes",
            "BOT_PROFILE": profile,
            "BOT_PROVIDER": "opencode-go",
            "HTTP_PROXY": proxy_url,
            "HTTPS_PROXY": proxy_url,
            "http_proxy": proxy_url,
            "https_proxy": proxy_url,
            "ALL_PROXY": proxy_url,
            "all_proxy": proxy_url,
            "NO_PROXY": "localhost,127.0.0.1",
            "no_proxy": "localhost,127.0.0.1",
            "TMPDIR": "/tmp",
            "PYTHONDONTWRITEBYTECODE": "1",
        },
        "labels": {
            "org.podverse.bots.managed": "true",
            "org.podverse.bots.profile": profile,
            "org.podverse.bots.kind": entry["kind"],
        },
    }
    spec["allowlist"] = (
        allowlist_for(
            profile,
            manifest=manifest,
            state=state,
            matrix_homeserver=os.environ.get("BOT_MATRIX_HOMESERVER") or None,
        )["domains"]
        if state is not None
        else allowlist_for(
            profile,
            manifest=manifest,
            matrix_homeserver=os.environ.get("BOT_MATRIX_HOMESERVER") or None,
        )["domains"]
    )
    return spec


def proxy_spec(profile, manifest=None, state=None, prefix=None):
    manifest = manifest or load_manifest()
    validate_manifest(manifest)
    if profile not in manifest["profiles"]:
        raise ConfigError("unknown bot profile")
    prefix = prefix or stack_prefix()
    state = Path(state or state_dir())
    internal = prefix + "_" + profile + "_internal"
    egress = prefix + "_egress"
    allowlist_path = state / "allowlists" / (profile + ".txt")
    return {
        "profile": profile,
        "name": prefix + "-egress-" + profile,
        "image": manifest["image"]["egress_proxy"],
        "user": "squid",
        "networks": [egress, internal],
        "read_only": True,
        "cap_drop": ["ALL"],
        "security_opt": ["no-new-privileges:true"],
        "mounts": [
            {
                "type": "bind",
                "source": str(allowlist_path),
                "target": "/etc/egress-proxy/allowlist.base.txt",
                "read_only": True,
            }
        ],
        "tmpfs": [
            "/tmp:rw,noexec,nosuid,nodev,size="
            + manifest["defaults"]["proxy_tmpfs_size"]
        ],
        "memory": manifest["defaults"]["proxy_memory"],
        "pids_limit": int(manifest["defaults"]["proxy_pids_limit"]),
        "restart": "unless-stopped",
        "labels": {
            "org.podverse.bots.managed": "true",
            "org.podverse.bots.profile": profile,
            "org.podverse.bots.role": "egress-proxy",
        },
    }


def _q(value):
    return json.dumps(str(value))


def render_compose(profiles, manifest=None, state=None, prefix=None, command=None):
    manifest = manifest or load_manifest()
    validate_manifest(manifest)
    state = Path(state or state_dir())
    prefix = prefix or stack_prefix()
    profiles = list(profiles)
    if not profiles:
        raise ConfigError("no profiles selected")
    lines = [
        "# Generated by containers/botctl.py. Runtime file; never commit.",
        "services:",
    ]
    network_names = []
    volume_names = []
    for profile in profiles:
        bot = container_spec(profile, manifest=manifest, state=state, prefix=prefix, command=command)
        proxy = proxy_spec(profile, manifest=manifest, state=state, prefix=prefix)
        network_names.extend([prefix + "_egress", bot["network"]])
        volume_names.append(bot["volume"])

        lines.append("  " + _q(proxy["name"]) + ":")
        lines.append("    image: " + _q(proxy["image"]))
        lines.append("    container_name: " + _q(proxy["name"]))
        lines.append("    user: " + _q(proxy["user"]))
        lines.append("    restart: " + _q(proxy["restart"]))
        lines.append("    read_only: true")
        lines.append("    cap_drop:")
        for item in proxy["cap_drop"]:
            lines.append("      - " + _q(item))
        lines.append("    security_opt:")
        for item in proxy["security_opt"]:
            lines.append("      - " + _q(item))
        lines.append("    mem_limit: " + _q(proxy["memory"]))
        lines.append("    pids_limit: " + str(proxy["pids_limit"]))
        lines.append("    tmpfs:")
        for item in proxy["tmpfs"]:
            lines.append("      - " + _q(item))
        lines.append("    volumes:")
        for mount in proxy["mounts"]:
            suffix = ":ro" if mount["read_only"] else ""
            lines.append("      - " + _q(mount["source"] + ":" + mount["target"] + suffix))
        lines.append("    networks:")
        for net in proxy["networks"]:
            lines.append("      - " + _q(net))
        lines.append("    labels:")
        for key in sorted(proxy["labels"]):
            lines.append("      " + _q(key) + ": " + _q(proxy["labels"][key]))

        lines.append("  " + _q(bot["name"]) + ":")
        lines.append("    image: " + _q(bot["image"]))
        lines.append("    container_name: " + _q(bot["name"]))
        lines.append("    user: " + _q(bot["user"]))
        lines.append("    restart: " + _q(bot["restart"]))
        lines.append("    read_only: true")
        lines.append("    cap_drop:")
        for item in bot["cap_drop"]:
            lines.append("      - " + _q(item))
        lines.append("    security_opt:")
        for item in bot["security_opt"]:
            lines.append("      - " + _q(item))
        lines.append("    mem_limit: " + _q(bot["memory"]))
        lines.append("    cpus: " + _q(bot["cpus"]))
        lines.append("    pids_limit: " + str(bot["pids_limit"]))
        lines.append("    stop_grace_period: " + _q(str(bot["stop_timeout"]) + "s"))
        lines.append("    tmpfs:")
        for item in bot["tmpfs"]:
            lines.append("      - " + _q(item))
        lines.append("    volumes:")
        for mount in bot["mounts"]:
            suffix = ":ro" if mount["read_only"] else ""
            lines.append(
                "      - " + _q(mount["source"] + ":" + mount["target"] + suffix)
            )
        lines.append("    networks:")
        for net in bot["networks"]:
            lines.append("      - " + _q(net))
        lines.append("    command:")
        for item in bot["command"]:
            lines.append("      - " + _q(item))
        lines.append("    environment:")
        for key in sorted(bot["environment"]):
            lines.append("      " + _q(key) + ": " + _q(bot["environment"][key]))
        lines.append("    labels:")
        for key in sorted(bot["labels"]):
            lines.append("      " + _q(key) + ": " + _q(bot["labels"][key]))
        lines.append("    depends_on:")
        lines.append("      - " + _q(proxy["name"]))
    lines.append("networks:")
    for net in sorted(set(network_names)):
        lines.append("  " + _q(net) + ":")
        lines.append("    name: " + _q(net))
        lines.append("    driver: " + _q("bridge"))
        if net.endswith("_internal"):
            lines.append("    internal: true")
    lines.append("volumes:")
    for volume in sorted(set(volume_names)):
        lines.append("  " + _q(volume) + ":")
        lines.append("    name: " + _q(volume))
    return "\n".join(lines) + "\n"


def write_allowlists(profiles, manifest=None, state=None):
    manifest = manifest or load_manifest()
    state = Path(state or state_dir())
    allowlist_dir = state / "allowlists"
    allowlist_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
    try:
        os.chmod(allowlist_dir, 0o700)
    except OSError:
        pass
    written = {}
    for profile in profiles:
        text = render_allowlist(profile, manifest=manifest, state=state)
        path = allowlist_dir / (profile + ".txt")
        temporary = path.with_name(path.name + ".tmp")
        temporary.write_text(text, encoding="utf-8")
        os.chmod(temporary, 0o600)
        temporary.replace(path)
        written[profile] = path
    return written


def _docker_binary():
    binary = shutil.which("docker")
    if not binary:
        raise ConfigError("docker CLI is not installed")
    return binary


def run_docker(args, check=True, input_text=None):
    binary = _docker_binary()
    done = subprocess.run(
        [binary] + list(args),
        input=input_text,
        text=True,
        capture_output=True,
        check=False,
    )
    if check and done.returncode != 0:
        detail = (done.stderr or done.stdout or "").strip().splitlines()
        safe = detail[-1][:200] if detail else "docker command failed"
        raise ConfigError("docker command failed: " + safe)
    return done


def docker_exists(args):
    return run_docker(args, check=False).returncode == 0


def ensure_network(name, internal=False):
    if docker_exists(["network", "inspect", name]):
        if internal:
            done = run_docker(["network", "inspect", "-f", "{{.Internal}}", name])
            if done.stdout.strip() != "true":
                raise ConfigError(
                    "network " + name + " exists but is not internal; refusing"
                )
        return
    args = ["network", "create"]
    if internal:
        args.append("--internal")
    args.extend(["--label", MANAGED_LABEL, name])
    run_docker(args)


def ensure_volume(name, prefix):
    if not docker_exists(["volume", "inspect", name]):
        run_docker(
            [
                "volume",
                "create",
                "--label",
                MANAGED_LABEL,
                "--label",
                "org.podverse.bots.prefix=" + prefix,
                name,
            ]
        )


def allowlist_hash(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def start_proxy(profile, manifest, state, prefix):
    proxy = proxy_spec(profile, manifest=manifest, state=state, prefix=prefix)
    allowlist_path = Path(proxy["mounts"][0]["source"])
    digest = allowlist_hash(allowlist_path)
    inspected = run_docker(
        [
            "inspect",
            "-f",
            "{{.State.Running}} {{index .Config.Labels \"org.podverse.bots.allowlist-sha256\"}}",
            proxy["name"],
        ],
        check=False,
    )
    if inspected.returncode == 0:
        parts = inspected.stdout.strip().split()
        if parts and parts[0] == "true" and len(parts) > 1 and parts[1] == digest:
            return proxy
    run_docker(["rm", "-f", proxy["name"]], check=False)
    args = [
        "run",
        "-d",
        "--name",
        proxy["name"],
        "--user",
        proxy["user"],
        "--restart",
        proxy["restart"],
        "--read-only",
        "--cap-drop=ALL",
        "--security-opt=no-new-privileges:true",
        "--memory=" + proxy["memory"],
        "--pids-limit=" + str(proxy["pids_limit"]),
    ]
    for tmpfs in proxy["tmpfs"]:
        args.extend(["--tmpfs", tmpfs])
    for mount in proxy["mounts"]:
        suffix = ":ro" if mount["read_only"] else ""
        args.extend(["-v", mount["source"] + ":" + mount["target"] + suffix])
    for key, value in proxy["labels"].items():
        args.extend(["--label", key + "=" + value])
    args.extend(["--label", "org.podverse.bots.allowlist-sha256=" + digest])
    args.extend(["--network", proxy["networks"][0], proxy["image"]])
    run_docker(args)
    internal = proxy["networks"][1]
    run_docker(["network", "connect", internal, proxy["name"]])
    for _attempt in range(40):
        state_done = run_docker(
            ["inspect", "-f", "{{.State.Running}}", proxy["name"]], check=False
        )
        if state_done.returncode != 0 or state_done.stdout.strip() != "true":
            logs = run_docker(["logs", "--tail", "20", proxy["name"]], check=False)
            raise ConfigError(
                "egress proxy failed to start: " + (logs.stderr or logs.stdout).strip()[:200]
            )
        ready = run_docker(
            ["exec", proxy["name"], "sh", "-c", "test -s /tmp/squid.pid"],
            check=False,
        )
        if ready.returncode == 0:
            return proxy
        time.sleep(0.25)
    raise ConfigError("egress proxy did not become ready")


def start_bot(profile, manifest, state, prefix, command=None):
    bot = container_spec(
        profile, manifest=manifest, state=state, prefix=prefix, command=command
    )
    inspected = run_docker(
        ["inspect", "-f", "{{.State.Running}}", bot["name"]], check=False
    )
    if inspected.returncode == 0 and inspected.stdout.strip() == "true":
        return bot
    run_docker(["rm", "-f", bot["name"]], check=False)
    args = [
        "run",
        "-d",
        "--name",
        bot["name"],
        "--user",
        bot["user"],
        "--restart",
        bot["restart"],
        "--stop-timeout",
        str(bot["stop_timeout"]),
        "--read-only",
        "--cap-drop=ALL",
        "--security-opt=no-new-privileges:true",
        "--memory=" + bot["memory"],
        "--cpus=" + bot["cpus"],
        "--pids-limit=" + str(bot["pids_limit"]),
        "--network",
        bot["network"],
    ]
    for tmpfs in bot["tmpfs"]:
        args.extend(["--tmpfs", tmpfs])
    for mount in bot["mounts"]:
        target = mount["source"] + ":" + mount["target"]
        if mount["read_only"]:
            target += ":ro"
        args.extend(["-v", target])
    for key in sorted(bot["environment"]):
        args.extend(["-e", key + "=" + bot["environment"][key]])
    for key in sorted(bot["labels"]):
        args.extend(["--label", key + "=" + bot["labels"][key]])
    args.append(bot["image"])
    args.extend(bot["command"])
    run_docker(args)
    return bot


def selected_profiles(manifest, requested, all_profiles=False):
    names = list(manifest["profiles"].keys())
    if all_profiles or not requested:
        return names
    for profile in requested:
        if profile not in manifest["profiles"]:
            raise ConfigError("unknown bot profile: " + profile)
    return list(requested)


def command_validate(args):
    manifest = load_manifest()
    validate_manifest(manifest)
    print("ok: " + str(len(manifest["profiles"])) + " bot profiles")
    return 0


def command_render(args):
    manifest = load_manifest()
    profiles = selected_profiles(manifest, args.profile, all_profiles=args.all)
    state = state_dir(args.state_dir)
    matrix_host = args.matrix_homeserver or os.environ.get("BOT_MATRIX_HOMESERVER")
    if args.format == "allowlist":
        if len(profiles) != 1:
            raise ConfigError("allowlist render requires exactly one profile")
        text = render_allowlist(
            profiles[0], manifest=manifest, state=state, matrix_homeserver=matrix_host
        )
    elif args.format == "json":
        rendered = {}
        for profile in profiles:
            rendered[profile] = {
                "container": container_spec(
                    profile,
                    manifest=manifest,
                    state=state,
                    command=args.command.split() if args.command else None,
                ),
                "proxy": proxy_spec(profile, manifest=manifest, state=state),
                "allowlist": allowlist_for(
                    profile,
                    manifest=manifest,
                    state=state,
                    matrix_homeserver=matrix_host,
                ),
            }
        text = json.dumps({"profiles": rendered}, indent=2, sort_keys=True) + "\n"
    elif args.format == "compose":
        state.mkdir(parents=True, exist_ok=True, mode=0o700)
        write_allowlists(profiles, manifest=manifest, state=state)
        text = render_compose(
            profiles,
            manifest=manifest,
            state=state,
            command=args.command.split() if args.command else None,
        )
    else:
        raise ConfigError("unknown render format")
    if args.out:
        out = Path(args.out).expanduser()
        out.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        out.write_text(text, encoding="utf-8")
        os.chmod(out, 0o600)
    else:
        sys.stdout.write(text)
    return 0


def command_build(args):
    manifest = load_manifest()
    base = args.base_image or manifest["image"]["base"]
    if not docker_exists(["image", "inspect", base]):
        raise ConfigError(
            "base image is missing; build podverse/org-shared sandbox/image first"
        )
    build_args = ["build", "-f", str(HERE / "image" / "Dockerfile")]
    build_args.extend(["--build-arg", "BOT_BASE_IMAGE=" + base])
    if os.environ.get("HERMES_AGENT_VERSION"):
        build_args.extend(
            ["--build-arg", "HERMES_AGENT_VERSION=" + os.environ["HERMES_AGENT_VERSION"]]
        )
    build_args.extend(["-t", manifest["image"]["local_tag"], str(REPO_ROOT)])
    run_docker(build_args)
    print("built " + manifest["image"]["local_tag"])
    return 0


def command_up(args):
    manifest = load_manifest()
    prefix = stack_prefix()
    profiles = selected_profiles(manifest, args.profile, all_profiles=args.all)
    if args.command and len(profiles) != 1:
        raise ConfigError("--command requires exactly one profile")
    state = state_dir(args.state_dir)
    state.mkdir(parents=True, exist_ok=True, mode=0o700)
    try:
        os.chmod(state, 0o700)
    except OSError:
        pass
    image = manifest["image"]["local_tag"]
    if not docker_exists(["image", "inspect", image]):
        raise ConfigError("bot image is missing; run botctl.py build first")
    if not docker_exists(["image", "inspect", manifest["image"]["egress_proxy"]]):
        raise ConfigError(
            "egress proxy image is missing; build podverse/org-shared sandbox/egress-proxy first"
        )
    ensure_network(prefix + "_egress", internal=False)
    for profile in profiles:
        ensure_network(prefix + "_" + profile + "_internal", internal=True)
    write_allowlists(profiles, manifest=manifest, state=state)
    command = args.command.split() if args.command else None
    for profile in profiles:
        ensure_volume(prefix + "-data-" + profile, prefix)
        proxy = start_proxy(profile, manifest, state, prefix)
        bot = start_bot(profile, manifest, state, prefix, command=command)
        print("up: " + bot["name"] + " via " + proxy["name"])
    return 0


def command_down(args):
    manifest = load_manifest()
    prefix = stack_prefix()
    profiles = selected_profiles(manifest, args.profile, all_profiles=args.all)
    state = state_dir(args.state_dir)
    for profile in profiles:
        run_docker(["rm", "-f", prefix + "-" + profile], check=False)
        run_docker(["rm", "-f", prefix + "-egress-" + profile], check=False)
        run_docker(["network", "rm", prefix + "_" + profile + "_internal"], check=False)
        if args.purge:
            run_docker(["volume", "rm", prefix + "-data-" + profile], check=False)
        print("down: " + profile + (" (volume purged)" if args.purge else ""))
    return 0


def command_status(args):
    manifest = load_manifest()
    prefix = stack_prefix()
    profiles = selected_profiles(manifest, args.profile, all_profiles=args.all)
    for profile in profiles:
        for name in (prefix + "-" + profile, prefix + "-egress-" + profile):
            done = run_docker(
                [
                    "ps",
                    "-a",
                    "--filter",
                    "name=^/" + name + "$",
                    "--format",
                    "{{.Names}}\t{{.Status}}\t{{.Image}}",
                ],
                check=False,
            )
            if done.stdout.strip():
                print(done.stdout.strip())
            else:
                print(name + "\tmissing")
    return 0


def parse_args(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)

    validate_parser = sub.add_parser("validate", help="validate the manifest")
    validate_parser.set_defaults(func=command_validate)

    build_parser = sub.add_parser("build", help="build the thin bot image")
    build_parser.add_argument("--base-image")
    build_parser.set_defaults(func=command_build)

    render_parser = sub.add_parser("render", help="render allowlists/specs/compose")
    render_parser.add_argument("--profile", action="append", default=[])
    render_parser.add_argument("--all", action="store_true")
    render_parser.add_argument(
        "--format", choices=("json", "compose", "allowlist"), default="json"
    )
    render_parser.add_argument("--state-dir")
    render_parser.add_argument("--out")
    render_parser.add_argument("--matrix-homeserver")
    render_parser.add_argument("--command")
    render_parser.set_defaults(func=command_render)

    up_parser = sub.add_parser("up", help="start proxy and bot containers")
    up_parser.add_argument("--profile", action="append", default=[])
    up_parser.add_argument("--all", action="store_true")
    up_parser.add_argument("--state-dir")
    up_parser.add_argument("--command")
    up_parser.set_defaults(func=command_up)

    down_parser = sub.add_parser("down", help="stop bot and proxy containers")
    down_parser.add_argument("--profile", action="append", default=[])
    down_parser.add_argument("--all", action="store_true")
    down_parser.add_argument("--state-dir")
    down_parser.add_argument("--purge", action="store_true")
    down_parser.set_defaults(func=command_down)

    status_parser = sub.add_parser("status", help="show bot and proxy containers")
    status_parser.add_argument("--profile", action="append", default=[])
    status_parser.add_argument("--all", action="store_true")
    status_parser.set_defaults(func=command_status)
    return parser.parse_args(argv)


def main(argv=None):
    args = parse_args(argv)
    try:
        return args.func(args)
    except ConfigError as exc:
        print("REFUSED: " + str(exc), file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
