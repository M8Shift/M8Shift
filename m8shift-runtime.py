#!/usr/bin/env python3
"""m8shift-runtime.py — optional local runtime companion for M8Shift.

The companion records local presence, operator messages, progress, and run lifecycle
sidecars under `.m8shift/runtime/`. It never edits `M8SHIFT.md` directly and never becomes
an authority for the pen; all routing remains owned by `m8shift.py`. Since RFC 049 PR B an
explicitly launched listener additionally makes two bounded core argv calls while its
child turn is alive — `claim <agent> --refresh` near TTL/2 (TTL extension + audit-only
beat) and the protective `heartbeat` verb — and still never plain-claims, force-claims,
appends, releases or completes.

For agent orientation, begin with the read-only `status-runtime`, `doctor`,
`providers check`, `usage status`, or `listener status` commands. Scaffold and
runtime commands keep their state under `.m8shift/`; bounded listener output is
available through `listener logs`.

Examples:
  m8shift-runtime.py status-runtime --json
  m8shift-runtime.py doctor
  m8shift-runtime.py listener status --agent agent-a --json
  m8shift-runtime.py init --agents agent-a,agent-b
"""
import abc
import argparse
import contextlib
import datetime as dt
import fnmatch
import hashlib
import importlib.util
import json
import math
import os
import plistlib
import posixpath
import re
import shlex
import shutil
import signal
import stat
import subprocess
import sys
import tempfile
import threading
import time
import uuid


class HelpfulArgumentParser(argparse.ArgumentParser):
    """Print command help plus a valid required-argument shape on errors."""

    def error(self, message):
        parts = [self.prog]
        for action in self._actions:
            if action.dest == "help" or not action.required:
                continue
            if action.option_strings:
                parts.append(action.option_strings[-1])
            if action.nargs != 0:
                value = action.metavar or action.dest.upper()
                parts.append(str(value[0] if isinstance(value, tuple) else value))
        old = self.epilog
        self.epilog = ((old + "\n\n") if old else "") + \
            "required invocation example:\n  " + " ".join(parts)
        self.print_help(sys.stderr)
        self.epilog = old
        self.exit(2, "\n%s: error: %s\n" % (self.prog, message))

VERSION = "4.5.1"
RUNTIME_EVENT_SCHEMA = "m8shift.runtime.event.v1"
PRESENCE_SCHEMA = "m8shift.runtime.presence.v1"
SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))


def _take_project_root_option(argv):
    """Consume the runtime-global --project-root option wherever it appears.

    Listener ``--cmd`` owns every following token, so provider argv is never
    inspected.  Consuming here is intentional: relay-owned paths are bound
    before the target ``m8shift.py`` module is imported.
    """
    values = []
    cleaned = [argv[0]]
    i = 1
    while i < len(argv):
        token = argv[i]
        if token in ("--", "--cmd"):
            cleaned.extend(argv[i:])
            break
        if token == "--project-root":
            if i + 1 >= len(argv):
                raise SystemExit("m8shift-runtime: --project-root requires a directory")
            values.append(argv[i + 1])
            i += 2
            continue
        if token.startswith("--project-root="):
            values.append(token.split("=", 1)[1])
            i += 1
            continue
        cleaned.append(token)
        i += 1
    if len(values) > 1:
        raise SystemExit("m8shift-runtime: --project-root may be specified only once")
    argv[:] = cleaned
    return values[0].strip() if values else ""


def _canonical_root(raw):
    return os.path.realpath(os.path.abspath(os.path.expanduser(raw)))


def _relay_root_at_or_above(start):
    candidate = _canonical_root(start)
    while True:
        if (os.path.isfile(os.path.join(candidate, "M8SHIFT.md"))
                and os.path.isfile(os.path.join(candidate, "m8shift.py"))):
            return candidate
        parent = os.path.dirname(candidate)
        if parent == candidate:
            return ""
        candidate = parent


def _resolve_project_root():
    cli_raw = _take_project_root_option(sys.argv)
    env_defined = "M8SHIFT_ROOT" in os.environ
    env_raw = (os.environ.get("M8SHIFT_ROOT") or "").strip()
    if env_defined and not env_raw:
        raise SystemExit(
            "m8shift-runtime: M8SHIFT_ROOT is defined but empty; "
            "unset it or provide an initialized relay root")

    cli_root = _canonical_root(cli_raw) if cli_raw else ""
    env_root = _canonical_root(env_raw) if env_raw else ""
    if cli_root and env_root and cli_root != env_root:
        raise SystemExit(
            "m8shift-runtime: mixed relay roots refused before launch: "
            f"--project-root={cli_root!r} differs from "
            f"M8SHIFT_ROOT={env_root!r}")

    if cli_root:
        root, provenance = cli_root, "cli"
    elif env_root:
        root, provenance = env_root, "env"
    else:
        cwd_root = _canonical_root(os.getcwd())
        discovered = cwd_root if (
            os.path.isfile(os.path.join(cwd_root, "M8SHIFT.md"))
            and os.path.isfile(os.path.join(cwd_root, "m8shift.py"))
        ) else ""
        if discovered:
            root, provenance = discovered, "discovery"
        else:
            root = _canonical_root(SCRIPT_DIR)
            provenance = "script_location"

    if not os.path.isdir(root):
        raise SystemExit(
            f"m8shift-runtime: selected project root is not a directory: {root}")
    required = ("m8shift.py",) if provenance == "script_location" else (
        "M8SHIFT.md", "m8shift.py")
    missing = [
        name for name in required
        if not os.path.isfile(os.path.join(root, name))
    ]
    if missing:
        source = "--project-root" if cli_root else (
            "M8SHIFT_ROOT" if env_defined else provenance)
        raise SystemExit(
            f"m8shift-runtime: {source} does not name an initialized relay "
            f"root ({root}); missing {', '.join(missing)}")
    return root, provenance, cli_raw


HERE, ROOT_PROVENANCE, PROJECT_ROOT_INPUT = _resolve_project_root()
CORE_PATH = os.path.join(HERE, "m8shift.py")
WORKTREE_PATH = os.path.join(HERE, "m8shift-worktree.py")
RUNTIME_DIR = os.path.join(HERE, ".m8shift", "runtime")
PROJECT_DIR = os.path.join(HERE, ".m8shift")
CONTEXT_DIR = os.path.join(PROJECT_DIR, "context")
CONTEXT_ADAPTERS_DIR = os.path.join(CONTEXT_DIR, "adapters")
CONTEXT_RTK_ADAPTER = os.path.join(CONTEXT_ADAPTERS_DIR, "rtk-shell-output.json")
CONTEXT_METRICS = os.path.join(CONTEXT_DIR, "metrics.jsonl")
PROVIDERS = os.path.join(PROJECT_DIR, "providers.json")
ROUTING_DIR = os.path.join(PROJECT_DIR, "routing")
ROUTING_SKILLS = os.path.join(ROUTING_DIR, "skills.json")
ROUTING_MODELS = os.path.join(ROUTING_DIR, "models.json")
ROUTING_SKILLS_SCHEMA = "m8shift.routing.skills.v1"
ROUTING_MODELS_SCHEMA = "m8shift.routing.models.v1"
ROLES_DIR = os.path.join(PROJECT_DIR, "roles")
WORKFLOWS_DIR = os.path.join(PROJECT_DIR, "workflows")
POLICIES_DIR = os.path.join(PROJECT_DIR, "policies")
RUN_REPORTS_DIR = os.path.join(PROJECT_DIR, "runs")
PRESENCE = os.path.join(RUNTIME_DIR, "presence.json")
RUNS = os.path.join(RUNTIME_DIR, "runs.jsonl")
CONSULTS = os.path.join(RUNTIME_DIR, "consults.jsonl")
GATEWAY = os.path.join(RUNTIME_DIR, "gateway.jsonl")
GATEWAY_MANDATES_DIR = os.path.join(RUNTIME_DIR, "gateway-mandates")
PROGRESS = os.path.join(RUNTIME_DIR, "progress.jsonl")
IDEMPOTENCY = os.path.join(RUNTIME_DIR, "idempotency.jsonl")
APPROVALS = os.path.join(RUNTIME_DIR, "approvals.jsonl")
CONSULT_SCHEMA = "m8shift.consult.exchange.v1"
GATEWAY_EVENT_SCHEMA = "m8shift.gateway.event.v1"
GATEWAY_ACTIONS = frozenset((
    "push", "pr_open", "pr_merge", "pr_close", "tag", "branch_delete",
    "merge_resolve", "publish_mirror", "issue_create", "issue_comment",
    "issue_close", "pr_comment",
))
GATEWAY_MANDATE_SCHEMA = "m8shift.gateway.mandate.v1"
GATEWAY_MANDATE_CONSUMPTION_SCHEMA = "m8shift.gateway.mandate-consumption.v1"
GATEWAY_MANDATE_RESULT_SCHEMA = "m8shift.gateway.mandate-result.v1"
# A mandate is transport authority, never integration/destructive authority.  Merge,
# close, tag, delete and mirror actions retain their existing human/operator gates.
GATEWAY_MANDATE_ACTIONS = frozenset((
    "push", "issue_comment", "pr_open", "pr_comment",
))
GATEWAY_MANDATE_ID_RE = re.compile(r"gm-[0-9a-f]{32}\Z")
GATEWAY_MANDATE_TTL_DEFAULT_S = 300
GATEWAY_MANDATE_TTL_MIN_S = 30
GATEWAY_MANDATE_TTL_MAX_S = 900
GATEWAY_MANDATE_MAX_ARGV = 128
GATEWAY_MANDATE_MAX_ARG_BYTES = 4096
GATEWAY_MANDATE_MAX_ARGV_BYTES = 64 * 1024
GATEWAY_GIT_SHA_RE = re.compile(r"[0-9a-f]{40}(?:[0-9a-f]{24})?\Z")
GATEWAY_OUTCOMES = frozenset(("ok", "refused", "retrying", "failed"))
GATEWAY_KEY_RE = re.compile(r"[a-z][a-z0-9_.-]{0,63}\Z")
GATEWAY_CAUSE_RE = re.compile(r"[a-z][a-z0-9_.-]{0,63}\Z")
GATEWAY_DIGEST_RE = re.compile(r"sha256:[0-9a-f]{64}\Z")
GATEWAY_VALUE_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._/#:@+-]{0,255}\Z")
GATEWAY_USERINFO_RE = re.compile(r"[^/@\s]+:[^/@\s]*@")
GATEWAY_MAX_PAIRS_PER_OPTION = 16
GATEWAY_MAX_RECORD_BYTES = 8 * 1024
CONSULT_CLASSIFICATIONS = frozenset((
    "completed", "timed_out", "launch_refused", "provider_failed",
    "invalid_output",
))
CONSULT_CHILD_DISPOSITIONS = frozenset((
    "not_started", "timed_out", "exited_zero_empty", "exited_zero_output",
    "exited_nonzero_empty", "exited_nonzero_output",
))
CONSULT_ROOT_MARKER = "$M8SHIFT_ROOT"
CONSULT_DEFAULT_TIMEOUT_S = 120
CONSULT_MAX_TIMEOUT_S = 900
CONSULT_DEFAULT_OUTPUT_BYTES = 64 * 1024
CONSULT_MAX_OUTPUT_BYTES = 1024 * 1024
CONSULT_MAX_BRIEF_BYTES = 256 * 1024
CONSULT_WRITE_SELECTORS = frozenset((
    "--dangerously-write",
    "--dangerously-bypass-approvals-and-sandbox",
    "--dangerously-skip-permissions",
    "--full-auto",
    "--yolo",
))
CONSULT_WRITE_SANDBOXES = frozenset(("workspace-write", "danger-full-access"))
CONSULT_SECRET_PATTERNS = (
    re.compile(r"(?i)\b(?:sk|rk|pk)-[A-Za-z0-9_-]{8,}"),
    re.compile(r"(?i)bearer\s+[A-Za-z0-9._~+/=-]{8,}"),
    re.compile(r"(?i)\b(?:api[_-]?key|access[_-]?key|token|secret|password|authorization|credential)\b\s*[:=]\s*\S+"),
    re.compile(r"\b[A-Za-z0-9+/_-]{32,}={0,2}\b"),
)
INBOX_DIR = os.path.join(RUNTIME_DIR, "inbox")
RETENTION_POLICY = os.path.join(RUNTIME_DIR, "retention.json")
RETENTION_ARCHIVE_INDEX = os.path.join(RUNTIME_DIR, "archive", "index.jsonl")
RETENTION_SCHEMA = "m8shift.runtime.retention.v1"
NOTIFY_DIR = os.path.join(RUNTIME_DIR, "notify")
NOTIFY_CONFIG = os.path.join(RUNTIME_DIR, "notify.config.json")
NOTIFY_LOG = os.path.join(NOTIFY_DIR, "log.jsonl")
NOTIFY_TIERS = {"stdout", "file", "bell", "os", "hook"}
NOTIFY_EVENTS = {"turn-ready", "stale", "stranded", "blocked", "done"}
NOTIFY_PLACEHOLDERS = {"{agent}", "{event}", "{state}"}
NOTIFY_DEFAULT_DEDUP_S = 300
SESSION_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:@-]{0,127}\Z")
AGENT_RE = re.compile(r"[a-z][a-z0-9_-]*\Z")
ENV_RE = re.compile(r"[A-Z_][A-Z0-9_]*\Z")
PLATFORM_RE = re.compile(r"[A-Za-z0-9_.-]+\Z")
ROUTING_ID_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:@/+~-]{0,127}\Z")
MODEL_ID_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:@/+~-]{0,127}\Z")
PROVIDER_TOKEN_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:@/+~-]{0,127}\Z")
PROVIDER_MODEL_UNSET = "UNSET"
PROMPT_MARKER = "$M8SHIFT_PROMPT"
AGENT_CLI_ADAPTER_SCHEMA = "m8shift.agent-cli-adapter.v1"
GEMINI_PROBED_CLI_VERSION = "0.51.0"
GEMINI_DEFAULT_MODEL = "gemini-2.5-pro"
PROVIDER_MODES = {"interactive", "headless", "hybrid", "local"}
DEFAULT_TIER_ORDER = ["economy", "balanced", "flagship"]
DEFAULT_COST_ORDER = ["$", "$$", "$$$", "$$$$"]
DEFAULT_LATENCY_ORDER = ["fast", "medium", "slow"]
DEFAULT_CONTEXT_ORDER = ["small", "large", "xlarge"]
ROUTING_EFFORTS = {"minimal", "low", "medium", "high", "xhigh", "max", "ultra"}
HIGH_STAKES_TASK_TYPES = {"adversarial-verify", "security-review", "legal-compliance-review", "legal-review"}
DEFAULT_CAPABILITIES = {
    "claude": ["read_repo", "write_repo", "review", "long_context"],
    "codex": ["read_repo", "write_repo", "run_tests"],
    "gemini": ["read_repo", "review", "image_reasoning"],
    "vibe": ["read_repo", "write_repo", "review"],
}
DEFAULT_ANCHORS = {
    "claude": "CLAUDE.md",
    "codex": "AGENTS.md",
    "gemini": "GEMINI.md",
    "vibe": "AGENTS.md",
}
DEFAULT_PROVIDER_ENV_ALLOWLIST = [
    "HOME", "PATH", "LANG", "LC_ALL", "LC_CTYPE", "TERM", "USER",
    "M8SHIFT_ROOT", "M8SHIFT_AGENT", "M8SHIFT_RUN_ID", "M8SHIFT_TURN",
]
HEADROOM_DEFAULTS = {
    "warn_after_turns_since_checkpoint": 8,
    "warn_after_handoff_body_bytes": 12000,
    "warn_after_relay_bytes": 250000,
    "pause_recommendation_after_turns_since_checkpoint": 15,
    "pause_recommendation_after_relay_bytes": 500000,
}
HEADROOM_LEVEL = {"ok": 0, "warning": 1, "high": 2}
MAX_HASH_BYTES = 512 * 1024 * 1024
# ── RFC 047 (Phases B–E) — listener lifecycle companion + OS backend adapters ──
SELF_PATH = os.path.abspath(__file__)
RELAY_PATH = os.path.join(HERE, "M8SHIFT.md")
RELAY_LOCK_BEGIN = "<!-- M8SHIFT:LOCK:BEGIN -->"
RELAY_LOCK_END = "<!-- M8SHIFT:LOCK:END -->"
LISTENERS_DIR = os.path.join(RUNTIME_DIR, "listeners")
LISTENER_LOGS_DIR = os.path.join(RUNTIME_DIR, "logs")
LISTENER_PROFILES_DIR = os.path.join(PROJECT_DIR, "providers")
DEFAULT_RUNNER_PATH = os.path.join(HERE, "examples", "headless_runner.py")
LISTENER_PROFILE_SCHEMA = "m8shift.listener.profile.v1"
LISTENER_STATE_SCHEMA = "m8shift.listener.state.v1"
LISTENER_PLAN_SCHEMA = "m8shift.listener.plan.v1"
LISTENER_PROFILE_IDENTITY_SCHEMA = "m8shift.listener.profile-identity.v1"
LISTENER_EXECUTABLE_IDENTITY_SCHEMA = "m8shift.listener.executable-identity.v1"
LISTENER_BACKEND_IDENTITY_SCHEMA = "m8shift.listener.backend-identity.v1"
LISTENER_SHA256_RE = re.compile(r"[0-9a-f]{64}\Z")
LISTENER_BACKEND_SCHEMA = "m8shift.listener.backend.v1"
RUNNER_HANDSHAKE_SCHEMA = "m8shift.runner.handshake.v1"
REVIEW_ARTIFACT_SCHEMA = "m8shift.review-artifact.v1"
REVIEW_ARTIFACT_DIR = os.path.join(RUNTIME_DIR, "reviews")
REVIEW_ARTIFACT_OUTPUT_KEYS = frozenset({
    "sha256", "bytes", "lines", "text",
    "truncated", "original_bytes", "original_lines",
})
"""#368 — MUST stay identical to m8shift.py's copy of the same name.

A lockstep test compares them. A mismatch does not present as a schema error: the
validator here returns None, the delivery is treated as failed, and the lane
retries, so the symptom is a launch count rather than a message."""


REVIEW_ARTIFACT_MAX_BYTES = 64 * 1024
REVIEW_TURN_BLOCK_RE = re.compile(
    r"<!-- M8SHIFT:TURN (?P<number>\d+) [a-z][a-z0-9_-]* BEGIN -->\r?\n"
    r".*?<!-- M8SHIFT:TURN (?P=number) [a-z][a-z0-9_-]* END -->",
    re.DOTALL,
)
RUNNER_HANDSHAKE_LIMIT = 4 * 1024
RUNNER_HANDSHAKE_TIMEOUT_S = 5
RUNNER_REQUIRED_CAPABILITIES = {
    "bounded-tty-tee-v1",
    "environment-write-probe-v1",
    "review-artifact-delivery-v1",
    "runner-exit-v2",
}
RUNNER_REQUIRED_OPTIONS = {
    "--agent-model", "--cmd", "--cwd", "--env-allowlist",
    "--m8shift", "--m8shift-py", "--once", "--resume-working",
    "--review-delivery", "--run-id", "--runtime-dir", "--start-on-idle",
}
LISTENER_PHASES = ("polling", "backoff", "halted")
LISTENER_CLASSIFICATIONS = {
    "", "success", "completed", "advanced", "review_delivered_pending",
    "non_completion", "stuck_working", "invalid_relay",
    "unverified_read_only", "review_output_empty", "review_permission_refused",
    "review_provider_error", "review_artifact_stale", "review_relay_mutated",
    "review_artifact_budget_invalid", "review_artifact_input_invalid",
    "review_artifact_unsafe_path", "review_artifact_write_failed",
    "review_artifact_truncation_empty", "review_return_receipt_invalid",
    "external_transition", "suspended", "failed_partial",
    "premise_superseded",
    "failed_missing_ledger", "timeout", "run_failure",
    "infrastructure_failure", "runner_crash", "runner_refused_argv",
    "environment_blocked", "approval_required", "headless_permission_refused",
    "provider_rate_limited", "provider_rate_limited_reset_unknown",
}
LISTENER_BACKENDS = ("auto", "local", "launchd", "systemd", "windows")
LISTENER_SERVICE_BACKENDS = ("launchd", "systemd", "windows")
LISTENER_BACKOFF_BASE_S = 20
LISTENER_MAX_BACKOFF_S = 300
# #370: how long `listener start` waits for the detached lane to become
# observable before it refuses to call the start a success.
LISTENER_START_OBSERVE_TIMEOUT_S = 10.0
LISTENER_RESTORE_TIMEOUT_ENV = "M8SHIFT_LISTENER_RESTORE_TIMEOUT"
LISTENER_DEFAULT_POLL_S = 20.0
LISTENER_DEFAULT_MAX_RETRIES = 3
LISTENER_DETACHED_ENV = "M8SHIFT_LISTENER_DETACHED"
LISTENER_GENERATION_ENV = "M8SHIFT_LISTENER_GENERATION"
# Injectable backend-probe seam (RFC 047 Phase D): a JSON object in this env var
# overrides any probed fact (platform/launchctl/systemctl/schtasks/gui_session/
# user_session/protected_folder), so tests and selection debugging never have to
# touch a real service manager.
LISTENER_BACKEND_PROBE_ENV = "M8SHIFT_LISTENER_BACKEND_PROBE"
# Writer-side log rotation (RFC 047): 5 MiB / keep 3 generations by default; the
# threshold is injectable so tests rotate at a tiny size. runs.jsonl is exempt
# (it is the runtime ledger, governed by `retention`, never by log rotation).
LISTENER_LOG_MAX_ENV = "M8SHIFT_LISTENER_LOG_MAX_BYTES"
LISTENER_LOG_MAX_BYTES = 5 * 1024 * 1024
LISTENER_LOG_KEEP = 3
LISTENER_REPEATED_NON_COMPLETION_N = 2
USAGE_WATCH_SCHEMA = "m8shift.usage-watch.lifecycle.v1"
USAGE_WATCHERS_DIR = os.path.join(RUNTIME_DIR, "usage-watchers")
USAGE_WATCH_UNKNOWN_LIMIT = 3
USAGE_WATCH_START_GRACE_S = 10.0
USAGE_WATCH_STOP_GRACE_S = 3.0
USAGE_WATCH_PROBE_TIMEOUT_S = 30.0
ATTENTION_STALE_AFTER_SECONDS = 300
# macOS TCC-protected user folders (heuristic, RFC 047): launchd services often
# cannot read projects under these; paths are always derived from expanduser("~").
MACOS_PROTECTED_FOLDERS = ("Documents", "Desktop", "Downloads",
                           os.path.join("Library", "Mobile Documents"))
# Runner one-shot exit vocabulary (RFC 047 Phase A / examples/headless_runner.py):
# 0 success, 1 run failure, 2 argparse refusal, 3 external_transition,
# 4 suspended, 5 infrastructure failure.
LISTENER_RUNNER_EXITS = {
    0: "success",
    1: "run_failure",
    2: "runner_refused_argv",
    3: "external_transition",
    4: "suspended",
    5: "infrastructure_failure",
}
ENVIRONMENT_BLOCKED_NOTIFICATIONS = {
    "write_probe_denied": (
        "environment blocked (write_probe_denied): add the provider trust entry "
        "for this project's exact path or grant workspace-write; trusting ~/code "
        "does not cover ~/code/My Project. Restart the listener after correcting access."
    ),
}
APPROVAL_REQUIRED_NOTIFICATION = (
    "provider approval required (approval_required): add the relay commands in "
    ".m8shift/PROVIDER-PERMISSIONS.md to this provider's documented headless "
    "permission allowlist, verify one bounded turn, then restart the listener."
)
HEADLESS_PERMISSION_REFUSED_NOTIFICATION = (
    "provider headless permission refused (headless_permission_refused): add an "
    "exact tool allow-rule under permissions.allow in settings.json, verify one "
    "bounded turn, then restart the listener."
)
PROVIDER_RATE_LIMIT_MARGIN_S = 30
# Provider terminal output is untrusted admission input. Eight days covers a
# weekly reset plus clock/timezone skew without allowing an arbitrary hold.
PROVIDER_RATE_LIMIT_MAX_HORIZON_S = 8 * 24 * 60 * 60
LISTENER_TURN_PROMPT = (
    "Apply M8SHIFT.protocol.md: you are {agent}; take exactly one relay turn "
    "(claim, work, append) and then exit."
)
LISTENER_REVIEW_PROMPT = (
    "Apply M8SHIFT.protocol.md: you are {agent}, a read-only reviewer. Do NOT "
    "claim, append, release, or otherwise mutate the relay. Read the incoming "
    "handoff and return an evidence-based APPROVE, REVISE, or REJECT review as "
    "your final response; the coordinator will consume the captured artifact."
)
LISTENER_RESUME_PROMPT = (
    "Apply M8SHIFT.protocol.md: you are {agent}; you ALREADY hold the pen "
    "(state WORKING_{agent_upper}) from an interrupted turn — do NOT claim again; "
    "finish the work, then append (or done) and exit."
)

# RFC 072 (slices 1-3) — declarative multi-listener fleet bootstrap.  The
# portable spec is operator-authored; generated identities and observed state
# stay under the already git-ignored runtime directory.
FLEET_SPEC_SCHEMA = "m8shift.fleet.spec.v1"
FLEET_IDENTITY_SCHEMA = "m8shift.agent-identity.v1"
FLEET_DIR = os.path.join(RUNTIME_DIR, "fleet")
FLEET_IDENTITIES_DIR = os.path.join(RUNTIME_DIR, "identities")
FLEET_EVENTS = os.path.join(FLEET_DIR, "events.jsonl")
FLEET_SUPERVISOR_PID = os.path.join(FLEET_DIR, "supervisor.pid")
FLEET_SUPERVISOR_LOCK = os.path.join(FLEET_DIR, "supervisor.lock")
FLEET_CONTROL = os.path.join(FLEET_DIR, "control.json")
FLEET_LANES_DIR = os.path.join(FLEET_DIR, "lanes")
FLEET_SESSIONS_DIR = os.path.join(FLEET_DIR, "sessions")
FLEET_SUPERVISOR_LOG = os.path.join(FLEET_DIR, "supervisor.log")
FLEET_SUPERVISOR_BACKEND = os.path.join(FLEET_DIR, "supervisor.backend.json")
FLEET_DESIRED = {"running", "stopped"}
FLEET_CONTROL_SCHEMA = "m8shift.fleet.control.v1"
FLEET_LANE_SCHEMA = "m8shift.fleet.lane.v1"
FLEET_SESSION_SCHEMA = "m8shift.fleet.session.v1"
FLEET_JOBS_SCHEMA = "m8shift.fleet.jobs.v1"
FLEET_JOB_SCHEMA = "m8shift.fleet.job.v1"
FLEET_ATTEMPT_SCHEMA = "m8shift.fleet.attempt.v1"
FLEET_ASSIGNMENT_SCHEMA = "m8shift.fleet.assignment.v1"
FLEET_INTEGRATION_SCHEMA = "m8shift.fleet.integration.v1"
FLEET_JOBS_DIR = os.path.join(FLEET_DIR, "jobs")
FLEET_JOB_ID_RE = re.compile(r"[a-z0-9][a-z0-9_.-]{0,63}\Z")
FLEET_VERIFY_TIMEOUT_MAX_S = 900

# RFC 081 / #331 — kit release transactions across independent relay roots.
# This is deliberately separate from RFC 072 ``fleet`` identity/listener
# management.  The private record is local evidence under the coordinator's
# runtime directory; it never carries a pen or routing authority.
FLEET_UPGRADE_SPEC_SCHEMA = "m8shift.fleet-upgrade.spec.v1"
FLEET_UPGRADE_OPERATION_SCHEMA = "m8shift.fleet-upgrade.operation.v1"
FLEET_UPGRADE_REPORT_SCHEMA = "m8shift.fleet-upgrade.report.v1"
FLEET_UPGRADE_POLICY = "ordered_fail_stop_retain_verified"
FLEET_UPGRADE_DIR = os.path.join(RUNTIME_DIR, "fleet-upgrades")
FLEET_UPGRADE_ID_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,127}\Z")
FLEET_UPGRADE_INSTANCE_ID_RE = re.compile(r"[a-z0-9][a-z0-9_.-]{0,63}\Z")
FLEET_UPGRADE_SHA256_RE = re.compile(r"[0-9a-f]{64}\Z")
FLEET_UPGRADE_MAX_INSTANCES = 64
FLEET_UPGRADE_MAX_MANIFEST_ENTRIES = 4096
FLEET_UPGRADE_MAX_SPEC_BYTES = 1024 * 1024
FLEET_UPGRADE_MAX_MANIFEST_BYTES = 4 * 1024 * 1024
FLEET_UPGRADE_MAX_PLAN_BYTES = 256 * 1024
FLEET_UPGRADE_MAX_OPERATION_BYTES = 16 * 1024 * 1024
FLEET_UPGRADE_TOP_PREFIX_MAX = 64 * 1024
FLEET_UPGRADE_TOP_FILE_MAX = 1024 * 1024
FLEET_UPGRADE_TOP_VERSION_FLAG = "--top-process-loaded-version"
FLEET_UPGRADE_TOP_ROOT_FLAG = "--top-process-root-digest"
FLEET_UPGRADE_TOP_VERSION_RE = re.compile(
    rb'(?m)^VERSION\s*=\s*"([0-9]+[.][0-9]+[.][0-9]+)"')
FLEET_UPGRADE_PROCESS_ROWS_UNSET = object()
FLEET_UPGRADE_GREEN = frozenset(("updated", "already_current"))
FLEET_UPGRADE_TERMINAL = frozenset((
    "excluded", "not_started", "already_current", "updated", "rolled_back",
    "failed", "updated_but_listener_down",
))
FLEET_UPGRADE_RELAY_FILES = (
    "M8SHIFT.md", "M8SHIFT.sessions.jsonl", "M8SHIFT.archive.md",
    "M8SHIFT.tasks.md", "M8SHIFT.requests.md",
)
FLEET_UPGRADE_GENERATED_FILES = (
    "M8SHIFT.protocol.md", "M8SHIFT.protocol-reference.md",
    "M8SHIFT.agent-pack.md", "CLAUDE.md", "AGENTS.md", "GEMINI.md",
)

# RFC 081 continuation / #332 — bounded doctor drift evidence.  These local
# artifacts classify diagnostics only; they never feed the pen or routing.
DOCTOR_BASELINE_SCHEMA = "m8shift.doctor-baseline.v1"
DOCTOR_BASELINE_NORMALIZER = "doctor-finding-multiset.v1"
DOCTOR_BASELINE_EXCEPTIONS_SCHEMA = "m8shift.doctor-baseline.exceptions.v1"
DOCTOR_BASELINE_REPORT_SCHEMA = "m8shift.doctor-baseline.comparison.v1"
DOCTOR_BASELINE_MAX_BYTES = 4 * 1024 * 1024
DOCTOR_BASELINE_MAX_FINDINGS = 4096
DOCTOR_BASELINE_MAX_STRING_BYTES = 1024
DOCTOR_BASELINE_TTL_DEFAULT_S = 86400
DOCTOR_BASELINE_TTL_MIN_S = 60
DOCTOR_BASELINE_TTL_MAX_S = 86400
DOCTOR_BASELINE_CLOCK_SKEW_S = 300
DOCTOR_BASELINE_CHECK_RE = re.compile(r"[a-z0-9][a-z0-9_.-]{0,127}\Z")
DOCTOR_BASELINE_KEY_RE = re.compile(r"[0-9a-f]{64}\Z")
DOCTOR_BASELINE_ACTOR_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.@-]{0,127}\Z")
DOCTOR_BASELINE_REF_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:/#-]{0,255}\Z")
DOCTOR_BASELINE_SEVERITIES = frozenset(("info", "warning", "error"))
USAGE_STALE_FINDING_AGENT_LIMIT = 6
USAGE_STALE_FINDING_AGENT_CAP = 24


def now():
    return dt.datetime.now(dt.timezone.utc).replace(microsecond=0)


def _runtime_display_sanitize(value, *, cap=40, fallback="unknown"):
    """Bound one untrusted advisory field before it reaches runtime stdout."""
    if not isinstance(value, str):
        return fallback
    cleaned = re.sub(r"[^A-Za-z0-9 _.:%()/+-]", "", value).strip()
    return cleaned[:cap] if cleaned else fallback


def iso(t=None):
    return (t or now()).strftime("%Y-%m-%dT%H:%M:%SZ")


def load_core():
    if not os.path.exists(CORE_PATH):
        sys.exit(f"m8shift-runtime: missing core at {CORE_PATH}")
    spec = importlib.util.spec_from_file_location("m8shift_core", CORE_PATH)
    core = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(core)
    return core


def scaffold_write_gate(args, command):
    """Use the core-owned target gate before any runtime scaffold write."""
    core = load_core()
    gate = getattr(core, "scaffold_write_gate", None)
    if gate is None:
        sys.exit("m8shift-runtime: core lacks the scaffold write gate; update the version-locked kit")
    return gate(
        bool(getattr(args, "confirm_script_dir", False)),
        script_dir=HERE,
        command=command,
    )


def ensure_runtime_dirs():
    os.makedirs(INBOX_DIR, exist_ok=True)


def ensure_notify_dir():
    os.makedirs(NOTIFY_DIR, exist_ok=True)


def ensure_project_dirs():
    os.makedirs(PROJECT_DIR, exist_ok=True)
    os.makedirs(ROUTING_DIR, exist_ok=True)
    os.makedirs(ROLES_DIR, exist_ok=True)
    os.makedirs(WORKFLOWS_DIR, exist_ok=True)
    os.makedirs(POLICIES_DIR, exist_ok=True)


def write_text_if_missing(path, text, force=False):
    if os.path.exists(path) and not force:
        return False
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    with open(path, "w", encoding="utf-8") as fh:
        fh.write(text)
    return True


def write_json_if_missing(path, data, force=False):
    if os.path.exists(path) and not force:
        return False
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    tmp = f"{path}.tmp.{os.getpid()}"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(data, fh, ensure_ascii=False, sort_keys=True, indent=2)
        fh.write("\n")
    os.replace(tmp, path)
    return True


def write_json_atomic(path, data):
    """Replace one local sidecar atomically (never the portable relay)."""
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    tmp = f"{path}.tmp.{os.getpid()}"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(data, fh, ensure_ascii=False, sort_keys=True, indent=2)
        fh.write("\n")
    os.replace(tmp, path)


def write_text_atomic(path, text):
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    tmp = f"{path}.tmp.{os.getpid()}"
    with open(tmp, "w", encoding="utf-8") as fh:
        fh.write(text)
    os.replace(tmp, path)


def canonical_json_bytes(data):
    return (json.dumps(data, ensure_ascii=False, sort_keys=True,
                       separators=(",", ":")) + "\n").encode("utf-8")


def write_json_immutable(path, data):
    """Create one immutable sidecar, accepting only a byte-identical retry."""
    reject_symlinked_runtime_path(path)
    raw = canonical_json_bytes(data)
    try:
        with open(path, "rb") as fh:
            existing = fh.read()
    except FileNotFoundError:
        existing = None
    if existing is not None:
        if existing != raw:
            raise ValueError(f"immutable record conflicts at {os.path.relpath(path, HERE)}")
        return False
    os.makedirs(os.path.dirname(path), exist_ok=True)
    reject_symlinked_runtime_path(path)
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL
    if hasattr(os, "O_NOFOLLOW"):
        flags |= os.O_NOFOLLOW
    try:
        fd = os.open(path, flags, 0o600)
    except FileExistsError:
        with open(path, "rb") as fh:
            if fh.read() != raw:
                raise ValueError(
                    f"immutable record conflicts at {os.path.relpath(path, HERE)}")
        return False
    with os.fdopen(fd, "wb") as fh:
        fh.write(raw)
        fh.flush()
        os.fsync(fh.fileno())
    return True


def read_text(path):
    with open(path, encoding="utf-8") as fh:
        return fh.read()


def parse_agent_csv(raw):
    agents = []
    for token in (raw or "").split(","):
        name = token.strip().lower()
        if not name:
            continue
        if not AGENT_RE.fullmatch(name):
            sys.exit(f"m8shift-runtime: invalid agent name {name!r}")
        if name not in agents:
            agents.append(name)
    return agents


def active_roster_or_default(raw=""):
    explicit = parse_agent_csv(raw)
    if explicit:
        return explicit
    try:
        core = load_core()
        text = core.load_or_die()
        return list(core.active_agents(core.get_lock(text)))
    except SystemExit:
        return ["claude", "codex"]


def provider_template(agent):
    argv = []
    permissions = "human-driven"
    mode = "interactive" if agent == "claude" else "headless"
    model = PROVIDER_MODEL_UNSET
    requires_env = []
    env_allowlist = []
    if agent == "codex":
        argv = ["codex", "exec", "$M8SHIFT_PROMPT"]
        permissions = "workspace-write"
    elif agent == "gemini":
        argv = ["gemini", "$M8SHIFT_PROMPT"]
        model = GEMINI_DEFAULT_MODEL
        requires_env = ["GEMINI_API_KEY"]
        env_allowlist = DEFAULT_PROVIDER_ENV_ALLOWLIST + ["GEMINI_API_KEY"]
        permissions = "workspace-write"
    elif agent == "vibe":
        argv = ["vibe", "-p", "$M8SHIFT_PROMPT"]
        requires_env = ["MISTRAL_API_KEY"]
        env_allowlist = DEFAULT_PROVIDER_ENV_ALLOWLIST + ["MISTRAL_API_KEY"]
        permissions = "workspace-write"
    provider = {
        "name": agent,
        "provider": {
            "claude": "anthropic-claude",
            "codex": "openai-codex",
            "gemini": "google-gemini",
            "vibe": "mistral-vibe",
        }.get(agent, agent),
        "mode": mode,
        "anchor": DEFAULT_ANCHORS.get(agent, "AGENTS.md"),
        "model": model,
        "argv": argv,
        "capabilities": DEFAULT_CAPABILITIES.get(agent, ["read_repo", "review"]),
        "requires_env": requires_env,
        "env_allowlist": env_allowlist,
        "permissions": permissions,
    }
    return provider


def curated_provider_examples():
    common_env = DEFAULT_PROVIDER_ENV_ALLOWLIST
    return [
        {
            "//": "Opt-in sample; copy into agents and adapt locally before running.",
            "name": "codex",
            "provider": "openai-codex",
            "mode": "headless",
            "anchor": "AGENTS.md",
            "model": PROVIDER_MODEL_UNSET,
            "argv": ["codex", "exec", "$M8SHIFT_PROMPT"],
            "argv_by_platform": {
                "default": ["codex", "exec", "$M8SHIFT_PROMPT"],
                "win32": ["codex.cmd", "exec", "$M8SHIFT_PROMPT"],
            },
            "env_allowlist": common_env,
            "capabilities": DEFAULT_CAPABILITIES.get("codex", ["read_repo", "write_repo", "run_tests"]),
            "requires_env": [],
            "permissions": "workspace-write",
        },
        {
            "//": ("Opt-in validated stub based on Mistral Vibe 2.20.0 source; "
                   "live lifecycle support remains disabled pending a local probe."),
            "name": "vibe",
            "provider": "mistral-vibe",
            "mode": "headless",
            "anchor": "AGENTS.md",
            "model": PROVIDER_MODEL_UNSET,
            "argv": ["vibe", "-p", "$M8SHIFT_PROMPT"],
            "argv_by_platform": {
                "default": ["vibe", "-p", "$M8SHIFT_PROMPT"],
                "win32": ["vibe.exe", "-p", "$M8SHIFT_PROMPT"],
            },
            "env_allowlist": common_env + ["MISTRAL_API_KEY"],
            "capabilities": DEFAULT_CAPABILITIES.get(
                "vibe", ["read_repo", "write_repo", "review"]),
            "requires_env": ["MISTRAL_API_KEY"],
            "permissions": "workspace-write",
        },
        {
            "//": "Opt-in sample; copy into agents and adapt locally before running.",
            "name": "claude",
            "provider": "anthropic-claude",
            "mode": "headless",
            "anchor": "CLAUDE.md",
            "model": PROVIDER_MODEL_UNSET,
            "argv": ["claude", "-p", "$M8SHIFT_PROMPT"],
            "argv_by_platform": {
                "default": ["claude", "-p", "$M8SHIFT_PROMPT"],
                "win32": ["claude.cmd", "-p", "$M8SHIFT_PROMPT"],
            },
            "env_allowlist": common_env,
            "capabilities": DEFAULT_CAPABILITIES.get("claude", ["read_repo", "write_repo", "review"]),
            "requires_env": [],
            "permissions": "workspace-write",
        },
        {
            "//": ("Opt-in API-key-only sample probed with Gemini CLI 0.51.0; "
                   "copy into agents and adapt locally before running."),
            "name": "gemini",
            "provider": "google-gemini",
            "mode": "headless",
            "anchor": "GEMINI.md",
            "model": GEMINI_DEFAULT_MODEL,
            "argv": ["gemini", "$M8SHIFT_PROMPT"],
            "argv_by_platform": {
                "default": ["gemini", "$M8SHIFT_PROMPT"],
                "win32": ["gemini.cmd", "$M8SHIFT_PROMPT"],
            },
            "env_allowlist": common_env + ["GEMINI_API_KEY"],
            "capabilities": DEFAULT_CAPABILITIES.get(
                "gemini", ["read_repo", "review", "image_reasoning"]),
            "requires_env": ["GEMINI_API_KEY"],
            "permissions": "workspace-write",
        },
    ]


def default_provider_registry(agents):
    return {
        "schema": "m8shift.providers.v1",
        "generated_by": f"m8shift-runtime.py {VERSION}",
        "agents": [provider_template(agent) for agent in agents],
        "examples": curated_provider_examples(),
    }


def default_routing_models_manifest():
    return {
        "schema": ROUTING_MODELS_SCHEMA,
        "authority": "advisory",
        "enabled": False,
        "cost_basis": "operator-supplied relative bands; NOT currency; no bundled vendor prices",
        "tiers": DEFAULT_TIER_ORDER,
        "cost_bands": DEFAULT_COST_ORDER,
        "latency_bands": DEFAULT_LATENCY_ORDER,
        "context_classes": DEFAULT_CONTEXT_ORDER,
        "models": [],
    }


def default_routing_skills_manifest():
    return {
        "schema": ROUTING_SKILLS_SCHEMA,
        "authority": "advisory",
        "enabled": True,
        "default_on_missing": "escalate_to_pen_holder",
        "defaults": {
            "min_model": "balanced",
            "optimum_model": "flagship",
            "effort": "high",
            "downgradable": True,
            "required_capabilities": [],
            "required_context_class": "small",
            "verify": ["pen-holder verifies against source before integrate"],
        },
        "task_types": {
            "mechanical-edit": {
                "min_model": "economy", "optimum_model": "balanced",
                "effort": "low", "verify": ["deterministic diff and check"],
            },
            "documentation-edit": {
                "min_model": "balanced", "optimum_model": "balanced",
                "effort": "medium", "verify": ["facts and cross-file terms checked"],
            },
            "implementation": {
                "min_model": "balanced", "optimum_model": "flagship",
                "effort": "high", "required_capabilities": ["write_repo"],
                "verify": ["project tests and scoped invariants pass"],
            },
            "review-critique": {
                "min_model": "balanced", "optimum_model": "flagship",
                "effort": "high", "required_capabilities": ["review"],
                "verify": ["pen-holder checks every material finding"],
            },
            "adversarial-verify": {
                "min_model": "flagship", "optimum_model": "flagship",
                "effort": "xhigh", "downgradable": False,
                "required_capabilities": ["review"],
                "required_context_class": "large",
                "verify": ["independent evidence; disagreements go to operator"],
            },
        },
    }


RUNTIME_README = """# M8Shift runtime companion

This directory is optional. It belongs to `m8shift-runtime.py`, not to the passive
core relay.

- `providers.json`: host-side agent/provider registry. Keep secrets out of it.
  Generated registries include opt-in `examples` for cooperative headless CLIs;
  copy/adapt them into active agents before use.
- `routing/`: optional advisory model/task routing manifests. The default model
  catalog is empty and provider-neutral; the small task table recommends only
  model tiers plus effort and contains no vendor prices.
- `roles/`: stable behavioral role contracts.
- `workflows/`: simple local workflow definitions.
- `policies/`: human approval and runtime policy notes.
- `runtime/`, `runs/`, `cache/`, `tmp/`: generated state; keep ignored.

Runtime JSONL sidecars use the `m8shift.runtime.event.v1` envelope. Invalid or
deleted sidecars are diagnostics, not core relay failures. The runtime companion
uses `presence.json` as one advisory lane per agent identity: a fresh lane blocks a
second managed runtime, and stale takeover must be explicit. Optional no-progress
thresholds warn or block only the companion loop when progress/run events stop. It
also provides `retention prune --keep N` for basic fixed-count JSONL pruning and
`retention apply` / `retention policy show` for an opt-in
`.m8shift/runtime/retention.json` policy. Older rows can be archived under
`.m8shift/runtime/archive/` with an audit index. It never edits `M8SHIFT.md`
directly and never owns the pen.
"""


DEFAULT_ROLES = {
    "coordinator": """# Coordinator role

Owns scope, sequencing, and handoff quality.

- Keep the M8Shift relay moving.
- Assign implementer/reviewer responsibilities explicitly.
- Escalate to the human when scope or authority is missing.
""",
    "implementer": """# Implementer role

Makes the requested change while holding the M8Shift pen.

- Claim before editing.
- Keep changes scoped.
- Run proportionate validation.
- Append with concrete files, tests, and next ask.
""",
    "reviewer": """# Reviewer role

Reviews a completed handoff without becoming the implementer by accident.

- Check the diff, tests, docs, and boundaries.
- Return `approve`, `revise`, or `reject` with evidence.
- Do not edit unless explicitly assigned implementation work.
""",
}


DEFAULT_WORKFLOW = {
    "schema": "m8shift.workflow.v1",
    "id": "default-code-review",
    "steps": [
        {"id": "plan", "role": "coordinator", "next": "implement"},
        {"id": "implement", "role": "implementer", "next": "review"},
        {"id": "review", "role": "reviewer", "next": "final"},
        {"id": "final", "role": "coordinator", "next": ""},
    ],
}


APPROVALS_POLICY = """# M8Shift approval policy

Require explicit human approval before:

- publishing, deployment, or pushes to protected branches;
- payments, account changes, or external messages;
- destructive filesystem cleanup;
- legal, medical, financial, or high-stakes claims;
- provider credential changes.

Record local approval evidence with:

```bash
python3 m8shift-runtime.py approve <run-id> <gate-id> --by <agent-or-human> --decision approved --reason "..."
```
"""


def read_json(path, default):
    try:
        with open(path, encoding="utf-8") as fh:
            data = json.load(fh)
        return data if isinstance(data, type(default)) else default
    except FileNotFoundError:
        return default
    except (OSError, json.JSONDecodeError) as e:
        sys.exit(f"m8shift-runtime: cannot read {os.path.relpath(path, HERE)}: {e}")


def atomic_write_json(path, data):
    ensure_runtime_dirs()
    tmp = f"{path}.tmp.{os.getpid()}"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(data, fh, ensure_ascii=False, sort_keys=True, indent=2)
        fh.write("\n")
    os.replace(tmp, path)


def append_jsonl(path, row):
    ensure_runtime_dirs()
    with open_append_jsonl_no_follow(path) as fh:
        fh.write(json.dumps(row, ensure_ascii=False, sort_keys=True) + "\n")


def append_jsonl_rows(path, rows):
    if not rows:
        return
    with open_append_jsonl_no_follow(path) as fh:
        for row in rows:
            fh.write(json.dumps(row, ensure_ascii=False, sort_keys=True) + "\n")


def reject_symlinked_runtime_path(path, error_type=SystemExit):
    """Reject runtime symlinks with a caller-selected failure type."""
    runtime_abs = os.path.abspath(RUNTIME_DIR)
    candidate = os.path.abspath(path)
    try:
        if os.path.commonpath([runtime_abs, candidate]) != runtime_abs:
            return
    except ValueError:
        return
    current = runtime_abs
    if os.path.lexists(current) and os.path.islink(current):
        raise error_type(
            f"m8shift-runtime: refusing to append through symlink "
            f"{os.path.relpath(current, HERE)}")
    relpath = os.path.relpath(candidate, runtime_abs)
    if relpath in ("", "."):
        return
    for part in relpath.split(os.sep):
        if not part or part == ".":
            continue
        current = os.path.join(current, part)
        if os.path.lexists(current) and os.path.islink(current):
            raise error_type(
                f"m8shift-runtime: refusing to append through symlink "
                f"{os.path.relpath(current, HERE)}")
        if not os.path.exists(current):
            break


def open_append_jsonl_no_follow(path):
    reject_symlinked_runtime_path(path)
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    reject_symlinked_runtime_path(path)
    flags = os.O_WRONLY | os.O_CREAT | os.O_APPEND
    if hasattr(os, "O_NOFOLLOW"):
        flags |= os.O_NOFOLLOW
    try:
        fd = os.open(path, flags, 0o600)
    except OSError as e:
        sys.exit(f"m8shift-runtime: cannot append {os.path.relpath(path, HERE)}: {e}")
    return os.fdopen(fd, "a", encoding="utf-8")


def atomic_write_jsonl(path, rows):
    ensure_runtime_dirs()
    tmp = f"{path}.tmp.{os.getpid()}"
    with open(tmp, "w", encoding="utf-8") as fh:
        for row in rows:
            fh.write(json.dumps(row, ensure_ascii=False, sort_keys=True) + "\n")
    os.replace(tmp, path)


def read_jsonl(path):
    rows = []
    try:
        with open(path, encoding="utf-8") as fh:
            for n, line in enumerate(fh, 1):
                if not line.strip():
                    continue
                try:
                    row = json.loads(line)
                except json.JSONDecodeError as e:
                    raise ValueError(f"{path}:{n}: {e}") from e
                if isinstance(row, dict):
                    rows.append(row)
    except FileNotFoundError:
        return []
    return rows


def read_json_diagnostic(path, default):
    try:
        with open(path, encoding="utf-8") as fh:
            data = json.load(fh)
    except FileNotFoundError:
        return default, None
    # Mirror read_jsonl_diagnostic: deeply-nested JSON raises RecursionError and a bad
    # encoding raises UnicodeDecodeError (a ValueError) — a malformed file must return
    # a diagnostic, never crash the caller.
    except (OSError, json.JSONDecodeError, RecursionError, ValueError) as e:
        return default, str(e)
    if not isinstance(data, type(default)):
        return default, f"expected {type(default).__name__}, got {type(data).__name__}"
    return data, None


def read_jsonl_diagnostic(path):
    rows = []
    try:
        with open(path, encoding="utf-8") as fh:
            for n, line in enumerate(fh, 1):
                if not line.strip():
                    continue
                try:
                    row = json.loads(line)
                except (json.JSONDecodeError, RecursionError, ValueError) as e:
                    return rows, f"{path}:{n}: {e}"
                if isinstance(row, dict):
                    rows.append(row)
    except FileNotFoundError:
        return [], None
    except OSError as e:
        return [], str(e)
    return rows, None


def declared_rtk_state():
    raw = os.environ.get("M8SHIFT_RTK")
    if raw is None or raw.strip() == "":
        return {"self_declared": "off", "source": "default"}, None
    value = raw.strip().lower()
    if value in {"1", "true", "yes", "on", "enabled", "rtk"}:
        return {"self_declared": "on", "source": "M8SHIFT_RTK"}, None
    if value in {"0", "false", "no", "off", "disabled", "native"}:
        return {"self_declared": "off", "source": "M8SHIFT_RTK"}, None
    return {
        "self_declared": "off",
        "source": "M8SHIFT_RTK",
        "raw": raw,
    }, {
        "severity": "warning",
        "check": "runtime.rtk_decl",
        "message": "M8SHIFT_RTK must be on/off; treating it as off",
    }


def sha256_file(path):
    st = os.stat(path)
    if not stat.S_ISREG(st.st_mode):
        raise ValueError("not a regular file")
    if st.st_size > MAX_HASH_BYTES:
        raise ValueError(f"file too large to hash ({st.st_size} bytes > {MAX_HASH_BYTES})")
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def latest_context_metrics():
    rows, err = read_jsonl_diagnostic(CONTEXT_METRICS)
    if err or not rows:
        return None
    row = rows[-1]
    return {
        "pack_id": row.get("pack_id", ""),
        "profile": row.get("profile", ""),
        "compression_ratio": row.get("compression_ratio"),
        "estimated_proxy_tokens_before": row.get("estimated_proxy_tokens_before"),
        "estimated_proxy_tokens_after": row.get("estimated_proxy_tokens_after"),
        "timestamp_utc": row.get("timestamp_utc", ""),
    }


def context_rtk_status():
    manifest, err = read_json_diagnostic(CONTEXT_RTK_ADAPTER, {})
    findings = []
    pinned = False
    reason = "adapter manifest missing; native context pack path"
    if err:
        findings.append({
            "severity": "warning",
            "check": "runtime.context_rtk",
            "message": f"{os.path.relpath(CONTEXT_RTK_ADAPTER, HERE)}: {err}",
        })
        reason = "adapter manifest unreadable; native context pack path"
    elif manifest:
        trusted = manifest.get("trusted_executable") if isinstance(manifest, dict) else None
        command = manifest.get("command") if isinstance(manifest, dict) else None
        program = command[0] if isinstance(command, list) and command else ""
        if program != "rtk":
            reason = "rtk adapter command is not rtk; native context pack path"
        elif not isinstance(trusted, dict):
            reason = "rtk adapter is not identity-pinned; native context pack path"
        else:
            path = trusted.get("path", "")
            expected = trusted.get("sha256", "")
            if not (isinstance(path, str) and os.path.isabs(path)):
                reason = "rtk trusted executable path is invalid; native context pack path"
            elif not (isinstance(expected, str) and re.fullmatch(r"[0-9a-f]{64}", expected)):
                reason = "rtk trusted executable hash is invalid; native context pack path"
            elif not os.path.exists(path):
                reason = "rtk trusted executable is absent; native context pack path"
            else:
                try:
                    actual = sha256_file(path)
                except (OSError, ValueError) as e:
                    reason = f"rtk trusted executable cannot be read: {e}; native context pack path"
                else:
                    if actual == expected:
                        pinned = True
                        reason = "pinned, compressing packs"
                    else:
                        reason = "rtk trusted executable hash mismatch; native context pack path"
    state = "on" if pinned else "off"
    return {
        "state": state,
        "pinned": pinned,
        "label": "RTK: ON (pinned, compressing packs)" if pinned else "RTK: OFF (native)",
        "reason": reason,
        "last_pack": latest_context_metrics(),
        "findings": findings,
    }


def rtk_adoption_findings(agents):
    """Best-effort local RTK routing audit. Advisory only and always fail-open.

    `rtk discover` currently audits Claude Code history; other agent lanes are
    reported explicitly as unavailable instead of being assigned invented data.
    """
    try:
        threshold = float(os.environ.get("M8SHIFT_RTK_ADOPTION_THRESHOLD", "0.5"))
    except ValueError:
        threshold = 0.5
    threshold = min(1.0, max(0.0, threshold))
    status = context_rtk_status()
    findings = []
    if not status.get("pinned"):
        return [{"severity": "info", "check": "runtime.rtk_adoption",
                 "message": f"{agent} RTK routing adoption: unavailable (RTK absent or disabled)"}
                for agent in agents]
    manifest, _ = read_json_diagnostic(CONTEXT_RTK_ADAPTER, {})
    exe = manifest.get("trusted_executable", {}).get("path")
    audit = None
    try:
        proc = subprocess.run([exe, "discover", "--format", "json", "--since", "30"],
                              cwd=HERE, capture_output=True, text=True, timeout=5,
                              check=False)
        if proc.returncode == 0 and len(proc.stdout) <= 1024 * 1024:
            candidate = json.loads(proc.stdout)
            if isinstance(candidate, dict):
                audit = candidate
    except (OSError, subprocess.SubprocessError, ValueError, json.JSONDecodeError):
        audit = None
    for agent in agents:
        if agent != "claude" or audit is None:
            findings.append({"severity": "info", "check": "runtime.rtk_adoption",
                             "message": f"{agent} RTK routing adoption: unavailable"})
            continue
        total = audit.get("total_commands")
        routed = audit.get("already_rtk")
        if not (isinstance(total, int) and total > 0 and isinstance(routed, int)
                and 0 <= routed <= total):
            findings.append({"severity": "info", "check": "runtime.rtk_adoption",
                             "message": f"{agent} RTK routing adoption: unavailable (no commands)"})
            continue
        ratio = routed / total
        findings.append({
            "severity": "warning" if ratio < threshold else "info",
            "check": "runtime.rtk_adoption",
            "message": (f"{agent} RTK routing adoption: {ratio:.0%} ({routed}/{total}); "
                        f"advisory threshold {threshold:.0%}"),
        })
    return findings


def presence_rtk_label(presence_row):
    if not isinstance(presence_row, dict):
        return "off"
    rtk = presence_row.get("rtk")
    if isinstance(rtk, dict):
        return rtk.get("self_declared", "off")
    if isinstance(rtk, str):
        return rtk if rtk in {"on", "off"} else "off"
    return "off"


def headless_runtime():
    return bool(os.environ.get("CI")) or not sys.stdout.isatty()


def default_notify_config():
    tiers = ["stdout", "file"]
    if not headless_runtime():
        tiers.append("bell")
    return {
        "tiers": tiers,
        "os_preset": "off",
        "hook": None,
        "dedup_window_seconds": NOTIFY_DEFAULT_DEDUP_S,
    }


def split_csv(value):
    return [item.strip() for item in (value or "").split(",") if item.strip()]


def normalize_notify_config(raw):
    cfg = default_notify_config()
    findings = []
    if not raw:
        return cfg, findings
    if not isinstance(raw, dict):
        return cfg, [{
            "severity": "warning",
            "check": "runtime.notify_config",
            "message": "notify config must be a JSON object; using defaults",
        }]
    tiers = raw.get("tiers", cfg["tiers"])
    if not isinstance(tiers, list) or not all(isinstance(t, str) for t in tiers):
        findings.append({
            "severity": "warning",
            "check": "runtime.notify_config",
            "message": "notify tiers must be a list of strings; using defaults",
        })
    else:
        unknown = [t for t in tiers if t not in NOTIFY_TIERS]
        if unknown:
            findings.append({
                "severity": "warning",
                "check": "runtime.notify_config",
                "message": f"unknown notify tier(s): {', '.join(sorted(unknown))}",
            })
        known = [t for t in tiers if t in NOTIFY_TIERS]
        if known:
            cfg["tiers"] = known
    preset = raw.get("os_preset", cfg["os_preset"])
    if isinstance(preset, str) and preset.strip():
        cfg["os_preset"] = preset.strip()
    elif preset not in (None, ""):
        findings.append({
            "severity": "warning",
            "check": "runtime.notify_config",
            "message": "os_preset must be a string; using default",
        })
    hook = raw.get("hook", cfg["hook"])
    if hook is None:
        cfg["hook"] = None
    elif isinstance(hook, list) and all(isinstance(x, str) and x for x in hook):
        cfg["hook"] = hook
    else:
        findings.append({
            "severity": "warning",
            "check": "runtime.notify_hook",
            "message": "hook must be an argv list of non-empty strings; hook tier disabled",
        })
        cfg["hook"] = None
    dedup = raw.get("dedup_window_seconds", cfg["dedup_window_seconds"])
    try:
        dedup = int(dedup)
        if dedup < 0:
            raise ValueError
        cfg["dedup_window_seconds"] = dedup
    except (TypeError, ValueError):
        findings.append({
            "severity": "warning",
            "check": "runtime.notify_config",
            "message": "dedup_window_seconds must be a non-negative integer; using default",
        })
    findings.extend(notify_hook_findings(cfg.get("hook")))
    return cfg, findings


def load_notify_config():
    raw, err = read_json_diagnostic(NOTIFY_CONFIG, {})
    cfg, findings = normalize_notify_config(raw)
    if err:
        findings.append({
            "severity": "warning",
            "check": "runtime.notify_config",
            "message": f"{os.path.relpath(NOTIFY_CONFIG, HERE)}: {err}",
        })
    return cfg, findings


def notify_hook_findings(hook):
    if not hook:
        return []
    findings = []
    if len(hook) == 1 and re.search(r"[;&|`$<>]", hook[0]):
        findings.append({
            "severity": "warning",
            "check": "runtime.notify_hook",
            "message": "hook looks like a shell string; configure argv items instead",
        })
    for arg in hook:
        if any(ph in arg for ph in NOTIFY_PLACEHOLDERS) and arg not in NOTIFY_PLACEHOLDERS:
            findings.append({
                "severity": "warning",
                "check": "runtime.notify_hook",
                "message": f"placeholder in hook arg {arg!r} is not a literal argv item",
            })
    return findings


def notify_prompt_path(agent):
    return os.path.join(NOTIFY_DIR, f"{agent}.prompt")


def notify_event_path(agent):
    return os.path.join(NOTIFY_DIR, f"{agent}.event.json")


def write_notify_text(path, text):
    ensure_notify_dir()
    tmp = f"{path}.tmp.{os.getpid()}"
    with open(tmp, "w", encoding="utf-8") as fh:
        fh.write(text)
    os.replace(tmp, path)


def write_notify_json(path, data):
    ensure_notify_dir()
    tmp = f"{path}.tmp.{os.getpid()}"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(data, fh, ensure_ascii=False, sort_keys=True, indent=2)
        fh.write("\n")
    os.replace(tmp, path)


def append_notify_log(row, findings=None):
    """Best-effort notification ledger append; delivery must never kill a listener."""
    try:
        ensure_notify_dir()
        with open(NOTIFY_LOG, "a", encoding="utf-8") as fh:
            fh.write(json.dumps(row, ensure_ascii=False, sort_keys=True) + "\n")
    except (OSError, TypeError, ValueError) as e:
        if findings is not None:
            findings.append({
                "severity": "warning",
                "check": "runtime.notify_log",
                "message": f"cannot append notification ledger: {e}; delivery remains best-effort",
            })
        return False
    return True


def latest_notify_delivered(agent, event):
    rows, err = read_jsonl_diagnostic(NOTIFY_LOG)
    if err:
        return None
    for row in reversed(rows):
        payload = row.get("payload") if isinstance(row.get("payload"), dict) else {}
        if (row.get("type") == "notify.delivered"
                and payload.get("agent") == agent
                and payload.get("event") == event):
            return row
    return None


def notify_duplicate(agent, event, window_seconds):
    if window_seconds <= 0:
        return False
    last = latest_notify_delivered(agent, event)
    if not last:
        return False
    ts = parse_utc(last.get("ts", ""))
    return bool(ts and (now() - ts).total_seconds() < window_seconds)


def default_resume_prompt(agent, event):
    if event == "turn-ready":
        return f"python3 m8shift.py next {agent}"
    return f"python3 m8shift-runtime.py status-runtime {agent}"


def read_prompt_source(path):
    if not path:
        return ""
    try:
        with open(path, encoding="utf-8") as fh:
            return fh.read().rstrip("\n")
    except OSError as e:
        sys.exit(f"m8shift-runtime: cannot read --prompt-file: {e}")


def os_notify_argv(preset, event, message):
    preset = (preset or "off").strip().lower()
    if preset in {"", "off", "none"}:
        return None, ""
    if preset == "auto":
        if sys.platform == "darwin":
            preset = "osascript"
        elif os.name == "nt":
            preset = "powershell"
        else:
            preset = "notify-send"
    if preset == "osascript":
        title = f"M8Shift {event}".replace("\\", "\\\\").replace('"', '\\"')
        body = (message or event).replace("\\", "\\\\").replace('"', '\\"')
        return ["osascript", "-e", f'display notification "{body}" with title "{title}"'], "osascript"
    if preset == "notify-send":
        return ["notify-send", f"M8Shift {event}", message or event], "notify-send"
    if preset in {"powershell", "pwsh"}:
        exe = "pwsh" if preset == "pwsh" else "powershell"
        # Local one-shot best-effort toast fallback: no shell=True; message is passed as argv.
        return [exe, "-NoProfile", "-Command", "Write-Output $args[0]", message or event], exe
    return [preset, f"M8Shift {event}", message or event], preset


def render_hook_argv(hook, *, agent, event, state):
    values = {"{agent}": agent, "{event}": event, "{state}": state}
    return [values.get(arg, arg) for arg in hook]


def run_argv(argv, tier, findings):
    if not argv:
        return False
    exe = argv[0]
    if os.path.isabs(exe):
        exists = os.path.exists(exe)
    else:
        exists = shutil.which(exe) is not None
    if not exists:
        findings.append({
            "severity": "warning",
            "check": f"runtime.notify_{tier}",
            "message": f"{tier} notifier executable {exe!r} not found; degraded to stdout/file",
        })
        return False
    try:
        r = subprocess.run(argv, cwd=HERE, capture_output=True, text=True, timeout=10, shell=False)
    except Exception as e:  # noqa: BLE001 - notification must never block the relay
        findings.append({
            "severity": "warning",
            "check": f"runtime.notify_{tier}",
            "message": f"{tier} notifier failed: {e}",
        })
        return False
    if r.returncode != 0:
        findings.append({
            "severity": "warning",
            "check": f"runtime.notify_{tier}",
            "message": f"{tier} notifier exited {r.returncode}: {(r.stderr or r.stdout).strip()}",
        })
        return False
    return True


def emit_notification(agent, event, message, *, prompt="", config=None, state="", holder="", json_output=False):
    cfg_findings = []
    if config is None:
        config, cfg_findings = load_notify_config()
    findings = list(cfg_findings)
    tiers = list(config.get("tiers", []))
    if notify_duplicate(agent, event, safe_int(config.get("dedup_window_seconds"), NOTIFY_DEFAULT_DEDUP_S)):
        row = runtime_event(
            "notify.suppressed",
            agent=agent,
            payload={"agent": agent, "event": event, "reason": "dedup", "state": state},
        )
        append_notify_log(row, findings)
        return {
            "ok": True,
            "delivered": False,
            "suppressed": "dedup",
            "tiers": [],
            "findings": findings,
        }

    prompt = prompt or default_resume_prompt(agent, event)
    payload = {
        "schema": "m8shift.runtime.notify.event.v1",
        "agent": agent,
        "event": event,
        "message": message,
        "prompt": prompt,
        "state": state,
        "holder": holder,
        "ts": iso(),
        "source": {"tool": "m8shift-runtime.py", "version": VERSION},
    }
    delivered = []
    skipped = []

    if "stdout" in tiers:
        delivered.append("stdout")
        if not json_output:
            print(f"notify {event} {agent}: {message}")
            if prompt:
                print(f"prompt: {prompt}")

    if "file" in tiers:
        try:
            write_notify_text(notify_prompt_path(agent), prompt + "\n")
            write_notify_json(notify_event_path(agent), payload)
            delivered.append("file")
        except OSError as e:
            findings.append({
                "severity": "warning",
                "check": "runtime.notify_file",
                "message": f"cannot write notification sidecar: {e}; degraded to stdout",
            })

    if "bell" in tiers:
        if os.environ.get("CI") or not sys.stdout.isatty():
            skipped.append("bell")
        else:
            sys.stdout.write("\a")
            sys.stdout.flush()
            delivered.append("bell")

    if "os" in tiers:
        if os.environ.get("CI"):
            skipped.append("os")
        else:
            argv, preset = os_notify_argv(config.get("os_preset", "auto"), event, message)
            if argv and run_argv(argv, "os", findings):
                delivered.append(f"os:{preset}")

    if "hook" in tiers:
        if os.environ.get("CI"):
            skipped.append("hook")
        elif config.get("hook"):
            argv = render_hook_argv(config["hook"], agent=agent, event=event, state=state)
            if run_argv(argv, "hook", findings):
                delivered.append("hook")
        else:
            findings.append({
                "severity": "warning",
                "check": "runtime.notify_hook",
                "message": "hook tier enabled but no hook argv configured",
            })

    if delivered:
        append_notify_log(runtime_event(
            "notify.delivered",
            agent=agent,
            payload={
                "agent": agent,
                "event": event,
                "message": message,
                "prompt": prompt,
                "state": state,
                "holder": holder,
                "tiers": delivered,
                "skipped": skipped,
                "findings": findings,
            },
        ), findings)
    return {
        "ok": True,
        "delivered": bool(delivered),
        "suppressed": "",
        "tiers": delivered,
        "skipped": skipped,
        "findings": findings,
        "event": payload,
    }


def emit_notification_nonfatal(*args, **kwargs):
    """Listener-loop boundary: no notification backend/config failure is fatal."""
    try:
        return emit_notification(*args, **kwargs)
    except Exception as e:  # noqa: BLE001 - notification is advisory by contract
        return {
            "ok": False,
            "delivered": False,
            "suppressed": "",
            "tiers": [],
            "skipped": [],
            "findings": [{
                "severity": "warning",
                "check": "runtime.notify_internal",
                "message": f"notification failed without stopping listener: {e}",
            }],
        }


def validate_session_id(session_id):
    if not SESSION_RE.fullmatch(session_id):
        sys.exit("m8shift-runtime: unsafe --session value")
    return session_id


def validate_run_id(run_id):
    if (not SESSION_RE.fullmatch(run_id)
            or run_id in {".", ".."}
            or "/" in run_id
            or "\\" in run_id
            or ":" in run_id):
        sys.exit("m8shift-runtime: unsafe run id")
    return run_id


def load_status(core):
    text = core.load_or_die()
    lk = core.get_lock(text)
    return text, lk


def safe_relay_snapshot():
    try:
        core = load_core()
        _, lk = load_status(core)
    except (SystemExit, Exception):
        return {}
    return {
        "state": lk.get("state", ""),
        "holder": lk.get("holder", ""),
        "turn": lk.get("turn", ""),
    }


def runtime_event(event_type, *, agent="", session_id="", run_id="", idempotency_key="",
                  payload=None, **legacy_fields):
    row = {
        "schema": RUNTIME_EVENT_SCHEMA,
        "type": event_type,
        "ts": iso(),
        "source": {"tool": "m8shift-runtime.py", "version": VERSION},
        "relay": safe_relay_snapshot(),
        "idempotency_key": idempotency_key or "",
        "payload": payload or {},
    }
    if agent:
        row["agent"] = agent
    if session_id:
        row["session_id"] = session_id
    if run_id:
        row["run_id"] = run_id
    row.update({k: v for k, v in legacy_fields.items() if v is not None})
    return row


def validate_agent(core, agent):
    load_status(core)  # sets the active roster in the imported core module
    return core.need_agent(agent)


def pid_alive(pid):
    if not isinstance(pid, int) or pid <= 0:
        return False
    try:
        os.kill(pid, 0)
        return True
    except PermissionError:
        return True
    except OSError:
        return False


def parse_utc(value):
    if not value:
        return None
    try:
        return dt.datetime.strptime(value, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=dt.timezone.utc)
    except ValueError:
        return None


def fresh_presence(row, stale_after):
    last = parse_utc(row.get("last_seen", ""))
    if not last:
        return False
    if (now() - last).total_seconds() > stale_after:
        return False
    pid = row.get("pid")
    return pid_alive(pid) or not isinstance(pid, int)


def producer_evidence(listener, presence, usage_watch, *, now_utc=None,
                      stale_after_seconds=ATTENTION_STALE_AFTER_SECONDS):
    """Classify local producer evidence without granting relay authority.

    The inputs are already-read sidecars so this function is deterministic and
    testable.  Residency, notification, and invocation stay distinct: a live
    notify-only listener is a notifier, never an invoker; a foreground UI or
    usage watcher only proves a currently blocked local process.
    """
    now_utc = now_utc or dt.datetime.now(dt.timezone.utc)
    observation = listener
    if isinstance(listener, dict) and "sidecar_valid" not in listener:
        resident = listener.get("process_resident") is True
        observation = {
            "pid_status": "alive" if resident else "dead",
            "process_resident": resident,
            "sidecar_valid": True,
            "generation_matches": True,
            "phase": ("polling" if (listener.get("can_invoke_agent") or
                                      listener.get("can_notify")) else ""),
            "notify_only": bool(listener.get("can_notify") and
                                not listener.get("can_invoke_agent")),
        }
    if isinstance(presence, dict) and isinstance(presence.get("pid"), int):
        presence = dict(presence, process_resident=pid_alive(presence.get("pid")))
    if isinstance(usage_watch, dict) and isinstance(usage_watch.get("pid"), int):
        usage_watch = dict(usage_watch,
                           process_resident=pid_alive(usage_watch.get("pid")))
    if (isinstance(usage_watch, dict)
            and usage_watch.get("schema") != USAGE_WATCH_SCHEMA):
        usage_watch = {}
    row = load_core().listener_snapshot(
        "", "", observation, presence, usage_watch,
        now_utc=now_utc, stale_after_seconds=stale_after_seconds)
    return {"coverage": row["coverage"], "source": row["source"],
            "fresh": row["coverage"] in ("invoker", "notifier", "foreground_watch"),
            "lifecycle": row["lifecycle"], "cause": row.get("cause", "")}


def relay_attention(state, since, evidence, *, now_utc=None,
                    stale_after_seconds=ATTENTION_STALE_AFTER_SECONDS):
    """Advisory attention verdict with strict-``>`` threshold semantics."""
    row = load_core().listener_snapshot(
        state, since, {}, {}, {}, evidence=evidence,
        now_utc=now_utc or dt.datetime.now(dt.timezone.utc),
        stale_after_seconds=stale_after_seconds)
    return {"verdict": row["attention"], "age_seconds": row["age_seconds"],
            "threshold_seconds": row["threshold_seconds"],
            "coverage": row["coverage"], "cause": row.get("cause", "")}


def usage_watch_path(agent):
    return os.path.join(USAGE_WATCHERS_DIR, "%s.json" % agent)


def usage_watch_lock_path(agent):
    return os.path.join(USAGE_WATCHERS_DIR, ".%s.lock" % agent)


def read_usage_watch(agent):
    doc, err = read_json_diagnostic(usage_watch_path(agent), {})
    return (doc if isinstance(doc, dict) else {}), err


def write_usage_watch(agent, *, mode, interval, started, phase,
                      last_tick="", last_success="", pid=None, lease_id="",
                      consecutive_unknown=0, total_ticks=0, successful_ticks=0,
                      tick_timeout=USAGE_WATCH_PROBE_TIMEOUT_S,
                      process_start_ref="", desired_state="running"):
    os.makedirs(USAGE_WATCHERS_DIR, exist_ok=True)
    actual_pid = os.getpid() if pid is None else pid
    doc = {"schema": USAGE_WATCH_SCHEMA, "kind": "usage_watch", "agent": agent,
           "pid": actual_pid,
           "process_start_ref": (process_start_ref
                                 or fleet_process_start_ref(actual_pid)),
           "lease_id": lease_id, "mode": mode, "interval": interval,
           "desired_state": desired_state,
           "started": started, "last_tick": last_tick,
           "last_success": last_success, "phase": phase,
           "tick_timeout": tick_timeout,
           "consecutive_unknown": consecutive_unknown,
           "total_ticks": total_ticks, "successful_ticks": successful_ticks,
           "success_rate": (successful_ticks / total_ticks if total_ticks else None)}
    atomic_write_json(usage_watch_path(agent), doc)
    return doc


def acquire_usage_watch_lock(agent):
    """Serialize one agent's registry transaction with an O_EXCL token."""
    os.makedirs(USAGE_WATCHERS_DIR, exist_ok=True)
    path = usage_watch_lock_path(agent)
    reject_symlinked_runtime_path(path, ValueError)
    token = uuid.uuid4().hex
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL
    if hasattr(os, "O_NOFOLLOW"):
        flags |= os.O_NOFOLLOW
    deadline = time.monotonic() + 2.0
    while True:
        try:
            fd = os.open(path, flags, 0o600)
        except FileExistsError:
            lock, err = read_json_diagnostic(path, {})
            owner = lock.get("pid") if not err else None
            expected_start = lock.get("process_start_ref", "") if not err else ""
            current_start = fleet_process_start_ref(owner) \
                if isinstance(owner, int) and pid_alive(owner) else ""
            stale = not isinstance(owner, int) or not pid_alive(owner)
            if expected_start and current_start and current_start != expected_start:
                stale = True
            elif not expected_start and isinstance(owner, int) and pid_alive(owner):
                stale = not runtime_process_matches(owner)
            if not err and stale:
                try:
                    os.unlink(path)
                except OSError:
                    pass
                continue
            if time.monotonic() >= deadline:
                raise ValueError("usage watcher registry transaction is busy")
            time.sleep(0.02)
            continue
        try:
            opened = os.fstat(fd)
            current = os.stat(path, follow_symlinks=False)
            if (opened.st_dev, opened.st_ino) != (current.st_dev, current.st_ino):
                os.close(fd)
                continue
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                json.dump({"pid": os.getpid(), "token": token,
                           "process_start_ref": fleet_process_start_ref(os.getpid()),
                           "created_at": iso()}, fh,
                          ensure_ascii=False, sort_keys=True)
                fh.write("\n")
                fh.flush()
                os.fsync(fh.fileno())
                opened = os.fstat(fh.fileno())
                current = os.stat(path, follow_symlinks=False)
                if (opened.st_dev, opened.st_ino) != (current.st_dev, current.st_ino):
                    continue
            return token
        except OSError:
            try:
                os.close(fd)
            except OSError:
                pass
            if time.monotonic() >= deadline:
                raise ValueError("usage watcher registry transaction is busy")


def release_usage_watch_lock(agent, token):
    path = usage_watch_lock_path(agent)
    reject_symlinked_runtime_path(path, ValueError)
    doc, err = read_json_diagnostic(path, {})
    if not err and doc.get("token") == token:
        try:
            os.unlink(path)
        except OSError:
            pass


def usage_watch_health(watch, *, now_utc=None, pid_probe=pid_alive,
                       unknown_limit=USAGE_WATCH_UNKNOWN_LIMIT):
    """Pure lifecycle/read-health classifier used by start and reconcile."""
    now_utc = now_utc or now()
    if not isinstance(watch, dict) or watch.get("schema") != USAGE_WATCH_SCHEMA:
        return {"status": "invalid", "finding": "registry is missing or malformed"}
    phase = watch.get("phase")
    pid = watch.get("pid")
    alive = isinstance(pid, int) and not isinstance(pid, bool) and pid_probe(pid)
    if phase == "stopped":
        return {"status": "stopped", "finding": "watcher is intentionally stopped"}
    if not alive:
        return {"status": "dead", "finding": "registered watcher pid is dead"}
    if phase == "running" and not watch.get("lease_id"):
        return {"status": "legacy",
                "finding": "live pre-lease watcher must be stopped before adoption"}
    expected_start = watch.get("process_start_ref")
    if isinstance(expected_start, str) and expected_start:
        current_start = fleet_process_start_ref(pid)
        if current_start and current_start != expected_start:
            return {"status": "dead",
                    "finding": "registered watcher pid was reused by another process"}
        if not current_start:
            return {"status": "invalid",
                    "finding": "registered watcher process identity is unverifiable"}
    interval = watch.get("interval")
    interval = float(interval) if isinstance(interval, (int, float)) \
        and not isinstance(interval, bool) and interval > 0 else 60.0
    last_tick = parse_utc(watch.get("last_tick", ""))
    started = parse_utc(watch.get("started", ""))
    if not last_tick and phase == "starting" and started:
        age = max(0.0, (now_utc - started).total_seconds())
        if age <= USAGE_WATCH_START_GRACE_S:
            return {"status": "healthy", "finding": "watcher is starting"}
    stale_after = max(USAGE_WATCH_START_GRACE_S, interval * 2.0)
    tick_age = ((now_utc - last_tick).total_seconds() if last_tick else None)
    if tick_age is None or tick_age > stale_after:
        return {"status": "stale", "finding": "watcher pid is alive but ticks are stale",
                "tick_age_seconds": tick_age, "stale_after_seconds": stale_after}
    unknown = watch.get("consecutive_unknown", 0)
    if isinstance(unknown, int) and not isinstance(unknown, bool) \
            and unknown >= unknown_limit:
        return {"status": "degraded",
                "finding": "%d consecutive adapter reads were unknown" % unknown,
                "tick_age_seconds": tick_age}
    return {"status": "healthy", "finding": "ticks and adapter reads are healthy",
            "tick_age_seconds": tick_age}


def usage_watch_start_decision(watch, *, replace=False, pid_probe=pid_alive):
    health = usage_watch_health(watch, pid_probe=pid_probe)
    pid = watch.get("pid") if isinstance(watch, dict) else None
    if health["status"] == "invalid" and isinstance(pid, int) and pid_probe(pid):
        return {"allowed": False, "action": "investigate", "health": health}
    if health["status"] in ("healthy", "stale", "degraded", "legacy"):
        if replace:
            return {"allowed": True, "action": "replace", "health": health}
        return {"allowed": False, "action": "refuse_live", "health": health}
    return {"allowed": True, "action": "start", "health": health}


def usage_watch_reconcile_decision(watch, *, probe_ok=False, now_utc=None,
                                   pid_probe=pid_alive):
    health = usage_watch_health(watch, now_utc=now_utc, pid_probe=pid_probe)
    status = health["status"]
    desired = watch.get("desired_state") if isinstance(watch, dict) else None
    if desired == "stopped" or (status == "stopped" and desired is None):
        return {"action": "keep_stopped", "health": health}
    if status in ("dead", "stopped"):
        return {"action": "start", "health": health}
    if status == "legacy":
        return {"action": "recycle", "health": health}
    if status in ("stale", "degraded"):
        decision = {"action": "recycle" if probe_ok else "investigate",
                    "health": health}
        if not probe_ok:
            decision["finding_check"] = "usage.watch_probe_failed"
        return decision
    return {"action": "keep" if status == "healthy" else "investigate",
            "health": health}


def process_argv(pid):
    """Return a live process argv when the host exposes it, else an empty list."""
    if not isinstance(pid, int) or isinstance(pid, bool) or pid <= 0:
        return []
    if sys.platform.startswith("linux"):
        try:
            with open("/proc/%d/cmdline" % pid, "rb") as fh:
                return [part.decode("utf-8", "surrogateescape")
                        for part in fh.read().split(b"\0") if part]
        except OSError:
            return []
    if os.name == "nt":  # pragma: no cover - fail closed without /proc
        return []
    try:
        result = subprocess.run(
            ["ps", "-o", "command=", "-p", str(pid)], capture_output=True,
            text=True, timeout=5)
    except (OSError, subprocess.TimeoutExpired):
        return []
    command = " ".join((result.stdout or "").split())
    if result.returncode != 0 or not command:
        return []
    try:
        return shlex.split(command)
    except ValueError:
        return []


def process_cwd(pid):
    """Return a process cwd where available, for resolving relative argv paths."""
    if sys.platform.startswith("linux"):
        try:
            return os.readlink("/proc/%d/cwd" % pid)
        except OSError:
            return ""
    if os.name == "nt":  # pragma: no cover - fail closed without /proc
        return ""
    try:
        result = subprocess.run(
            ["lsof", "-a", "-p", str(pid), "-d", "cwd", "-Fn"],
            capture_output=True, text=True, timeout=5)
    except (OSError, subprocess.TimeoutExpired):
        return ""
    if result.returncode == 0:
        for line in (result.stdout or "").splitlines():
            if line.startswith("n") and len(line) > 1:
                return line[1:]
    return ""


def process_arg_matches_self(pid, arg):
    if not isinstance(arg, str) or not arg:
        return False
    if os.path.isabs(arg):
        return os.path.abspath(arg) == SELF_PATH
    cwd = process_cwd(pid)
    return bool(cwd and os.path.abspath(os.path.join(cwd, arg)) == SELF_PATH)


def runtime_process_matches(pid):
    """Fail-closed check that pid still runs this runtime companion."""
    argv = process_argv(pid)
    if not argv:
        return False
    return any(process_arg_matches_self(pid, arg) for arg in argv)


def usage_watch_process_matches(pid):
    """Fail-closed legacy identity check before signalling a watcher."""
    argv = process_argv(pid)
    if not argv:
        return False
    try:
        script_index = next(index for index, arg in enumerate(argv)
                            if process_arg_matches_self(pid, arg))
    except StopIteration:
        return False
    return any(argv[index:index + 2] == ["usage", "watch"]
               for index in range(script_index + 1, len(argv) - 1))


def usage_watch_terminate(pid, process_start_ref=""):
    """Signal one watcher group; lease replacement prevents stale final writes.

    A foreground watch can become a zombie owned by its invoking shell/test parent;
    signal-0 still reports that zombie until its parent reaps it, so successful
    signal delivery (followed by a bounded KILL) is the portable stop boundary.
    """
    if not isinstance(pid, int) or isinstance(pid, bool) or pid <= 0:
        return True
    if process_start_ref:
        current_start = fleet_process_start_ref(pid)
        if not current_start or current_start != process_start_ref:
            return False
    elif not usage_watch_process_matches(pid):
        return False
    if os.name == "nt":  # pragma: no cover - Windows-only process control
        try:
            result = subprocess.run(
                ["taskkill", "/PID", str(pid), "/T", "/F"], capture_output=True,
                text=True, timeout=30)
        except (OSError, subprocess.TimeoutExpired):
            return False
        return result.returncode == 0 or not listener_pid_alive(pid)
    sent = _posix_signal_group_or_pid(pid, signal.SIGTERM)
    deadline = time.monotonic() + USAGE_WATCH_STOP_GRACE_S
    while time.monotonic() < deadline:
        if not listener_pid_alive(pid):
            return True
        time.sleep(0.05)
    _posix_signal_group_or_pid(pid, signal.SIGKILL)
    return sent


def usage_watch_child_argv(agent, watch, lease_id):
    argv = [sys.executable, SELF_PATH, "usage", "watch", "--agent", agent,
            "--interval", str(watch.get("interval", USAGE_WATCH_INTERVAL_DEFAULT_S)),
            "--tick-timeout", str(watch.get("tick_timeout",
                                              USAGE_WATCH_PROBE_TIMEOUT_S)),
            "--warn-threshold", str(watch.get("warn_threshold",
                                                USAGE_WARN_THRESHOLD_DEFAULT)),
            "--limit-threshold", str(watch.get("limit_threshold",
                                                 USAGE_LIMIT_THRESHOLD_DEFAULT)),
            "--stale-after-minutes", str(watch.get(
                "stale_after_minutes", USAGE_STALE_AFTER_MINUTES_DEFAULT)),
        "--managed-lease", lease_id]
    if watch.get("mode") == "apply":
        argv.append("--apply")
    return argv


def spawn_usage_watch(agent, watch):
    """Spawn one detached watcher and publish its pid before releasing the lock."""
    lease_id = uuid.uuid4().hex
    os.makedirs(USAGE_WATCHERS_DIR, exist_ok=True)
    log_path = os.path.join(USAGE_WATCHERS_DIR, "%s.log" % agent)
    popen_kwargs = {"cwd": HERE, "stdin": subprocess.DEVNULL}
    if os.name == "nt":  # pragma: no cover - Windows-only process control
        popen_kwargs["creationflags"] = (
            getattr(subprocess, "DETACHED_PROCESS", 0x00000008)
            | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0x00000200)
            | getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000))
    else:
        popen_kwargs["start_new_session"] = True
    with open(log_path, "ab") as log_fh:
        popen_kwargs["stdout"] = log_fh
        popen_kwargs["stderr"] = log_fh
        proc = subprocess.Popen(usage_watch_child_argv(agent, watch, lease_id),
                                **popen_kwargs)
    row = write_usage_watch(
        agent, mode=watch.get("mode", "advisory"),
        interval=watch.get("interval", USAGE_WATCH_INTERVAL_DEFAULT_S),
        started=iso(), phase="starting", pid=proc.pid, lease_id=lease_id,
        tick_timeout=watch.get("tick_timeout", USAGE_WATCH_PROBE_TIMEOUT_S),
        process_start_ref=fleet_process_start_ref(proc.pid))
    row.update({
        "warn_threshold": watch.get("warn_threshold", USAGE_WARN_THRESHOLD_DEFAULT),
        "limit_threshold": watch.get("limit_threshold", USAGE_LIMIT_THRESHOLD_DEFAULT),
        "stale_after_minutes": watch.get("stale_after_minutes",
                                            USAGE_STALE_AFTER_MINUTES_DEFAULT),
    })
    atomic_write_json(usage_watch_path(agent), row)
    return row


def runtime_attention(status, agent, stale_after_seconds=ATTENTION_STALE_AFTER_SECONDS,
                      now_utc=None):
    """Read bounded sidecars and apply the shared pure producer/attention rules."""
    exists, pid, pid_generation = read_listener_identity(agent)
    state_doc, state_err = read_json_diagnostic(listener_paths(agent)["state"], {})
    # Match the core attention classifier: unverifiable advisory evidence does
    # not prove coverage. Both passive and lifecycle probes treat EPERM as
    # resident because signal-0 permission denial still proves process presence.
    alive = bool(pid and pid_alive(pid))
    generation_matches = load_core().listener_generation_matches(
        alive, pid_generation, state_doc, pid)
    listener_problem = state_err or (
        "resident listener has missing/empty state" if alive and not state_doc else "")
    listener = {
        "pid_status": "alive" if alive else "stale" if exists else "dead",
        "process_resident": alive,
        "sidecar_valid": bool(state_doc) and not bool(listener_problem),
        "generation_matches": generation_matches,
        "phase": state_doc.get("phase", "") if isinstance(state_doc, dict) else "",
        "notify_only": bool(state_doc.get("notify_only")) if isinstance(state_doc, dict) else False,
        "reason": state_doc.get("reason", "") if isinstance(state_doc, dict) else "",
    }
    presence_doc, presence_err = read_json_diagnostic(PRESENCE, {})
    presence = presence_doc.get(agent) if isinstance(presence_doc, dict) else presence_doc
    watch, watch_err = read_usage_watch(agent)
    if isinstance(presence, dict) and isinstance(presence.get("pid"), int):
        presence = dict(presence, process_resident=pid_alive(presence.get("pid")))
    if isinstance(watch, dict) and isinstance(watch.get("pid"), int):
        watch = dict(watch, process_resident=pid_alive(watch.get("pid")))
    if isinstance(watch, dict) and watch.get("schema") != USAGE_WATCH_SCHEMA:
        watch = {}
    row = load_core().listener_snapshot(
        status.get("state", ""), status.get("since", ""), listener,
        presence if not presence_err else presence_err,
        watch if not watch_err else watch_err,
        now_utc=now_utc or dt.datetime.now(dt.timezone.utc),
        stale_after_seconds=stale_after_seconds)
    evidence = {"coverage": row["coverage"], "source": row["source"],
                "fresh": row["coverage"] in ("invoker", "notifier", "foreground_watch"),
                "lifecycle": row["lifecycle"], "cause": row.get("cause", "")}
    attention = {"verdict": row["attention"], "age_seconds": row["age_seconds"],
                 "threshold_seconds": row["threshold_seconds"],
                 "coverage": row["coverage"], "cause": row.get("cause", "")}
    return {"producer": evidence, "attention": attention,
            "sidecar_errors": [e for e in (listener_problem, presence_err, watch_err) if e]}


def maybe_notify_stranded(status, stale_after_seconds=ATTENTION_STALE_AFTER_SECONDS):
    """Emit through configured local tiers when an observed awaiting lane strands.

    This is called only by an already-running listener poll loop.  With no local
    producer there is intentionally nobody to deliver a notification; status and
    doctor still surface the structured verdict for the next observer.
    """
    state = status.get("state", "") if isinstance(status, dict) else ""
    if not state.startswith("AWAITING_"):
        return None
    agent = state[len("AWAITING_"):].lower()
    verdict = runtime_attention(status, agent, stale_after_seconds)
    attention = verdict["attention"]
    attention_verdict = attention.get("verdict")
    cause = attention.get("cause", "")
    if attention_verdict == "operator_action_required":
        # The listener loop already emits the environment-blocked notification
        # at the transition that persists this cause.  Do not send it twice from
        # the observer path; other resident halts still need an operator alert.
        if cause.startswith("environment_blocked:"):
            return None
        return emit_notification_nonfatal(
            agent, "blocked",
            "%s has a resident halted listener; operator action is required (%s)" % (
                state, cause or "listener_halted"),
            state=state, holder=status.get("holder", ""))
    if attention_verdict != "stranded":
        return None
    return emit_notification_nonfatal(
        agent, "stranded",
        "%s has no fresh wake-up producer after %ss; human reactivation is required" % (
            state, verdict["attention"].get("age_seconds")),
        state=state, holder=status.get("holder", ""))


def relay_runtime_state(lk, agent):
    st = lk.get("state", "")
    if st in ("IDLE", f"AWAITING_{agent.upper()}"):
        return "blocked"
    if st == f"WORKING_{agent.upper()}":
        return "working"
    if st == "DONE":
        return "stale"
    return "waiting"


def iso_from_dt(value):
    return value.strftime("%Y-%m-%dT%H:%M:%SZ") if value else ""


def latest_runtime_activity(agent, run_id):
    findings = []
    latest = None
    for path in (RUNS, PROGRESS):
        rows, err = read_jsonl_diagnostic(path)
        if err:
            findings.append({"severity": "warning", "check": "runtime.jsonl", "message": err})
            continue
        for row in rows:
            if row.get("agent") != agent:
                continue
            if run_id and row.get("run_id") != run_id:
                continue
            ts = parse_utc(row.get("ts", ""))
            if ts and (latest is None or ts > latest):
                latest = ts
    return latest, findings


def no_progress_hint(agent, run_id):
    target = f"{agent}/{run_id}" if run_id else agent
    return (
        f"Record progress for {target}, inspect status-runtime/doctor, or ask the "
        "operator for a handoff decision; no automatic force recovery is performed."
    )


def no_progress_finding(agent, row):
    status = row.get("no_progress_status")
    if status not in {"warning", "blocked"}:
        return None
    severity = "error" if status == "blocked" else "warning"
    return {
        "severity": severity,
        "check": "runtime.no_progress",
        "message": (
            f"{agent} runtime has no progress for "
            f"{row.get('no_progress_elapsed_seconds', 0)}s"
        ),
        "hint": row.get("no_progress_hint", ""),
    }


def safe_int(value, default=0):
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def bytes_len(text):
    return len((text or "").encode("utf-8"))


def latest_headroom_checkpoint(session_id):
    rows, err = read_jsonl_diagnostic(RUNS)
    if err:
        return None, {"severity": "warning", "check": "runtime.jsonl", "message": err}
    best = None
    for row in rows:
        event = row.get("event") or row.get("type")
        if event != "headroom.checkpoint":
            continue
        payload = row.get("payload") if isinstance(row.get("payload"), dict) else {}
        row_session = row.get("session_id") or payload.get("session_id")
        if session_id and row_session and row_session != session_id:
            continue
        turn = safe_int(payload.get("turn", row.get("turn", 0)), 0)
        ts = parse_utc(row.get("ts", ""))
        candidate = {
            "turn": turn,
            "ts": row.get("ts", ""),
            "path": payload.get("path", row.get("path", "")),
        }
        if best is None:
            best = candidate
            continue
        best_ts = parse_utc(best.get("ts", ""))
        if turn > best.get("turn", 0) or (turn == best.get("turn", 0) and ts and (not best_ts or ts > best_ts)):
            best = candidate
    return best, None


def runtime_ledgers_bytes():
    total = 0
    for path in runtime_ledger_paths():
        try:
            total += os.path.getsize(path)
        except OSError:
            continue
    return total


def headroom_status_from_signals(warnings, highs, harness_status=""):
    if harness_status == "high" or highs:
        return "high"
    if harness_status == "warning" or warnings:
        return "warning"
    return "ok"


def headroom_next_action(status):
    if status == "high":
        return "checkpoint + pause recommended before more implementation"
    if status == "warning":
        return "write a checkpoint soon; pause if no immediate safe handoff exists"
    return "continue; checkpoint optional"


def compute_headroom(agent="", *, warn_turns=None, warn_body_bytes=None,
                     warn_relay_bytes=None, high_turns=None, high_relay_bytes=None,
                     harness_status="", harness_reason=""):
    core = load_core()
    if agent:
        validate_agent(core, agent)
    text, lk = load_status(core)
    turns = core.parse_turns(text)
    current_turn = safe_int(lk.get("turn", ""), max([t["n"] for t in turns], default=0))
    session_id = lk.get("session", "")
    checkpoint, checkpoint_finding = latest_headroom_checkpoint(session_id)
    checkpoint_turn = safe_int((checkpoint or {}).get("turn", 0), 0)
    turns_since_checkpoint = max(0, current_turn - checkpoint_turn)
    body_sizes = [bytes_len(t.get("body", "")) for t in turns]
    max_body_bytes = max(body_sizes, default=0)
    last_body_bytes = body_sizes[-1] if body_sizes else 0
    relay_bytes = bytes_len(text)
    runtime_bytes = runtime_ledgers_bytes()

    warn_turns = HEADROOM_DEFAULTS["warn_after_turns_since_checkpoint"] if warn_turns is None else warn_turns
    warn_body_bytes = HEADROOM_DEFAULTS["warn_after_handoff_body_bytes"] if warn_body_bytes is None else warn_body_bytes
    warn_relay_bytes = HEADROOM_DEFAULTS["warn_after_relay_bytes"] if warn_relay_bytes is None else warn_relay_bytes
    high_turns = HEADROOM_DEFAULTS["pause_recommendation_after_turns_since_checkpoint"] if high_turns is None else high_turns
    high_relay_bytes = HEADROOM_DEFAULTS["pause_recommendation_after_relay_bytes"] if high_relay_bytes is None else high_relay_bytes

    warnings = []
    highs = []
    if high_turns and turns_since_checkpoint >= high_turns:
        highs.append(f"{turns_since_checkpoint} turns since checkpoint")
    elif warn_turns and turns_since_checkpoint >= warn_turns:
        warnings.append(f"{turns_since_checkpoint} turns since checkpoint")
    if high_relay_bytes and relay_bytes >= high_relay_bytes:
        highs.append(f"relay is {relay_bytes} bytes")
    elif warn_relay_bytes and relay_bytes >= warn_relay_bytes:
        warnings.append(f"relay is {relay_bytes} bytes")
    if warn_body_bytes and max_body_bytes >= warn_body_bytes:
        warnings.append(f"largest handoff body is {max_body_bytes} bytes")
    if harness_status and harness_reason:
        (highs if harness_status == "high" else warnings).append(harness_reason)

    status = headroom_status_from_signals(warnings, highs, harness_status=harness_status)
    findings = [checkpoint_finding] if checkpoint_finding else []
    payload = {
        "status": status,
        "reasons": highs + warnings,
        "next": headroom_next_action(status),
        "metrics": {
            "turn": current_turn,
            "turns_total": len(turns),
            "turns_since_checkpoint": turns_since_checkpoint,
            "relay_bytes": relay_bytes,
            "runtime_ledger_bytes": runtime_bytes,
            "last_handoff_body_bytes": last_body_bytes,
            "max_handoff_body_bytes": max_body_bytes,
        },
        "thresholds": {
            "warn_after_turns_since_checkpoint": warn_turns,
            "warn_after_handoff_body_bytes": warn_body_bytes,
            "warn_after_relay_bytes": warn_relay_bytes,
            "pause_recommendation_after_turns_since_checkpoint": high_turns,
            "pause_recommendation_after_relay_bytes": high_relay_bytes,
        },
        "checkpoint": checkpoint or {},
        "relay": {"state": lk.get("state", ""), "holder": lk.get("holder", ""), "session": session_id},
        "agent": agent,
        "runtime_findings": findings,
        "runtime_version": VERSION,
    }
    return payload


def headroom_finding(headroom):
    status = headroom.get("status")
    if status not in {"warning", "high"}:
        return None
    severity = "error" if status == "high" else "warning"
    reasons = "; ".join(headroom.get("reasons") or ["headroom risk"])
    return {
        "severity": severity,
        "check": "runtime.headroom",
        "message": reasons,
        "hint": headroom.get("next", ""),
    }


def headroom_checkpoint_path(session_id, turn):
    safe_session = re.sub(r"[^A-Za-z0-9_.:@-]+", "-", session_id or "current").strip("-") or "current"
    name = f"headroom-{safe_session}-turn-{turn}-{uuid.uuid4().hex[:8]}.md"
    return os.path.join(".m8shift", "runs", name).replace(os.sep, "/")


def write_headroom_checkpoint(agent, headroom, reason):
    ensure_runtime_dirs()
    session_id = headroom.get("relay", {}).get("session", "")
    turn = headroom.get("metrics", {}).get("turn", 0)
    rel = headroom_checkpoint_path(session_id, turn)
    result = subprocess.run(
        [sys.executable, CORE_PATH, "session", "report", "current", "--write", "--output", rel],
        cwd=HERE,
        capture_output=True,
        text=True,
    )
    if result.returncode != 0:
        raise RuntimeError((result.stderr or result.stdout).strip())
    run_id = f"headroom-{uuid.uuid4().hex[:8]}"
    row = runtime_event(
        "headroom.checkpoint",
        agent=agent,
        session_id=session_id,
        run_id=run_id,
        payload={
            "path": rel,
            "turn": turn,
            "reason": reason,
            "session_id": session_id,
            "headroom_status": headroom.get("status"),
            "metrics": headroom.get("metrics", {}),
        },
        event="headroom.checkpoint",
        path=rel,
        turn=turn,
        reason=reason,
    )
    append_jsonl(RUNS, row)
    return rel


def evaluate_no_progress(agent, run_id, previous, warn_after=0, block_after=0):
    fields = {}
    if not warn_after and not block_after:
        return fields, []
    latest, findings = latest_runtime_activity(agent, run_id)
    latest_iso = iso_from_dt(latest)

    current = now()
    previous_activity = previous.get("last_activity_at", "") if isinstance(previous, dict) else ""
    if latest_iso and latest_iso != previous_activity:
        since = iso_from_dt(current)
    elif isinstance(previous, dict) and previous.get("no_progress_since"):
        since = previous["no_progress_since"]
    else:
        since = iso_from_dt(current)
    since_dt = parse_utc(since) or current
    elapsed = max(0, int((current - since_dt).total_seconds()))
    status = "ok"
    if block_after and elapsed >= block_after:
        status = "blocked"
    elif warn_after and elapsed >= warn_after:
        status = "warning"
    fields.update({
        "last_activity_at": latest_iso,
        "no_progress_since": since,
        "no_progress_elapsed_seconds": elapsed,
        "no_progress_warn_after_seconds": warn_after,
        "no_progress_block_after_seconds": block_after,
        "no_progress_status": status,
        "no_progress_hint": no_progress_hint(agent, run_id),
    })
    finding = no_progress_finding(agent, fields)
    if finding:
        findings.append(finding)
    return fields, findings


def update_presence(core, agent, session_id, mode, state, run_id="", stale_after=300,
                    takeover_stale=False, no_progress_warn_after=0, no_progress_block_after=0):
    validate_agent(core, agent)
    presence = read_json(PRESENCE, {})
    existing = presence.get(agent)
    findings = []
    takeover_from = ""
    if existing and existing.get("session_id") != session_id:
        owner = existing.get("session_id") or "<unknown>"
        is_fresh = fresh_presence(existing, stale_after)
        if not takeover_stale:
            sys.exit(
                f"m8shift-runtime: lane {agent!r} is already owned by session "
                f"{owner!r}; rerun with --takeover-stale only after it is stale"
            )
        if is_fresh:
            sys.exit(
                f"m8shift-runtime: lane {agent!r} is still fresh for session "
                f"{owner!r}; takeover refused"
            )
        takeover_from = owner
    _, lk = load_status(core)
    row = {
        "schema": PRESENCE_SCHEMA,
        "session_id": session_id,
        "run_id": run_id,
        "mode": mode,
        "state": state,
        "stale_after_seconds": stale_after,
        "relay_state": lk.get("state", ""),
        "holder": lk.get("holder", ""),
        "turn": lk.get("turn", ""),
        "last_seen": iso(),
        "cwd": HERE,
        "pid": os.getpid(),
        "m8shift_version": getattr(core, "VERSION", ""),
        "runtime_version": VERSION,
    }
    rtk, rtk_finding = declared_rtk_state()
    row["rtk"] = rtk
    if rtk_finding:
        findings.append(rtk_finding)
    if takeover_from:
        row["takeover_from"] = takeover_from
        row["takeover_at"] = row["last_seen"]
    previous = existing if existing and existing.get("session_id") == session_id else {}
    no_progress_fields, no_progress_findings = evaluate_no_progress(
        agent, run_id, previous,
        warn_after=no_progress_warn_after,
        block_after=no_progress_block_after,
    )
    row.update(no_progress_fields)
    findings.extend(no_progress_findings)
    presence[agent] = row
    atomic_write_json(PRESENCE, presence)
    return presence[agent], findings


def listener_managed_instance_env(agent, generation=""):
    """Environment binding one listener process incarnation to core mutations."""
    suffix = (generation or os.environ.get(LISTENER_GENERATION_ENV, "") or
              ("pid-%s" % os.getpid()))
    if not re.fullmatch(r"[A-Za-z0-9_.-]{1,80}", suffix):
        suffix = hashlib.sha256(suffix.encode("utf-8", "surrogateescape")).hexdigest()[:24]
    env = os.environ.copy()
    env["M8SHIFT_INSTANCE"] = "listener-%s-%s" % (agent, suffix)
    env["M8SHIFT_INSTANCE_MODE"] = "managed"
    return env


def reserve_turn_before_launch(agent, instance_env=None):
    """#320 — take the pen BEFORE the expensive work, not after it.

    A listener and an interactive session of the same identity could both take
    charge of one incoming turn: the pen mutex serialises writes but reserved
    nothing while either was still reasoning. Claiming here makes the reservation
    visible in the LOCK, where any other producer already looks. It never forces
    or steals: a refused claim means the work is held elsewhere and this lane
    simply does not launch."""
    result = subprocess.run([sys.executable, CORE_PATH, "claim", agent],
                            cwd=HERE, env=instance_env,
                            capture_output=True, text=True, timeout=30)
    return result.returncode == 0, (result.stderr or result.stdout).strip()


def release_unused_reservation(agent, pre_turn, instance_env=None):
    """Give the pen back when the work we reserved it for did not happen.

    Two independent readings of the reverted first attempt agreed that releasing
    only on a failed LAUNCH was the defect: a failed RUN left the relay
    WORKING_<agent> with nobody working, which broke the explicit `--restart`
    recovery path (it clears the sidecar and can then no longer launch the held
    turn). One release point after the child exits covers run failure, HALT and
    every other non-appending exit.

    Returns True when the pen was returned. Refuses to act on anything but our own
    unadvanced hold: if the turn moved, the provider did append and the pen is no
    longer ours to give back."""
    snapshot = read_relay_lock_fields()
    if not isinstance(snapshot, dict):
        return False
    if snapshot.get("state", "") != f"WORKING_{agent.upper()}":
        return False
    if snapshot.get("holder", "") != agent:
        return False
    if str(snapshot.get("turn", "")) != str(pre_turn):
        return False  # the turn advanced: the provider appended, nothing to undo
    # `unclaim`, not `release`: release HANDS OFF, and measured on a real relay it
    # leaves a turn addressed to claude sitting as AWAITING_CODEX -- the turn
    # changes recipient, which is one of the harms #320 names. unclaim restores the
    # same agent at the same turn and reroutes nothing.
    result = subprocess.run(
        [sys.executable, CORE_PATH, "unclaim", agent,
         "--reason", "listener reservation abandoned: the reserved turn was not authored"],
        cwd=HERE, env=instance_env, capture_output=True, text=True, timeout=30)
    return result.returncode == 0


def run_core_json(*args):
    r = subprocess.run([sys.executable, CORE_PATH, *args], cwd=HERE, capture_output=True, text=True)
    if r.returncode != 0:
        raise RuntimeError((r.stderr or r.stdout).strip())
    return json.loads(r.stdout)


def watch_notification_event(lk, agent, prompt, blocked):
    state = lk.get("state", "")
    if blocked:
        return "blocked"
    if state == "DONE":
        return "done"
    if prompt and state == f"AWAITING_{agent.upper()}":
        return "turn-ready"
    if state.startswith("WORKING_"):
        expires = parse_utc(lk.get("expires", ""))
        if expires and now() > expires:
            return "stale"
    return ""


def cmd_watch(args):
    if args.interval < 1:
        sys.exit("m8shift-runtime: --interval must be >= 1")
    if args.no_progress_warn_after < 0 or args.no_progress_block_after < 0:
        sys.exit("m8shift-runtime: no-progress thresholds must be >= 0")
    if (args.no_progress_warn_after and args.no_progress_block_after
            and args.no_progress_block_after < args.no_progress_warn_after):
        sys.exit("m8shift-runtime: --no-progress-block-after must be >= --no-progress-warn-after")
    core = load_core()
    agent = validate_agent(core, args.agent)
    session_id = validate_session_id(args.session or f"{agent}-{uuid.uuid4().hex[:8]}")
    run_id = args.run or f"{iso().replace('-', '').replace(':', '')}-{agent}-{uuid.uuid4().hex[:6]}"
    while True:
        _, lk = load_status(core)
        state = relay_runtime_state(lk, agent)
        row, findings = update_presence(
            core, agent, session_id, "ui-watch", state,
            run_id=run_id, stale_after=args.stale_after,
            takeover_stale=args.takeover_stale or args.force,
            no_progress_warn_after=args.no_progress_warn_after,
            no_progress_block_after=args.no_progress_block_after,
        )
        prompt = ""
        if lk.get("state") in ("IDLE", f"AWAITING_{agent.upper()}"):
            prompt = f"python3 m8shift.py next {agent}"
        blocked = row.get("no_progress_status") == "blocked"
        notify_result = None
        event = watch_notification_event(lk, agent, prompt, blocked)
        if event and not args.json and not args.no_notify:
            notify_result = emit_notification(
                agent, event,
                row.get("no_progress_hint") if event == "blocked" else (prompt or lk.get("state", "")),
                prompt=prompt,
                state=lk.get("state", ""),
                holder=lk.get("holder", ""),
            )
        if args.json:
            print(json.dumps({
                "presence": row,
                "resume_prompt": prompt,
                "runtime_findings": findings,
            }, ensure_ascii=False, sort_keys=True))
        else:
            print(f"{iso()} {agent} runtime={state} relay={lk.get('state')} holder={lk.get('holder')}")
            if prompt:
                print(f"resume: {prompt}")
            for finding in findings:
                print(f"{finding['severity']} {finding['check']}: {finding['message']}")
                if finding.get("hint"):
                    print(f"hint: {finding['hint']}")
            if notify_result:
                for finding in notify_result.get("findings", []):
                    print(f"{finding['severity']} {finding['check']}: {finding['message']}")
        if blocked:
            return 2
        if args.once:
            return 0
        time.sleep(args.interval)


def cmd_notify(args):
    if args.target == "config":
        return cmd_notify_config(args)
    return cmd_notify_event(args)


def cmd_notify_config(args):
    raw, err = read_json_diagnostic(NOTIFY_CONFIG, {})
    config, findings = normalize_notify_config(raw)
    if err:
        findings.append({
            "severity": "warning",
            "check": "runtime.notify_config",
            "message": f"{os.path.relpath(NOTIFY_CONFIG, HERE)}: {err}",
        })
    changed = False
    if args.enable:
        tiers = split_csv(args.enable)
        unknown = [t for t in tiers if t not in NOTIFY_TIERS]
        if unknown:
            sys.exit(f"m8shift-runtime: unknown notify tier(s): {', '.join(sorted(unknown))}")
        if "stdout" not in tiers:
            tiers.insert(0, "stdout")
        config["tiers"] = tiers
        changed = True
    if args.os_preset:
        config["os_preset"] = args.os_preset
        changed = True
    if args.hook_argv is not None and args.hook_json:
        sys.exit("m8shift-runtime: use either --hook-argv or --hook-json, not both")
    if args.hook_argv is not None:
        if not args.hook_argv:
            sys.exit("m8shift-runtime: --hook-argv requires at least one argv item")
        config["hook"] = args.hook_argv
        changed = True
    if args.hook_json:
        try:
            hook = json.loads(args.hook_json)
        except json.JSONDecodeError as e:
            sys.exit(f"m8shift-runtime: invalid --hook-json: {e}")
        if not isinstance(hook, list) or not all(isinstance(item, str) and item for item in hook):
            sys.exit("m8shift-runtime: --hook-json must be a JSON array of non-empty strings")
        config["hook"] = hook
        changed = True
    if args.dedup_window_seconds is not None:
        if args.dedup_window_seconds < 0:
            sys.exit("m8shift-runtime: --dedup-window-seconds must be >= 0")
        config["dedup_window_seconds"] = args.dedup_window_seconds
        changed = True
    config, post_findings = normalize_notify_config(config)
    findings.extend(post_findings)
    if changed:
        ensure_runtime_dirs()
        atomic_write_json(NOTIFY_CONFIG, config)
        ensure_runtime_gitignore()
    payload = {
        "config": config,
        "config_path": os.path.relpath(NOTIFY_CONFIG, HERE),
        "findings": findings,
        "runtime_version": VERSION,
        "written": changed,
    }
    if args.json:
        print(json.dumps(payload, ensure_ascii=False, sort_keys=True))
        return 0
    print(json.dumps(config, ensure_ascii=False, sort_keys=True, indent=2))
    for finding in findings:
        print(f"{finding['severity']} {finding['check']}: {finding['message']}")
    return 0


def cmd_notify_event(args):
    core = load_core()
    agent = validate_agent(core, args.target)
    if not args.event:
        sys.exit("m8shift-runtime: notify requires --event")
    if args.event not in NOTIFY_EVENTS:
        sys.exit(f"m8shift-runtime: invalid notify event {args.event!r}")
    _, lk = load_status(core)
    prompt = read_prompt_source(args.prompt_file) or default_resume_prompt(agent, args.event)
    message = args.message or prompt or args.event
    result = emit_notification(
        agent, args.event, message,
        prompt=prompt,
        state=lk.get("state", ""),
        holder=lk.get("holder", ""),
        json_output=args.json,
    )
    if args.json:
        print(json.dumps(result, ensure_ascii=False, sort_keys=True))
    else:
        if result.get("suppressed"):
            print(f"notify suppressed: {result['suppressed']}")
        for finding in result.get("findings", []):
            print(f"{finding['severity']} {finding['check']}: {finding['message']}")
    return 0


def _gateway_pairs(values, option, *, digests=False):
    """Parse repeated key=value arguments without retaining unsafe free text."""
    values = values or []
    if len(values) > GATEWAY_MAX_PAIRS_PER_OPTION:
        sys.exit("m8shift-runtime: %s accepts at most %d entries" % (
            option, GATEWAY_MAX_PAIRS_PER_OPTION))
    out = {}
    for item in values:
        if not isinstance(item, str) or "=" not in item:
            sys.exit(f"m8shift-runtime: {option} requires key=value")
        key, value = item.split("=", 1)
        if not GATEWAY_KEY_RE.fullmatch(key):
            sys.exit(f"m8shift-runtime: {option} has an unsafe key")
        if key in out:
            sys.exit(f"m8shift-runtime: duplicate {option} key {key!r}")
        value = value.strip()
        if digests:
            if not GATEWAY_DIGEST_RE.fullmatch(value):
                sys.exit(f"m8shift-runtime: {option} values must be sha256:<64 lowercase hex>")
        else:
            # Refs and forge-local ids are intentionally not URLs, filesystem
            # absolutes, parent traversals, multiline output, or unbounded logs.
            if GATEWAY_USERINFO_RE.search(value):
                sys.exit("m8shift-runtime: %s value must not contain credential "
                         "userinfo" % option)
            value = redact_consult_brief(value)
            if (value != "[REDACTED]" and not GATEWAY_VALUE_RE.fullmatch(value)):
                sys.exit(f"m8shift-runtime: {option} value must be a repo-relative ref or id")
            if (not value or len(value) > 256 or "\n" in value or "\r" in value
                    or "://" in value or os.path.isabs(value)
                    or ".." in value.replace("\\", "/").split("/")):
                sys.exit(f"m8shift-runtime: {option} value must be a bounded repo-relative identifier")
        out[key] = value
    return out


def cmd_gateway_event(args):
    """Append one validated delivery event; never read or mutate relay state."""
    actor = redact_consult_brief(args.actor.strip())
    if not AGENT_RE.fullmatch(actor):
        sys.exit("m8shift-runtime: --actor must be a safe local role or agent id")
    cause = args.cause.strip()
    if args.outcome == "ok":
        if cause:
            sys.exit("m8shift-runtime: --cause is only valid for a non-ok outcome")
    elif not GATEWAY_CAUSE_RE.fullmatch(cause):
        sys.exit("m8shift-runtime: non-ok outcomes require a stable --cause token")
    row = {
        "schema": GATEWAY_EVENT_SCHEMA,
        "ts": iso(),
        "actor": actor,
        "action": args.action,
        "outcome": args.outcome,
        "cause": cause,
        "refs": _gateway_pairs(args.ref, "--ref"),
        "ids": _gateway_pairs(args.id, "--id"),
        "digests": _gateway_pairs(args.digest, "--digest", digests=True),
        "source": {"tool": "m8shift-runtime.py", "version": VERSION},
    }
    encoded = (json.dumps(row, ensure_ascii=False, sort_keys=True) + "\n").encode("utf-8")
    if len(encoded) > GATEWAY_MAX_RECORD_BYTES:
        sys.exit("m8shift-runtime: gateway event exceeds the %d-byte record cap" %
                 GATEWAY_MAX_RECORD_BYTES)
    append_jsonl(GATEWAY, row)
    ensure_runtime_gitignore()
    if args.json:
        print(json.dumps({
            "event": row,
            "ledger": os.path.relpath(GATEWAY, HERE),
        }, ensure_ascii=False, sort_keys=True))
    else:
        print("gateway event recorded: %s %s (%s)" % (
            row["action"], row["outcome"], os.path.relpath(GATEWAY, HERE)))
    return 0


def _gateway_mandate_argv(raw):
    """Return one bounded shell-free argv and its content digest.

    The argv itself is deliberately never persisted: forge comment bodies and local
    command details are not durable authority evidence.  The canonical digest is.
    """
    argv = list(raw or [])
    if argv and argv[0] == "--":
        argv = argv[1:]
    if not argv or len(argv) > GATEWAY_MANDATE_MAX_ARGV:
        raise ValueError("gateway mandate requires 1..%d argv items after --" %
                         GATEWAY_MANDATE_MAX_ARGV)
    total = 0
    for item in argv:
        if not isinstance(item, str) or not item or "\x00" in item:
            raise ValueError("gateway mandate argv items must be non-empty strings")
        size = len(item.encode("utf-8"))
        if size > GATEWAY_MANDATE_MAX_ARG_BYTES:
            raise ValueError("gateway mandate argv item exceeds %d bytes" %
                             GATEWAY_MANDATE_MAX_ARG_BYTES)
        total += size
    if total > GATEWAY_MANDATE_MAX_ARGV_BYTES:
        raise ValueError("gateway mandate argv exceeds %d bytes" %
                         GATEWAY_MANDATE_MAX_ARGV_BYTES)
    # Refuse the credential shapes that would also be unsafe in a process list.
    # Do not use the broad opaque-blob redactor here: exact Git SHAs are legitimate
    # command arguments and are separately bound as targets.
    credential_patterns = CONSULT_SECRET_PATTERNS[:3]
    if any(pattern.search(item) for item in argv for pattern in credential_patterns) \
            or any(GATEWAY_USERINFO_RE.search(item) for item in argv):
        raise ValueError("gateway mandate argv must not contain credential-shaped data")
    digest = "sha256:" + hashlib.sha256(canonical_json_bytes(argv)).hexdigest()
    return argv, digest


def _gateway_mandate_targets(values):
    """Validate exact, inspectable target identifiers without lossy redaction."""
    values = values or []
    if not values or len(values) > GATEWAY_MAX_PAIRS_PER_OPTION:
        raise ValueError("--target requires 1..%d key=value entries" %
                         GATEWAY_MAX_PAIRS_PER_OPTION)
    out = {}
    for item in values:
        if not isinstance(item, str) or "=" not in item:
            raise ValueError("--target requires key=value")
        key, value = item.split("=", 1)
        value = value.strip()
        if not GATEWAY_KEY_RE.fullmatch(key) or key in out:
            raise ValueError("--target keys must be unique safe identifiers")
        is_exact_sha = key in {"commit", "head", "sha", "source"} \
            and GATEWAY_GIT_SHA_RE.fullmatch(value)
        if not is_exact_sha:
            if redact_consult_brief(value) != value:
                raise ValueError("--target values must not contain secret-shaped data")
            if (not GATEWAY_VALUE_RE.fullmatch(value) or "\n" in value or "\r" in value
                    or "://" in value or os.path.isabs(value)
                    or ".." in value.replace("\\", "/").split("/")):
                raise ValueError("--target values must be bounded repo-relative identifiers")
        out[key] = value
    return {key: out[key] for key in sorted(out)}


def _validate_gateway_action_targets(action, targets):
    keys = set(targets)
    sha_keys = keys & {"commit", "head", "sha", "source"}
    ref_keys = keys & {"branch", "ref"}
    if action == "push":
        if keys - {"remote", "commit", "head", "sha", "source", "branch", "ref"} \
                or len(sha_keys) != 1 or len(ref_keys) != 1 or "remote" not in keys:
            raise ValueError(
                "push mandates require only remote, one exact commit/head SHA, "
                "and one branch/ref")
        return
    if action == "issue_comment":
        ids = keys & {"issue", "ticket"}
        if keys - {"repo", "issue", "ticket"} or len(ids) != 1 or "repo" not in keys:
            raise ValueError(
                "issue_comment mandates require only repo and one issue/ticket id")
        return
    if action == "pr_open":
        if keys - {"repo", "base", "commit", "head", "sha", "source",
                   "branch", "ref"} \
                or len(sha_keys) != 1 or len(ref_keys) != 1 \
                or not {"repo", "base"} <= keys:
            raise ValueError(
                "pr_open mandates require only repo, base, one exact head SHA, "
                "and one branch/ref")
        return
    if action == "pr_comment":
        if keys != {"repo", "pr"}:
            raise ValueError("pr_comment mandates require only repo and pr=<id>")
        return
    raise ValueError("gateway action has no safe target binding")


def _gateway_target_value(targets, names):
    values = [targets[name] for name in names if name in targets]
    if len(values) != 1:
        raise ValueError("gateway target must name exactly one of %s" % "/".join(names))
    return values[0]


def _gateway_program_name(argv):
    name = os.path.basename(argv[0]).lower()
    return name[:-4] if name.endswith(".exe") else name


def _gateway_open_executable(argv):
    """Open and hash the executable inode that gateway-exec will later launch."""
    candidate = argv[0]
    resolved = candidate if os.path.isabs(candidate) or os.sep in candidate \
        else shutil.which(candidate)
    if not resolved:
        raise ValueError("gateway argv executable cannot be resolved")
    resolved = os.path.realpath(os.path.abspath(resolved))
    flags = os.O_RDONLY
    if hasattr(os, "O_NOFOLLOW"):
        flags |= os.O_NOFOLLOW
    fd = -1
    try:
        fd = os.open(resolved, flags)
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or not info.st_mode & 0o111:
            raise ValueError("gateway argv executable is not a regular executable file")
        digest = hashlib.sha256()
        while True:
            chunk = os.read(fd, 1024 * 1024)
            if not chunk:
                break
            digest.update(chunk)
        os.lseek(fd, 0, os.SEEK_SET)
        return "sha256:" + digest.hexdigest(), resolved, fd
    except ValueError:
        if fd >= 0:
            os.close(fd)
        raise
    except OSError as exc:
        if fd >= 0:
            os.close(fd)
        raise ValueError("gateway argv executable cannot be hashed (%s)" %
                         exc.__class__.__name__) from None


def _gateway_executable_digest(argv):
    digest, resolved, fd = _gateway_open_executable(argv)
    os.close(fd)
    return digest, resolved


def _gateway_executable_snapshot(fd, directory):
    """Materialize the already-open executable bytes into one private launch path.

    macOS mounts /dev/fd as non-executable and exposes no fexecve.  Copying from the
    verified descriptor into a create-exclusive file under the private mandate
    directory removes the attacker-controlled original path from the launch.  The
    caller verifies this second digest and deletes the snapshot after the child exits.
    """
    os.makedirs(directory, mode=0o700, exist_ok=True)
    reject_symlinked_runtime_path(directory, ValueError)
    directory_info = os.stat(directory, follow_symlinks=False)
    if not stat.S_ISDIR(directory_info.st_mode) \
            or (os.name == "posix" and stat.S_IMODE(directory_info.st_mode) & 0o077):
        raise ValueError("gateway executable snapshot directory is not private")
    snapshot = os.path.join(directory, ".exec-" + uuid.uuid4().hex)
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL
    if hasattr(os, "O_NOFOLLOW"):
        flags |= os.O_NOFOLLOW
    out_fd = -1
    try:
        out_fd = os.open(snapshot, flags, 0o500)
        os.lseek(fd, 0, os.SEEK_SET)
        digest = hashlib.sha256()
        while True:
            chunk = os.read(fd, 1024 * 1024)
            if not chunk:
                break
            digest.update(chunk)
            view = memoryview(chunk)
            while view:
                written = os.write(out_fd, view)
                view = view[written:]
        os.fsync(out_fd)
        os.close(out_fd)
        out_fd = -1
        return snapshot, "sha256:" + digest.hexdigest()
    except OSError as exc:
        if out_fd >= 0:
            os.close(out_fd)
        try:
            os.unlink(snapshot)
        except OSError:
            pass
        raise ValueError("gateway executable snapshot failed (%s)" %
                         exc.__class__.__name__) from None


def _validate_gateway_command_binding(action, targets, argv, *, verify_live_ref=False):
    """Make the declared action a verified command family, not a free-form label."""
    program = _gateway_program_name(argv)
    if action == "push":
        sha = _gateway_target_value(targets, ("commit", "head", "sha", "source"))
        branch = _gateway_target_value(targets, ("branch", "ref"))
        branch_ref = branch if branch.startswith("refs/heads/") else "refs/heads/" + branch
        expected = [argv[0], "push", targets["remote"], sha + ":" + branch_ref]
        if program != "git" or argv != expected:
            raise ValueError(
                "push mandate argv must be exactly: git push <remote> <sha>:refs/heads/<branch>")
        return
    if program != "tea":
        raise ValueError("forge record mandates require the tea CLI")
    if action in {"issue_comment", "pr_comment"}:
        expected_id = _gateway_target_value(
            targets, ("issue", "ticket") if action == "issue_comment" else ("pr",))
        if len(argv) != 8 or argv[1:7] != [
                "comments", "add", expected_id,
                "--repo", targets["repo"], "--description",
        ] or argv[7].startswith("-"):
            raise ValueError(
                "%s mandate argv must be exactly: tea comments add <id> "
                "--repo <repo> --description <body>" % action)
        return
    if action == "pr_open":
        branch = _gateway_target_value(targets, ("branch", "ref"))
        sha = _gateway_target_value(targets, ("commit", "head", "sha", "source"))
        prefix = [
            argv[0], "pulls", "create", "--repo", targets["repo"],
            "--head", branch, "--base", targets["base"], "--title",
        ]
        if len(argv) not in {11, 13} or argv[:10] != prefix \
                or argv[10].startswith("-") \
                or (len(argv) == 13 and
                    (argv[11] != "--description" or argv[12].startswith("-"))):
            raise ValueError(
                "pr_open mandate argv must be exactly: tea pulls create --repo <repo> "
                "--head <branch> --base <base> --title <title> "
                "[--description <body>]")
        if verify_live_ref:
            checked = subprocess.run(
                ["git", "rev-parse", "--verify", branch + "^{commit}"],
                cwd=os.getcwd(), capture_output=True, text=True,
            )
            if checked.returncode != 0 or checked.stdout.strip().lower() != sha:
                raise ValueError("pr_open local head no longer matches the mandated SHA")
        return
    raise ValueError("gateway action has no safe command binding")


def _gateway_mandate_path(mandate_id, name="mandate.json"):
    if not isinstance(mandate_id, str) or not GATEWAY_MANDATE_ID_RE.fullmatch(mandate_id):
        raise ValueError("gateway mandate id is invalid")
    return os.path.join(GATEWAY_MANDATES_DIR, mandate_id, name)


def _read_gateway_mandate_json(path):
    reject_symlinked_runtime_path(path, ValueError)
    flags = os.O_RDONLY
    if hasattr(os, "O_NOFOLLOW"):
        flags |= os.O_NOFOLLOW
    try:
        fd = os.open(path, flags)
    except FileNotFoundError:
        raise ValueError("unknown gateway mandate") from None
    except OSError as exc:
        raise ValueError("cannot read gateway mandate (%s)" % exc.__class__.__name__) from None
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise ValueError("gateway mandate record is not a regular file")
        with os.fdopen(fd, encoding="utf-8") as fh:
            fd = -1
            doc = json.load(fh)
    except (UnicodeError, json.JSONDecodeError, RecursionError, OSError, ValueError) as exc:
        if isinstance(exc, ValueError) and str(exc).startswith("gateway mandate record"):
            raise
        raise ValueError("gateway mandate record is malformed") from None
    finally:
        if fd >= 0:
            os.close(fd)
    return doc


def _gateway_mandate_project_ref():
    return "sha256:" + hashlib.sha256(os.path.realpath(HERE).encode("utf-8")).hexdigest()


def _gateway_mandate_cwd_ref():
    return "sha256:" + hashlib.sha256(os.path.realpath(os.getcwd()).encode("utf-8")).hexdigest()


def _load_gateway_mandate(mandate_id, *, require_cwd):
    path = _gateway_mandate_path(mandate_id)
    doc = _read_gateway_mandate_json(path)
    fields = {"schema", "id", "issued_at", "expires_at", "issuer", "actor",
              "action", "targets", "argv_sha256", "executable_sha256",
              "project_ref", "cwd_ref", "relay", "source"}
    relay_fields = {"state", "holder", "turn"}
    source_fields = {"tool", "version"}
    if not isinstance(doc, dict) or set(doc) != fields \
            or doc.get("schema") != GATEWAY_MANDATE_SCHEMA \
            or doc.get("id") != mandate_id \
            or not isinstance(doc.get("relay"), dict) \
            or set(doc["relay"]) != relay_fields \
            or not isinstance(doc.get("source"), dict) \
            or set(doc["source"]) != source_fields:
        raise ValueError("gateway mandate record is malformed")
    issuer = doc.get("issuer")
    actor = doc.get("actor")
    issued_at = doc.get("issued_at")
    expires_at = doc.get("expires_at")
    try:
        stored_targets = _gateway_mandate_targets(
            ["%s=%s" % item for item in sorted(doc.get("targets", {}).items())]
        ) if isinstance(doc.get("targets"), dict) else None
    except (TypeError, ValueError):
        stored_targets = None
    issued_dt = parse_utc(issued_at) if isinstance(issued_at, str) else None
    expires_dt = parse_utc(expires_at) if isinstance(expires_at, str) else None
    lifetime = (expires_dt - issued_dt).total_seconds() if issued_dt and expires_dt else -1
    if not isinstance(issuer, str) or not AGENT_RE.fullmatch(issuer) \
            or not isinstance(actor, str) or not AGENT_RE.fullmatch(actor) \
            or issuer == actor \
            or doc.get("action") not in GATEWAY_MANDATE_ACTIONS \
            or not isinstance(doc.get("argv_sha256"), str) \
            or not GATEWAY_DIGEST_RE.fullmatch(doc["argv_sha256"]) \
            or not isinstance(doc.get("executable_sha256"), str) \
            or not GATEWAY_DIGEST_RE.fullmatch(doc["executable_sha256"]) \
            or not isinstance(doc.get("project_ref"), str) \
            or not GATEWAY_DIGEST_RE.fullmatch(doc["project_ref"]) \
            or not isinstance(doc.get("cwd_ref"), str) \
            or not GATEWAY_DIGEST_RE.fullmatch(doc["cwd_ref"]) \
            or issued_dt is None or expires_dt is None \
            or not GATEWAY_MANDATE_TTL_MIN_S <= lifetime <= GATEWAY_MANDATE_TTL_MAX_S \
            or not isinstance(doc.get("targets"), dict) \
            or stored_targets != doc.get("targets"):
        raise ValueError("gateway mandate record is malformed")
    if doc["relay"].get("holder") != issuer \
            or doc["relay"].get("state") != "WORKING_" + issuer.upper() \
            or not isinstance(doc["source"].get("tool"), str) \
            or doc["source"].get("tool") != "m8shift-runtime.py" \
            or not isinstance(doc["source"].get("version"), str):
        raise ValueError("gateway mandate record is malformed")
    _validate_gateway_action_targets(doc["action"], stored_targets)
    if doc["project_ref"] != _gateway_mandate_project_ref():
        raise ValueError("gateway mandate belongs to another project root")
    if require_cwd and doc["cwd_ref"] != _gateway_mandate_cwd_ref():
        raise ValueError("gateway mandate belongs to another working directory")
    return doc


def _write_gateway_consumption_once(path, row):
    """Atomically claim a mandate; unlike immutable specs, retries always refuse."""
    reject_symlinked_runtime_path(path, ValueError)
    os.makedirs(os.path.dirname(path), mode=0o700, exist_ok=True)
    reject_symlinked_runtime_path(path, ValueError)
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL
    if hasattr(os, "O_NOFOLLOW"):
        flags |= os.O_NOFOLLOW
    try:
        fd = os.open(path, flags, 0o600)
    except FileExistsError:
        raise ValueError("gateway mandate was already consumed; replay refused") from None
    with os.fdopen(fd, "wb") as fh:
        fh.write(canonical_json_bytes(row))
        fh.flush()
        os.fsync(fh.fileno())


def _gateway_record_present(path):
    reject_symlinked_runtime_path(path, ValueError)
    try:
        info = os.lstat(path)
    except FileNotFoundError:
        return False
    except OSError as exc:
        raise ValueError("gateway mandate state cannot be inspected (%s)" %
                         exc.__class__.__name__) from None
    if not stat.S_ISREG(info.st_mode):
        raise ValueError("gateway mandate state is not a regular file")
    return True


def cmd_gateway_mandate_create(args):
    try:
        issuer = fleet_holder_preflight(args.by)
        actor = (args.actor or "").strip()
        if not AGENT_RE.fullmatch(actor):
            raise ValueError("--actor must be a safe named gateway identity")
        if actor == issuer:
            raise ValueError("gateway actor must differ from the live pen holder")
        if args.action not in GATEWAY_MANDATE_ACTIONS:
            raise ValueError("gateway mandates do not authorize integration or destructive actions")
        if not GATEWAY_MANDATE_TTL_MIN_S <= args.ttl_seconds <= GATEWAY_MANDATE_TTL_MAX_S:
            raise ValueError("--ttl-seconds must be %d..%d" % (
                GATEWAY_MANDATE_TTL_MIN_S, GATEWAY_MANDATE_TTL_MAX_S))
        targets = _gateway_mandate_targets(args.target)
        _validate_gateway_action_targets(args.action, targets)
        mandate_argv, argv_digest = _gateway_mandate_argv(args.command)
        _validate_gateway_command_binding(
            args.action, targets, mandate_argv, verify_live_ref=args.action == "pr_open")
        executable_digest, _resolved_executable = _gateway_executable_digest(mandate_argv)
        issued = now()
        relay = safe_relay_snapshot()
        if relay.get("holder") != issuer or relay.get("state") != "WORKING_" + issuer.upper():
            raise ValueError("live relay holder changed before mandate creation")
        mandate_id = "gm-" + uuid.uuid4().hex
        row = {
            "schema": GATEWAY_MANDATE_SCHEMA,
            "id": mandate_id,
            "issued_at": iso(issued),
            "expires_at": iso(issued + dt.timedelta(seconds=args.ttl_seconds)),
            "issuer": issuer,
            "actor": actor,
            "action": args.action,
            "targets": targets,
            "argv_sha256": argv_digest,
            "executable_sha256": executable_digest,
            "project_ref": _gateway_mandate_project_ref(),
            "cwd_ref": _gateway_mandate_cwd_ref(),
            "relay": relay,
            "source": {"tool": "m8shift-runtime.py", "version": VERSION},
        }
        mandate_path = _gateway_mandate_path(mandate_id)
        os.makedirs(os.path.dirname(mandate_path), mode=0o700)
        write_json_immutable(mandate_path, row)
        ensure_runtime_gitignore()
    except (OSError, ValueError) as exc:
        sys.exit("m8shift-runtime: %s" % exc)
    payload = {"ok": True, "mandate": row, "command_persisted": False}
    if args.json:
        print(json.dumps(payload, ensure_ascii=False, sort_keys=True))
    else:
        print("gateway mandate created: %s action=%s actor=%s expires=%s" % (
            mandate_id, row["action"], row["actor"], row["expires_at"]))
    return 0


def cmd_gateway_mandate_show(args):
    try:
        row = _load_gateway_mandate(args.id, require_cwd=False)
        consumed_path = _gateway_mandate_path(args.id, "consumption.json")
        result_path = _gateway_mandate_path(args.id, "result.json")
        consumed = _gateway_record_present(consumed_path)
        completed = _gateway_record_present(result_path)
        expired = now() >= parse_utc(row["expires_at"])
        status = "completed" if completed else "consumed" if consumed else \
            "expired" if expired else "pending"
    except (OSError, ValueError) as exc:
        sys.exit("m8shift-runtime: %s" % exc)
    payload = {"ok": True, "status": status, "mandate": row}
    if args.json:
        print(json.dumps(payload, ensure_ascii=False, sort_keys=True))
    else:
        print("gateway mandate %s: %s action=%s actor=%s expires=%s" % (
            args.id, status, row["action"], row["actor"], row["expires_at"]))
    return 0


def _gateway_child_returncode(returncode):
    return 128 + (-returncode) if returncode < 0 else returncode


def cmd_gateway_exec(args):
    executable_fd = -1
    executable_snapshot = ""
    try:
        row = _load_gateway_mandate(args.mandate, require_cwd=True)
        actor = (args.actor or "").strip()
        if not AGENT_RE.fullmatch(actor) or actor != row["actor"]:
            raise ValueError("gateway actor does not match the mandate")
        if args.action != row["action"]:
            raise ValueError("gateway action does not match the mandate")
        targets = _gateway_mandate_targets(args.target)
        _validate_gateway_action_targets(args.action, targets)
        if targets != row["targets"]:
            raise ValueError("gateway target does not match the mandate")
        argv, argv_digest = _gateway_mandate_argv(args.command)
        if argv_digest != row["argv_sha256"]:
            raise ValueError("gateway argv does not match the mandate")
        _validate_gateway_command_binding(
            args.action, targets, argv, verify_live_ref=args.action == "pr_open")
        executable_digest, _resolved_executable, executable_fd = \
            _gateway_open_executable(argv)
        if executable_digest != row["executable_sha256"]:
            raise ValueError("gateway executable bytes no longer match the mandate")
        consumed_dt = now()
        if consumed_dt >= parse_utc(row["expires_at"]):
            raise ValueError("gateway mandate expired before consumption")
        executable_snapshot, snapshot_digest = _gateway_executable_snapshot(
            executable_fd, os.path.dirname(_gateway_mandate_path(args.mandate)))
        os.close(executable_fd)
        executable_fd = -1
        if snapshot_digest != executable_digest:
            raise ValueError("gateway executable snapshot digest mismatch")
        mandate_digest = "sha256:" + hashlib.sha256(canonical_json_bytes(row)).hexdigest()
        consumed_at = iso(consumed_dt)
        consumption = {
            "schema": GATEWAY_MANDATE_CONSUMPTION_SCHEMA,
            "mandate": args.mandate,
            "consumed_at": consumed_at,
            "actor": actor,
            "action": args.action,
            "mandate_sha256": mandate_digest,
            "project_ref": row["project_ref"],
            "cwd_ref": row["cwd_ref"],
        }
        _write_gateway_consumption_once(
            _gateway_mandate_path(args.mandate, "consumption.json"), consumption)
    except (OSError, ValueError) as exc:
        if executable_fd >= 0:
            os.close(executable_fd)
        if executable_snapshot:
            try:
                os.unlink(executable_snapshot)
            except OSError:
                pass
        sys.exit("m8shift-runtime: %s" % exc)

    cause = ""
    try:
        exec_argv = [executable_snapshot] + argv[1:]
        completed = subprocess.run(exec_argv, cwd=os.getcwd()).returncode
        exit_code = _gateway_child_returncode(completed)
        if exit_code != 0:
            cause = "command_exit"
    except FileNotFoundError:
        exit_code, cause = 127, "command_not_found"
    except (PermissionError, OSError):
        exit_code, cause = 126, "command_not_executable"
    finally:
        try:
            os.unlink(executable_snapshot)
        except OSError:
            pass

    result = {
        "schema": GATEWAY_MANDATE_RESULT_SCHEMA,
        "mandate": args.mandate,
        "completed_at": iso(),
        "actor": actor,
        "action": args.action,
        "exit_code": exit_code,
        "outcome": "ok" if exit_code == 0 else "failed",
        "cause": cause,
        "mandate_sha256": mandate_digest,
    }
    try:
        write_json_immutable(_gateway_mandate_path(args.mandate, "result.json"), result)
        event = {
            "schema": GATEWAY_EVENT_SCHEMA,
            "ts": result["completed_at"],
            "actor": actor,
            "action": args.action,
            "outcome": result["outcome"],
            "cause": cause,
            "refs": {},
            "ids": {"mandate": args.mandate},
            "digests": {"mandate": mandate_digest},
            "source": {"tool": "m8shift-runtime.py", "version": VERSION},
        }
        append_jsonl(GATEWAY, event)
        ensure_runtime_gitignore()
    except (OSError, ValueError) as exc:
        print("m8shift-runtime: gateway command completed but audit persistence failed (%s)" %
              exc.__class__.__name__, file=sys.stderr)
        return 1
    print("gateway mandate consumed: %s outcome=%s exit=%d" % (
        args.mandate, result["outcome"], exit_code), file=sys.stderr)
    return exit_code


def idempotency_seen(key):
    if not key:
        return False
    return any(row.get("key") == key for row in read_jsonl(IDEMPOTENCY))


def record_idempotency(key, action):
    if key:
        append_jsonl(IDEMPOTENCY, runtime_event(
            "idempotency.recorded",
            idempotency_key=key,
            payload={"action": action, "key": key},
            key=key,
            action=action,
        ))


def cmd_operator(args):
    core = load_core()
    agent = validate_agent(core, args.agent)
    if args.idempotency_key and idempotency_seen(args.idempotency_key):
        print(f"duplicate ignored: idempotency key {args.idempotency_key}")
        return 0
    behavior = {
        "status": "Ask for progress only; no scope change.",
        "followup": "Deliver after the current safe point.",
        "collect": "Accumulate notes before the next turn or summary.",
        "interrupt": "Ask the active runtime to summarize and hand off safely.",
    }[args.mode]
    row = runtime_event(
        "operator.message",
        agent=agent,
        idempotency_key=args.idempotency_key or "",
        payload={"mode": args.mode, "message": args.message, "required_behavior": behavior},
        mode=args.mode,
        message=args.message,
    )
    append_jsonl(os.path.join(INBOX_DIR, f"{agent}.jsonl"), row)
    record_idempotency(args.idempotency_key, "operator")
    print(f"✓ queued {args.mode} message for {agent}")
    return 0


def cmd_progress(args):
    core = load_core()
    agent = validate_agent(core, args.agent)
    run_id = validate_run_id(args.run)
    row = runtime_event(
        "progress",
        agent=agent,
        run_id=run_id,
        payload={"message": args.message},
        message=args.message,
    )
    append_jsonl(PROGRESS, row)
    print(f"✓ progress recorded for {agent}/{args.run}")
    return 0


def select_provider_argv(row, platform=None):
    platform = platform or sys.platform
    by_platform = row.get("argv_by_platform")
    if isinstance(by_platform, dict):
        keys = [platform]
        if platform.startswith("linux"):
            keys.append("linux")
        elif platform.startswith("darwin"):
            keys.append("darwin")
        elif platform.startswith(("win32", "cygwin", "msys")):
            keys.extend(["win32", "windows"])
        keys.append("default")
        for key in keys:
            value = by_platform.get(key)
            if value:
                return value, key
    return row.get("argv", []), ""


def render_argv_template(argv, *, agent, prompt, run_id=""):
    values = {
        "$M8SHIFT_PROMPT": prompt,
        "$M8SHIFT_AGENT": agent,
        "$M8SHIFT_RUN_ID": run_id,
    }
    out = []
    for arg in argv:
        value = arg
        for marker, replacement in values.items():
            value = value.replace(marker, replacement)
        out.append(value)
    return out


def provider_argv_templates(agent):
    """Return every configured argv template with a stable diagnostic label."""
    templates = []
    if isinstance(agent.get("argv"), list) and agent.get("argv"):
        templates.append(("argv", agent["argv"]))
    by_platform = agent.get("argv_by_platform")
    if isinstance(by_platform, dict):
        for platform, argv in by_platform.items():
            if isinstance(argv, list) and argv:
                templates.append((f"argv_by_platform[{platform!r}]", argv))
    return templates


def provider_identity_artifact(row):
    """Return a validated exact-identity artifact, or fail closed.

    Only RFC 072 fleet rows carry these fields.  The relative path is derived
    from the exact agent name and may neither redirect nor symlink elsewhere.
    """
    schema = row.get("identity_schema")
    relpath = row.get("identity_file")
    if schema in (None, "") and relpath in (None, ""):
        return None
    name = row.get("name", "")
    if schema != FLEET_IDENTITY_SCHEMA or not AGENT_RE.fullmatch(name or ""):
        raise ValueError("invalid exact-identity metadata")
    expected_relpath = fleet_identity_relpath(name)
    if relpath != expected_relpath:
        raise ValueError(f"identity_file must be {expected_relpath}")
    path = fleet_identity_path(name)
    try:
        st = os.lstat(path)
        if stat.S_ISLNK(st.st_mode) or not stat.S_ISREG(st.st_mode):
            raise ValueError("identity artifact must be a regular non-symlink file")
        content = read_text(path)
    except OSError as exc:
        raise ValueError(f"identity artifact is unavailable: {exc}")
    if content != fleet_identity_text(name):
        raise ValueError(f"identity artifact does not assert exact agent {name}")
    return path, content


class AdapterInterface(abc.ABC):
    """Versioned provider-CLI boundary owned by the optional runtime companion.

    Lifecycle methods return normalized intent/observation data only.  Process
    creation, signalling, retry, persistence, and relay verification remain in
    the generic runner/supervisor; an adapter never gains relay authority.
    """

    schema = AGENT_CLI_ADAPTER_SCHEMA
    provider = ""
    managed = False
    supports_profile = False
    supports_effort = True
    validated_stub = False

    @abc.abstractmethod
    def launch_argv(self, row, prompt, run_id="", platform=None):
        """Compile one shell-free argv array from a validated provider row."""

    @abc.abstractmethod
    def stop(self, process_ref, mode="graceful"):
        """Describe provider stop intent; the supervisor performs termination."""

    @abc.abstractmethod
    def resume(self, row, prompt, session_ref, run_id="", platform=None):
        """Compile a resume attempt or fail closed when it is unsupported."""

    @abc.abstractmethod
    def health(self, process_ref=None, session_ref=""):
        """Return a normalized lifecycle observation, never relay completion."""

    def compile_consult(self, row, prompt, root, run_id="", platform=None):
        """Compile an explicitly configured read-only one-shot consultation.

        The adapter must return both argv and machine-checkable evidence.  The
        generic runtime never invents a vendor sandbox flag.
        """
        raise ValueError(
            f"{self.provider or 'provider'} adapter does not attest read-only consults")


class DeclarativeAdapter(AdapterInterface):
    """Safe argv adapter and fail-closed lifecycle baseline for any provider."""

    def __init__(self, provider):
        self.provider = provider

    def managed_options(self, row):
        return []

    def managed_selector(self, argv):
        selectors = {
            "--model", "--model=", "--profile", "--profile=", "--effort",
            "--effort=",
        }
        for arg in argv:
            if arg in selectors or any(
                    arg.startswith(prefix) for prefix in selectors
                    if prefix.endswith("=")):
                return arg
        return ""

    def launch_argv(self, row, prompt, run_id="", platform=None):
        argv, _platform = select_provider_argv(row, platform)
        argv = list(argv or [])
        if self.managed:
            marker_indexes = [i for i, arg in enumerate(argv)
                              if arg == PROMPT_MARKER]
            if len(marker_indexes) != 1:
                raise ValueError(
                    "managed provider argv must contain exactly one literal "
                    "$M8SHIFT_PROMPT item")
            argv[marker_indexes[0]:marker_indexes[0]] = self.managed_options(row)
        return render_argv_template(
            argv, agent=row.get("name", ""), prompt=prompt, run_id=run_id,
        )

    def stop(self, process_ref, mode="graceful"):
        if mode not in {"graceful", "force"}:
            raise ValueError("stop mode must be graceful or force")
        return {
            "schema": self.schema,
            "provider": self.provider,
            "operation": "stop",
            "mode": mode,
            "process_ref": process_ref,
            "strategy": "process-group",
        }

    def resume(self, row, prompt, session_ref, run_id="", platform=None):
        del row, prompt, session_ref, run_id, platform
        raise ValueError(f"{self.provider} adapter does not declare resume support")

    def health(self, process_ref=None, session_ref=""):
        return {
            "schema": self.schema,
            "provider": self.provider,
            "state": "unknown",
            "process_ref": process_ref,
            "session_ref_present": bool(session_ref),
            "relay_completion": False,
        }

    def compile_consult(self, row, prompt, root, run_id="", platform=None):
        policy = row.get("consult")
        if not isinstance(policy, dict):
            raise ValueError("provider row has no consult policy")
        attestation = policy.get("attestation")
        if not isinstance(attestation, dict):
            raise ValueError("consult policy has no structured attestation")
        if attestation.get("sandbox") != "read_only":
            raise ValueError("consult sandbox attestation must be read_only")
        if attestation.get("cwd") != CONSULT_ROOT_MARKER:
            raise ValueError("consult cwd attestation must pin $M8SHIFT_ROOT")
        if attestation.get("prompt") != "literal":
            raise ValueError("consult prompt attestation must be literal")
        evidence = attestation.get("sandbox_argv")
        if (not isinstance(evidence, list) or not evidence
                or not all(isinstance(arg, str) and arg for arg in evidence)):
            raise ValueError("consult sandbox_argv evidence must be a non-empty argv array")

        consult_row = dict(row)
        consult_row["argv"] = policy.get("argv", [])
        consult_row["argv_by_platform"] = policy.get("argv_by_platform", {})
        template, _selected = select_provider_argv(consult_row, platform)
        template = list(template or [])
        if (sum(arg == PROMPT_MARKER for arg in template) != 1
                or any(PROMPT_MARKER in arg and arg != PROMPT_MARKER
                       for arg in template)):
            raise ValueError(
                "consult argv must contain exactly one literal $M8SHIFT_PROMPT item")
        argv = self.launch_argv(consult_row, prompt, run_id, platform)
        width = len(evidence)
        if not any(argv[index:index + width] == evidence
                   for index in range(len(argv) - width + 1)):
            raise ValueError("compiled consult argv does not contain sandbox evidence")
        return {
            "argv": argv,
            "attestation": {
                "sandbox": "read_only",
                "sandbox_argv": list(evidence),
                "cwd": root,
                "prompt": "literal",
            },
        }


class OpenAICodexAdapter(DeclarativeAdapter):
    provider = "openai-codex"
    managed = True
    supports_profile = True

    def __init__(self):
        super().__init__(self.provider)

    def managed_options(self, row):
        options = []
        profile = row.get("profile", "")
        effort = row.get("effort", "")
        if profile:
            options += ["--profile", profile]
        options += ["--model", row.get("model", "")]
        if effort:
            options += ["--config", f'model_reasoning_effort="{effort}"']
        identity = provider_identity_artifact(row)
        if identity is not None:
            _path, content = identity
            options += ["--config", "developer_instructions=" +
                        json.dumps(content, ensure_ascii=False)]
        return options

    def managed_selector(self, argv):
        selectors = {
            "--model", "--model=", "--profile", "--profile=", "--effort",
            "--effort=", "-m", "-p",
        }
        for index, arg in enumerate(argv):
            if arg in selectors or any(
                    arg.startswith(prefix) for prefix in selectors
                    if prefix.endswith("=")):
                return arg
            if arg in {"--config", "-c"} and index + 1 < len(argv):
                if str(argv[index + 1]).split("=", 1)[0] == \
                        "model_reasoning_effort":
                    return f"{arg} model_reasoning_effort"
            if arg.startswith("model_reasoning_effort="):
                return arg
        return ""


class AnthropicClaudeAdapter(DeclarativeAdapter):
    provider = "anthropic-claude"
    managed = True

    def __init__(self):
        super().__init__(self.provider)

    def managed_options(self, row):
        options = ["--model", row.get("model", "")]
        effort = row.get("effort", "")
        if effort:
            options += ["--effort", effort]
        identity = provider_identity_artifact(row)
        if identity is not None:
            path, _content = identity
            options += ["--append-system-prompt-file", path]
        return options


class GeminiAdapter(DeclarativeAdapter):
    """Live Gemini CLI 0.51.0 adapter with fail-closed native resume.

    The probed CLI accepts ``-m MODEL -p PROMPT`` and can emit text or JSON.
    Its resume surface accepts only a project-local index or ``latest``; that
    cannot represent M8Shift's project/identity/job-bound opaque session ref.
    Fresh one-shot reconstruction therefore remains the only safe path.
    """

    provider = "google-gemini"
    managed = True
    supports_effort = False
    probed_cli_version = GEMINI_PROBED_CLI_VERSION

    def __init__(self):
        super().__init__(self.provider)

    def managed_options(self, row):
        return ["-m", row.get("model", ""), "-p"]

    def managed_selector(self, argv):
        selectors = {"-m", "--model", "--model=", "-p", "--prompt", "--prompt="}
        for arg in argv:
            if arg in selectors or any(
                    arg.startswith(prefix) for prefix in selectors
                    if prefix.endswith("=")):
                return arg
        return ""

    def launch_argv(self, row, prompt, run_id="", platform=None):
        identity = provider_identity_artifact(row)
        if identity is not None:
            _path, content = identity
            prompt = content + "\n" + prompt
        return super().launch_argv(row, prompt, run_id, platform)

    def resume(self, row, prompt, session_ref, run_id="", platform=None):
        del row, prompt, session_ref, run_id, platform
        raise ValueError(
            "google-gemini 0.51.0 native resume is unsafe: --resume accepts "
            "only a project-local index or latest, not a bound opaque reference")

    def health(self, process_ref=None, session_ref=""):
        executable = shutil.which("gemini")
        version = ""
        if executable:
            try:
                probe = subprocess.run(
                    [executable, "--version"], capture_output=True, text=True,
                    timeout=5,
                )
                if probe.returncode == 0:
                    version = (probe.stdout or "").strip().splitlines()[0]
            except (OSError, subprocess.TimeoutExpired, IndexError):
                version = ""
        if not executable:
            state = "missing"
        elif version == self.probed_cli_version:
            state = "ready"
        else:
            state = "unsupported"
        return {
            "schema": self.schema,
            "provider": self.provider,
            "state": state,
            "process_ref": process_ref,
            "cli_version": version,
            "probed_cli_version": self.probed_cli_version,
            "session_ref_present": bool(session_ref),
            "native_resume": False,
            "relay_completion": False,
        }


class MistralVibeAdapter(DeclarativeAdapter):
    """Source-validated stub; live lifecycle awaits a local CLI probe."""

    provider = "mistral-vibe"
    validated_stub = True

    def __init__(self):
        super().__init__(self.provider)


ADAPTER_REGISTRY = {}


def register_adapter(adapter):
    """Register one complete v1 adapter without changing generic callers."""
    if not isinstance(adapter, AdapterInterface):
        raise TypeError("adapter must implement AdapterInterface")
    if (not isinstance(adapter.provider, str)
            or not PROVIDER_TOKEN_RE.fullmatch(adapter.provider)):
        raise ValueError("adapter provider key is invalid")
    if adapter.provider in ADAPTER_REGISTRY:
        raise ValueError(f"duplicate adapter for provider {adapter.provider}")
    ADAPTER_REGISTRY[adapter.provider] = adapter
    return adapter


register_adapter(OpenAICodexAdapter())
register_adapter(AnthropicClaudeAdapter())
register_adapter(GeminiAdapter())
register_adapter(MistralVibeAdapter())
MANAGED_PROVIDER_ADAPTERS = frozenset(
    provider for provider, adapter in ADAPTER_REGISTRY.items()
    if adapter.managed
)


def provider_adapter(provider):
    """Dispatch by provider; unknown rows retain declarative argv behavior."""
    return ADAPTER_REGISTRY.get(provider) or DeclarativeAdapter(provider)


def managed_selector_in_argv(provider, argv):
    """Compatibility wrapper around the provider adapter validation hook."""
    return provider_adapter(provider).managed_selector(argv)


def consult_write_selector_in_argv(argv):
    """Return one known write-capable selector from an attested consult argv."""
    for index, arg in enumerate(argv):
        if not isinstance(arg, str):
            continue
        normalized = arg.lower()
        if normalized in CONSULT_WRITE_SELECTORS:
            return arg
        if normalized.startswith("--sandbox="):
            if normalized.split("=", 1)[1] in CONSULT_WRITE_SANDBOXES:
                return arg
        if normalized == "--sandbox" and index + 1 < len(argv):
            value = argv[index + 1]
            if (isinstance(value, str)
                    and value.lower() in CONSULT_WRITE_SANDBOXES):
                return f"{arg} {argv[index + 1]}"
    return ""


def provider_managed_options(row):
    """Compatibility wrapper; managed option compilation lives on adapters."""
    return provider_adapter(row.get("provider", "")).managed_options(row)


def provider_launch_argv(row, prompt, run_id="", platform=None):
    """Compatibility wrapper; launch compilation dispatches through the registry."""
    return provider_adapter(row.get("provider", "")).launch_argv(
        row, prompt, run_id, platform,
    )


def compile_consult_argv(row, brief, root, run_id="", platform=None):
    """Pure, shell-free consult compiler with fail-closed adapter attestation."""
    if not isinstance(row, dict):
        raise ValueError("provider row must be an object")
    if not isinstance(brief, str) or not brief.strip():
        raise ValueError("consult brief must contain text")
    physical_root = os.path.realpath(root)
    if os.path.abspath(root) != physical_root:
        raise ValueError("consult root must be the pinned physical project root")
    result = provider_adapter(row.get("provider", "")).compile_consult(
        row, brief, physical_root, run_id, platform,
    )
    argv = result.get("argv") if isinstance(result, dict) else None
    attestation = result.get("attestation") if isinstance(result, dict) else None
    if (not isinstance(argv, list) or not argv
            or not all(isinstance(arg, str) and arg and "\x00" not in arg
                       for arg in argv)):
        raise ValueError("compiled consult argv must be a non-empty string array")
    competing = consult_write_selector_in_argv(argv)
    if competing:
        raise ValueError(
            f"compiled consult argv embeds write-capable selector {competing!r}")
    if not isinstance(attestation, dict):
        raise ValueError("consult adapter returned no structured attestation")
    if attestation.get("sandbox") != "read_only":
        raise ValueError("consult adapter did not attest sandbox=read_only")
    if attestation.get("cwd") != physical_root:
        raise ValueError("consult adapter did not attest the pinned physical cwd")
    if attestation.get("prompt") != "literal" or argv.count(brief) != 1:
        raise ValueError("consult adapter did not preserve one literal prompt item")
    evidence = attestation.get("sandbox_argv")
    width = len(evidence) if isinstance(evidence, list) else 0
    if not width or not any(argv[index:index + width] == evidence
                            for index in range(len(argv) - width + 1)):
        raise ValueError("consult adapter sandbox evidence is absent from compiled argv")
    return {"argv": list(argv), "attestation": dict(attestation)}


def consult_policy_findings(agent, label):
    policy = agent.get("consult")
    if policy in (None, ""):
        return []
    if not isinstance(policy, dict):
        return [{"severity": "error", "check": "providers.consult",
                 "message": f"{label} consult policy must be an object"}]
    findings = []
    templates = []
    argv = policy.get("argv", [])
    if isinstance(argv, list) and argv:
        templates.append(("argv", argv))
    elif argv not in (None, []):
        findings.append({"severity": "error", "check": "providers.consult_argv",
                         "message": f"{label} consult argv must be a string array"})
    by_platform = policy.get("argv_by_platform", {})
    if by_platform not in (None, "", {}) and not isinstance(by_platform, dict):
        findings.append({"severity": "error", "check": "providers.consult_argv",
                         "message": f"{label} consult argv_by_platform must be an object"})
    elif isinstance(by_platform, dict):
        for platform, platform_argv in by_platform.items():
            if (not isinstance(platform, str) or not PLATFORM_RE.fullmatch(platform)
                    or not isinstance(platform_argv, list) or not platform_argv
                    or not all(isinstance(arg, str) and arg for arg in platform_argv)):
                findings.append({
                    "severity": "error", "check": "providers.consult_argv",
                    "message": f"{label} consult argv_by_platform[{platform!r}] is invalid",
                })
            else:
                templates.append((f"argv_by_platform[{platform!r}]", platform_argv))
    if not templates:
        findings.append({"severity": "error", "check": "providers.consult_argv",
                         "message": f"{label} consult policy has no argv template"})
    for template_label, template in templates:
        if (not all(isinstance(arg, str) and arg for arg in template)
                or sum(arg == PROMPT_MARKER for arg in template) != 1
                or any(PROMPT_MARKER in arg and arg != PROMPT_MARKER
                       for arg in template if isinstance(arg, str))):
            findings.append({
                "severity": "error", "check": "providers.consult_prompt",
                "message": (f"{label} consult {template_label} must contain exactly "
                            "one literal $M8SHIFT_PROMPT item"),
            })
        competing = consult_write_selector_in_argv(template)
        if competing:
            findings.append({
                "severity": "error", "check": "providers.consult_write_selector",
                "message": (f"{label} consult {template_label} embeds write-capable "
                            f"selector {competing!r}"),
            })
    attestation = policy.get("attestation")
    if not isinstance(attestation, dict):
        findings.append({"severity": "error", "check": "providers.consult_attestation",
                         "message": f"{label} consult attestation must be an object"})
        return findings
    evidence = attestation.get("sandbox_argv")
    if (attestation.get("sandbox") != "read_only"
            or attestation.get("cwd") != CONSULT_ROOT_MARKER
            or attestation.get("prompt") != "literal"
            or not isinstance(evidence, list) or not evidence
            or not all(isinstance(arg, str) and arg for arg in evidence)):
        findings.append({
            "severity": "error", "check": "providers.consult_attestation",
            "message": (f"{label} consult attestation must declare sandbox=read_only, "
                        "cwd=$M8SHIFT_ROOT, prompt=literal, and non-empty sandbox_argv"),
        })
    elif templates:
        width = len(evidence)
        for template_label, template in templates:
            if not any(template[index:index + width] == evidence
                       for index in range(len(template) - width + 1)):
                findings.append({
                    "severity": "error", "check": "providers.consult_attestation",
                    "message": (f"{label} consult {template_label} does not contain "
                                "the attested sandbox_argv evidence"),
                })
    return findings


def provider_entry_findings(agent, prefix, seen=None, active=True):
    findings = []
    if not isinstance(agent, dict):
        return [{"severity": "error", "check": "providers.agent", "message": f"{prefix} is not an object"}]
    name = agent.get("name", "")
    if not isinstance(name, str) or not AGENT_RE.fullmatch(name):
        findings.append({"severity": "error", "check": "providers.name", "message": f"{prefix}.name is invalid"})
    elif seen is not None and name in seen:
        findings.append({"severity": "error", "check": "providers.name_duplicate", "message": f"duplicate agent {name}"})
    if seen is not None and isinstance(name, str):
        seen.add(name)
    # An inactive entry is a template, and templates are allowed to carry the same
    # NAME as a live agent — the shipped registry ships `claude` and `codex`
    # examples beside the real ones. Dropping the prefix for anything named
    # therefore made every example finding read as if it were about the live agent
    # of that name: `providers check` reported two unset model pins while both
    # active pins were valid (#284). The scope is kept for inactive entries, and
    # this fixes every check in this function rather than one message.
    label = name or prefix
    if not active and name:
        label = f"{prefix} ({name} template)"
    findings.extend(consult_policy_findings(agent, label))
    if not isinstance(agent.get("provider", ""), str) or not agent.get("provider", "").strip():
        findings.append({"severity": "error", "check": "providers.provider", "message": f"{label} provider is required"})
    provider = agent.get("provider", "")
    try:
        provider_identity_artifact(agent)
    except ValueError as exc:
        findings.append({"severity": "error", "check": "providers.identity",
                         "message": f"{label} {exc}"})
    mode = agent.get("mode", "")
    if mode not in PROVIDER_MODES:
        findings.append({"severity": "error", "check": "providers.mode", "message": f"{label} mode must be one of {', '.join(sorted(PROVIDER_MODES))}"})
    if not isinstance(agent.get("anchor", ""), str) or not agent.get("anchor", "").strip():
        findings.append({"severity": "warning", "check": "providers.anchor", "message": f"{label} anchor is missing"})
    argv = agent.get("argv", [])
    if isinstance(argv, str):
        findings.append({"severity": "error", "check": "providers.argv_string", "message": f"{label} argv must be an array, not a shell string"})
    elif not isinstance(argv, list) or not all(isinstance(v, str) and v for v in argv):
        findings.append({"severity": "error", "check": "providers.argv", "message": f"{label} argv must be a list of non-empty strings"})
    by_platform = agent.get("argv_by_platform", {})
    if by_platform in (None, ""):
        by_platform = {}
    if by_platform and not isinstance(by_platform, dict):
        findings.append({"severity": "error", "check": "providers.argv_by_platform", "message": f"{label} argv_by_platform must be an object"})
    elif isinstance(by_platform, dict):
        for platform, platform_argv in by_platform.items():
            if not isinstance(platform, str) or not PLATFORM_RE.fullmatch(platform):
                findings.append({"severity": "error", "check": "providers.platform", "message": f"{label} has invalid platform key {platform!r}"})
            if isinstance(platform_argv, str):
                findings.append({"severity": "error", "check": "providers.argv_by_platform_string", "message": f"{label} argv_by_platform[{platform!r}] must be an array, not a shell string"})
            elif not isinstance(platform_argv, list) or not all(isinstance(v, str) and v for v in platform_argv):
                findings.append({"severity": "error", "check": "providers.argv_by_platform", "message": f"{label} argv_by_platform[{platform!r}] must be a list of non-empty strings"})
    selected_argv, selected_key = select_provider_argv(agent)
    launchable = bool(provider_argv_templates(agent))
    model = agent.get("model", "")
    model_valid = (isinstance(model, str) and model != PROVIDER_MODEL_UNSET
                   and MODEL_ID_RE.fullmatch(model) is not None)
    adapter = provider_adapter(provider)
    if adapter.managed:
        # A template with no model is not a defect: the shipped examples omit the
        # key on purpose and say so — "copy into agents and adapt locally before
        # running". Warning on that fires for every healthy install, and a check
        # that cries during normal operation is one nobody reads on the day it is
        # right. So an inactive entry is silent when the pin is simply absent or
        # the UNSET sentinel, and still reports a pin that is present but
        # malformed, which is a real authoring error (#284).
        model_absent = model in (None, "", PROVIDER_MODEL_UNSET)
        if not model_valid and not (not active and model_absent):
            severity = "error" if active and launchable else "warning"
            findings.append({
                "severity": severity,
                "check": "providers.model",
                "message": (f"{label} model pin is unset or invalid; set model to a real "
                            "accessible model id before provider-backed launch"),
            })
        for field in ("profile", "effort"):
            value = agent.get(field, "")
            if value not in (None, "") and (not isinstance(value, str)
                                              or not PROVIDER_TOKEN_RE.fullmatch(value)):
                findings.append({
                    "severity": "error", "check": f"providers.{field}",
                    "message": f"{label} {field} must be a bounded safe token",
                })
        if not adapter.supports_profile and agent.get("profile") not in (None, ""):
            findings.append({
                "severity": "error", "check": "providers.profile_unsupported",
                "message": f"{label} profile is not supported by the {provider} adapter",
            })
        if not adapter.supports_effort and agent.get("effort") not in (None, ""):
            findings.append({
                "severity": "error", "check": "providers.effort_unsupported",
                "message": f"{label} effort is not supported by the {provider} adapter",
            })
        for argv_label, template in provider_argv_templates(agent):
            embedded = managed_selector_in_argv(provider, template)
            if embedded:
                findings.append({
                    "severity": "error", "check": "providers.managed_selector",
                    "message": (f"{label} {argv_label} embeds managed selector {embedded!r}; "
                                "move this value to the provider model/profile/effort field"),
                })
            exact = sum(arg == PROMPT_MARKER for arg in template)
            embedded_prompt = any(PROMPT_MARKER in arg and arg != PROMPT_MARKER for arg in template)
            if exact != 1 or embedded_prompt:
                findings.append({
                    "severity": "error", "check": "providers.prompt_marker",
                    "message": (f"{label} {argv_label} must contain exactly one literal "
                                "$M8SHIFT_PROMPT item"),
                })
    if mode in {"headless", "hybrid"} and not selected_argv:
        findings.append({"severity": "warning", "check": "providers.argv_missing", "message": f"{label} has mode={mode} but no argv"})
    elif isinstance(selected_argv, list) and selected_argv:
        exe = selected_argv[0]
        if os.path.isabs(exe):
            if not os.path.exists(exe):
                findings.append({"severity": "warning", "check": "providers.executable_missing", "message": f"{label} executable {exe!r} not found"})
        elif "/" in exe or "\\" in exe:
            findings.append({"severity": "error", "check": "providers.executable_path", "message": f"{label} argv[0] must be a bare PATH program or absolute path"})
        elif shutil.which(exe) is None:
            where = f" for platform {selected_key}" if selected_key else ""
            findings.append({"severity": "warning", "check": "providers.executable_missing", "message": f"{label} executable {exe!r}{where} not found on PATH"})
    for field in ("capabilities", "requires_env", "env_allowlist"):
        values = agent.get(field, [])
        if values in (None, "") and field == "env_allowlist":
            values = []
        if not isinstance(values, list) or not all(isinstance(v, str) and v for v in values):
            findings.append({"severity": "error", "check": f"providers.{field}", "message": f"{label} {field} must be a list of strings"})
    for env_name in agent.get("requires_env", []):
        if not ENV_RE.fullmatch(env_name):
            findings.append({"severity": "error", "check": "providers.env_name", "message": f"{label} has invalid env var name {env_name!r}"})
        elif not os.environ.get(env_name):
            severity = "error" if active and launchable else "warning"
            findings.append({"severity": severity, "check": "providers.env_missing", "message": f"{label} requires missing environment variable {env_name}"})
        if env_name not in agent.get("env_allowlist", []):
            findings.append({"severity": "error", "check": "providers.env_not_allowed",
                             "message": f"{label} required environment variable {env_name} is not in env_allowlist"})
    for env_name in agent.get("env_allowlist", []):
        if not ENV_RE.fullmatch(env_name):
            findings.append({"severity": "error", "check": "providers.env_allowlist_name", "message": f"{label} has invalid env allowlist name {env_name!r}"})
    return findings


def provider_findings(registry):
    findings = []
    if not isinstance(registry, dict):
        return [{"severity": "error", "check": "providers.schema", "message": "provider registry is not a JSON object"}]
    if registry.get("schema") != "m8shift.providers.v1":
        findings.append({"severity": "error", "check": "providers.schema", "message": "expected schema m8shift.providers.v1"})
    agents = registry.get("agents")
    if not isinstance(agents, list):
        return findings + [{"severity": "error", "check": "providers.agents", "message": "agents must be a list"}]
    seen = set()
    for idx, agent in enumerate(agents):
        findings.extend(provider_entry_findings(agent, f"agents[{idx}]", seen))
    examples = registry.get("examples", [])
    if examples in (None, ""):
        examples = []
    if not isinstance(examples, list):
        findings.append({"severity": "error", "check": "providers.examples", "message": "examples must be a list"})
    else:
        for idx, example in enumerate(examples):
            findings.extend(provider_entry_findings(example, f"examples[{idx}]", None, active=False))
    return findings


def load_provider_registry():
    return read_json(PROVIDERS, {"schema": "m8shift.providers.v1", "agents": []})


def provider_by_name(name):
    for agent in load_provider_registry().get("agents", []):
        if agent.get("name") == name:
            return agent
    return None


def cmd_runtime_init(args):
    scaffold_write_gate(args, "runtime init")
    agents = active_roster_or_default(args.agents)
    ensure_project_dirs()
    ensure_runtime_dirs()
    created = []
    if write_text_if_missing(os.path.join(PROJECT_DIR, "README.md"), RUNTIME_README, args.force):
        created.append(".m8shift/README.md")
    for name, text in DEFAULT_ROLES.items():
        if write_text_if_missing(os.path.join(ROLES_DIR, f"{name}.md"), text, args.force):
            created.append(f".m8shift/roles/{name}.md")
    if write_json_if_missing(os.path.join(WORKFLOWS_DIR, "default-code-review.json"), DEFAULT_WORKFLOW, args.force):
        created.append(".m8shift/workflows/default-code-review.json")
    if write_text_if_missing(os.path.join(POLICIES_DIR, "approvals.md"), APPROVALS_POLICY, args.force):
        created.append(".m8shift/policies/approvals.md")
    if write_json_if_missing(PROVIDERS, default_provider_registry(agents), args.force):
        created.append(".m8shift/providers.json")
    if write_json_if_missing(ROUTING_MODELS, default_routing_models_manifest(), args.force):
        created.append(".m8shift/routing/models.json")
    if write_json_if_missing(ROUTING_SKILLS, default_routing_skills_manifest(), args.force):
        created.append(".m8shift/routing/skills.json")
    if write_json_if_missing(PRESENCE, {}, args.force):
        created.append(".m8shift/runtime/presence.json")
    if write_json_if_missing(NOTIFY_CONFIG, default_notify_config(), args.force):
        created.append(".m8shift/runtime/notify.config.json")
    for path, label in (
        (RUNS, ".m8shift/runtime/runs.jsonl"),
        (CONSULTS, ".m8shift/runtime/consults.jsonl"),
        (GATEWAY, ".m8shift/runtime/gateway.jsonl"),
        (PROGRESS, ".m8shift/runtime/progress.jsonl"),
        (IDEMPOTENCY, ".m8shift/runtime/idempotency.jsonl"),
        (APPROVALS, ".m8shift/runtime/approvals.jsonl"),
    ):
        if write_text_if_missing(path, "", args.force):
            created.append(label)
    ensure_runtime_gitignore()
    if args.json:
        print(json.dumps({"created": created, "agents": agents, "runtime_version": VERSION}, ensure_ascii=False, sort_keys=True))
    else:
        print(f"✓ runtime companion scaffold ready ({len(created)} file(s) written).")
        for path in created:
            print(f"  {path}")
    return 0


def cmd_providers_init(args):
    scaffold_write_gate(args, "runtime providers init")
    agents = active_roster_or_default(args.agents)
    ensure_project_dirs()
    created = write_json_if_missing(PROVIDERS, default_provider_registry(agents), args.force)
    ensure_runtime_gitignore()
    print(("✓ wrote " if created else "✓ kept ") + ".m8shift/providers.json")
    return 0


def cmd_providers_list(args):
    registry = load_provider_registry()
    rows = registry.get("agents", [])
    if args.json:
        print(json.dumps({"agents": rows, "runtime_version": VERSION}, ensure_ascii=False, sort_keys=True))
        return 0
    for row in rows:
        caps = ",".join(row.get("capabilities", [])) or "-"
        print(f"{row.get('name')}  provider={row.get('provider')} model={row.get('model', PROVIDER_MODEL_UNSET)} mode={row.get('mode')} anchor={row.get('anchor')} caps={caps}")
    return 0


def cmd_providers_show(args):
    agent = parse_agent_csv(args.agent)
    if len(agent) != 1:
        sys.exit("m8shift-runtime: invalid agent")
    row = provider_by_name(agent[0])
    if not row:
        sys.exit(f"m8shift-runtime: no provider entry for {agent[0]}")
    print(json.dumps(row, ensure_ascii=False, sort_keys=True, indent=2))
    return 0


def cmd_providers_check(args):
    registry = load_provider_registry()
    findings = provider_findings(registry)
    if args.agent:
        names = parse_agent_csv(args.agent)
        findings = [f for f in findings if not names or any(name in f.get("message", "") for name in names)]
    ok = not any(f["severity"] == "error" for f in findings)
    if args.json:
        print(json.dumps({"ok": ok, "findings": findings, "runtime_version": VERSION}, ensure_ascii=False, sort_keys=True))
    else:
        if not findings:
            print("✓ provider registry OK")
        for f in findings:
            print(f"{f['severity']} {f['check']}: {f['message']}")
    return 0 if ok else 1


def render_provider_argv(row, prompt, run_id=""):
    return provider_launch_argv(row, prompt, run_id)


def cmd_providers_render(args):
    names = parse_agent_csv(args.agent)
    row = provider_by_name(names[0]) if names else None
    if not row:
        sys.exit(f"m8shift-runtime: no provider entry for {args.agent}")
    errors = [f for f in provider_findings(
        {"schema": "m8shift.providers.v1", "agents": [row]}
    ) if f["severity"] == "error"]
    if errors:
        sys.exit(f"m8shift-runtime: provider entry for {args.agent} is invalid: "
                 + "; ".join(f["message"] for f in errors))
    argv_template, platform_key = select_provider_argv(row)
    if not argv_template:
        sys.exit(f"m8shift-runtime: provider entry for {args.agent} has no argv")
    try:
        argv = provider_launch_argv(row, args.prompt, args.run)
    except ValueError as exc:
        sys.exit(f"m8shift-runtime: provider entry for {args.agent} is invalid: {exc}")
    payload = {
        "agent": row.get("name"),
        "argv": argv,
        "mode": row.get("mode"),
        "provider": row.get("provider"),
        "platform": platform_key or sys.platform,
    }
    if args.json:
        print(json.dumps(payload, ensure_ascii=False, sort_keys=True))
    else:
        print(json.dumps(argv, ensure_ascii=False))
    return 0


def read_consult_brief(path):
    """Read one bounded regular brief without following a final symlink."""
    absolute = os.path.abspath(path)
    try:
        st = os.lstat(absolute)
    except OSError as exc:
        raise ValueError(f"cannot read brief file: {exc.__class__.__name__}")
    if stat.S_ISLNK(st.st_mode) or not stat.S_ISREG(st.st_mode):
        raise ValueError("brief file must be a regular non-symlink file")
    if st.st_size > CONSULT_MAX_BRIEF_BYTES:
        raise ValueError(
            f"brief file exceeds {CONSULT_MAX_BRIEF_BYTES} bytes")
    try:
        with open(absolute, "rb") as fh:
            raw = fh.read(CONSULT_MAX_BRIEF_BYTES + 1)
    except OSError as exc:
        raise ValueError(f"cannot read brief file: {exc.__class__.__name__}")
    if len(raw) > CONSULT_MAX_BRIEF_BYTES:
        raise ValueError(
            f"brief file exceeds {CONSULT_MAX_BRIEF_BYTES} bytes")
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError:
        raise ValueError("brief file must be valid UTF-8")
    if not text.strip():
        raise ValueError("brief file must contain text")
    return text


def redact_consult_brief(text):
    """Redact credential shapes and the operator's RFC 052 denylist."""
    redacted = text
    for pattern in CONSULT_SECRET_PATTERNS:
        redacted = pattern.sub("[REDACTED]", redacted)
    try:
        core = load_core()
        rules, _allows, _findings = core._load_denylist()
        redacted = core._denylist_redact(redacted, rules)
    except Exception:  # noqa: BLE001 - unavailable denylist never exposes more
        pass
    return redacted


def consult_response_target(relative):
    """Resolve a response artifact strictly inside the ignored runtime tree."""
    if not isinstance(relative, str) or not relative.strip():
        raise ValueError("--save-response requires a relative runtime path")
    relative = relative.strip()
    if os.path.isabs(relative) or relative.startswith(("/", "\\")):
        raise ValueError("--save-response must be relative to the kit")
    if any(part in ("", ".", "..") for part in re.split(r"[/\\]", relative)):
        raise ValueError("--save-response contains an unsafe path segment")
    target = os.path.abspath(os.path.join(HERE, relative))
    runtime = os.path.abspath(RUNTIME_DIR)
    try:
        inside = os.path.commonpath([runtime, target]) == runtime
    except ValueError:
        inside = False
    if not inside or target == runtime:
        raise ValueError("--save-response must stay under .m8shift/runtime/")
    reject_symlinked_runtime_path(target, ValueError)
    stored = os.path.relpath(target, HERE).replace(os.sep, "/")
    return target, stored


def write_consult_response(path, raw):
    """Create a private response artifact without overwriting or symlink traversal."""
    reject_symlinked_runtime_path(path, OSError)
    os.makedirs(os.path.dirname(path), mode=0o700, exist_ok=True)
    reject_symlinked_runtime_path(path, OSError)
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL
    if hasattr(os, "O_NOFOLLOW"):
        flags |= os.O_NOFOLLOW
    fd = os.open(path, flags, 0o600)
    with os.fdopen(fd, "wb") as fh:
        fh.write(raw)
        fh.flush()
        os.fsync(fh.fileno())


def consult_process_env(row, root, run_id):
    allow = row.get("env_allowlist") or []
    if not isinstance(allow, list):
        raise ValueError("provider env_allowlist must be an array")
    env = {name: os.environ[name] for name in allow
           if isinstance(name, str) and name in os.environ}
    derived = {
        "M8SHIFT_ROOT": root,
        "M8SHIFT_AGENT": row.get("name", ""),
        "M8SHIFT_RUN_ID": run_id,
    }
    for name, value in derived.items():
        if name in allow:
            env[name] = value
    return env


def terminate_consult_process(proc):
    """Terminate the whole consult process group, then hard-kill if needed."""
    try:
        if os.name == "nt":  # pragma: no cover - Windows-only process control
            proc.terminate()
        else:
            os.killpg(proc.pid, signal.SIGTERM)
        proc.wait(timeout=2)
        return
    except (OSError, subprocess.TimeoutExpired):
        pass
    try:
        if os.name == "nt":  # pragma: no cover - Windows-only process control
            proc.kill()
        else:
            os.killpg(proc.pid, signal.SIGKILL)
    except OSError:
        pass
    try:
        proc.wait(timeout=2)
    except subprocess.TimeoutExpired:
        pass


def run_consult_process(argv, root, env, timeout_s, max_output_bytes):
    """Run shell-free argv with bounded capture and concurrent pipe draining."""
    creationflags = 0
    popen_extra = {}
    if os.name == "nt":  # pragma: no cover - Windows-only process control
        creationflags = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
    else:
        popen_extra["start_new_session"] = True
    proc = subprocess.Popen(
        argv, cwd=root, env=env, stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, shell=False,
        creationflags=creationflags, **popen_extra,
    )
    stdout_chunks = []
    stdout_total = [0]
    stdout_stored = [0]

    def drain(stream, keep):
        try:
            while True:
                chunk = stream.read(64 * 1024)
                if not chunk:
                    return
                if keep:
                    stdout_total[0] += len(chunk)
                    remaining = max_output_bytes - stdout_stored[0]
                    if remaining > 0:
                        kept = chunk[:remaining]
                        stdout_chunks.append(kept)
                        stdout_stored[0] += len(kept)
        except (OSError, ValueError):
            return

    threads = [
        threading.Thread(target=drain, args=(proc.stdout, True), daemon=True),
        threading.Thread(target=drain, args=(proc.stderr, False), daemon=True),
    ]
    for thread in threads:
        thread.start()
    timed_out = False
    try:
        returncode = proc.wait(timeout=timeout_s)
    except subprocess.TimeoutExpired:
        timed_out = True
        terminate_consult_process(proc)
        returncode = proc.returncode
    for thread in threads:
        thread.join(timeout=5)
    drain_incomplete = any(thread.is_alive() for thread in threads)
    if drain_incomplete:
        for stream in (proc.stdout, proc.stderr):
            try:
                stream.close()
            except OSError:
                pass
        for thread in threads:
            thread.join(timeout=1)
    raw = b"".join(stdout_chunks)
    return {
        "returncode": returncode,
        "stdout": raw,
        "truncated": stdout_total[0] > len(raw) or drain_incomplete,
        "timed_out": timed_out,
    }


def consult_child_disposition(outcome, response):
    """Return one bounded, non-secret child outcome for the consult ledger."""
    if outcome.get("timed_out"):
        return "timed_out"
    empty = not response
    if outcome.get("returncode") == 0:
        return "exited_zero_empty" if empty else "exited_zero_output"
    return "exited_nonzero_empty" if empty else "exited_nonzero_output"


def consult_record_is_valid(record, require_child=False):
    """Validate terminal consult enums while accepting pre-#343 v1 rows."""
    if (record.get("schema") != CONSULT_SCHEMA
            or record.get("classification") not in CONSULT_CLASSIFICATIONS):
        return False
    child_keys = (
        "child_started", "child_returncode", "child_timed_out",
        "child_output_truncated", "child_disposition",
    )
    present = [key in record for key in child_keys]
    if not any(present):
        return not require_child
    if not all(present):
        return False
    structurally_valid = (
        isinstance(record["child_started"], bool)
        and (record["child_returncode"] is None
             or type(record["child_returncode"]) is int)
        and isinstance(record["child_timed_out"], bool)
        and isinstance(record["child_output_truncated"], bool)
        and record["child_disposition"] in CONSULT_CHILD_DISPOSITIONS
    )
    if not structurally_valid:
        return False
    if not record["child_started"]:
        return (record["child_returncode"] is None
                and not record["child_timed_out"]
                and not record["child_output_truncated"]
                and record["child_disposition"] == "not_started")
    return (record["child_disposition"] != "not_started"
            and (record["child_timed_out"]
                 == (record["child_disposition"] == "timed_out"))
            and ("response_truncated" not in record
                 or record["child_output_truncated"]
                 == bool(record["response_truncated"])))


def consult_record_base(consult_id, requester, responder, row, brief,
                        root, timeout_s, max_output_bytes, response_sink):
    redacted = redact_consult_brief(brief)
    redacted_raw = redacted.encode("utf-8")
    return {
        "schema": CONSULT_SCHEMA,
        "authority": "advisory",
        "consult_id": consult_id,
        "at": iso(),
        "requester": requester,
        "responder": responder,
        "root_fingerprint": "sha256:" + hashlib.sha256(
            root.encode("utf-8")).hexdigest(),
        "provider": row.get("provider", "") if isinstance(row, dict) else "",
        "model": row.get("model", "") if isinstance(row, dict) else "",
        "brief_redacted": redacted,
        "brief_sha256": hashlib.sha256(redacted_raw).hexdigest(),
        "brief_bytes": len(redacted_raw),
        "compiled_argv_sha256": "",
        "sandbox": "",
        "cwd_attested": False,
        "prompt_attested": False,
        "timeout_seconds": timeout_s,
        "max_output_bytes": max_output_bytes,
        "classification": "launch_refused",
        "child_started": False,
        "child_returncode": None,
        "child_timed_out": False,
        "child_output_truncated": False,
        "child_disposition": "not_started",
        "response_sha256": hashlib.sha256(b"").hexdigest(),
        "response_bytes": 0,
        "response_truncated": False,
        "response_sink": response_sink,
        "response_saved": False,
    }


def append_consult_record(record):
    if not consult_record_is_valid(record, require_child=True):
        raise ValueError("invalid consult terminal record")
    append_jsonl(CONSULTS, record)


def cmd_consult(args):
    if not 1 <= args.timeout <= CONSULT_MAX_TIMEOUT_S:
        print(f"m8shift-runtime: --timeout must be between 1 and "
              f"{CONSULT_MAX_TIMEOUT_S} seconds", file=sys.stderr)
        return 2
    if not 1 <= args.max_output_bytes <= CONSULT_MAX_OUTPUT_BYTES:
        print(f"m8shift-runtime: --max-output-bytes must be between 1 and "
              f"{CONSULT_MAX_OUTPUT_BYTES}", file=sys.stderr)
        return 2
    requester = parse_agent_csv(args.requester)
    responder = parse_agent_csv(args.responder)
    if len(requester) != 1 or len(responder) != 1:
        print("m8shift-runtime: consult requires one valid requester and responder",
              file=sys.stderr)
        return 2
    try:
        brief = read_consult_brief(args.brief_file)
    except ValueError as exc:
        print(f"m8shift-runtime: {exc}", file=sys.stderr)
        return 2
    root = os.path.realpath(HERE)
    consult_id = "consult-" + uuid.uuid4().hex
    row = provider_by_name(responder[0])
    response_path = ""
    response_sink = "stdout"
    path_error = ""
    if args.save_response:
        try:
            response_path, response_sink = consult_response_target(args.save_response)
            if os.path.lexists(response_path):
                raise ValueError("--save-response target already exists")
        except ValueError as exc:
            path_error = str(exc)
            response_sink = "invalid"
    record = consult_record_base(
        consult_id, requester[0], responder[0], row, brief, root,
        args.timeout, args.max_output_bytes, response_sink,
    )

    refusal = path_error
    if row is None:
        refusal = refusal or "responder has no active provider row"
    if row is not None and not refusal:
        errors = [finding for finding in provider_entry_findings(
            row, f"agent {responder[0]}") if finding["severity"] == "error"]
        if errors:
            refusal = "responder provider row is not launchable"
    compiled = None
    if not refusal:
        try:
            compiled = compile_consult_argv(row, brief, root, consult_id)
            argv_raw = json.dumps(
                compiled["argv"], ensure_ascii=False,
                separators=(",", ":"),
            ).encode("utf-8")
            record["compiled_argv_sha256"] = hashlib.sha256(argv_raw).hexdigest()
            record["sandbox"] = compiled["attestation"]["sandbox"]
            record["cwd_attested"] = compiled["attestation"]["cwd"] == root
            record["prompt_attested"] = compiled["attestation"]["prompt"] == "literal"
        except ValueError as exc:
            refusal = str(exc)
    if refusal:
        append_consult_record(record)
        print(f"m8shift-runtime: consult {consult_id} launch_refused: {refusal}",
              file=sys.stderr)
        return 2

    try:
        outcome = run_consult_process(
            compiled["argv"], root,
            consult_process_env(row, root, consult_id),
            args.timeout, args.max_output_bytes,
        )
    except (OSError, ValueError) as exc:
        append_consult_record(record)
        print(f"m8shift-runtime: consult {consult_id} launch_refused: "
              f"{exc.__class__.__name__}", file=sys.stderr)
        return 2

    response = outcome["stdout"]
    try:
        decoded = response.decode("utf-8")
    except UnicodeDecodeError:
        decoded = None
    empty_review = decoded is not None and not decoded.strip()
    record["child_started"] = True
    record["child_returncode"] = (
        outcome["returncode"] if isinstance(outcome.get("returncode"), int) else None
    )
    record["child_timed_out"] = bool(outcome["timed_out"])
    record["child_output_truncated"] = bool(outcome["truncated"])
    record["child_disposition"] = consult_child_disposition(outcome, response)
    record["response_sha256"] = hashlib.sha256(response).hexdigest()
    record["response_bytes"] = len(response)
    record["response_truncated"] = bool(outcome["truncated"])
    if outcome["timed_out"]:
        classification = "timed_out"
        exit_code = 124
    elif outcome["returncode"] != 0:
        classification = "provider_failed"
        exit_code = 1
    else:
        if decoded is None or empty_review:
            classification = "invalid_output"
            exit_code = 65
        else:
            classification = "completed"
            exit_code = 0
    if response_path and classification != "invalid_output":
        try:
            write_consult_response(response_path, response)
            record["response_saved"] = True
        except OSError:
            classification = "invalid_output"
            exit_code = 65
    record["classification"] = classification
    append_consult_record(record)

    if response_sink == "stdout" and classification != "invalid_output" and response:
        sys.stdout.buffer.write(response)
        sys.stdout.buffer.flush()
    elif response_path and record["response_saved"]:
        print(f"✓ consult {consult_id} {classification}; response saved to {response_sink}")
    if classification != "completed":
        empty_note = ""
        if empty_review:
            empty_note = (f": empty reviewer output ({record['child_disposition']}); "
                          "an empty review is not a verdict")
        print(f"m8shift-runtime: consult {consult_id} {classification}{empty_note}",
              file=sys.stderr)
    return exit_code


def load_fleet_spec(path):
    doc, err = read_json_diagnostic(os.path.abspath(path), {})
    if err:
        raise ValueError(f"cannot read fleet spec: {err}")
    if not isinstance(doc, dict) or doc.get("schema") != FLEET_SPEC_SCHEMA:
        raise ValueError(f"fleet spec must use schema {FLEET_SPEC_SCHEMA}")
    rows = doc.get("agents")
    if not isinstance(rows, list) or not rows:
        raise ValueError("fleet spec agents must be a non-empty list")
    seen = set()
    normalized = []
    for index, row in enumerate(rows):
        if not isinstance(row, dict):
            raise ValueError(f"agents[{index}] must be an object")
        name = row.get("name", "")
        template = row.get("template", "")
        model = row.get("model", "")
        desired = row.get("desired", "running")
        if not isinstance(name, str) or not AGENT_RE.fullmatch(name):
            raise ValueError(f"agents[{index}].name is invalid")
        if name in seen:
            raise ValueError(f"duplicate fleet agent {name}")
        seen.add(name)
        if not isinstance(template, str) or not AGENT_RE.fullmatch(template):
            raise ValueError(f"{name} template must name a provider example")
        if not isinstance(model, str) or model == PROVIDER_MODEL_UNSET \
                or MODEL_ID_RE.fullmatch(model) is None:
            raise ValueError(f"{name} requires an explicit valid model")
        if desired not in FLEET_DESIRED:
            raise ValueError(f"{name} desired must be running or stopped")
        normalized.append({
            "name": name, "template": template, "model": model,
            "desired": desired,
        })
    return {"schema": FLEET_SPEC_SCHEMA, "agents": normalized}


def fleet_templates(registry):
    out = {}
    for row in registry.get("examples", []):
        if isinstance(row, dict) and isinstance(row.get("name"), str):
            out[row["name"]] = row
    return out


def fleet_identity_relpath(agent):
    return os.path.join(".m8shift", "runtime", "identities", f"{agent}.md")


def fleet_identity_path(agent):
    return os.path.join(FLEET_IDENTITIES_DIR, f"{agent}.md")


def fleet_identity_text(agent):
    return (
        "# M8Shift exact agent identity\n\n"
        f"You are the exact M8Shift roster identity `{agent}`.\n"
        f"For this process, `M8SHIFT_AGENT={agent}` is authoritative.\n"
        "Never claim, append, release, or report work as a similar identity. "
        "Read M8SHIFT.protocol.md and use only the exact identity above.\n"
    )


def fleet_project_ref():
    """Opaque binding for durable records; never persists the checkout path."""
    return hashlib.sha256(os.path.realpath(HERE).encode("utf-8")).hexdigest()


def fleet_lane_path(agent):
    return os.path.join(FLEET_LANES_DIR, f"{agent}.json")


def fleet_session_path(session_ref):
    return os.path.join(FLEET_SESSIONS_DIR, f"{session_ref}.json")


def write_fleet_bytes_atomic(path, raw):
    """Crash-consistent restricted replacement of already-validated bytes."""
    if not isinstance(raw, bytes):
        raise TypeError("fleet atomic payload must be bytes")
    reject_symlinked_runtime_path(path)
    parent = os.path.dirname(path)
    os.makedirs(parent, mode=0o700, exist_ok=True)
    reject_symlinked_runtime_path(path)
    tmp = f"{path}.tmp.{os.getpid()}.{uuid.uuid4().hex}"
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL
    if hasattr(os, "O_NOFOLLOW"):
        flags |= os.O_NOFOLLOW
    fd = os.open(tmp, flags, 0o600)
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(raw)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, path)
        try:
            dir_fd = os.open(parent, os.O_RDONLY)
        except OSError:
            dir_fd = -1
        if dir_fd >= 0:
            try:
                os.fsync(dir_fd)
            finally:
                os.close(dir_fd)
    finally:
        try:
            os.unlink(tmp)
        except OSError:
            pass


def write_fleet_json_atomic(path, doc):
    """Crash-consistent, restricted, non-symlink-following fleet JSON write."""
    write_fleet_bytes_atomic(path, canonical_json_bytes(doc))


def acquire_fleet_supervisor_lock():
    """Atomically serialize supervisor startup; recovery is operator-only."""
    os.makedirs(FLEET_DIR, mode=0o700, exist_ok=True)
    reject_symlinked_runtime_path(FLEET_SUPERVISOR_LOCK)
    token = uuid.uuid4().hex
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL
    if hasattr(os, "O_NOFOLLOW"):
        flags |= os.O_NOFOLLOW
    try:
        fd = os.open(FLEET_SUPERVISOR_LOCK, flags, 0o600)
    except FileExistsError:
        raise ValueError(
            "fleet supervisor startup lock is busy or stale; inspect fleet health "
            "and use fleet resolve --control only after confirming no supervisor "
            "startup is active")
    try:
        payload = canonical_json_bytes({
            "schema": "m8shift.fleet.supervisor-lock.v1",
            "pid": os.getpid(), "token": token, "created_at": iso(),
        })
        with os.fdopen(fd, "wb") as fh:
            fh.write(payload)
            fh.flush()
            os.fsync(fh.fileno())
    except Exception:
        try:
            os.unlink(FLEET_SUPERVISOR_LOCK)
        except OSError:
            pass
        raise
    return token


def release_fleet_supervisor_lock(token):
    """Remove only the startup lock carrying our unguessable token."""
    doc, err = read_json_diagnostic(FLEET_SUPERVISOR_LOCK, {})
    if not err and isinstance(doc, dict) and doc.get("token") == token:
        try:
            os.unlink(FLEET_SUPERVISOR_LOCK)
        except OSError:
            pass


def fleet_process_start_ref(pid):
    """Return a stable start identity for a live pid, or an empty string.

    Linux exposes an unambiguous boot-id + /proc start tick.  Other POSIX hosts
    use ps lstart; Windows keeps the conservative pid-only probe unavailable so
    startup reconciliation fails closed instead of adopting a reused pid.
    """
    if not listener_pid_alive(pid):
        return ""
    if sys.platform.startswith("linux"):
        try:
            with open(f"/proc/{pid}/stat", encoding="utf-8") as fh:
                fields = fh.read().rsplit(")", 1)[1].split()
            with open("/proc/sys/kernel/random/boot_id", encoding="utf-8") as fh:
                boot_id = fh.read().strip()
            start_ticks = fields[19]
            if boot_id and start_ticks.isdigit():
                return f"linux:{boot_id}:{start_ticks}"
        except (OSError, IndexError):
            return ""
    if os.name == "nt":  # pragma: no cover - exercised only on Windows hosts
        try:
            import ctypes
            from ctypes import wintypes
            process = ctypes.windll.kernel32.OpenProcess(0x1000, False, int(pid))
            if not process:
                return ""
            created = wintypes.FILETIME()
            exited = wintypes.FILETIME()
            kernel = wintypes.FILETIME()
            user = wintypes.FILETIME()
            ok = ctypes.windll.kernel32.GetProcessTimes(
                process, ctypes.byref(created), ctypes.byref(exited),
                ctypes.byref(kernel), ctypes.byref(user))
            ctypes.windll.kernel32.CloseHandle(process)
            if not ok:
                return ""
            value = (created.dwHighDateTime << 32) | created.dwLowDateTime
            return f"windows:{value}" if value else ""
        except (AttributeError, OSError, ValueError):
            return ""
    else:
        try:
            result = subprocess.run(
                ["ps", "-o", "lstart=", "-p", str(pid)],
                capture_output=True, text=True, timeout=5,
            )
        except (OSError, subprocess.TimeoutExpired):
            return ""
        value = " ".join((result.stdout or "").split())
        return f"posix:{value}" if result.returncode == 0 and value else ""


def fleet_provider_rows():
    registry = load_provider_registry()
    return {row.get("name"): row for row in registry.get("agents", [])
            if isinstance(row, dict) and isinstance(row.get("name"), str)}


def load_fleet_lane(agent):
    """Strictly validate one durable lane. Absence is distinct from corruption."""
    path = fleet_lane_path(agent)
    doc, err = read_json_diagnostic(path, {})
    if err:
        raise ValueError(f"durable lane {agent} is corrupt: {err}")
    if not doc:
        return None
    required = {"schema", "project_ref", "identity", "provider", "model",
                "pid", "process_start_ref", "session_ref", "desired",
                "backend", "status", "updated_at"}
    if set(doc) != required or doc.get("schema") != FLEET_LANE_SCHEMA:
        raise ValueError(f"durable lane {agent} has an invalid schema or fields")
    if doc.get("project_ref") != fleet_project_ref() or doc.get("identity") != agent:
        raise ValueError(f"durable lane {agent} has a mismatched project/identity binding")
    if doc.get("desired") not in FLEET_DESIRED:
        raise ValueError(f"durable lane {agent} has an invalid desired state")
    if doc.get("status") not in {"running", "stopped", "missing",
                                 "needs_reconciliation"}:
        raise ValueError(f"durable lane {agent} has an invalid status")
    for field in ("provider", "model", "process_start_ref", "session_ref",
                  "backend", "updated_at"):
        if not isinstance(doc.get(field), str):
            raise ValueError(f"durable lane {agent} has invalid {field}")
    pid = doc.get("pid")
    if pid is not None and (not isinstance(pid, int) or isinstance(pid, bool) or pid <= 0):
        raise ValueError(f"durable lane {agent} has an invalid pid")
    if doc["status"] == "running" and (pid is None or not doc["process_start_ref"]):
        raise ValueError(f"durable lane {agent} lacks running process identity")
    return doc


def write_fleet_session(agent, provider, model, session_ref):
    doc = {"schema": FLEET_SESSION_SCHEMA, "project_ref": fleet_project_ref(),
           "identity": agent, "provider": provider, "model": model,
           "session_ref": session_ref, "created_at": iso()}
    write_fleet_json_atomic(fleet_session_path(session_ref), doc)


def load_fleet_control():
    doc, err = read_json_diagnostic(FLEET_CONTROL, {})
    if err:
        raise ValueError(f"durable fleet control is corrupt: {err}")
    if not doc:
        return None
    required = {"schema", "project_ref", "pid", "process_start_ref", "backend",
                "spec_digest", "state", "ticks", "updated_at"}
    if set(doc) != required or doc.get("schema") != FLEET_CONTROL_SCHEMA \
            or doc.get("project_ref") != fleet_project_ref():
        raise ValueError("durable fleet control has an invalid schema/project binding")
    if doc.get("state") not in {"running", "stopped"} \
            or not isinstance(doc.get("ticks"), int):
        raise ValueError("durable fleet control has invalid lifecycle fields")
    if doc.get("pid") is not None and (not isinstance(doc.get("pid"), int)
                                       or isinstance(doc.get("pid"), bool)
                                       or doc.get("pid") <= 0):
        raise ValueError("durable fleet control has an invalid pid")
    for field in ("process_start_ref", "backend", "spec_digest", "updated_at"):
        if not isinstance(doc.get(field), str):
            raise ValueError(f"durable fleet control has invalid {field}")
    return doc


def fleet_supervisor_health():
    try:
        control = load_fleet_control()
    except ValueError as exc:
        return {"status": "needs_reconciliation", "reason": str(exc),
                "backend": "", "durability_tier": "unknown", "pid": None}
    backend_doc, backend_err = read_json_diagnostic(FLEET_SUPERVISOR_BACKEND, {})
    if backend_err:
        return {"status": "needs_reconciliation",
                "reason": f"fleet service record is corrupt: {backend_err}",
                "backend": "", "durability_tier": "unknown", "pid": None}
    if not control:
        return {"status": "stopped", "reason": "", "backend": "",
                "durability_tier": "none", "pid": None}
    pid = control["pid"]
    alive = bool(pid and listener_pid_alive(pid))
    exact = bool(alive and control["process_start_ref"] and
                 fleet_process_start_ref(pid) == control["process_start_ref"])
    if alive and not exact:
        status = "needs_reconciliation"
        reason = "supervisor pid/start identity is ambiguous"
    elif exact:
        status = "running"
        reason = ""
    elif control["state"] == "running":
        status = "missing"
        reason = "durable desired-running supervisor is not resident"
    else:
        status = "stopped"
        reason = ""
    backend = control.get("backend", "")
    native = backend in LISTENER_SERVICE_BACKENDS and bool(backend_doc)
    return {"status": status, "reason": reason, "backend": backend,
            "durability_tier": "native-service" if native else "local-detached",
            "pid": pid if exact else None, "ticks": control["ticks"],
            "updated_at": control["updated_at"]}


def fleet_spec_digest(spec):
    return hashlib.sha256(canonical_json_bytes(spec)).hexdigest()


def write_fleet_control(spec, args, state, ticks=0):
    pid = os.getpid() if state == "running" else None
    start_ref = fleet_process_start_ref(pid) if pid else ""
    if state == "running" and not start_ref:
        # Our own start identity is stable; an empty probe here is transient
        # (e.g. a `ps` hiccup).  Never bake it into durable state: a persisted
        # empty ref would later be misread as a reused-pid mismatch and orphan
        # or double-launch this supervisor.  Preserve the last good ref.
        previous, _prev_err = read_json_diagnostic(FLEET_CONTROL, {})
        if isinstance(previous, dict) and previous.get("pid") == pid \
                and isinstance(previous.get("process_start_ref"), str) \
                and previous.get("process_start_ref"):
            start_ref = previous["process_start_ref"]
    doc = {"schema": FLEET_CONTROL_SCHEMA, "project_ref": fleet_project_ref(),
           "pid": pid, "process_start_ref": start_ref,
           "backend": getattr(args, "_selected_backend", args.backend),
           "spec_digest": fleet_spec_digest(spec),
           "state": state, "ticks": ticks, "updated_at": iso()}
    write_fleet_json_atomic(FLEET_CONTROL, doc)
    return doc


def fleet_supervisor_child_argv(args, backend):
    argv = [sys.executable, SELF_PATH, "fleet", "supervise",
            "--spec", os.path.abspath(args.spec), "--backend", backend,
            "--poll-interval", str(args.poll_interval),
        "--grace", str(args.grace), "--service-payload"]
    if args.runner:
        argv += ["--runner", os.path.abspath(args.runner)]
    if args.max_ticks:
        argv += ["--max-ticks", str(args.max_ticks)]
    if getattr(args, "reconcile_control", False):
        argv.append("--reconcile-control")
    return argv


def fleet_supervisor_service_plan(backend, args):
    """Render the existing OS-service seam around the one fleet control plane."""
    label = listener_service_label("fleet-supervisor")
    child = fleet_supervisor_child_argv(args, backend)
    if backend == "launchd":
        service_file = os.path.join(FLEET_DIR, f"{label}.plist")
        launchd_doc = launchd_plist_doc(
            label, child, HERE, FLEET_SUPERVISOR_LOG)
        launchd_doc["KeepAlive"] = True
        launchd_doc["ThrottleInterval"] = 5
        content = plistlib.dumps(launchd_doc, fmt=plistlib.FMT_XML).decode("utf-8")
        uid = os.getuid() if hasattr(os, "getuid") else 0
        domain = f"gui/{uid}"
        install = [
            {"argv": ["launchctl", "bootout", f"{domain}/{label}"],
             "required": False},
            {"argv": ["launchctl", "bootstrap", domain, service_file],
             "required": True},
        ]
        uninstall = [{"argv": ["launchctl", "bootout", f"{domain}/{label}"],
                      "required": False}]
    elif backend == "systemd":
        unit = f"{label}.service"
        service_file = os.path.join(FLEET_DIR, unit)
        content = systemd_unit_text(
            label, child, HERE, FLEET_SUPERVISOR_LOG).replace(
                "Restart=no\n", "Restart=on-failure\nRestartSec=5\n")
        install = [
            {"argv": ["systemctl", "--user", "link", service_file], "required": True},
            {"argv": ["systemctl", "--user", "start", unit], "required": True},
        ]
        uninstall = [
            {"argv": ["systemctl", "--user", "stop", unit], "required": False},
            {"argv": ["systemctl", "--user", "disable", unit], "required": False},
        ]
    elif backend == "windows":
        service_file = os.path.join(FLEET_DIR, f"{label}.task.json")
        command = windows_task_command(child)
        content = json.dumps({"schema": LISTENER_BACKEND_SCHEMA,
                              "task_name": label, "schedule": "ONCE",
                              "command": command},
                             ensure_ascii=False, sort_keys=True, indent=2) + "\n"
        install = [
            {"argv": ["schtasks", "/Create", "/F", "/SC", "ONCE", "/ST", "00:00",
                      "/TN", label, "/TR", command], "required": True},
            {"argv": ["schtasks", "/Run", "/TN", label], "required": True},
        ]
        uninstall = [
            {"argv": ["schtasks", "/End", "/TN", label], "required": False},
            {"argv": ["schtasks", "/Delete", "/TN", label, "/F"], "required": False},
        ]
    else:
        raise ValueError(f"no fleet service plan for backend {backend}")
    return {"backend": backend, "label": label, "service_file": service_file,
            "content": content, "child_argv": child,
            "install": install, "uninstall": uninstall}


def confirm_detached_fleet_supervisor(proc, timeout=5.0):
    """Confirm the detached child passed startup guards and owns control."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if proc.poll() is not None:
            raise ValueError(
                f"detached fleet supervisor exited during startup (rc {proc.returncode}); "
                f"inspect {os.path.relpath(FLEET_SUPERVISOR_LOG, HERE)}")
        try:
            control = load_fleet_control()
        except ValueError:
            control = None
        if control and control.get("state") == "running" \
                and control.get("pid") == proc.pid \
                and control.get("process_start_ref"):
            current = fleet_process_start_ref(proc.pid)
            if current and current == control["process_start_ref"]:
                return control
        time.sleep(0.05)
    try:
        listener_terminate_group(proc.pid, 0.0)
    except OSError:
        pass
    raise ValueError(
        "detached fleet supervisor did not publish verifiable running control "
        f"within {timeout:g}s; child stopped fail-closed")


def detach_fleet_supervisor(args, backend):
    child = fleet_supervisor_child_argv(args, backend)
    os.makedirs(FLEET_DIR, exist_ok=True)
    env = os.environ.copy()
    popen_kwargs = {"stdin": subprocess.DEVNULL, "cwd": HERE, "env": env}
    if os.name == "nt":  # pragma: no cover - Windows hosts
        popen_kwargs["creationflags"] = (
            getattr(subprocess, "DETACHED_PROCESS", 0x00000008)
            | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0x00000200)
            | getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000))
    else:
        popen_kwargs["start_new_session"] = True
    with open(FLEET_SUPERVISOR_LOG, "ab") as log_fh:
        popen_kwargs["stdout"] = log_fh
        popen_kwargs["stderr"] = log_fh
        proc = subprocess.Popen(child, **popen_kwargs)
    write_text_atomic(FLEET_SUPERVISOR_PID, f"{proc.pid}\n")
    confirm_detached_fleet_supervisor(proc)
    return proc.pid


def install_fleet_service_backend(plan):
    os.makedirs(FLEET_DIR, exist_ok=True)
    write_text_atomic(plan["service_file"], plan["content"])
    record = {"schema": LISTENER_BACKEND_SCHEMA, "backend": plan["backend"],
              "label": plan["label"],
              "service_file": os.path.relpath(plan["service_file"], HERE),
              "installed_at": iso(), "uninstall": plan["uninstall"],
              "last_error": ""}
    write_fleet_json_atomic(FLEET_SUPERVISOR_BACKEND, record)
    for step in plan["install"]:
        detail = run_service_argv(step["argv"])
        if detail and step.get("required", True):
            record["last_error"] = detail[:300]
            write_fleet_json_atomic(FLEET_SUPERVISOR_BACKEND, record)
            print(f"m8shift-runtime: {plan['backend']} fleet service install failed: "
                  f"{detail}", file=sys.stderr)
            return 1
    return 0


def stop_fleet_supervisor(grace):
    """Stop service resurrection first, then the exact supervisor process group."""
    control = load_fleet_control()
    backend, backend_err = read_json_diagnostic(FLEET_SUPERVISOR_BACKEND, {})
    if backend_err:
        raise ValueError(f"fleet service record is corrupt: {backend_err}")
    if backend:
        for step in backend.get("uninstall") or []:
            argv = step.get("argv") if isinstance(step, dict) else None
            if isinstance(argv, list) and argv and all(
                    isinstance(item, str) and item for item in argv):
                run_service_argv(argv)
        service_file = backend.get("service_file", "")
        path = (service_file if os.path.isabs(service_file) else
                os.path.join(HERE, service_file))
        if service_file and os.path.realpath(path).startswith(
                os.path.realpath(FLEET_DIR) + os.sep):
            try:
                os.unlink(path)
            except OSError:
                pass
        try:
            os.unlink(FLEET_SUPERVISOR_BACKEND)
        except OSError:
            pass
    if not control:
        return False
    if not control["pid"] or not listener_pid_alive(control["pid"]):
        stopped = dict(control)
        stopped.update(pid=None, process_start_ref="", state="stopped", updated_at=iso())
        write_fleet_json_atomic(FLEET_CONTROL, stopped)
        try:
            os.unlink(FLEET_SUPERVISOR_PID)
        except OSError:
            pass
        return False
    current = fleet_process_start_ref(control["pid"])
    if current and control["process_start_ref"] \
            and current != control["process_start_ref"]:
        # A NON-EMPTY persisted ref that differs from a non-empty live probe is a
        # determinate mismatch: the persisted pid now belongs to a different,
        # unrelated process, so the supervisor is already gone.  Never signal the
        # stranger -- just clear the stale control so nothing stays wedged.
        stopped = dict(control)
        stopped.update(pid=None, process_start_ref="", state="stopped",
                       updated_at=iso())
        write_fleet_json_atomic(FLEET_CONTROL, stopped)
        try:
            os.unlink(FLEET_SUPERVISOR_PID)
        except OSError:
            pass
        return False
    if not current or not control["process_start_ref"]:
        # Indeterminate: the live probe failed, or the persisted ref was never
        # recorded (empty).  Either way we cannot prove whose process the pid is,
        # so refuse to signal a possibly-live supervisor.  Retry once identity is
        # readable on both sides.
        raise ValueError("fleet supervisor pid/start identity is unverifiable; "
                         "refusing to signal it")
    if not listener_terminate_group(control["pid"], grace):
        raise ValueError(f"fleet supervisor pid {control['pid']} did not stop")
    stopped = dict(control)
    stopped.update(pid=None, process_start_ref="", state="stopped", updated_at=iso())
    write_fleet_json_atomic(FLEET_CONTROL, stopped)
    try:
        os.unlink(FLEET_SUPERVISOR_PID)
    except OSError:
        pass
    return True


def validate_fleet_session(lane):
    session_ref = lane.get("session_ref", "")
    if not session_ref or not re.fullmatch(r"[0-9a-f]{32}", session_ref):
        raise ValueError(f"durable lane {lane['identity']} has an invalid session ref")
    doc, err = read_json_diagnostic(fleet_session_path(session_ref), {})
    if err or not isinstance(doc, dict):
        raise ValueError(f"durable lane {lane['identity']} session record is corrupt")
    fields = {"schema", "project_ref", "identity", "provider", "model",
              "session_ref", "created_at"}
    if set(doc) != fields or not isinstance(doc.get("created_at"), str):
        raise ValueError(f"durable lane {lane['identity']} session record is invalid")
    expected = {"schema": FLEET_SESSION_SCHEMA,
                "project_ref": lane["project_ref"], "identity": lane["identity"],
                "provider": lane["provider"], "model": lane["model"],
                "session_ref": session_ref}
    if any(doc.get(key) != value for key, value in expected.items()):
        raise ValueError(f"durable lane {lane['identity']} session binding is stale")


def persist_fleet_lane(item, provider_row, listener, backend, status=None,
                       session_ref=""):
    pid = listener.get("pid")
    start_ref = fleet_process_start_ref(pid) if pid else ""
    previous = load_fleet_lane(item["name"])
    if pid and not start_ref and previous and previous.get("pid") == pid \
            and previous.get("process_start_ref"):
        # Never durably bake a live PID with an empty start ref (a transient
        # probe): a later readable tick would misread the empty ref as a
        # reused-pid mismatch.  Preserve the prior good ref for the same PID.
        start_ref = previous["process_start_ref"]
    effective_status = status or ("running" if pid and start_ref else "stopped")
    if effective_status == "running" and (not pid or not start_ref):
        raise ValueError(
            f"cannot durably adopt {item['name']}: process start identity unavailable")
    ref = session_ref or (previous or {}).get("session_ref", "") or uuid.uuid4().hex
    if not os.path.exists(fleet_session_path(ref)):
        write_fleet_session(item["name"], provider_row.get("provider", ""),
                            item["model"], ref)
    doc = {"schema": FLEET_LANE_SCHEMA, "project_ref": fleet_project_ref(),
           "identity": item["name"], "provider": provider_row.get("provider", ""),
           "model": item["model"], "pid": pid, "process_start_ref": start_ref,
           "session_ref": ref, "desired": item["desired"], "backend": backend,
           "status": effective_status,
           "updated_at": iso()}
    write_fleet_json_atomic(fleet_lane_path(item["name"]), doc)
    return doc


def fleet_provider_row(item, template):
    row = {key: value for key, value in template.items() if key != "//"}
    row["name"] = item["name"]
    row["model"] = item["model"]
    row["identity_schema"] = FLEET_IDENTITY_SCHEMA
    row["identity_file"] = fleet_identity_relpath(item["name"])
    return row


def fleet_relay_snapshot():
    try:
        core = load_core()
        lk = core.get_lock(core.load_or_die())
        return {
            "state": lk.get("state", ""), "holder": lk.get("holder", ""),
            "agents": list(core.active_agents(lk)), "turn": int(lk.get("turn", "0")),
            "session": lk.get("session", ""),
        }
    except (SystemExit, ValueError, TypeError):
        return {"state": "invalid", "holder": "", "agents": [], "turn": 0,
                "session": ""}


def fleet_listener_health(agent):
    exists, pid = read_listener_pid(agent)
    alive = bool(pid and listener_pid_alive(pid))
    state = read_listener_state(agent)
    if alive:
        status = "running"
    elif exists:
        status = "stale"
    elif state.get("phase") == "halted":
        status = "halted"
    else:
        status = "stopped"
    return {"status": status, "pid": pid if alive else None,
            "phase": state.get("phase", ""),
            "last_classification": state.get("last_classification", "")}


def build_fleet_plan(spec):
    registry = load_provider_registry()
    templates = fleet_templates(registry)
    providers = {row.get("name"): row for row in registry.get("agents", [])
                 if isinstance(row, dict)}
    relay = fleet_relay_snapshot()
    actions = []
    health = []
    for item in spec["agents"]:
        template = templates.get(item["template"])
        if template is None:
            raise ValueError(f"{item['name']} references missing provider template "
                             f"{item['template']}")
        candidate = fleet_provider_row(item, template)
        identity_ok = False
        try:
            identity_ok = read_text(fleet_identity_path(item["name"])) == \
                fleet_identity_text(item["name"])
        except OSError:
            pass
        listener = fleet_listener_health(item["name"])
        row = {
            "name": item["name"], "desired": item["desired"],
            "member": item["name"] in relay["agents"],
            "provider_ready": providers.get(item["name"]) == candidate,
            "identity_ready": identity_ok, "listener": listener,
        }
        health.append(row)
        if not row["identity_ready"]:
            actions.append({"action": "write_identity", "agent": item["name"]})
        if not row["provider_ready"]:
            actions.append({"action": "upsert_provider", "agent": item["name"]})
        if not row["member"]:
            actions.append({"action": "roster_add", "agent": item["name"]})
        observed_running = listener["status"] == "running"
        if item["desired"] == "running" and not observed_running:
            actions.append({"action": "start_listener", "agent": item["name"]})
        if item["desired"] == "stopped" and observed_running:
            actions.append({"action": "stop_listener", "agent": item["name"]})
    return {"schema": "m8shift.fleet.plan.v1", "relay": relay,
            "health": health, "actions": actions}


# ── RFC 081 / #331 — re-entrant fleet kit-upgrade transaction ───────────────

def fleet_upgrade_digest(data):
    return hashlib.sha256(canonical_json_bytes(data)).hexdigest()


def fleet_upgrade_path_digest(path):
    return hashlib.sha256(os.path.realpath(path).encode("utf-8")).hexdigest()


def fleet_upgrade_top_on_disk(root, observed_at=None):
    """Read one canonical top version through a bounded stable descriptor."""
    observed_at = observed_at or iso()
    result = {"status": "unreadable", "version": "", "observed_at": observed_at}
    path = os.path.join(os.path.realpath(root), "m8shift-top.py")
    try:
        before = os.lstat(path)
    except FileNotFoundError:
        result["status"] = "missing"
        return result
    except OSError:
        return result
    if stat.S_ISLNK(before.st_mode):
        result["status"] = "symlink_refused"
        return result
    if not stat.S_ISREG(before.st_mode):
        result["status"] = "non_regular"
        return result
    if before.st_size > FLEET_UPGRADE_TOP_FILE_MAX:
        result["status"] = "oversized"
        return result
    flags = os.O_RDONLY
    if hasattr(os, "O_CLOEXEC"):
        flags |= os.O_CLOEXEC
    if hasattr(os, "O_NOFOLLOW"):
        flags |= os.O_NOFOLLOW
    fd = None
    try:
        fd = os.open(path, flags)
        opened = os.fstat(fd)
        if (not stat.S_ISREG(opened.st_mode)
                or opened.st_size > FLEET_UPGRADE_TOP_FILE_MAX
                or (opened.st_dev, opened.st_ino) != (before.st_dev, before.st_ino)):
            result["status"] = "changed_during_read"
            return result
        chunks, remaining = [], FLEET_UPGRADE_TOP_PREFIX_MAX
        while remaining:
            chunk = os.read(fd, min(8192, remaining))
            if not chunk:
                break
            chunks.append(chunk)
            remaining -= len(chunk)
        opened_after = os.fstat(fd)
    except OSError:
        return result
    finally:
        if fd is not None:
            os.close(fd)
    try:
        after = os.lstat(path)
    except OSError:
        result["status"] = "changed_during_read"
        return result
    before_identity = (
        opened.st_dev, opened.st_ino, opened.st_size,
        getattr(opened, "st_mtime_ns", int(opened.st_mtime * 1000000000)))
    after_identity = (
        opened_after.st_dev, opened_after.st_ino, opened_after.st_size,
        getattr(opened_after, "st_mtime_ns",
                int(opened_after.st_mtime * 1000000000)))
    if (before_identity != after_identity
            or stat.S_ISLNK(after.st_mode) or not stat.S_ISREG(after.st_mode)
            or (after.st_dev, after.st_ino) !=
            (opened_after.st_dev, opened_after.st_ino)):
        result["status"] = "changed_during_read"
        return result
    match = FLEET_UPGRADE_TOP_VERSION_RE.search(b"".join(chunks))
    if match is None:
        result["status"] = "version_invalid"
        return result
    result.update(status="observed", version=match.group(1).decode("ascii"))
    return result


class ProcessCensusRows(list):
    """Process rows plus the quality of the argv census that produced them.

    This stays list-compatible for the existing read-only consumers, but makes a
    width-truncated fallback impossible to mistake for complete evidence.  A
    negative conclusion drawn from ``degraded`` rows is not a clean census.
    """

    def __init__(self, rows=(), *, degraded=False, degradation_reason=""):
        super().__init__(rows)
        self.degraded = bool(degraded)
        self.degradation_reason = str(degradation_reason or "")


def fleet_upgrade_process_rows():
    """Return marked read-only argv rows, or None when no census is possible."""
    if os.name == "nt":  # pragma: no cover - no portable argv census
        return None
    try:
        # -ww forbids the width truncation `ps` applies by default to the terminal
        # width -- often 80 columns under CI or systemd, which silently cuts the
        # very --runner/--project-root arguments a relay lane is identified by.
        # Guessing at truncation from a length threshold is a mirage: a line cut at
        # 80 characters is short, not long.
        proc = subprocess.run(
            ["ps", "-axww", "-o", "pid=,command="], capture_output=True,
            text=True, timeout=5)
        degraded = False
        degradation_reason = ""
        if proc.returncode != 0:  # -ww unsupported: fall back, truncation possible
            proc = subprocess.run(
                ["ps", "-axo", "pid=,command="], capture_output=True,
                text=True, timeout=5)
            degraded = True
            degradation_reason = "ps_axww_unsupported_width_truncation_possible"
    except (OSError, subprocess.TimeoutExpired):
        return None
    if proc.returncode != 0:
        return None
    rows = []
    for line in (proc.stdout or "").splitlines():
        match = re.match(r"\s*([0-9]+)\s+(.+)$", line)
        if not match:
            continue
        # ``ps command`` is a display string, not a shell-escaped command line.
        # Splitting it with shlex can reject a perfectly live process when any
        # unrelated argument contains an unmatched quote.  TOP identity markers
        # are deliberately whitespace-free, so plain field splitting retains
        # the evidence without pretending that argv can be reconstructed.
        argv = match.group(2).split()
        if argv:
            rows.append({"pid": int(match.group(1)), "argv": argv})
    return ProcessCensusRows(
        rows, degraded=degraded, degradation_reason=degradation_reason)


def _fleet_upgrade_top_flag_values(argv, flag):
    return [item[len(flag) + 1:] for item in argv
            if isinstance(item, str) and item.startswith(flag + "=")]


def _fleet_upgrade_top_script_matches(row, canonical):
    pid = row.get("pid")
    cwd = row.get("cwd") or ""
    for arg in row.get("argv") or []:
        if not isinstance(arg, str) or os.path.basename(arg) != "m8shift-top.py":
            continue
        if os.path.isabs(arg):
            candidate = arg
        else:
            cwd = cwd or process_cwd(pid)
            if not cwd:
                continue
            candidate = os.path.join(cwd, arg)
        if os.path.realpath(candidate) == canonical:
            return True
    return False


def fleet_upgrade_top_process_loaded(
        root, process_rows=FLEET_UPGRADE_PROCESS_ROWS_UNSET, observed_at=None):
    """Observe marker-bearing top argv without signalling or reparenting it."""
    observed_at = observed_at or iso()
    rows = (fleet_upgrade_process_rows()
            if process_rows is FLEET_UPGRADE_PROCESS_ROWS_UNSET else process_rows)
    census_degraded = bool(getattr(rows, "degraded", False))
    base = {"status": "unobservable", "versions": [], "process_count": 0,
            "legacy_count": 0, "invalid_count": 0,
            "observed_at": observed_at}
    if rows is None:
        base["reason"] = "process_argv_unavailable"
        return base
    root_digest = fleet_upgrade_path_digest(root)
    canonical = os.path.realpath(os.path.join(root, "m8shift-top.py"))
    versions, legacy, invalid = [], 0, 0
    for row in rows:
        argv = row.get("argv") if isinstance(row, dict) else None
        if not isinstance(argv, list) or not argv:
            continue
        version_values = _fleet_upgrade_top_flag_values(
            argv, FLEET_UPGRADE_TOP_VERSION_FLAG)
        root_values = _fleet_upgrade_top_flag_values(
            argv, FLEET_UPGRADE_TOP_ROOT_FLAG)
        script_matches = _fleet_upgrade_top_script_matches(row, canonical)
        targets_root = root_digest in root_values
        if not targets_root and not script_matches:
            continue
        if not version_values and not root_values:
            legacy += 1
            continue
        if (len(version_values) != 1 or len(root_values) != 1
                or root_values[0] != root_digest
                or not re.fullmatch(r"[0-9]+[.][0-9]+[.][0-9]+",
                                    version_values[0])):
            invalid += 1
            continue
        versions.append(version_values[0])
    unique = sorted(set(versions), key=lambda value: tuple(
        int(part) for part in value.split(".")))
    base.update(versions=unique, process_count=len(versions),
                legacy_count=legacy, invalid_count=invalid)
    if unique and not legacy and not invalid:
        base["status"] = "partial" if census_degraded else "observed"
    elif unique:
        base["status"] = "partial"
    elif legacy or invalid:
        base["status"] = "unobservable"
        base["reason"] = "legacy_or_invalid_markers"
    else:
        base["status"] = "unobservable" if census_degraded else "absent"
    if census_degraded:
        base["reason"] = (getattr(rows, "degradation_reason", "")
                          or "process_argv_census_degraded")
    return base


def fleet_upgrade_top_observation(
        root, process_rows=FLEET_UPGRADE_PROCESS_ROWS_UNSET, observed_at=None):
    observed_at = observed_at or iso()
    on_disk = fleet_upgrade_top_on_disk(root, observed_at)
    loaded = fleet_upgrade_top_process_loaded(
        root, process_rows=process_rows, observed_at=observed_at)
    disk_version = on_disk.get("version") if on_disk.get("status") == "observed" else ""
    restart_required = bool(
        disk_version and any(version != disk_version
                             for version in loaded.get("versions") or []))
    return {"top_on_disk": on_disk, "top_process_loaded": loaded,
            "restart_required": restart_required, "observed_at": observed_at}


def fleet_upgrade_operation_dir(operation_id):
    return os.path.join(FLEET_UPGRADE_DIR, operation_id)


def fleet_upgrade_state_path(operation_id):
    return os.path.join(fleet_upgrade_operation_dir(operation_id), "operation.json")


def fleet_upgrade_report_path(operation_id, suffix):
    return os.path.join(fleet_upgrade_operation_dir(operation_id), f"report.{suffix}")


def fleet_upgrade_safe_relpath(raw, role):
    if (not isinstance(raw, str) or not raw or len(raw.encode("utf-8")) > 512
            or os.path.isabs(raw)):
        raise ValueError(f"{role} path is invalid")
    rel = os.path.normpath(raw)
    if rel in (".", "..") or rel.startswith(".." + os.sep):
        raise ValueError(f"{role} path escapes its root")
    return rel


def fleet_upgrade_manifest(source_root):
    path = os.path.join(source_root, "checksums.sha256")
    try:
        info = os.lstat(path)
    except OSError as exc:
        raise ValueError(f"source checksums.sha256 is unavailable: {exc}") from exc
    if (stat.S_ISLNK(info.st_mode) or not stat.S_ISREG(info.st_mode)
            or info.st_size > FLEET_UPGRADE_MAX_MANIFEST_BYTES):
        raise ValueError(
            "source checksums.sha256 must be a bounded regular non-symlink file")
    entries = {}
    try:
        with open(path, encoding="utf-8") as fh:
            lines = fh.read().splitlines()
    except (OSError, UnicodeDecodeError) as exc:
        raise ValueError(f"source checksums.sha256 is unreadable: {exc}") from exc
    for number, line in enumerate(lines, 1):
        if number > FLEET_UPGRADE_MAX_MANIFEST_ENTRIES:
            raise ValueError("source manifest exceeds the fleet-upgrade entry limit")
        match = re.fullmatch(r"([0-9a-fA-F]{64}) [ *](.+)", line)
        if not match:
            raise ValueError(f"source checksums.sha256:{number} is malformed")
        rel = fleet_upgrade_safe_relpath(match.group(2), "source manifest")
        if rel in entries:
            raise ValueError(f"source manifest repeats {rel}")
        entries[rel] = match.group(1).lower()
    if not entries or "m8shift.py" not in entries:
        raise ValueError("source manifest is empty or lacks m8shift.py")
    return path, entries


def fleet_upgrade_verify_source(source_root, expected):
    source_root = _canonical_root(source_root)
    try:
        info = os.lstat(source_root)
    except OSError as exc:
        raise ValueError(f"source root is unavailable: {exc}") from exc
    if stat.S_ISLNK(info.st_mode) or not stat.S_ISDIR(info.st_mode):
        raise ValueError("source root must be a real non-symlink directory")
    manifest_path, entries = fleet_upgrade_manifest(source_root)
    manifest_digest = sha256_file(manifest_path)
    if manifest_digest != expected["manifest_sha256"]:
        raise ValueError("source manifest digest does not match the approved spec")
    version = script_version(os.path.join(source_root, "m8shift.py"))
    if version != expected["version"]:
        raise ValueError(
            f"source version {version or '-'} does not match approved {expected['version']}")
    generation = int(version.split(".", 1)[0])
    if generation != expected["generation"]:
        raise ValueError("source Generation does not match the approved spec")
    identities = []
    for rel, wanted in sorted(entries.items()):
        absolute = os.path.join(source_root, rel)
        if not _path_is_within(absolute, source_root):
            raise ValueError(f"source manifest path escapes the source: {rel}")
        try:
            item = os.lstat(absolute)
        except OSError as exc:
            raise ValueError(f"source manifest path is unavailable: {rel}: {exc}") from exc
        if stat.S_ISLNK(item.st_mode) or not stat.S_ISREG(item.st_mode):
            raise ValueError(f"source manifest path is not a regular file: {rel}")
        got = sha256_file(absolute)
        if got != wanted:
            raise ValueError(f"source checksum mismatch for {rel}")
        identities.append({"path": rel, "sha256": got, "size": item.st_size,
                           "mode": stat.S_IMODE(item.st_mode)})
    return {"root": source_root, "manifest_sha256": manifest_digest,
            "version": version, "generation": generation,
            "entries": entries, "identities": identities}


def load_fleet_upgrade_spec(path):
    absolute = os.path.abspath(path)
    try:
        info = os.lstat(absolute)
    except OSError as exc:
        raise ValueError(f"fleet-upgrade spec is unavailable: {exc}") from exc
    if (stat.S_ISLNK(info.st_mode) or not stat.S_ISREG(info.st_mode)
            or info.st_size > FLEET_UPGRADE_MAX_SPEC_BYTES):
        raise ValueError("fleet-upgrade spec must be a bounded regular non-symlink file")
    doc, err = read_json_diagnostic(absolute, {})
    if err:
        raise ValueError(f"fleet-upgrade spec is unreadable: {err}")
    if doc.get("schema") != FLEET_UPGRADE_SPEC_SCHEMA:
        raise ValueError(f"fleet-upgrade spec schema must be {FLEET_UPGRADE_SPEC_SCHEMA}")
    if set(doc) != {"schema", "operation_id", "coordinator", "policy", "source",
                    "allow_generation_changes", "instances"}:
        raise ValueError("fleet-upgrade spec has unsupported or missing fields")
    operation_id = doc.get("operation_id")
    coordinator = doc.get("coordinator")
    if not isinstance(operation_id, str) or not FLEET_UPGRADE_ID_RE.fullmatch(operation_id):
        raise ValueError("fleet-upgrade operation_id is invalid")
    if not isinstance(coordinator, str) or not AGENT_RE.fullmatch(coordinator):
        raise ValueError("fleet-upgrade coordinator is invalid")
    if doc.get("policy") != FLEET_UPGRADE_POLICY:
        raise ValueError(f"fleet-upgrade policy must be {FLEET_UPGRADE_POLICY}")
    source = doc.get("source")
    if not isinstance(source, dict) or set(source) != {
            "version", "generation", "manifest_sha256"}:
        raise ValueError("fleet-upgrade source identity has invalid fields")
    if not isinstance(source.get("version"), str) or not re.fullmatch(
            r"[0-9]+[.][0-9]+[.][0-9]+", source["version"]):
        raise ValueError("fleet-upgrade source version is invalid")
    if (not isinstance(source.get("generation"), int)
            or isinstance(source.get("generation"), bool)
            or source["generation"] < 0):
        raise ValueError("fleet-upgrade source generation is invalid")
    if not isinstance(source.get("manifest_sha256"), str) or not \
            FLEET_UPGRADE_SHA256_RE.fullmatch(source["manifest_sha256"]):
        raise ValueError("fleet-upgrade source manifest digest is invalid")
    approvals = doc.get("allow_generation_changes")
    if not isinstance(approvals, list):
        raise ValueError("fleet-upgrade allow_generation_changes must be an array")
    approved = {}
    for index, row in enumerate(approvals):
        if not isinstance(row, dict) or set(row) != {
                "instance_id", "from", "to", "approval_ref"}:
            raise ValueError(f"generation approval {index} has invalid fields")
        instance_id = row.get("instance_id")
        approval_ref = row.get("approval_ref")
        if not isinstance(instance_id, str) or not \
                FLEET_UPGRADE_INSTANCE_ID_RE.fullmatch(instance_id):
            raise ValueError(f"generation approval {index} instance_id is invalid")
        if instance_id in approved:
            raise ValueError(f"duplicate generation approval for {instance_id}")
        if any(isinstance(row.get(key), bool) or not isinstance(row.get(key), int)
               or row[key] < 0 for key in ("from", "to")):
            raise ValueError(f"generation approval {index} versions are invalid")
        if not isinstance(approval_ref, str) or not FLEET_UPGRADE_ID_RE.fullmatch(
                approval_ref):
            raise ValueError(f"generation approval {index} approval_ref is invalid")
        approved[instance_id] = dict(row)
    instances = doc.get("instances")
    if not isinstance(instances, list) or not instances \
            or len(instances) > FLEET_UPGRADE_MAX_INSTANCES:
        raise ValueError("fleet-upgrade instances must be a non-empty array")
    seen_ids, seen_roots, normalized = set(), set(), []
    for index, row in enumerate(instances):
        if not isinstance(row, dict) or set(row) != {"id", "root", "resume_relay"}:
            raise ValueError(f"fleet-upgrade instance {index} has invalid fields")
        instance_id = row.get("id")
        root_raw = row.get("root")
        if not isinstance(instance_id, str) or not \
                FLEET_UPGRADE_INSTANCE_ID_RE.fullmatch(instance_id):
            raise ValueError(f"fleet-upgrade instance {index} id is invalid")
        if instance_id in seen_ids:
            raise ValueError(f"duplicate fleet-upgrade instance id {instance_id}")
        if not isinstance(root_raw, str) or not os.path.isabs(root_raw):
            raise ValueError(f"fleet-upgrade instance {instance_id} root must be absolute")
        try:
            info = os.lstat(root_raw)
        except OSError as exc:
            raise ValueError(f"fleet-upgrade instance {instance_id} root is unavailable: {exc}") from exc
        root = _canonical_root(root_raw)
        if stat.S_ISLNK(info.st_mode) or not stat.S_ISDIR(info.st_mode):
            raise ValueError(f"fleet-upgrade instance {instance_id} root must be a real directory")
        if root != os.path.abspath(root_raw):
            raise ValueError(f"fleet-upgrade instance {instance_id} root is not canonical")
        if root in seen_roots:
            raise ValueError(f"duplicate fleet-upgrade root for {instance_id}")
        if not isinstance(row.get("resume_relay"), bool):
            raise ValueError(f"fleet-upgrade instance {instance_id} resume_relay must be boolean")
        seen_ids.add(instance_id)
        seen_roots.add(root)
        normalized.append({"id": instance_id, "root": root,
                           "resume_relay": row["resume_relay"]})
    roots = [row["root"] for row in normalized]
    for index, root in enumerate(roots):
        for other in roots[index + 1:]:
            if os.path.commonpath((root, other)) in (root, other):
                raise ValueError("nested fleet-upgrade roots are refused")
    unknown_approvals = set(approved) - seen_ids
    if unknown_approvals:
        raise ValueError("generation approval names an undeclared instance")
    result = dict(doc)
    result["instances"] = normalized
    result["_generation_approvals"] = approved
    return result


def fleet_upgrade_validate_topology(spec, source):
    source_root = source["root"]
    for row in spec["instances"]:
        common = os.path.commonpath((source_root, row["root"]))
        if common in (source_root, row["root"]):
            raise ValueError("source and target relay roots must be independent")


def fleet_upgrade_lock_fields(root):
    relay = os.path.join(root, "M8SHIFT.md")
    try:
        with open(relay, encoding="utf-8") as fh:
            text = fh.read()
    except (OSError, UnicodeDecodeError) as exc:
        raise ValueError(f"relay is unreadable: {exc}") from exc
    if RELAY_LOCK_BEGIN not in text or RELAY_LOCK_END not in text:
        raise ValueError("relay LOCK block is missing")
    body = text.split(RELAY_LOCK_BEGIN, 1)[1].split(RELAY_LOCK_END, 1)[0]
    fields = {}
    for line in body.splitlines():
        match = re.match(r"([a-z_]+):\s*(.*)$", line.strip())
        if match:
            fields[match.group(1)] = match.group(2).strip()
    required = ("state", "agents", "session", "turn", "note")
    if any(not fields.get(key) for key in required):
        raise ValueError("relay LOCK block is incomplete")
    agents = [item.strip() for item in fields["agents"].split(",") if item.strip()]
    if len(agents) < 2 or any(not AGENT_RE.fullmatch(item) for item in agents):
        raise ValueError("relay roster is invalid")
    try:
        turn = int(fields["turn"])
    except ValueError as exc:
        raise ValueError("relay turn is invalid") from exc
    fields["agents_list"] = agents
    fields["turn_int"] = turn
    return fields, text


def fleet_upgrade_file_identities(root, relpaths):
    rows = []
    for rel in sorted(set(relpaths)):
        rel = fleet_upgrade_safe_relpath(rel, "target")
        path = os.path.join(root, rel)
        if not _path_is_within(path, root):
            raise ValueError(f"target path escapes the relay root: {rel}")
        try:
            info = os.lstat(path)
        except FileNotFoundError:
            rows.append({"path": rel, "present": False, "sha256": "", "mode": None})
            continue
        except OSError as exc:
            raise ValueError(f"target path is unreadable: {rel}: {exc}") from exc
        if stat.S_ISLNK(info.st_mode) or not stat.S_ISREG(info.st_mode):
            raise ValueError(f"target path is not a regular file: {rel}")
        rows.append({"path": rel, "present": True, "sha256": sha256_file(path),
                     "mode": stat.S_IMODE(info.st_mode), "size": info.st_size})
    return rows


def fleet_upgrade_kit_paths(root):
    path = os.path.join(root, ".m8shift", "kit.json")
    kit, err = read_json_diagnostic(path, {})
    if err or kit.get("schema") != "m8shift.kit.v1":
        raise ValueError("target kit manifest is missing or invalid")
    core = kit.get("core")
    companions = kit.get("companions", [])
    runners = kit.get("runners", [])
    if not isinstance(core, dict) or core.get("script") != "m8shift.py" \
            or not isinstance(companions, list) or not isinstance(runners, list):
        raise ValueError("target kit manifest has invalid component fields")
    paths = ["m8shift.py", os.path.join(".m8shift", "kit.json")]
    companion_names = []
    for row in companions:
        if (not isinstance(row, dict)
                or not isinstance(row.get("name"), str)
                or not re.fullmatch(r"[a-z0-9-]+", row["name"])):
            raise ValueError("target kit companion row is invalid")
        rel = fleet_upgrade_safe_relpath(row.get("script"), "companion")
        if rel != f"m8shift-{row['name']}.py":
            raise ValueError(f"target kit companion path is unsupported: {rel}")
        paths.append(rel)
        companion_names.append(row["name"])
    for row in runners:
        if not isinstance(row, dict):
            raise ValueError("target kit runner row is invalid")
        paths.append(fleet_upgrade_safe_relpath(row.get("path"), "runner"))
    paths += list(FLEET_UPGRADE_GENERATED_FILES)
    return kit, sorted(set(paths)), sorted(set(companion_names))


def fleet_upgrade_relay_identities(root):
    return fleet_upgrade_file_identities(root, FLEET_UPGRADE_RELAY_FILES)


def fleet_upgrade_run_json(argv, cwd, role, timeout=180):
    try:
        result = subprocess.run(argv, cwd=cwd, capture_output=True, text=True,
                                timeout=timeout, env={**os.environ, "M8SHIFT_ROOT": cwd})
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise ValueError(f"{role} could not run: {exc}") from exc
    try:
        payload = json.loads(result.stdout)
    except (json.JSONDecodeError, TypeError) as exc:
        detail = (result.stderr or result.stdout or "no output").strip().splitlines()
        raise ValueError(f"{role} returned invalid JSON: {(detail[0] if detail else 'no output')[:300]}") from exc
    if not isinstance(payload, dict):
        raise ValueError(f"{role} returned a non-object JSON payload")
    return result.returncode, payload


def fleet_upgrade_update_argv(source, target, companions, dry_run=False,
                              allow_generation_change=False):
    argv = [sys.executable, os.path.join(source, "m8shift.py"), "update",
            "--target", target, "--source", source,
            "--components", "core,protocol,pack,anchors,companions,runner",
            "--json"]
    if companions:
        argv += ["--companions", ",".join(companions)]
    if dry_run:
        argv.append("--dry-run")
    if allow_generation_change:
        argv.append("--allow-generation-change")
    return argv


def fleet_upgrade_update_plan(source, target, companions, allow_generation_change):
    rc, payload = fleet_upgrade_run_json(
        fleet_upgrade_update_argv(source, target, companions, dry_run=True,
                                  allow_generation_change=allow_generation_change),
        target, "update dry-run")
    if rc != 0 or payload.get("ok") is not True:
        refusal = payload.get("refusal") or {}
        raise ValueError("update dry-run refused: " + str(
            refusal.get("reason") or "component plan is incomplete"))
    return payload


def fleet_upgrade_plan_is_current(payload):
    rows = payload.get("components")
    return bool(rows) and all(
        isinstance(row, dict) and row.get("result") in ("already_current", "skipped")
        for row in rows)


def fleet_upgrade_installed_subset_current(source, identities):
    ignored = set(FLEET_UPGRADE_GENERATED_FILES) | {
        os.path.join(".m8shift", "kit.json")}
    selected = [row for row in identities if row["path"] not in ignored]
    return bool(selected) and all(
        row.get("present") is True
        and source["entries"].get(row["path"]) == row.get("sha256")
        for row in selected)


def fleet_upgrade_discover_listener_agents(root, roster):
    directory = os.path.join(root, ".m8shift", "runtime", "listeners")
    agents = set(roster)
    try:
        names = os.listdir(directory)
    except FileNotFoundError:
        return sorted(agents)
    except OSError as exc:
        raise ValueError(f"listener directory is unreadable: {exc}") from exc
    suffixes = (".backend.json", ".plan.json", ".json", ".pid")
    for name in names:
        agent = ""
        for suffix in suffixes:
            if name.endswith(suffix):
                agent = name[:-len(suffix)]
                break
        if agent and AGENT_RE.fullmatch(agent):
            agents.add(agent)
    return sorted(agents)


def fleet_upgrade_listener_status(root, agent):
    argv = [sys.executable, SELF_PATH, "--project-root", root,
            "listener", "status", "--agent", agent, "--json"]
    rc, payload = fleet_upgrade_run_json(argv, root, f"listener status {agent}")
    if rc != 0:
        raise ValueError(f"listener status {agent} failed")
    return payload


def fleet_upgrade_listener_preflight(root, roster):
    rows, restore = [], []
    for agent in fleet_upgrade_discover_listener_agents(root, roster):
        status = fleet_upgrade_listener_status(root, agent)
        resident = status.get("process_resident") is True
        lifecycle = status.get("status", "")
        if resident:
            if not isinstance(lifecycle, str) or not lifecycle.startswith("ALIVE"):
                raise ValueError(f"resident listener {agent} is not demonstrably ALIVE")
            if status.get("roots_consistent") is not True:
                raise ValueError(f"resident listener {agent} has inconsistent roots")
            if not (status.get("can_invoke_agent") is True
                    or status.get("can_notify") is True):
                raise ValueError(f"resident listener {agent} has no invoker/notifier coverage")
            plan_rel = fleet_upgrade_safe_relpath(status.get("plan_file"), "listener plan")
            plan_path = os.path.join(root, plan_rel)
            try:
                if os.path.getsize(plan_path) > FLEET_UPGRADE_MAX_PLAN_BYTES:
                    raise ValueError("plan exceeds the size limit")
                plan_digest = sha256_file(plan_path)
            except (OSError, ValueError) as exc:
                raise ValueError(f"resident listener {agent} plan is not replayable: {exc}") from exc
            restore.append({
                "agent": agent, "pid": status.get("pid"),
                "coverage": status.get("coverage"),
                "can_invoke_agent": bool(status.get("can_invoke_agent")),
                "can_notify": bool(status.get("can_notify")),
                "notify_only": bool(status.get("notify_only")),
                "plan_file": plan_rel, "plan_sha256": plan_digest,
            })
        rows.append({
            "agent": agent, "lifecycle": lifecycle,
            "process_resident": resident, "coverage": status.get("coverage", ""),
            "can_invoke_agent": bool(status.get("can_invoke_agent")),
            "can_notify": bool(status.get("can_notify")),
            "notify_only": bool(status.get("notify_only")),
        })
    return rows, restore


def fleet_upgrade_capture_doctor(root, operation_dir, instance_id, moment):
    argv = [sys.executable, os.path.join(root, "m8shift.py"), "doctor", "--json"]
    _rc, payload = fleet_upgrade_run_json(argv, root, f"doctor {moment}")
    rel = os.path.join("doctor", f"{instance_id}-{moment}.json")
    path = os.path.join(operation_dir, rel)
    write_json_immutable(path, payload)
    return {"artifact": rel, "sha256": fleet_upgrade_digest(payload)}


def fleet_upgrade_preflight_instance(spec, source, row, operation_dir):
    root = row["root"]
    if os.path.basename(root).lower() in {
            "archive", "archives", "backup", "backups", "trash", "temporary"}:
        raise ValueError("target root is an excluded archive/backup/trash location")
    fields, relay_text = fleet_upgrade_lock_fields(root)
    if spec["coordinator"] not in fields["agents_list"]:
        raise ValueError("coordinator is not rostered in target")
    state = fields["state"]
    if state == "PAUSED":
        boundary = r"[A-Za-z0-9_.-]"
        if not re.search(
                rf"(?<!{boundary}){re.escape(spec['operation_id'])}(?!{boundary})",
                fields.get("note", "")):
            raise ValueError("target pause is not bound to this operation_id")
    elif state != "DONE":
        raise ValueError(f"target relay state {state} is not PAUSED or DONE")
    kit, kit_paths, companions = fleet_upgrade_kit_paths(root)
    target_version = ((kit.get("core") or {}).get("version") or "")
    target_generation = int(target_version.split(".", 1)[0]) if re.fullmatch(
        r"[0-9]+[.][0-9]+[.][0-9]+", target_version) else None
    if target_generation is None:
        raise ValueError("target kit core version is invalid")
    generation_change = target_generation != source["generation"]
    approval = spec["_generation_approvals"].get(row["id"])
    if generation_change and (not approval
            or approval["from"] != target_generation
            or approval["to"] != source["generation"]):
        raise ValueError("Generation change lacks an exact per-instance approval")
    if not generation_change and approval:
        raise ValueError("Generation approval is present but no Generation change is required")
    relay_ids = fleet_upgrade_relay_identities(root)
    kit_ids = fleet_upgrade_file_identities(root, kit_paths)
    doctor = fleet_upgrade_capture_doctor(
        root, operation_dir, row["id"], "pre")
    listeners, restore = fleet_upgrade_listener_preflight(
        root, fields["agents_list"])
    dry_run = fleet_upgrade_update_plan(
        source["root"], root, companions, generation_change)
    return {
        "id": row["id"], "root": root,
        "root_digest": fleet_upgrade_path_digest(root),
        "resume_relay": row["resume_relay"], "relay_state": state,
        "relay": {"session": fields["session"], "turn": fields["turn_int"],
                  "roster": fields["agents_list"],
                  "lock_digest": hashlib.sha256(relay_text.encode("utf-8")).hexdigest(),
                  "files": relay_ids},
        "kit": {"version": target_version, "generation": target_generation,
                "manifest_sha256": sha256_file(os.path.join(root, ".m8shift", "kit.json")),
                "paths": kit_ids, "companions": companions},
        "doctor_pre": doctor, "listeners": listeners, "restore_set": restore,
        "dry_run_digest": fleet_upgrade_digest(dry_run),
        "already_current": (
            target_version == source["version"]
            and fleet_upgrade_installed_subset_current(source, kit_ids)),
        "generation_approval": approval,
        "phase": "preflighted", "outcome": None, "reason": "",
        "updated_at": iso(),
    }


def acquire_fleet_upgrade_lock(operation_id):
    directory = fleet_upgrade_operation_dir(operation_id)
    os.makedirs(directory, mode=0o700, exist_ok=True)
    path = os.path.join(directory, "operation.lock")
    token = uuid.uuid4().hex
    for _attempt in range(2):
        flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL
        if hasattr(os, "O_NOFOLLOW"):
            flags |= os.O_NOFOLLOW
        try:
            fd = os.open(path, flags, 0o600)
        except FileExistsError:
            owner, err = read_json_diagnostic(path, {})
            pid = owner.get("pid") if not err else None
            start_ref = owner.get("process_start_ref") if not err else ""
            if err or not isinstance(pid, int) or pid <= 0 \
                    or not isinstance(start_ref, str):
                raise ValueError(
                    "fleet-upgrade operation lock is malformed or incomplete; "
                    "manual reconciliation is required")
            if isinstance(pid, int) and listener_pid_alive(pid):
                current = fleet_process_start_ref(pid)
                if not start_ref or not current or current == start_ref:
                    raise ValueError("fleet-upgrade operation is already running")
            try:
                os.unlink(path)
            except FileNotFoundError:
                continue
            except OSError as exc:
                raise ValueError(f"fleet-upgrade stale lock cannot be cleared: {exc}") from exc
            continue
        payload = canonical_json_bytes({
            "pid": os.getpid(), "process_start_ref": fleet_process_start_ref(os.getpid()),
            "token": token, "created_at": iso(),
        })
        with os.fdopen(fd, "wb") as fh:
            fh.write(payload)
            fh.flush()
            os.fsync(fh.fileno())
        return token
    raise ValueError("fleet-upgrade operation lock could not be acquired")


def release_fleet_upgrade_lock(operation_id, token):
    path = os.path.join(fleet_upgrade_operation_dir(operation_id), "operation.lock")
    doc, err = read_json_diagnostic(path, {})
    if not err and doc.get("token") == token:
        try:
            os.unlink(path)
        except OSError:
            pass


def fleet_upgrade_checkpoint(operation, instance=None, phase=None, reason=None):
    if instance is not None and phase is not None:
        instance["phase"] = phase
        instance["updated_at"] = iso()
    if instance is not None and reason is not None:
        instance["reason"] = reason
    # Terminal observations are captured before the crash-consistent operation
    # checkpoint. Reopening a completed report therefore never invents newer
    # process evidence, while an in-memory top skew remains a warning only.
    terminal_without_top = [row for row in operation.get("instances") or []
                            if (isinstance(row, dict)
                                and row.get("phase") == "terminal"
                                and not isinstance(row.get("top_observation"), dict))]
    process_rows = (fleet_upgrade_process_rows()
                    if terminal_without_top else FLEET_UPGRADE_PROCESS_ROWS_UNSET)
    for row in terminal_without_top:
        row["top_observation"] = fleet_upgrade_top_observation(
            row["root"], process_rows=process_rows)
    operation["updated_at"] = iso()
    write_fleet_json_atomic(
        fleet_upgrade_state_path(operation["operation_id"]), operation)


def fleet_upgrade_interrupt(args, instance_id, phase):
    requested = getattr(args, "interrupt_after", "") or ""
    if requested == f"{instance_id}:{phase}":
        raise SystemExit(75)


def fleet_upgrade_backup(operation, instance):
    operation_dir = fleet_upgrade_operation_dir(operation["operation_id"])
    root = instance["root"]
    backup_root = os.path.join(operation_dir, "backups", instance["id"])
    manifest = []
    expected = {row["path"]: row for row in instance["kit"]["paths"]}
    current = {row["path"]: row for row in fleet_upgrade_file_identities(
        root, expected)}
    if current != expected:
        raise ValueError("target kit changed after preflight and before backup")
    for rel, identity in sorted(expected.items()):
        row = dict(identity)
        if identity["present"]:
            source_path = os.path.join(root, rel)
            target_path = os.path.join(backup_root, rel)
            os.makedirs(os.path.dirname(target_path), mode=0o700, exist_ok=True)
            shutil.copy2(source_path, target_path)
            os.chmod(target_path, 0o600)
            if sha256_file(target_path) != identity["sha256"]:
                raise ValueError(f"backup digest mismatch for {rel}")
        manifest.append(row)
    rel = os.path.join("backups", instance["id"], "manifest.json")
    write_json_immutable(os.path.join(operation_dir, rel), {
        "schema": "m8shift.fleet-upgrade.backup.v1", "instance_id": instance["id"],
        "files": manifest,
    })
    instance["backup"] = {"manifest": rel,
                          "sha256": fleet_upgrade_digest(manifest)}
    return manifest


def fleet_upgrade_load_backup(operation, instance):
    backup = instance.get("backup") or {}
    rel = fleet_upgrade_safe_relpath(backup.get("manifest"), "backup manifest")
    path = os.path.join(fleet_upgrade_operation_dir(operation["operation_id"]), rel)
    doc, err = read_json_diagnostic(path, {})
    if err or doc.get("schema") != "m8shift.fleet-upgrade.backup.v1" \
            or doc.get("instance_id") != instance["id"] \
            or not isinstance(doc.get("files"), list):
        raise ValueError("fleet-upgrade backup manifest is invalid")
    if fleet_upgrade_digest(doc["files"]) != backup.get("sha256"):
        raise ValueError("fleet-upgrade backup manifest digest changed")
    return doc["files"]


def fleet_upgrade_matches_backup(operation, instance):
    manifest = fleet_upgrade_load_backup(operation, instance)
    current = fleet_upgrade_file_identities(
        instance["root"], [row["path"] for row in manifest])
    return current == manifest


def fleet_upgrade_restore_backup(operation, instance):
    manifest = fleet_upgrade_load_backup(operation, instance)
    operation_dir = fleet_upgrade_operation_dir(operation["operation_id"])
    backup_root = os.path.join(operation_dir, "backups", instance["id"])
    root = instance["root"]
    for row in manifest:
        rel = fleet_upgrade_safe_relpath(row.get("path"), "backup")
        target = os.path.join(root, rel)
        if not _path_is_within(target, root):
            raise ValueError(f"rollback path escapes target: {rel}")
        try:
            current = os.lstat(target)
        except FileNotFoundError:
            current = None
        if current is not None and (stat.S_ISLNK(current.st_mode)
                                    or not stat.S_ISREG(current.st_mode)):
            raise ValueError(f"rollback target is not a regular file: {rel}")
        if not row.get("present"):
            if current is not None:
                os.unlink(target)
            continue
        source = os.path.join(backup_root, rel)
        if sha256_file(source) != row.get("sha256"):
            raise ValueError(f"rollback backup bytes changed for {rel}")
        os.makedirs(os.path.dirname(target), exist_ok=True)
        fd, tmp = tempfile.mkstemp(prefix=".m8shift-fleet-rollback-",
                                   dir=os.path.dirname(target))
        try:
            with os.fdopen(fd, "wb") as out, open(source, "rb") as inp:
                shutil.copyfileobj(inp, out)
                out.flush()
                os.fsync(out.fileno())
            os.chmod(tmp, row.get("mode") or 0o600)
            os.replace(tmp, target)
            tmp = ""
        finally:
            if tmp:
                try:
                    os.unlink(tmp)
                except OSError:
                    pass
    if not fleet_upgrade_matches_backup(operation, instance):
        raise ValueError("rollback could not prove the original kit identity")


def fleet_upgrade_relay_unchanged(instance):
    return fleet_upgrade_relay_identities(instance["root"]) == instance["relay"]["files"]


def fleet_upgrade_revalidate_before_mutation(spec, source, instance):
    """Re-prove preflight evidence at the last boundary before process/file writes."""
    fleet_upgrade_verify_source(source["root"], spec["source"])
    if not fleet_upgrade_relay_unchanged(instance):
        raise ValueError("relay bytes changed after cohort preflight")
    expected = instance["kit"]["paths"]
    current = fleet_upgrade_file_identities(
        instance["root"], [row["path"] for row in expected])
    if current != expected:
        raise ValueError("target kit changed after cohort preflight")


def fleet_upgrade_verify_target(operation, spec, source, instance):
    if not fleet_upgrade_relay_unchanged(instance):
        raise ValueError("relay journal or ledger bytes changed during kit upgrade")
    fleet_upgrade_verify_source(source["root"], spec["source"])
    plan = fleet_upgrade_update_plan(
        source["root"], instance["root"], instance["kit"]["companions"],
        instance["kit"]["generation"] != source["generation"])
    if not fleet_upgrade_plan_is_current(plan):
        raise ValueError("installed kit does not exactly match the approved source")
    instance["verified_plan_sha256"] = fleet_upgrade_digest(plan)
    return True


def fleet_upgrade_prepare_plan_migrations(operation, instance, source):
    """Promote only the runner identity sealed by #329 after approved kit proof.

    ``listener start --from-plan`` keeps its strict digest check.  The upgrade
    transaction therefore records both complete plan documents and both
    digests before replacing any plan.  Re-entry adopts exactly old or new
    bytes; any third value needs reconciliation.
    """
    root = instance["root"]
    pending = []
    for lane in instance["restore_set"]:
        migration = lane.get("plan_migration")
        if migration:
            pending.append((lane, migration))
            continue
        path = os.path.join(root, lane["plan_file"])
        if os.path.getsize(path) > FLEET_UPGRADE_MAX_PLAN_BYTES:
            raise ValueError(f"listener {lane['agent']} plan exceeds the size limit")
        try:
            with open(path, "rb") as fh:
                old_plan_raw = fh.read()
            old_plan_text = old_plan_raw.decode("utf-8")
        except (OSError, UnicodeDecodeError) as exc:
            raise ValueError(
                f"listener {lane['agent']} plan bytes are unreadable: {exc}") from exc
        plan, err = read_json_diagnostic(path, {})
        if err or plan.get("schema") != LISTENER_PLAN_SCHEMA \
                or plan.get("agent") != lane["agent"]:
            raise ValueError(f"listener {lane['agent']} plan is invalid before migration")
        old_digest = hashlib.sha256(old_plan_raw).hexdigest()
        if old_digest != lane["plan_sha256"]:
            raise ValueError(f"listener {lane['agent']} plan changed before migration")
        identity = plan.get("runner_identity")
        if not isinstance(identity, dict) or identity.get("schema") != \
                LISTENER_EXECUTABLE_IDENTITY_SCHEMA:
            raise ValueError(f"listener {lane['agent']} plan lacks runner identity")
        runner_rel = fleet_upgrade_safe_relpath(identity.get("path"), "listener runner")
        approved = source["entries"].get(runner_rel)
        if not approved:
            raise ValueError(f"listener {lane['agent']} runner is absent from source manifest")
        runner_path = os.path.join(root, runner_rel)
        if sha256_file(runner_path) != approved:
            raise ValueError(f"listener {lane['agent']} runner does not match approved source")
        new_plan = json.loads(json.dumps(plan))
        new_plan["runner_identity"]["sha256"] = approved
        new_plan["runner_identity"]["status"] = "validated"
        new_plan["runtime_version"] = source["version"]
        new_plan["upgrade_lineage"] = {
            "schema": "m8shift.listener.plan-upgrade.v1",
            "operation_id": operation["operation_id"],
            "previous_plan_sha256": old_digest,
            "source_manifest_sha256": source["manifest_sha256"],
        }
        new_digest = hashlib.sha256(canonical_json_bytes(new_plan)).hexdigest()
        migration = {
            "old_sha256": old_digest, "new_sha256": new_digest,
            "old_plan_text": old_plan_text,
            "new_plan": new_plan, "applied": False,
        }
        lane["plan_migration"] = migration
        pending.append((lane, migration))
    fleet_upgrade_checkpoint(operation, instance, "migrating_listener_plans")
    for lane, migration in pending:
        path = os.path.join(root, lane["plan_file"])
        current = sha256_file(path)
        if current == migration["new_sha256"]:
            pass
        elif current == migration["old_sha256"]:
            write_fleet_json_atomic(path, migration["new_plan"])
            if sha256_file(path) != migration["new_sha256"]:
                raise ValueError(f"listener {lane['agent']} migrated plan digest mismatch")
        else:
            raise ValueError(f"listener {lane['agent']} plan is neither original nor migrated")
        migration["applied"] = True
        lane["original_plan_sha256"] = migration["old_sha256"]
        lane["plan_sha256"] = migration["new_sha256"]
        fleet_upgrade_checkpoint(operation)


def fleet_upgrade_restore_original_plans(operation, instance):
    root = instance["root"]
    for lane in instance.get("restore_set", []):
        migration = lane.get("plan_migration")
        if not migration:
            continue
        path = os.path.join(root, lane["plan_file"])
        current = sha256_file(path)
        if current == migration["new_sha256"]:
            original = migration.get("old_plan_text")
            if not isinstance(original, str):
                raise ValueError(
                    f"listener {lane['agent']} original plan bytes are unavailable")
            write_fleet_bytes_atomic(path, original.encode("utf-8"))
        elif current != migration["old_sha256"]:
            raise ValueError(f"listener {lane['agent']} plan cannot be rolled back safely")
        if sha256_file(path) != migration["old_sha256"]:
            raise ValueError(f"listener {lane['agent']} original plan was not restored")
        lane["plan_sha256"] = migration["old_sha256"]
        migration["applied"] = False
        fleet_upgrade_checkpoint(operation)


def fleet_upgrade_stop_listeners(operation, instance, args):
    root = instance["root"]
    # Validate the whole immutable set before stopping the first lane. A changed
    # later plan must not leave an earlier listener unnecessarily stopped.
    for lane in instance["restore_set"]:
        try:
            if sha256_file(os.path.join(root, lane["plan_file"])) != lane["plan_sha256"]:
                raise ValueError(f"listener {lane['agent']} plan changed before stop")
        except (OSError, ValueError) as exc:
            raise ValueError(f"listener {lane['agent']} plan changed before stop: {exc}") from exc
        status = fleet_upgrade_listener_status(root, lane["agent"])
        if status.get("process_resident") is not True:
            if lane.get("stop_intent") is True:
                continue
            raise ValueError(f"listener {lane['agent']} disappeared before stop intent")
        if (status.get("pid") != lane["pid"]
                or not str(status.get("status", "")).startswith("ALIVE")):
            raise ValueError(f"listener {lane['agent']} identity changed before stop")
    for lane in instance["restore_set"]:
        status = fleet_upgrade_listener_status(root, lane["agent"])
        if status.get("process_resident") is not True:
            if lane.get("stop_intent") is not True:
                raise ValueError(f"listener {lane['agent']} disappeared during stop set")
            lane["stopped"] = True
            fleet_upgrade_checkpoint(operation)
            continue
        if (status.get("pid") != lane["pid"]
                or not str(status.get("status", "")).startswith("ALIVE")):
            raise ValueError(f"listener {lane['agent']} identity changed during stop set")
        if lane.get("stop_intent") is not True:
            lane["stop_intent"] = True
            fleet_upgrade_checkpoint(operation)
        argv = [sys.executable, SELF_PATH, "--project-root", root,
                "listener", "stop", "--agent", lane["agent"], "--grace", "10"]
        result = subprocess.run(argv, cwd=root, capture_output=True, text=True,
                                timeout=30, env={**os.environ, "M8SHIFT_ROOT": root})
        if result.returncode != 0:
            raise ValueError(f"listener stop failed for {lane['agent']}: " +
                             (result.stderr or result.stdout).strip()[:300])
        after = fleet_upgrade_listener_status(root, lane["agent"])
        if after.get("process_resident") is True:
            raise ValueError(f"listener {lane['agent']} remained resident after stop")
        lane["stopped"] = True
        fleet_upgrade_checkpoint(operation)
        fleet_upgrade_interrupt(
            args, instance["id"], f"listener_stopped:{lane['agent']}")


def fleet_upgrade_restore_listeners(instance):
    root = instance["root"]
    failures = []
    for lane in instance["restore_set"]:
        plan = os.path.join(root, lane["plan_file"])
        try:
            current_plan = sha256_file(plan)
        except (OSError, ValueError):
            current_plan = ""
        if current_plan != lane["plan_sha256"]:
            failures.append(f"{lane['agent']}: listener plan identity changed")
            continue
        status = fleet_upgrade_listener_status(root, lane["agent"])
        if status.get("process_resident") is not True:
            plan_doc, plan_err = read_json_diagnostic(plan, {})
            if plan_err:
                failures.append(f"{lane['agent']}: listener plan became unreadable")
                continue
            provenance = plan_doc.get("root_provenance")
            runtime = os.path.join(root, "m8shift-runtime.py")
            argv = [sys.executable, runtime]
            env = os.environ.copy()
            env.pop("M8SHIFT_ROOT", None)
            if provenance == "cli":
                argv += ["--project-root", root]
            elif provenance == "env":
                env["M8SHIFT_ROOT"] = root
            elif provenance != "discovery":
                failures.append(
                    f"{lane['agent']}: unsupported listener root provenance {provenance!r}")
                continue
            argv += ["listener", "start", "--agent", lane["agent"], "--from-plan"]
            result = subprocess.run(argv, cwd=root, capture_output=True, text=True,
                                    timeout=30, env=env)
            if result.returncode != 0:
                failures.append(f"{lane['agent']}: " +
                                (result.stderr or result.stdout).strip()[:240])
                continue
            deadline = time.monotonic() + 5.0
            while True:
                status = fleet_upgrade_listener_status(root, lane["agent"])
                if str(status.get("status", "")).startswith("ALIVE") \
                        or status.get("process_resident") is not True \
                        or time.monotonic() >= deadline:
                    break
                time.sleep(0.05)
        mismatches = []
        if status.get("process_resident") is not True:
            mismatches.append("not_resident")
        if not str(status.get("status", "")).startswith("ALIVE"):
            mismatches.append("not_alive")
        if status.get("coverage") != lane["coverage"]:
            mismatches.append("coverage")
        if bool(status.get("can_invoke_agent")) != lane["can_invoke_agent"]:
            mismatches.append("invoker_capability")
        if bool(status.get("can_notify")) != lane["can_notify"]:
            mismatches.append("notifier_capability")
        if status.get("roots_consistent") is not True:
            mismatches.append("roots")
        if mismatches:
            failures.append(
                f"{lane['agent']}: restored listener postconditions failed: "
                + ",".join(mismatches)
                + f" (lifecycle={status.get('status', '')!r}, "
                  f"coverage={status.get('coverage', '')!r}, "
                  f"cause={status.get('cause', '')!r})")
    return failures


def fleet_upgrade_resume_relay(spec, instance):
    if instance["relay_state"] == "DONE" or not instance["resume_relay"]:
        return
    fields, _text = fleet_upgrade_lock_fields(instance["root"])
    expected = f"AWAITING_{spec['coordinator'].upper()}"
    if fields["state"] == expected and fields.get("holder") == spec["coordinator"]:
        return
    boundary = r"[A-Za-z0-9_.-]"
    bound = re.search(
        rf"(?<!{boundary}){re.escape(spec['operation_id'])}(?!{boundary})",
        fields["note"])
    if fields["state"] != "PAUSED" or not bound:
        raise ValueError("relay is no longer paused for this operation")
    argv = [sys.executable, os.path.join(instance["root"], "m8shift.py"),
            "resume", spec["coordinator"], "--reason",
            f"fleet-upgrade {spec['operation_id']} verified"]
    result = subprocess.run(argv, cwd=instance["root"], capture_output=True, text=True,
                            timeout=30, env={**os.environ, "M8SHIFT_ROOT": instance["root"]})
    if result.returncode != 0:
        raise ValueError("relay resume failed: " +
                         (result.stderr or result.stdout).strip()[:300])
    fields, _text = fleet_upgrade_lock_fields(instance["root"])
    if fields["state"] != expected or fields.get("holder") != spec["coordinator"]:
        raise ValueError("relay did not resume to the named coordinator")


def fleet_upgrade_public_report(operation):
    rows = []
    for instance in operation["instances"]:
        top = instance.get("top_observation") or {
            "top_on_disk": {"status": "unobservable", "version": ""},
            "top_process_loaded": {"status": "unobservable", "versions": []},
            "restart_required": False, "observed_at": "",
        }
        rows.append({
            "id": instance["id"], "root_digest": instance["root_digest"],
            "phase": instance["phase"],
            "outcome": instance.get("outcome") or "not_started",
            "reason": instance.get("reason", ""),
            "kit_before": {
                "version": instance.get("kit", {}).get("version", ""),
                "manifest_sha256": instance.get("kit", {}).get("manifest_sha256", ""),
            },
            "listener_classes": [
                {"agent": lane["agent"], "coverage": lane["coverage"],
                 "notify_only": lane["notify_only"]}
                for lane in instance.get("restore_set", [])
            ],
            "doctor_pre_sha256": instance.get("doctor_pre", {}).get("sha256", ""),
            "doctor_post_sha256": instance.get("doctor_post", {}).get("sha256", ""),
            "top_on_disk": top["top_on_disk"],
            "top_process_loaded": top["top_process_loaded"],
            "top_restart_required": bool(top.get("restart_required")),
            "top_observed_at": top.get("observed_at", ""),
        })
    green = bool(rows) and all(row["outcome"] in FLEET_UPGRADE_GREEN for row in rows)
    return {
        "schema": FLEET_UPGRADE_REPORT_SCHEMA,
        "operation_id": operation["operation_id"],
        "coordinator": operation["coordinator"], "policy": operation["policy"],
        "source": operation["source_public"],
        "inventory_sha256": operation["inventory_sha256"],
        "state": operation["state"], "green": green,
        "instances": rows, "updated_at": operation["updated_at"],
    }


def fleet_upgrade_report_markdown(report):
    lines = [
        f"# M8Shift fleet upgrade {report['operation_id']}", "",
        f"- Coordinator: `{report['coordinator']}`",
        f"- Policy: `{report['policy']}`",
        f"- State: `{report['state']}`",
        f"- Green: `{'yes' if report['green'] else 'no'}`", "",
        "| Instance | Outcome | Phase | TOP on disk | TOP process loaded | Restart | Root digest |",
        "|---|---|---|---|---|---|---|",
    ]
    for row in report["instances"]:
        on_disk = row["top_on_disk"]
        loaded = row["top_process_loaded"]
        disk_cell = (on_disk.get("version") or on_disk.get("status") or "unobservable")
        versions = loaded.get("versions") or []
        loaded_cell = (",".join(versions) if versions else
                       loaded.get("status") or "unobservable")
        restart = "required" if row["top_restart_required"] else "no"
        lines.append(f"| `{row['id']}` | `{row['outcome']}` | `{row['phase']}` | "
                     f"`{disk_cell}` | `{loaded_cell}` | `{restart}` | "
                     f"`{row['root_digest']}` |")
    lines += ["", "Only `updated` and `already_current` are green outcomes. "
              "A TOP restart warning is observational and does not make an otherwise "
              "verified fleet upgrade red.", ""]
    return "\n".join(lines)


def fleet_upgrade_write_reports(operation):
    report = fleet_upgrade_public_report(operation)
    write_fleet_json_atomic(
        fleet_upgrade_report_path(operation["operation_id"], "json"), report)
    write_text_atomic(
        fleet_upgrade_report_path(operation["operation_id"], "md"),
        fleet_upgrade_report_markdown(report))
    return report


def fleet_upgrade_initial_operation(spec, source):
    public_spec = {key: value for key, value in spec.items() if not key.startswith("_")}
    inventory = [{"id": row["id"], "root_digest": fleet_upgrade_path_digest(row["root"]),
                  "resume_relay": row["resume_relay"]} for row in spec["instances"]]
    return {
        "schema": FLEET_UPGRADE_OPERATION_SCHEMA,
        "operation_id": spec["operation_id"], "coordinator": spec["coordinator"],
        "policy": spec["policy"], "spec_sha256": fleet_upgrade_digest(public_spec),
        "source_public": dict(spec["source"]), "source_root": source["root"],
        "source_manifest_sha256": source["manifest_sha256"],
        "inventory_sha256": fleet_upgrade_digest(inventory),
        "state": "planned", "current_index": 0, "instances": [],
        "created_at": iso(), "updated_at": iso(),
    }


def fleet_upgrade_load_operation(spec, source, resume):
    path = fleet_upgrade_state_path(spec["operation_id"])
    try:
        info = os.lstat(path)
    except FileNotFoundError:
        info = None
    except OSError as exc:
        raise ValueError(f"fleet-upgrade operation record is unavailable: {exc}") from exc
    if info is not None and (stat.S_ISLNK(info.st_mode)
                             or not stat.S_ISREG(info.st_mode)
                             or info.st_size > FLEET_UPGRADE_MAX_OPERATION_BYTES):
        raise ValueError("fleet-upgrade operation record is unsafe or too large")
    existing, err = read_json_diagnostic(path, {})
    public_spec = {key: value for key, value in spec.items() if not key.startswith("_")}
    if err:
        raise ValueError(f"fleet-upgrade operation record is unreadable: {err}")
    if existing:
        if not resume:
            raise ValueError("fleet-upgrade operation exists; re-run with --resume")
        expected = {
            "schema": FLEET_UPGRADE_OPERATION_SCHEMA,
            "operation_id": spec["operation_id"], "coordinator": spec["coordinator"],
            "policy": spec["policy"], "spec_sha256": fleet_upgrade_digest(public_spec),
            "source_manifest_sha256": source["manifest_sha256"],
            "source_root": source["root"],
        }
        if any(existing.get(key) != value for key, value in expected.items()):
            raise ValueError("fleet-upgrade resume identity does not match the operation")
        if existing.get("state") not in {
                "planned", "preflighted", "running", "halted",
                "needs_reconciliation", "complete"}:
            raise ValueError("fleet-upgrade operation state is invalid")
        rows = existing.get("instances")
        if not isinstance(rows, list) or len(rows) > len(spec["instances"]):
            raise ValueError("fleet-upgrade operation instances are invalid")
        declared = {row["id"]: row for row in spec["instances"]}
        seen = set()
        for row in rows:
            if not isinstance(row, dict) or row.get("id") in seen \
                    or row.get("id") not in declared \
                    or row.get("root") != declared[row.get("id")]["root"]:
                raise ValueError("fleet-upgrade operation instance binding is invalid")
            if row.get("phase") not in {
                    "preflighted", "stopping_listeners", "listeners_stopped",
                    "updating", "verifying", "migrating_listener_plans",
                    "restoring_listeners", "resuming_relay", "terminal"}:
                raise ValueError("fleet-upgrade operation instance phase is invalid")
            outcome = row.get("outcome")
            if outcome is not None and outcome not in FLEET_UPGRADE_TERMINAL:
                raise ValueError("fleet-upgrade operation outcome is invalid")
            seen.add(row["id"])
        return existing
    if resume:
        raise ValueError("fleet-upgrade has no operation record to resume")
    operation = fleet_upgrade_initial_operation(spec, source)
    fleet_upgrade_checkpoint(operation)
    return operation


def fleet_upgrade_mark_preflight_failure(operation, spec, failed_id, reason):
    by_id = {row["id"]: row for row in operation["instances"]}
    rows = []
    for declared in spec["instances"]:
        current = by_id.get(declared["id"], {
            "id": declared["id"], "root": declared["root"],
            "root_digest": fleet_upgrade_path_digest(declared["root"]),
            "resume_relay": declared["resume_relay"], "phase": "terminal",
            "relay_state": "", "kit": {}, "restore_set": [],
        })
        current["phase"] = "terminal"
        current["outcome"] = "excluded" if declared["id"] == failed_id else "not_started"
        current["reason"] = ("preflight_refused" if declared["id"] == failed_id
                             else "cohort_preflight_failed")
        if declared["id"] == failed_id:
            current["private_reason"] = reason
        rows.append(current)
    operation["instances"] = rows
    operation["state"] = "halted"
    fleet_upgrade_checkpoint(operation)


def fleet_upgrade_preflight(operation, spec, source):
    operation_dir = fleet_upgrade_operation_dir(operation["operation_id"])
    completed = {row["id"] for row in operation["instances"]
                 if row.get("phase") == "preflighted"}
    for declared in spec["instances"]:
        if declared["id"] in completed:
            continue
        try:
            instance = fleet_upgrade_preflight_instance(
                spec, source, declared, operation_dir)
        except ValueError as exc:
            fleet_upgrade_mark_preflight_failure(
                operation, spec, declared["id"], str(exc)[:300])
            return False
        operation["instances"].append(instance)
        fleet_upgrade_checkpoint(operation)
    operation["state"] = "preflighted"
    fleet_upgrade_checkpoint(operation)
    return True


def fleet_upgrade_finish_current(operation, spec, instance):
    if not fleet_upgrade_relay_unchanged(instance):
        raise ValueError("relay bytes changed during already-current verification")
    fleet_upgrade_resume_relay(spec, instance)
    instance["doctor_post"] = fleet_upgrade_capture_doctor(
        instance["root"], fleet_upgrade_operation_dir(operation["operation_id"]),
        instance["id"], "post")
    instance["outcome"] = "already_current"
    fleet_upgrade_checkpoint(operation, instance, "terminal")


def fleet_upgrade_process_instance(operation, spec, source, instance, args):
    phase = instance["phase"]
    resumed_from_updating = bool(getattr(args, "resume", False) and phase == "updating")
    if phase in ("preflighted", "stopping_listeners"):
        try:
            fleet_upgrade_revalidate_before_mutation(spec, source, instance)
        except ValueError as exc:
            instance["outcome"] = "failed"
            instance["private_reason"] = str(exc)[:300]
            operation["state"] = "needs_reconciliation"
            fleet_upgrade_checkpoint(
                operation, instance, "terminal", "pre_mutation_evidence_drift")
            return False
    if phase == "preflighted" and instance.get("already_current"):
        fleet_upgrade_finish_current(operation, spec, instance)
        return True
    if phase == "preflighted":
        fleet_upgrade_checkpoint(operation, instance, "stopping_listeners")
        fleet_upgrade_interrupt(args, instance["id"], "stopping_listeners")
        phase = "stopping_listeners"
    if phase == "stopping_listeners":
        fleet_upgrade_stop_listeners(operation, instance, args)
        fleet_upgrade_checkpoint(operation, instance, "listeners_stopped")
        fleet_upgrade_interrupt(args, instance["id"], "listeners_stopped")
        phase = "listeners_stopped"
    if phase == "listeners_stopped":
        fleet_upgrade_backup(operation, instance)
        fleet_upgrade_checkpoint(operation, instance, "updating")
        fleet_upgrade_interrupt(args, instance["id"], "updating")
        phase = "updating"
    if phase == "updating":
        # Re-entry after an update intent is evidence-driven. Exact target bytes
        # advance; exact original bytes become a proven local rollback; any mix
        # needs reconciliation and is never overwritten by a second update.
        if resumed_from_updating:
            try:
                current = fleet_upgrade_update_plan(
                    source["root"], instance["root"], instance["kit"]["companions"],
                    instance["kit"]["generation"] != source["generation"])
                target_exact = fleet_upgrade_plan_is_current(current)
            except ValueError:
                target_exact = False
            if target_exact:
                fleet_upgrade_checkpoint(operation, instance, "verifying")
                phase = "verifying"
            elif fleet_upgrade_matches_backup(operation, instance):
                failures = fleet_upgrade_restore_listeners(instance)
                instance["outcome"] = "rolled_back" if not failures else "failed"
                instance["reason"] = ("interrupted_before_update" if not failures else
                                      "listener_restore_failed_after_rollback")
                if failures:
                    instance["private_reason"] = failures[0]
                else:
                    instance["doctor_post"] = fleet_upgrade_capture_doctor(
                        instance["root"],
                        fleet_upgrade_operation_dir(operation["operation_id"]),
                        instance["id"], "post")
                operation["state"] = "halted" if not failures else "needs_reconciliation"
                fleet_upgrade_checkpoint(operation, instance, "terminal")
                return False
            else:
                instance["outcome"] = "failed"
                operation["state"] = "needs_reconciliation"
                fleet_upgrade_checkpoint(
                    operation, instance, "terminal", "mixed_or_unknown_kit_after_interruption")
                return False
        else:
            fleet_upgrade_verify_source(source["root"], spec["source"])
            if getattr(args, "fail_update_instance", "") == instance["id"]:
                rc, payload = 1, {"ok": False, "refusal": {
                    "reason": "injected hermetic update failure"}}
            else:
                rc, payload = fleet_upgrade_run_json(
                    fleet_upgrade_update_argv(
                        source["root"], instance["root"], instance["kit"]["companions"],
                        allow_generation_change=(
                            instance["kit"]["generation"] != source["generation"])),
                    instance["root"], "kit update", timeout=300)
            if rc != 0 or payload.get("ok") is not True:
                try:
                    fleet_upgrade_restore_backup(operation, instance)
                    failures = fleet_upgrade_restore_listeners(instance)
                except ValueError as exc:
                    failures = [str(exc)]
                instance["outcome"] = "rolled_back" if not failures else "failed"
                instance["reason"] = "update_failed" if not failures else "rollback_failed"
                if failures:
                    instance["private_reason"] = failures[0]
                if not failures:
                    instance["doctor_post"] = fleet_upgrade_capture_doctor(
                        instance["root"],
                        fleet_upgrade_operation_dir(operation["operation_id"]),
                        instance["id"], "post")
                operation["state"] = "halted" if not failures else "needs_reconciliation"
                fleet_upgrade_checkpoint(operation, instance, "terminal")
                return False
            fleet_upgrade_checkpoint(operation, instance, "verifying")
            fleet_upgrade_interrupt(args, instance["id"], "verifying")
            phase = "verifying"
    if phase == "verifying":
        try:
            fleet_upgrade_verify_target(operation, spec, source, instance)
            fleet_upgrade_prepare_plan_migrations(operation, instance, source)
        except ValueError:
            try:
                fleet_upgrade_restore_backup(operation, instance)
                fleet_upgrade_restore_original_plans(operation, instance)
                failures = fleet_upgrade_restore_listeners(instance)
            except ValueError as exc:
                failures = [str(exc)]
            instance["outcome"] = "rolled_back" if not failures else "failed"
            instance["reason"] = "verification_failed" if not failures else "rollback_failed"
            if failures:
                instance["private_reason"] = failures[0]
            if not failures:
                instance["doctor_post"] = fleet_upgrade_capture_doctor(
                    instance["root"],
                    fleet_upgrade_operation_dir(operation["operation_id"]),
                    instance["id"], "post")
            operation["state"] = "halted" if not failures else "needs_reconciliation"
            fleet_upgrade_checkpoint(operation, instance, "terminal")
            return False
        fleet_upgrade_interrupt(args, instance["id"], "migrating_listener_plans")
        phase = "migrating_listener_plans"
    if phase == "migrating_listener_plans":
        try:
            fleet_upgrade_prepare_plan_migrations(operation, instance, source)
        except ValueError as exc:
            instance["outcome"] = "failed"
            instance["private_reason"] = str(exc)[:300]
            operation["state"] = "needs_reconciliation"
            fleet_upgrade_checkpoint(
                operation, instance, "terminal", "listener_plan_migration_failed")
            return False
        fleet_upgrade_checkpoint(operation, instance, "restoring_listeners")
        fleet_upgrade_interrupt(args, instance["id"], "restoring_listeners")
        phase = "restoring_listeners"
    if phase == "restoring_listeners":
        failures = fleet_upgrade_restore_listeners(instance)
        if failures:
            instance["outcome"] = "updated_but_listener_down"
            instance["reason"] = "listener_restore_failed"
            instance["private_reason"] = failures[0][:300]
            instance["doctor_post"] = fleet_upgrade_capture_doctor(
                instance["root"], fleet_upgrade_operation_dir(operation["operation_id"]),
                instance["id"], "post")
            operation["state"] = "halted"
            fleet_upgrade_checkpoint(operation, instance, "terminal")
            return False
        if instance["resume_relay"] and instance["relay_state"] != "DONE":
            fleet_upgrade_checkpoint(operation, instance, "resuming_relay")
            fleet_upgrade_interrupt(args, instance["id"], "resuming_relay")
            phase = "resuming_relay"
        else:
            phase = "terminal"
    if phase == "resuming_relay":
        try:
            fleet_upgrade_resume_relay(spec, instance)
        except ValueError as exc:
            instance["outcome"] = "failed"
            operation["state"] = "needs_reconciliation"
            instance["private_reason"] = str(exc)[:300]
            fleet_upgrade_checkpoint(operation, instance, "terminal", "relay_resume_failed")
            return False
        fleet_upgrade_interrupt(args, instance["id"], "relay_resumed")
        phase = "terminal"
    if phase == "terminal" and not instance.get("outcome"):
        instance["doctor_post"] = fleet_upgrade_capture_doctor(
            instance["root"], fleet_upgrade_operation_dir(operation["operation_id"]),
            instance["id"], "post")
        instance["outcome"] = "updated"
        fleet_upgrade_checkpoint(operation, instance, "terminal")
    return instance.get("outcome") in FLEET_UPGRADE_GREEN


def cmd_fleet_upgrade(args):
    try:
        spec = load_fleet_upgrade_spec(args.spec)
        source = fleet_upgrade_verify_source(args.source, spec["source"])
        fleet_upgrade_validate_topology(spec, source)
        token = acquire_fleet_upgrade_lock(spec["operation_id"])
    except ValueError as exc:
        sys.exit(f"m8shift-runtime: {exc}")
    try:
        operation = fleet_upgrade_load_operation(spec, source, args.resume)
        if operation["state"] == "planned":
            if not fleet_upgrade_preflight(operation, spec, source):
                report = fleet_upgrade_write_reports(operation)
                if args.json:
                    print(json.dumps(report, ensure_ascii=False, sort_keys=True))
                else:
                    print(f"fleet-upgrade {operation['operation_id']}: halted during preflight")
                return 1
        if operation["state"] in ("halted", "needs_reconciliation", "complete"):
            report = fleet_upgrade_write_reports(operation)
            if args.json:
                print(json.dumps(report, ensure_ascii=False, sort_keys=True))
            else:
                print(f"fleet-upgrade {operation['operation_id']}: {operation['state']}")
            return 0 if report["green"] else 1
        operation["state"] = "running"
        fleet_upgrade_checkpoint(operation)
        for index, instance in enumerate(operation["instances"]):
            operation["current_index"] = index
            fleet_upgrade_checkpoint(operation)
            if instance.get("outcome") in FLEET_UPGRADE_TERMINAL:
                continue
            if not fleet_upgrade_process_instance(
                    operation, spec, source, instance, args):
                for later in operation["instances"][index + 1:]:
                    if not later.get("outcome"):
                        later["outcome"] = "not_started"
                        later["phase"] = "terminal"
                        later["reason"] = "earlier_instance_halted_cohort"
                fleet_upgrade_checkpoint(operation)
                break
        else:
            operation["state"] = "complete"
            operation["current_index"] = len(operation["instances"])
            fleet_upgrade_checkpoint(operation)
        report = fleet_upgrade_write_reports(operation)
        if args.json:
            print(json.dumps(report, ensure_ascii=False, sort_keys=True))
        else:
            print(f"fleet-upgrade {operation['operation_id']}: {operation['state']} "
                  f"(green={'yes' if report['green'] else 'no'})")
            for row in report["instances"]:
                print(f"  {row['id']}: {row['outcome']}")
        return 0 if report["green"] else 1
    except ValueError as exc:
        sys.exit(f"m8shift-runtime: {exc}")
    finally:
        release_fleet_upgrade_lock(spec["operation_id"], token)


# ── RFC 081 continuation / #332 — doctor baseline classification ───────────

def doctor_baseline_digest(doc):
    return hashlib.sha256(canonical_json_bytes(doc)).hexdigest()


def doctor_baseline_parse_time(value, role):
    if not isinstance(value, str):
        raise ValueError(f"{role} timestamp is invalid")
    try:
        parsed = dt.datetime.strptime(value, "%Y-%m-%dT%H:%M:%SZ")
    except ValueError as exc:
        raise ValueError(f"{role} timestamp must be strict UTC Z") from exc
    return parsed.replace(tzinfo=dt.timezone.utc)


def doctor_baseline_read_json(path, role):
    absolute = os.path.abspath(path)
    fd = -1
    try:
        try:
            before = os.lstat(absolute)
            if (stat.S_ISLNK(before.st_mode) or not stat.S_ISREG(before.st_mode)
                    or before.st_size > DOCTOR_BASELINE_MAX_BYTES):
                raise ValueError(
                    f"{role} must be a stable bounded regular non-symlink file")
            flags = os.O_RDONLY
            if hasattr(os, "O_NOFOLLOW"):
                flags |= os.O_NOFOLLOW
            fd = os.open(absolute, flags)
            opened = os.fstat(fd)
            after = os.lstat(absolute)
        except OSError as exc:
            raise ValueError(f"{role} is unavailable: {exc}") from exc
        identities = (
            (before.st_dev, before.st_ino),
            (opened.st_dev, opened.st_ino),
            (after.st_dev, after.st_ino),
        )
        if (stat.S_ISLNK(before.st_mode) or stat.S_ISLNK(after.st_mode)
                or not stat.S_ISREG(opened.st_mode)
                or len(set(identities)) != 1
                or max(before.st_size, opened.st_size, after.st_size)
                > DOCTOR_BASELINE_MAX_BYTES):
            raise ValueError(f"{role} must be a stable bounded regular non-symlink file")
        with os.fdopen(fd, "rb") as fh:
            fd = -1
            raw = fh.read(DOCTOR_BASELINE_MAX_BYTES + 1)
        if len(raw) > DOCTOR_BASELINE_MAX_BYTES:
            raise ValueError(f"{role} exceeds the byte limit")
        try:
            doc = json.loads(raw.decode("utf-8"))
        except (UnicodeError, json.JSONDecodeError, RecursionError) as exc:
            raise ValueError(f"{role} is unreadable: {exc}") from exc
    except OSError as exc:
        raise ValueError(f"{role} is unreadable: {exc}") from exc
    finally:
        if fd >= 0:
            os.close(fd)
    if not isinstance(doc, dict):
        raise ValueError(f"{role} must contain one JSON object")
    return doc


def doctor_baseline_string(value, role, *, allow_empty=False, max_bytes=None):
    limit = max_bytes or DOCTOR_BASELINE_MAX_STRING_BYTES
    if (not isinstance(value, str) or (not allow_empty and not value)
            or len(value.encode("utf-8")) > limit
            or any(ord(char) < 32 and char not in "\t" for char in value)):
        raise ValueError(f"{role} is invalid or exceeds its bound")
    return value


def doctor_baseline_path(value):
    raw = doctor_baseline_string(
        value if value is not None else "", "doctor finding path",
        allow_empty=True, max_bytes=512)
    if not raw:
        return ""
    portable = raw.replace("\\", "/")
    if portable.startswith("/") or re.match(r"^[A-Za-z]:", portable):
        raise ValueError("doctor finding path must be project-relative")
    if ".." in portable.split("/"):
        raise ValueError("doctor finding path must not contain traversal segments")
    normalized = posixpath.normpath(portable)
    if normalized == ".." or normalized.startswith("../"):
        raise ValueError("doctor finding path escapes the project root")
    if normalized == "." and portable != ".":
        return ""
    return normalized


def doctor_baseline_finding_key(check, severity, path):
    return doctor_baseline_digest({
        "check": check, "severity": severity, "path": path,
    })


def doctor_baseline_normalize(payload):
    if not isinstance(payload, dict) or not isinstance(payload.get("findings"), list):
        raise ValueError("doctor payload must be an object with a findings array")
    version = payload.get("m8shift_version")
    if not isinstance(version, str) or not re.fullmatch(r"[0-9]+[.][0-9]+[.][0-9]+", version):
        raise ValueError("doctor payload m8shift_version is invalid")
    findings = payload["findings"]
    if len(findings) > DOCTOR_BASELINE_MAX_FINDINGS:
        raise ValueError("doctor payload exceeds the finding limit")
    counts = {}
    allowed = {"check", "severity", "message", "path", "fix_hint"}
    for index, finding in enumerate(findings):
        if not isinstance(finding, dict) or not set(finding).issubset(allowed) \
                or not {"check", "severity", "message"}.issubset(finding):
            raise ValueError(f"doctor finding {index} has unsupported or missing fields")
        check = doctor_baseline_string(finding.get("check"), f"doctor finding {index} check")
        if not DOCTOR_BASELINE_CHECK_RE.fullmatch(check):
            raise ValueError(f"doctor finding {index} check is not a stable identifier")
        severity = finding.get("severity")
        if severity not in DOCTOR_BASELINE_SEVERITIES:
            raise ValueError(f"doctor finding {index} severity is invalid")
        doctor_baseline_string(
            finding.get("message"), f"doctor finding {index} message", allow_empty=True)
        if "fix_hint" in finding:
            doctor_baseline_string(
                finding["fix_hint"], f"doctor finding {index} fix_hint", allow_empty=True)
        path = doctor_baseline_path(finding.get("path", ""))
        key = doctor_baseline_finding_key(check, severity, path)
        row = counts.setdefault(key, {
            "key": key, "check": check, "severity": severity,
            "path": path, "count": 0,
        })
        row["count"] += 1
    return sorted(counts.values(), key=lambda row: row["key"])


def doctor_baseline_context():
    fields, _relay = fleet_upgrade_lock_fields(HERE)
    kit_path = os.path.join(HERE, ".m8shift", "kit.json")
    kit = doctor_baseline_read_json(kit_path, "kit manifest")
    if kit.get("schema") != "m8shift.kit.v1" or not isinstance(kit.get("core"), dict):
        raise ValueError("kit manifest is missing its v1 core identity")
    kit_version = kit["core"].get("version")
    core_version = script_version(CORE_PATH)
    for value, role in ((kit_version, "kit version"), (core_version, "core version")):
        if not isinstance(value, str) or not re.fullmatch(
                r"[0-9]+[.][0-9]+[.][0-9]+", value):
            raise ValueError(f"{role} is invalid")
    if kit_version != core_version:
        raise ValueError("installed kit and core versions differ")
    return {
        "root_digest": hashlib.sha256(
            os.path.realpath(HERE).encode("utf-8")).hexdigest(),
        "core_version": core_version, "kit_version": kit_version,
        "session": fields["session"], "turn": fields["turn_int"],
    }


def doctor_baseline_live_payload():
    rc, payload = fleet_upgrade_run_json(
        [sys.executable, CORE_PATH, "doctor", "--json"], HERE, "doctor baseline")
    if rc != 0:
        raise ValueError("doctor baseline command failed")
    return payload


def doctor_baseline_payload(path, role):
    return doctor_baseline_read_json(path, role) if path else doctor_baseline_live_payload()


def doctor_baseline_build(payload, ttl_seconds):
    if (isinstance(ttl_seconds, bool) or not isinstance(ttl_seconds, int)
            or ttl_seconds < DOCTOR_BASELINE_TTL_MIN_S
            or ttl_seconds > DOCTOR_BASELINE_TTL_MAX_S):
        raise ValueError(
            f"doctor baseline ttl must be {DOCTOR_BASELINE_TTL_MIN_S}.."
            f"{DOCTOR_BASELINE_TTL_MAX_S} seconds")
    context = doctor_baseline_context()
    if payload.get("m8shift_version") != context["core_version"]:
        raise ValueError("doctor payload version does not match the current core")
    captured = now()
    return {
        "schema": DOCTOR_BASELINE_SCHEMA,
        "normalizer": DOCTOR_BASELINE_NORMALIZER,
        **context,
        "captured_at": iso(captured),
        "expires_at": iso(captured + dt.timedelta(seconds=ttl_seconds)),
        "doctor_payload_sha256": doctor_baseline_digest(payload),
        "findings": doctor_baseline_normalize(payload),
    }


def doctor_baseline_output_path(raw):
    if not isinstance(raw, str) or not raw:
        raise ValueError("doctor baseline output path is required")
    candidate = os.path.abspath(raw if os.path.isabs(raw) else os.path.join(HERE, raw))
    runtime = os.path.abspath(RUNTIME_DIR)
    try:
        within = os.path.commonpath((candidate, runtime)) == runtime
    except ValueError:
        within = False
    if not within or not candidate.endswith(".json"):
        raise ValueError("doctor baseline output must be a JSON file under .m8shift/runtime")
    if os.path.lexists(candidate):
        raise ValueError("doctor baseline output already exists")
    reject_symlinked_runtime_path(candidate, ValueError)
    return candidate


def doctor_baseline_validate_rows(rows):
    if not isinstance(rows, list) or len(rows) > DOCTOR_BASELINE_MAX_FINDINGS:
        raise ValueError("doctor baseline normalized findings are invalid")
    previous = ""
    normalized = []
    for index, row in enumerate(rows):
        if not isinstance(row, dict) or set(row) != {
                "key", "check", "severity", "path", "count"}:
            raise ValueError(f"doctor baseline finding {index} has invalid fields")
        check = row.get("check")
        severity = row.get("severity")
        path = row.get("path")
        count = row.get("count")
        key = row.get("key")
        if not isinstance(check, str) or not DOCTOR_BASELINE_CHECK_RE.fullmatch(check) \
                or severity not in DOCTOR_BASELINE_SEVERITIES \
                or doctor_baseline_path(path) != path \
                or isinstance(count, bool) or not isinstance(count, int) \
                or count < 1 or count > DOCTOR_BASELINE_MAX_FINDINGS \
                or key != doctor_baseline_finding_key(check, severity, path) \
                or key <= previous:
            raise ValueError(f"doctor baseline finding {index} identity is invalid")
        previous = key
        normalized.append(dict(row))
    if sum(row["count"] for row in normalized) > DOCTOR_BASELINE_MAX_FINDINGS:
        raise ValueError("doctor baseline aggregate count exceeds the finding limit")
    return normalized


def doctor_baseline_validate(doc, context, instant=None):
    expected_fields = {
        "schema", "normalizer", "root_digest", "core_version", "kit_version",
        "session", "turn", "captured_at", "expires_at",
        "doctor_payload_sha256", "findings",
    }
    if not isinstance(doc, dict) or set(doc) != expected_fields \
            or doc.get("schema") != DOCTOR_BASELINE_SCHEMA \
            or doc.get("normalizer") != DOCTOR_BASELINE_NORMALIZER:
        raise ValueError("doctor baseline schema or fields are incompatible")
    for field in ("root_digest", "doctor_payload_sha256"):
        if not isinstance(doc.get(field), str) or not DOCTOR_BASELINE_KEY_RE.fullmatch(doc[field]):
            raise ValueError(f"doctor baseline {field} is invalid")
    for field in ("core_version", "kit_version"):
        if not isinstance(doc.get(field), str) or not re.fullmatch(
                r"[0-9]+[.][0-9]+[.][0-9]+", doc[field]):
            raise ValueError(f"doctor baseline {field} is invalid")
    if doc["core_version"] != doc["kit_version"]:
        raise ValueError("doctor baseline kit and core versions differ")
    if not isinstance(doc.get("session"), str) or not SESSION_RE.fullmatch(doc["session"]):
        raise ValueError("doctor baseline session is invalid")
    if isinstance(doc.get("turn"), bool) or not isinstance(doc.get("turn"), int) \
            or doc["turn"] < 0:
        raise ValueError("doctor baseline turn is invalid")
    captured = doctor_baseline_parse_time(doc.get("captured_at"), "doctor baseline captured_at")
    expires = doctor_baseline_parse_time(doc.get("expires_at"), "doctor baseline expires_at")
    current = instant or now()
    lifetime = (expires - captured).total_seconds()
    if (captured > current + dt.timedelta(seconds=DOCTOR_BASELINE_CLOCK_SKEW_S)
            or lifetime < DOCTOR_BASELINE_TTL_MIN_S
            or lifetime > DOCTOR_BASELINE_TTL_MAX_S
            or current > expires):
        raise ValueError("doctor baseline is stale or has an invalid lifetime")
    if doc["root_digest"] != context["root_digest"]:
        raise ValueError("doctor baseline belongs to a different relay root")
    if doc["session"] != context["session"]:
        raise ValueError("doctor baseline belongs to a different relay session")
    if context["turn"] < doc["turn"]:
        raise ValueError("current relay turn precedes the doctor baseline")
    doctor_baseline_validate_rows(doc["findings"])
    return captured, expires


def doctor_baseline_validate_exceptions(doc, baseline, baseline_sha, context,
                                        baseline_expires, instant=None):
    fields = {
        "schema", "baseline_sha256", "root_digest", "accepted_by",
        "decision_ref", "created_at", "expires_at", "exceptions",
    }
    if not isinstance(doc, dict) or set(doc) != fields \
            or doc.get("schema") != DOCTOR_BASELINE_EXCEPTIONS_SCHEMA:
        raise ValueError("doctor baseline exceptions schema or fields are incompatible")
    if doc.get("baseline_sha256") != baseline_sha:
        raise ValueError("doctor baseline exceptions bind a different baseline")
    if doc.get("root_digest") != context["root_digest"] \
            or doc["root_digest"] != baseline["root_digest"]:
        raise ValueError("doctor baseline exceptions bind a different relay root")
    actor = doc.get("accepted_by")
    decision_ref = doc.get("decision_ref")
    if not isinstance(actor, str) or not DOCTOR_BASELINE_ACTOR_RE.fullmatch(actor):
        raise ValueError("doctor baseline exceptions accepted_by is invalid")
    if not isinstance(decision_ref, str) or not DOCTOR_BASELINE_REF_RE.fullmatch(decision_ref):
        raise ValueError("doctor baseline exceptions decision_ref is invalid")
    created = doctor_baseline_parse_time(
        doc.get("created_at"), "doctor baseline exceptions created_at")
    expires = doctor_baseline_parse_time(
        doc.get("expires_at"), "doctor baseline exceptions expires_at")
    current = instant or now()
    baseline_captured = doctor_baseline_parse_time(
        baseline["captured_at"], "doctor baseline captured_at")
    lifetime = (expires - created).total_seconds()
    if (created < baseline_captured - dt.timedelta(seconds=DOCTOR_BASELINE_CLOCK_SKEW_S)
            or created > current + dt.timedelta(seconds=DOCTOR_BASELINE_CLOCK_SKEW_S)
            or lifetime <= 0 or lifetime > DOCTOR_BASELINE_TTL_MAX_S
            or current > expires or expires > baseline_expires):
        raise ValueError("doctor baseline exceptions are stale or have an invalid lifetime")
    rows = doc.get("exceptions")
    if not isinstance(rows, list) or len(rows) > DOCTOR_BASELINE_MAX_FINDINGS:
        raise ValueError("doctor baseline exceptions array is invalid")
    result = {}
    for index, row in enumerate(rows):
        if not isinstance(row, dict) or set(row) != {
                "finding_key", "max_introduced", "reason"}:
            raise ValueError(f"doctor baseline exception {index} has invalid fields")
        key = row.get("finding_key")
        maximum = row.get("max_introduced")
        doctor_baseline_string(
            row.get("reason"), f"doctor baseline exception {index} reason", max_bytes=512)
        if not isinstance(key, str) or not DOCTOR_BASELINE_KEY_RE.fullmatch(key):
            raise ValueError(f"doctor baseline exception {index} key is invalid")
        if key in result:
            raise ValueError(f"doctor baseline exception {index} repeats a finding key")
        if isinstance(maximum, bool) or not isinstance(maximum, int) \
                or maximum < 1 or maximum > DOCTOR_BASELINE_MAX_FINDINGS:
            raise ValueError(f"doctor baseline exception {index} count is invalid")
        result[key] = maximum
    return result


def doctor_baseline_classify(baseline, current_rows, exceptions=None):
    before = {row["key"]: row for row in baseline["findings"]}
    after = {row["key"]: row for row in current_rows}
    allowed = exceptions or {}
    classifications = []
    totals = {"preexisting": 0, "resolved": 0, "introduced": 0,
              "accepted": 0, "blocking": 0}
    for key in sorted(set(before) | set(after)):
        old = before.get(key)
        new = after.get(key)
        identity = new or old
        old_count = old["count"] if old else 0
        new_count = new["count"] if new else 0
        preexisting = min(old_count, new_count)
        resolved = max(0, old_count - new_count)
        introduced = max(0, new_count - old_count)
        accepted = min(introduced, allowed.get(key, 0))
        blocking = 0
        if identity["severity"] in ("warning", "error"):
            blocking = introduced - accepted
        row = {
            "finding_key": key, "check": identity["check"],
            "severity": identity["severity"], "path": identity["path"],
            "preexisting": preexisting, "resolved": resolved,
            "introduced": introduced, "accepted": accepted,
            "blocking": blocking,
        }
        classifications.append(row)
        for field in totals:
            totals[field] += row[field]
    return classifications, totals


def doctor_baseline_compare(baseline, current_payload, context,
                            exceptions_doc=None, instant=None):
    _captured, baseline_expires = doctor_baseline_validate(
        baseline, context, instant=instant)
    if current_payload.get("m8shift_version") != context["core_version"]:
        raise ValueError("current doctor payload version does not match the current core")
    current_rows = doctor_baseline_normalize(current_payload)
    baseline_sha = doctor_baseline_digest(baseline)
    exception_map = {}
    exception_sha = ""
    if exceptions_doc is not None:
        exception_map = doctor_baseline_validate_exceptions(
            exceptions_doc, baseline, baseline_sha, context,
            baseline_expires, instant=instant)
        exception_sha = doctor_baseline_digest(exceptions_doc)
    classifications, totals = doctor_baseline_classify(
        baseline, current_rows, exception_map)
    by_key = {row["finding_key"]: row for row in classifications}
    for key in exception_map:
        row = by_key.get(key)
        if row is None or row["introduced"] < 1 \
                or row["severity"] not in ("warning", "error"):
            raise ValueError(
                "doctor baseline exceptions contain a non-blocking or absent finding key")
    return {
        "schema": DOCTOR_BASELINE_REPORT_SCHEMA,
        "normalizer": DOCTOR_BASELINE_NORMALIZER,
        "baseline_sha256": baseline_sha,
        "current_doctor_sha256": doctor_baseline_digest(current_payload),
        "exceptions_sha256": exception_sha,
        "root_digest": context["root_digest"],
        "session": context["session"],
        "baseline_turn": baseline["turn"], "current_turn": context["turn"],
        "baseline_core_version": baseline["core_version"],
        "current_core_version": context["core_version"],
        "baseline_kit_version": baseline["kit_version"],
        "current_kit_version": context["kit_version"],
        "baseline_captured_at": baseline["captured_at"],
        "baseline_expires_at": baseline["expires_at"],
        "green": totals["blocking"] == 0,
        "counts": totals, "classifications": classifications,
    }


def doctor_baseline_print_report(report):
    print("M8Shift doctor baseline comparison")
    print(f"  baseline: {report['baseline_sha256']}")
    print(f"  root: {report['root_digest']}")
    print(f"  session: {report['session']} "
          f"(turn {report['baseline_turn']} -> {report['current_turn']})")
    print(f"  green: {'yes' if report['green'] else 'no'}")
    counts = report["counts"]
    print("  counts: " + ", ".join(
        f"{name}={counts[name]}" for name in (
            "preexisting", "resolved", "introduced", "accepted", "blocking")))
    for row in report["classifications"]:
        print(f"  {row['severity']} {row['check']} path={row['path'] or '-'} "
              f"preexisting={row['preexisting']} resolved={row['resolved']} "
              f"introduced={row['introduced']} accepted={row['accepted']} "
              f"blocking={row['blocking']}")


def cmd_doctor_baseline_capture(args):
    try:
        payload = doctor_baseline_payload(args.doctor_json, "doctor JSON input")
        baseline = doctor_baseline_build(payload, args.ttl_seconds)
        path = doctor_baseline_output_path(args.output)
        write_json_immutable(path, baseline)
    except ValueError as exc:
        print(f"m8shift-runtime: {exc}", file=sys.stderr)
        return 2
    summary = {
        "schema": DOCTOR_BASELINE_SCHEMA,
        "baseline_sha256": doctor_baseline_digest(baseline),
        "root_digest": baseline["root_digest"],
        "session": baseline["session"], "turn": baseline["turn"],
        "captured_at": baseline["captured_at"],
        "expires_at": baseline["expires_at"],
        "finding_classes": len(baseline["findings"]),
        "output": os.path.relpath(path, HERE).replace(os.sep, "/"),
    }
    if args.json:
        print(json.dumps(summary, ensure_ascii=False, sort_keys=True))
    else:
        print(f"doctor baseline captured: {summary['baseline_sha256']}")
        print(f"  output: {summary['output']}")
        print(f"  expires: {summary['expires_at']}")
    return 0


def cmd_doctor_baseline_compare(args):
    try:
        baseline = doctor_baseline_read_json(args.baseline, "doctor baseline")
        current = doctor_baseline_payload(args.current_json, "current doctor JSON")
        exceptions = (doctor_baseline_read_json(
            args.exceptions, "doctor baseline exceptions") if args.exceptions else None)
        report = doctor_baseline_compare(
            baseline, current, doctor_baseline_context(), exceptions)
    except ValueError as exc:
        if args.json:
            print(json.dumps({
                "schema": DOCTOR_BASELINE_REPORT_SCHEMA,
                "green": False, "error": str(exc),
            }, ensure_ascii=False, sort_keys=True))
        else:
            print(f"m8shift-runtime: {exc}", file=sys.stderr)
        return 2
    if args.json:
        print(json.dumps(report, ensure_ascii=False, sort_keys=True))
    else:
        doctor_baseline_print_report(report)
    return 0 if report["green"] else 1


def cmd_fleet_plan(args):
    try:
        spec = load_fleet_spec(args.spec)
        plan = build_fleet_plan(spec)
    except ValueError as exc:
        sys.exit(f"m8shift-runtime: {exc}")
    if args.json:
        print(json.dumps(plan, ensure_ascii=False, sort_keys=True))
    else:
        for action in plan["actions"]:
            print(f"{action['action']} {action['agent']}")
        if not plan["actions"]:
            print("✓ fleet matches desired state")
    return 0


def cmd_fleet_health(args):
    try:
        spec = load_fleet_spec(args.spec)
        plan = build_fleet_plan(spec)
    except ValueError as exc:
        sys.exit(f"m8shift-runtime: {exc}")
    ok = all(row["member"] and row["provider_ready"] and row["identity_ready"]
             and ((row["desired"] == "running" and row["listener"]["status"] == "running")
                  or (row["desired"] == "stopped" and row["listener"]["status"] != "running"))
             for row in plan["health"])
    payload = {"ok": ok, "health": plan["health"], "relay": plan["relay"],
               "supervisor": fleet_supervisor_health()}
    if args.json:
        print(json.dumps(payload, ensure_ascii=False, sort_keys=True))
    else:
        supervisor = payload["supervisor"]
        print(f"supervisor status={supervisor['status']} "
              f"backend={supervisor['backend'] or '-'} "
              f"tier={supervisor['durability_tier']}")
        for row in plan["health"]:
            print(f"{row['name']} desired={row['desired']} listener={row['listener']['status']} "
                  f"member={str(row['member']).lower()} identity={str(row['identity_ready']).lower()} "
                  f"provider={str(row['provider_ready']).lower()}")
    return 0 if ok else 1


def fleet_holder_preflight(actor):
    parsed = parse_agent_csv(actor)
    if len(parsed) != 1:
        raise ValueError("fleet apply requires one valid --by holder")
    result = subprocess.run(
        [sys.executable, CORE_PATH, "may-i-write", parsed[0]],
        cwd=HERE, capture_output=True, text=True,
    )
    if result.returncode != 0:
        detail = (result.stderr or result.stdout or "holder has no live pen").strip()
        raise ValueError(detail)
    return parsed[0]


def fleet_bootstrap(spec, actor):
    """Materialize exact identities/providers, then delegate membership to core."""
    actor = fleet_holder_preflight(actor)
    registry = load_provider_registry()
    templates = fleet_templates(registry)
    rows = [row for row in registry.get("agents", []) if isinstance(row, dict)]
    by_name = {row.get("name"): row for row in rows}
    candidates = []
    for item in spec["agents"]:
        template = templates.get(item["template"])
        if template is None:
            raise ValueError(f"{item['name']} references missing provider template "
                             f"{item['template']}")
        candidates.append((item, fleet_provider_row(item, template)))

    ensure_runtime_gitignore()
    changed_identities = []
    for item, _row in candidates:
        path = fleet_identity_path(item["name"])
        content = fleet_identity_text(item["name"])
        try:
            unchanged = read_text(path) == content
        except OSError:
            unchanged = False
        if not unchanged:
            write_text_atomic(path, content)
            changed_identities.append(item["name"])

    for item, row in candidates:
        by_name[item["name"]] = row
    new_rows = []
    emitted = set()
    for row in rows:
        name = row.get("name")
        if name in by_name and name not in emitted:
            new_rows.append(by_name[name])
            emitted.add(name)
    for item, _row in candidates:
        if item["name"] not in emitted:
            new_rows.append(by_name[item["name"]])
            emitted.add(item["name"])
    updated = dict(registry)
    updated["agents"] = new_rows
    errors = []
    for item, row in candidates:
        errors.extend(f for f in provider_entry_findings(
            row, item["name"], set(), active=True) if f["severity"] == "error")
    if errors:
        raise ValueError("bootstrapped provider registry is invalid: " +
                         "; ".join(f["message"] for f in errors))
    providers_changed = updated != registry
    if providers_changed:
        write_json_atomic(PROVIDERS, updated)

    added = []
    for item, _row in candidates:
        result = subprocess.run(
            [sys.executable, CORE_PATH, "roster", "add", item["name"], "--by", actor],
            cwd=HERE, capture_output=True, text=True,
        )
        if result.returncode != 0:
            detail = (result.stderr or result.stdout or "roster add failed").strip()
            raise ValueError(f"core roster add {item['name']} failed: {detail}")
        added.append(item["name"])
    event = {"schema": "m8shift.fleet.event.v1", "event": "fleet.applied",
             "at": iso(), "by": actor, "agents": added,
             "identity_changes": changed_identities,
             "providers_changed": providers_changed}
    append_jsonl(FLEET_EVENTS, event)
    return event


def cmd_fleet_apply(args):
    try:
        spec = load_fleet_spec(args.spec)
        event = fleet_bootstrap(spec, args.by)
        plan = build_fleet_plan(spec)
    except ValueError as exc:
        sys.exit(f"m8shift-runtime: {exc}")
    payload = {"ok": True, "event": event, "remaining_actions": plan["actions"]}
    if args.json:
        print(json.dumps(payload, ensure_ascii=False, sort_keys=True))
    else:
        print(f"✓ fleet bootstrap applied by {event['by']} for "
              + ",".join(event["agents"]))
    return 0


def fleet_bootstrap_ready(plan):
    bad = [row["name"] for row in plan["health"]
           if not (row["member"] and row["provider_ready"] and row["identity_ready"])]
    if bad:
        raise ValueError("fleet bootstrap is incomplete for " + ",".join(bad) +
                         "; run fleet apply with the live holder first")


def fleet_durable_preflight(spec, plan, record_failures=False):
    """Validate every durable lane before any process action.

    A live process without matching persisted start identity is ambiguous.  It
    is never adopted, stopped, or duplicated automatically.
    """
    providers = fleet_provider_rows()
    observations = {}
    health_by_name = {row["name"]: row for row in plan["health"]}
    for item in spec["agents"]:
        agent = item["name"]
        lane = load_fleet_lane(agent)
        live = health_by_name[agent]["listener"]
        if lane is None:
            if live["status"] == "running":
                raise ValueError(
                    f"live listener {agent} has no durable start identity; "
                    "needs_reconciliation")
            observations[agent] = {"state": "absent", "lane": None,
                                   "adapter_health": {}}
            continue
        expected = providers.get(agent)
        if expected is None or lane["provider"] != expected.get("provider") \
                or lane["model"] != item["model"]:
            raise ValueError(f"durable lane {agent} provider/model binding is stale")
        validate_fleet_session(lane)
        if lane["status"] == "needs_reconciliation":
            raise ValueError(f"durable lane {agent} requires explicit reconciliation")
        adapter = provider_adapter(lane["provider"])
        process_ref = {"pid": lane["pid"],
                       "process_start_ref": lane["process_start_ref"]}
        adapter_health = adapter.health(process_ref, lane["session_ref"])
        if adapter_health.get("relay_completion") is not False:
            raise ValueError(f"adapter health for {agent} violated relay isolation")
        pid = lane["pid"]
        if pid and listener_pid_alive(pid):
            current = fleet_process_start_ref(pid)
            if current and lane["process_start_ref"] \
                    and current == lane["process_start_ref"]:
                # Confirmed: the same process instance is still alive -> adopt.
                state = "adopted"
            elif current and lane["process_start_ref"] \
                    and current != lane["process_start_ref"]:
                # Determinate mismatch -- BOTH refs non-empty and differing --
                # proves a *different* process now owns this pid, so our listener
                # is gone.  Restart a desired-running lane exactly once; we never
                # signal the unrelated pid.
                state = "missing"
            elif lane["process_start_ref"] and not current:
                # Transient: the persisted identity IS known; only this tick's
                # probe failed (e.g. a POSIX `ps` hiccup).  Never wedge and never
                # double-launch: defer all lifecycle action and re-verify on a
                # later readable tick.
                state = "adopted_unverified"
            else:
                # The persisted ref is empty while the pid is alive: this lane's
                # identity was never recorded, so it can NEVER self-verify.  A
                # silent defer would report false success on stop/resume while an
                # unmanageable live pid persists, so fail closed VISIBLY (never
                # launch, never signal) -- analogous to the supervisor-control
                # path.  (codex, independent review of the first fix.)
                if record_failures:
                    blocked = dict(lane)
                    blocked["status"] = "needs_reconciliation"
                    blocked["updated_at"] = iso()
                    write_fleet_json_atomic(fleet_lane_path(agent), blocked)
                raise ValueError(
                    f"durable lane {agent} has a live pid but no persisted start "
                    "identity; needs_reconciliation")
        elif live["status"] == "running":
            if record_failures:
                blocked = dict(lane)
                blocked["status"] = "needs_reconciliation"
                blocked["updated_at"] = iso()
                write_fleet_json_atomic(fleet_lane_path(agent), blocked)
            raise ValueError(
                f"listener {agent} pid differs from its durable lane; "
                "needs_reconciliation")
        else:
            state = "missing"
        observations[agent] = {"state": state, "lane": lane,
                               "adapter_health": adapter_health}
    return observations


def fleet_usage_preflight(agent):
    hold, hold_error = read_usage_hold(agent)
    if hold_error:
        raise ValueError(f"{agent} usage hold is corrupt: {hold_error}")
    if hold:
        raise ValueError(f"{agent} has an active usage hold until "
                         f"{hold.get('resets_at', '-')}")


def fleet_listener_command(agent, action, args, provider_row=None, lane=None):
    adapter = provider_adapter((provider_row or {}).get("provider", ""))
    process_ref = ({"pid": lane.get("pid"),
                    "process_start_ref": lane.get("process_start_ref", "")}
                   if lane else None)
    if action == "start_listener":
        # Native provider resume is optional and fail-closed.  The generic fresh
        # listener reconstruction remains the mandatory fallback in slice 2.
        if lane and lane.get("session_ref"):
            try:
                adapter.resume(provider_row, LISTENER_RESUME_PROMPT.format(
                    agent=agent, agent_upper=agent.upper()), lane["session_ref"])
            except ValueError:
                pass
            else:
                raise ValueError(
                    f"adapter {adapter.provider} returned native resume argv, but "
                    "provider-session execution is not enabled until RFC 073 slice 3")
        argv = [sys.executable, SELF_PATH, "listener", "start", "--agent", agent,
                "--provider", "--backend", args.backend]
        if args.runner:
            argv += ["--runner", args.runner]
        if getattr(args, "dry_run", False):
            argv.append("--dry-run")
    else:
        intent = adapter.stop(process_ref, "graceful")
        if intent.get("strategy") != "process-group":
            raise ValueError(f"adapter stop for {agent} did not preserve process-group safety")
        argv = [sys.executable, SELF_PATH, "listener", "stop", "--agent", agent,
                "--grace", str(args.grace)]
    result = subprocess.run(argv, cwd=HERE, capture_output=True, text=True)
    if result.returncode != 0:
        detail = (result.stderr or result.stdout or "listener command failed").strip()
        raise ValueError(f"{action} {agent} failed: {detail}")
    return {"action": action, "agent": agent, "output": result.stdout.strip()}


def fleet_reconcile_once(spec, args, desired_override=""):
    plan = build_fleet_plan(spec)
    fleet_bootstrap_ready(plan)
    observations = fleet_durable_preflight(
        spec, plan, record_failures=not getattr(args, "dry_run", False))
    provider_rows = fleet_provider_rows()
    items = {item["name"]: item for item in spec["agents"]}
    actions = []
    for row in plan["health"]:
        desired = desired_override or row["desired"]
        observation = observations[row["name"]]
        if observation["state"] == "adopted_unverified":
            # Start identity could not be verified this tick: defer every
            # lifecycle action (no launch, no signal) and leave the durable
            # lane untouched.  A later tick with a readable probe adopts,
            # restarts, or flags it.
            continue
        running = observation["state"] == "adopted"
        action = ("start_listener" if desired == "running" and not running else
                  "stop_listener" if desired == "stopped" and running else "")
        if not action:
            if not getattr(args, "dry_run", False):
                item = dict(items[row["name"]])
                item["desired"] = desired
                persist_fleet_lane(
                    item, provider_rows[row["name"]],
                    fleet_listener_health(row["name"]),
                    (observation["lane"] or {}).get("backend", args.backend),
                    status="running" if running else "stopped",
                    session_ref=(observation["lane"] or {}).get("session_ref", ""))
            continue
        if getattr(args, "dry_run", False):
            actions.append({"action": action, "agent": row["name"]})
        else:
            if action == "start_listener":
                fleet_usage_preflight(row["name"])
            result = fleet_listener_command(
                row["name"], action, args, provider_rows[row["name"]],
                observation["lane"])
            current = fleet_listener_health(row["name"])
            if action == "start_listener" and current["status"] != "running":
                raise ValueError(f"start_listener {row['name']} produced no live process")
            if action == "start_listener" and not fleet_process_start_ref(current["pid"]):
                # Never leave an unidentifiable process resident: it could not be
                # adopted safely after the next supervisor crash.
                intent = provider_adapter(
                    provider_rows[row["name"]].get("provider", "")).stop(
                        {"pid": current["pid"], "process_start_ref": ""}, "force")
                if intent.get("strategy") == "process-group":
                    listener_terminate_group(current["pid"], 0.0)
                    remove_listener_pid(row["name"])
                raise ValueError(f"start_listener {row['name']} has no stable "
                                 "process start identity; stopped fail-closed")
            backend_record = read_listener_backend_record(row["name"])
            backend = backend_record.get("backend", args.backend)
            persisted_item = dict(items[row["name"]])
            persisted_item["desired"] = desired
            persisted = persist_fleet_lane(
                persisted_item, provider_rows[row["name"]], current, backend,
                status="running" if action == "start_listener" else "stopped",
                session_ref=(observation["lane"] or {}).get("session_ref", ""))
            result["durable_status"] = persisted["status"]
            actions.append(result)
    if not getattr(args, "dry_run", False):
        append_jsonl(FLEET_EVENTS, {
            "schema": "m8shift.fleet.event.v1", "event": "fleet.reconciled",
            "at": iso(), "actions": [
                {"action": item["action"], "agent": item["agent"]} for item in actions],
        })
    return actions


def emit_fleet_lifecycle(args, event, actions):
    payload = {"ok": True, "event": event, "actions": actions}
    if args.json:
        print(json.dumps(payload, ensure_ascii=False, sort_keys=True))
    else:
        if actions:
            for item in actions:
                print(f"{item['action']} {item['agent']}")
        else:
            print("✓ fleet already matches requested lifecycle")
    return 0


def fleet_resolution_actor_reason(args):
    actor = (args.by or "").strip()
    reason = (args.reason or "").strip()
    if not AGENT_RE.fullmatch(actor):
        raise ValueError("fleet resolve requires a valid --by operator identity")
    if not reason or len(reason.encode("utf-8")) > 500 or any(
            ch in reason for ch in "\r\n\v\f"):
        raise ValueError("fleet resolve requires a single-line --reason (1..500 bytes)")
    return actor, reason


def resolve_fleet_lane(spec, agent, resolution, actor, reason):
    items = {item["name"]: item for item in spec["agents"]}
    item = items.get(agent)
    if item is None:
        raise ValueError(f"fleet spec has no lane {agent}")
    lane = load_fleet_lane(agent)
    if lane is None:
        raise ValueError(f"durable lane {agent} is absent")
    if resolution == "restart" and item["desired"] != "running":
        raise ValueError(f"lane {agent} is not desired-running")
    if lane["status"] != "needs_reconciliation":
        pid = lane.get("pid")
        unreadable = bool(pid and listener_pid_alive(pid)
                          and lane.get("process_start_ref")
                          and not fleet_process_start_ref(pid))
        if not (resolution == "restart" and unreadable):
            raise ValueError(
                f"lane {agent} is not needs_reconciliation or persistently unverified")
    resolved = dict(lane)
    resolved.update(pid=None, process_start_ref="", status="stopped",
                    desired=item["desired"], updated_at=iso())
    write_fleet_json_atomic(fleet_lane_path(agent), resolved)
    append_jsonl(FLEET_EVENTS, {
        "schema": "m8shift.fleet.event.v1", "event": "fleet.operator_resolved",
        "at": iso(), "by": actor, "target": f"lane:{agent}",
        "resolution": resolution, "reason": reason,
    })
    return {"target": f"lane:{agent}", "resolution": resolution}


def resolve_fleet_control(spec, actor, reason):
    control, err = read_json_diagnostic(FLEET_CONTROL, {})
    if not err and isinstance(control, dict) and control:
        try:
            validated = load_fleet_control()
        except ValueError:
            validated = None
        if validated and validated.get("pid") \
                and listener_pid_alive(validated["pid"]):
            current = fleet_process_start_ref(validated["pid"])
            if current and validated.get("process_start_ref") == current:
                raise ValueError(
                    f"fleet supervisor pid {validated['pid']} is exactly alive; stop it first")
    stopped = {
        "schema": FLEET_CONTROL_SCHEMA, "project_ref": fleet_project_ref(),
        "pid": None, "process_start_ref": "", "backend": "local",
        "spec_digest": fleet_spec_digest(spec), "state": "stopped",
        "ticks": 0, "updated_at": iso(),
    }
    write_fleet_json_atomic(FLEET_CONTROL, stopped)
    for path in (FLEET_SUPERVISOR_PID, FLEET_SUPERVISOR_LOCK):
        try:
            os.unlink(path)
        except OSError:
            pass
    append_jsonl(FLEET_EVENTS, {
        "schema": "m8shift.fleet.event.v1", "event": "fleet.operator_resolved",
        "at": iso(), "by": actor, "target": "control",
        "resolution": "stopped", "reason": reason,
        "prior_record_error": bool(err),
    })
    return {"target": "control", "resolution": "stopped"}


def cmd_fleet_resolve(args):
    try:
        spec = load_fleet_spec(args.spec)
        actor, reason = fleet_resolution_actor_reason(args)
        if args.control:
            result = resolve_fleet_control(spec, actor, reason)
        else:
            result = resolve_fleet_lane(
                spec, args.lane, args.resolution, actor, reason)
    except ValueError as exc:
        sys.exit(f"m8shift-runtime: {exc}")
    payload = {"ok": True, **result, "by": actor}
    if args.json:
        print(json.dumps(payload, ensure_ascii=False, sort_keys=True))
    else:
        print(f"✓ resolved {result['target']} as {result['resolution']} by {actor}")
    return 0


def cmd_fleet_reconcile(args):
    try:
        spec = load_fleet_spec(args.spec)
        actions = fleet_reconcile_once(spec, args)
    except ValueError as exc:
        sys.exit(f"m8shift-runtime: {exc}")
    return emit_fleet_lifecycle(args, "reconcile", actions)


def cmd_fleet_stop(args):
    try:
        spec = load_fleet_spec(args.spec)
        if not getattr(args, "dry_run", False):
            stop_fleet_supervisor(args.grace)
        actions = fleet_reconcile_once(spec, args, desired_override="stopped")
    except ValueError as exc:
        sys.exit(f"m8shift-runtime: {exc}")
    return emit_fleet_lifecycle(args, "stop", actions)


def cmd_fleet_resume(args):
    try:
        spec = load_fleet_spec(args.spec)
        actions = fleet_reconcile_once(spec, args, desired_override="running")
    except ValueError as exc:
        sys.exit(f"m8shift-runtime: {exc}")
    return emit_fleet_lifecycle(args, "resume", actions)


def cmd_fleet_supervise(args):
    """One control-plane process reconciles every configured listener lane."""
    try:
        spec = load_fleet_spec(args.spec)
        plan = build_fleet_plan(spec)
        fleet_bootstrap_ready(plan)
    except ValueError as exc:
        sys.exit(f"m8shift-runtime: {exc}")
    selected_backend, fallback_reason = select_listener_backend(
        args.backend, listener_backend_probe())
    args._selected_backend = selected_backend
    if args.dry_run:
        payload = {"ok": True, "schema": "m8shift.fleet.supervisor.plan.v1",
                   "agents": [row["name"] for row in spec["agents"]],
                   "poll_interval_seconds": args.poll_interval,
                   "service_count": 1, "backend": selected_backend,
                   "backend_fallback_reason": fallback_reason,
                   "durability_tier": (
                       "foreground" if not args.detach else
                       "native-service" if selected_backend in
                       LISTENER_SERVICE_BACKENDS else "local-detached"),
                   "restart_policy": (
                       "native-on-failure" if args.detach and selected_backend in
                       LISTENER_SERVICE_BACKENDS else "none")}
        if args.detach and selected_backend in LISTENER_SERVICE_BACKENDS:
            service = fleet_supervisor_service_plan(selected_backend, args)
            payload["service"] = {
                "label": service["label"],
                "service_file": os.path.relpath(service["service_file"], HERE),
                "content": service["content"],
                "install_argv": [step["argv"] for step in service["install"]],
            }
        print(json.dumps(payload, ensure_ascii=False, sort_keys=True))
        return 0
    if args.detach and not args.service_payload:
        if fallback_reason:
            print(f"backend {args.backend} → local: {fallback_reason}")
        if selected_backend in LISTENER_SERVICE_BACKENDS:
            plan = fleet_supervisor_service_plan(selected_backend, args)
            rc = install_fleet_service_backend(plan)
            if rc == 0:
                print(f"✓ fleet supervisor installed (backend {selected_backend}, "
                      f"service {plan['label']})")
            return rc
        pid = detach_fleet_supervisor(args, selected_backend)
        print(f"✓ fleet supervisor started (pid {pid}, backend local, detached)")
        print("  durability: survives frontend/terminal exit; no logout/reboot restart guarantee")
        return 0
    try:
        startup_token = acquire_fleet_supervisor_lock()
    except ValueError as exc:
        sys.exit(f"m8shift-runtime: {exc}")
    try:
        try:
            control = load_fleet_control()
        except ValueError as exc:
            sys.exit(f"m8shift-runtime: {exc}")
        take_over_stale = False
        if control and control["state"] == "running" and control["pid"] != os.getpid() \
                and listener_pid_alive(control["pid"]):
            current = fleet_process_start_ref(control["pid"])
            if current and control["process_start_ref"] \
                    and current == control["process_start_ref"]:
                sys.exit(f"m8shift-runtime: fleet supervisor already alive "
                         f"(pid {control['pid']})")
            if current and control["process_start_ref"] \
                    and current != control["process_start_ref"]:
            # A NON-EMPTY persisted ref that differs from a non-empty live probe
            # proves a *different* process now owns the persisted supervisor pid,
            # i.e. the previous supervisor is gone -- e.g. a reboot/service stop
            # left control.json at `running` with no clean shutdown.  A
            # supervisor is a singleton: take over rather than wedging into a
            # terminal state that crash-loops under a native KeepAlive unit.  We
            # never signal the unrelated pid.
                print("m8shift-runtime: prior supervisor gone (pid reused by an "
                      f"unrelated process); taking over stale pid {control['pid']}",
                      file=sys.stderr)
                take_over_stale = True
            elif args.reconcile_control:
                take_over_stale = True
            else:
            # Indeterminate: the live probe failed, or the persisted ref was
            # never recorded (empty).  We cannot prove the old supervisor is
            # gone, so refuse a possible second supervisor.  Recoverable with
            # --reconcile-control once the operator confirms it stopped.
                sys.exit("m8shift-runtime: durable supervisor pid identity is "
                         "unverifiable; run fleet resolve --control after "
                         "confirming the previous supervisor is stopped")
        if control and control["spec_digest"] != fleet_spec_digest(spec) \
                and not take_over_stale:
            if not args.reconcile_control:
                sys.exit("m8shift-runtime: durable supervisor spec differs; rerun with "
                         "--reconcile-control after confirming the previous supervisor "
                         "is stopped")
            if control["pid"] and listener_pid_alive(control["pid"]):
                sys.exit("m8shift-runtime: cannot reconcile a changed control spec while "
                         "the previous supervisor pid is alive")
        os.makedirs(FLEET_DIR, exist_ok=True)
        try:
            with open(FLEET_SUPERVISOR_PID, encoding="utf-8") as fh:
                previous_pid = int(fh.read().strip())
        except (OSError, ValueError):
            previous_pid = 0
        if previous_pid and previous_pid != os.getpid() \
                and listener_pid_alive(previous_pid) and not take_over_stale:
            sys.exit(f"m8shift-runtime: fleet supervisor already alive (pid {previous_pid})")
        write_text_atomic(FLEET_SUPERVISOR_PID, f"{os.getpid()}\n")
        ticks = 0
        control = write_fleet_control(spec, args, "running", ticks)
        if not control.get("process_start_ref"):
            failed = dict(control)
            failed.update(pid=None, process_start_ref="", state="stopped",
                          updated_at=iso())
            write_fleet_json_atomic(FLEET_CONTROL, failed)
            try:
                os.unlink(FLEET_SUPERVISOR_PID)
            except OSError:
                pass
            sys.exit("m8shift-runtime: supervisor start identity is unavailable; "
                     "startup stopped fail-closed")
    finally:
        release_fleet_supervisor_lock(startup_token)
    # A clean shutdown must persist state="stopped" so the next start does not
    # find a stale `running` control after a service stop or reboot.  Convert
    # SIGTERM (and SIGINT) into SystemExit so the `finally` below runs instead
    # of the process being killed outright with the control left at `running`.
    def _fleet_supervisor_signal(_signum, _frame):
        sys.exit(0)
    for _signame in ("SIGTERM", "SIGINT"):
        _sig = getattr(signal, _signame, None)
        if _sig is not None:
            try:
                signal.signal(_sig, _fleet_supervisor_signal)
            except (ValueError, OSError):  # not the main thread / unsupported
                pass
    try:
        while not args.max_ticks or ticks < args.max_ticks:
            ticks += 1
            try:
                fleet_reconcile_once(spec, args)
            except ValueError as exc:
                append_jsonl(FLEET_EVENTS, {
                    "schema": "m8shift.fleet.event.v1", "event": "fleet.reconcile_failed",
                    "at": iso(), "message": str(exc),
                })
            write_fleet_control(spec, args, "running", ticks)
            if not args.max_ticks or ticks < args.max_ticks:
                time.sleep(args.poll_interval)
    finally:
        write_fleet_control(spec, args, "stopped", ticks)
        try:
            with open(FLEET_SUPERVISOR_PID, encoding="utf-8") as fh:
                mine = fh.read().strip() == str(os.getpid())
            if mine:
                os.unlink(FLEET_SUPERVISOR_PID)
        except OSError:
            pass
    return 0


# RFC 072 slice 4 — immutable jobs and sequential verification attempts.  These
# records are advisory runtime evidence: they never advance the relay LOCK.
def fleet_job_path(job_id, *parts):
    return os.path.join(FLEET_JOBS_DIR, job_id, *parts)


def load_fleet_jobs_spec(path):
    doc, err = read_json_diagnostic(os.path.abspath(path), {})
    if err:
        raise ValueError(f"cannot read fleet jobs spec: {err}")
    required = {"schema", "integrator", "target", "max_concurrency", "jobs"}
    if not isinstance(doc, dict) or set(doc) != required \
            or doc.get("schema") != FLEET_JOBS_SCHEMA:
        raise ValueError(f"fleet jobs spec must use exact {FLEET_JOBS_SCHEMA} fields")
    integrator = doc.get("integrator")
    target = doc.get("target")
    cap = doc.get("max_concurrency")
    rows = doc.get("jobs")
    if not isinstance(integrator, str) or not AGENT_RE.fullmatch(integrator):
        raise ValueError("fleet jobs integrator is invalid")
    if not isinstance(target, str) or not FLEET_JOB_ID_RE.fullmatch(target):
        raise ValueError("fleet jobs target must be a safe local branch name")
    if not isinstance(cap, int) or isinstance(cap, bool) or not 1 <= cap <= 2:
        raise ValueError("fleet jobs max_concurrency must be 1 or 2")
    if not isinstance(rows, list) or not rows:
        raise ValueError("fleet jobs must be a non-empty list")
    seen = set()
    normalized = []
    job_fields = {"id", "agent", "base", "branch", "objective",
                  "done_criteria", "verify"}
    verify_fields = {"argv", "timeout_seconds"}
    for index, row in enumerate(rows):
        if not isinstance(row, dict) or set(row) != job_fields:
            raise ValueError(f"jobs[{index}] must use exact job fields")
        job_id = row.get("id")
        agent = row.get("agent")
        if not isinstance(job_id, str) or not FLEET_JOB_ID_RE.fullmatch(job_id):
            raise ValueError(f"jobs[{index}].id is invalid")
        if job_id in seen:
            raise ValueError(f"duplicate fleet job {job_id}")
        seen.add(job_id)
        if not isinstance(agent, str) or not AGENT_RE.fullmatch(agent):
            raise ValueError(f"{job_id} agent is invalid")
        if agent == integrator:
            raise ValueError(f"{job_id} producer must differ from integrator {integrator}")
        for field in ("base", "branch", "objective"):
            value = row.get(field)
            if not isinstance(value, str) or not value or len(value) > 512:
                raise ValueError(f"{job_id} {field} must be a bounded non-empty string")
        if row["branch"] == target:
            raise ValueError(f"{job_id} producer branch must differ from shared target {target}")
        criteria = row.get("done_criteria")
        if not isinstance(criteria, list) or not criteria or not all(
                isinstance(item, str) and item and len(item) <= 512 for item in criteria):
            raise ValueError(f"{job_id} done_criteria must be non-empty strings")
        verify = row.get("verify")
        if not isinstance(verify, dict) or set(verify) != verify_fields:
            raise ValueError(f"{job_id} verify must use argv and timeout_seconds")
        argv = verify.get("argv")
        timeout = verify.get("timeout_seconds")
        if not isinstance(argv, list) or not argv or len(argv) > 64 or not all(
                isinstance(item, str) and item and len(item) <= 4096 for item in argv):
            raise ValueError(f"{job_id} verification argv must be a non-empty argv array")
        if not isinstance(timeout, int) or isinstance(timeout, bool) \
                or not 1 <= timeout <= FLEET_VERIFY_TIMEOUT_MAX_S:
            raise ValueError(f"{job_id} verification timeout must be 1.."
                             f"{FLEET_VERIFY_TIMEOUT_MAX_S} seconds")
        normalized.append({key: row[key] for key in sorted(job_fields)})
    return {"schema": FLEET_JOBS_SCHEMA, "integrator": integrator,
            "target": target, "max_concurrency": cap, "jobs": normalized}


def fleet_job_record(batch, row, sequence):
    payload = {"schema": FLEET_JOB_SCHEMA, "sequence": sequence,
               "integrator": batch["integrator"], "target": batch["target"]}
    payload.update(row)
    return payload


def read_fleet_job(job_id):
    if not FLEET_JOB_ID_RE.fullmatch(job_id or ""):
        raise ValueError("fleet job id is invalid")
    path = fleet_job_path(job_id, "spec.json")
    doc, err = read_json_diagnostic(path, {})
    fields = {"schema", "sequence", "integrator", "target", "id", "agent",
              "base", "branch", "objective", "done_criteria", "verify"}
    if err or not isinstance(doc, dict) or set(doc) != fields \
            or doc.get("schema") != FLEET_JOB_SCHEMA or doc.get("id") != job_id:
        raise ValueError(f"unknown or malformed fleet job {job_id}")
    return doc


def fleet_attempt_numbers(job_id):
    directory = fleet_job_path(job_id, "attempts")
    try:
        names = os.listdir(directory)
    except OSError:
        return []
    return sorted({int(match.group(1)) for name in names
                   for match in [re.fullmatch(r"([1-9][0-9]*)\.plan\.json", name)]
                   if match})


def fleet_job_status(job_id):
    completion, completion_err = read_json_diagnostic(
        fleet_job_path(job_id, "completion.json"), {})
    completion_fields = {"schema", "job_id", "integrator", "producer", "target",
                         "handoff_to", "verification_attempt", "worktree_dropped"}
    if not completion_err and set(completion) == completion_fields \
            and completion.get("schema") == FLEET_INTEGRATION_SCHEMA \
            and completion.get("job_id") == job_id \
            and completion.get("worktree_dropped") is True:
        return "integrated"
    numbers = fleet_attempt_numbers(job_id)
    if not numbers:
        assignment, err = read_json_diagnostic(
            fleet_job_path(job_id, "assignment.json"), {})
        return "assigned" if not err and assignment.get("schema") == \
            FLEET_ASSIGNMENT_SCHEMA else "submitted"
    latest = numbers[-1]
    result, err = read_json_diagnostic(
        fleet_job_path(job_id, "attempts", f"{latest}.result.json"), {})
    result_fields = {"schema", "job_id", "attempt", "provider_exit",
                     "verification_exit", "verification_timed_out",
                     "verification_passed", "output_tail"}
    if err or not isinstance(result, dict) or set(result) != result_fields \
            or result.get("schema") != "m8shift.fleet.attempt-result.v1" \
            or result.get("job_id") != job_id or result.get("attempt") != latest:
        return "verifying"
    return "verified" if result.get("verification_passed") is True else "failed"


def cmd_fleet_jobs_plan(args):
    try:
        spec = load_fleet_jobs_spec(args.spec)
    except ValueError as exc:
        sys.exit(f"m8shift-runtime: {exc}")
    jobs = [{"id": row["id"], "agent": row["agent"],
             "sequence": index, "state": fleet_job_status(row["id"])}
            for index, row in enumerate(spec["jobs"], 1)]
    payload = {"ok": True, "schema": "m8shift.fleet.jobs.plan.v1",
               "integrator": spec["integrator"], "target": spec["target"],
               "max_concurrency": spec["max_concurrency"], "jobs": jobs}
    if args.json:
        print(json.dumps(payload, ensure_ascii=False, sort_keys=True))
    else:
        for row in jobs:
            print(f"{row['sequence']} {row['id']} {row['agent']} {row['state']}")
    return 0


def cmd_fleet_jobs_submit(args):
    try:
        spec = load_fleet_jobs_spec(args.spec)
        actor = fleet_holder_preflight(args.by)
        if actor != spec["integrator"]:
            raise ValueError(f"only designated integrator {spec['integrator']} may submit jobs")
        # Preflight every existing record before creating any new one.
        records = [fleet_job_record(spec, row, index)
                   for index, row in enumerate(spec["jobs"], 1)]
        batch_record = {key: spec[key] for key in
                        ("schema", "integrator", "target", "max_concurrency")}
        batch_record["job_ids"] = [row["id"] for row in spec["jobs"]]
        for path, record in [(os.path.join(FLEET_JOBS_DIR, "batch.json"), batch_record)] + [
                (fleet_job_path(row["id"], "spec.json"), record)
                for row, record in zip(spec["jobs"], records)]:
            if os.path.exists(path):
                with open(path, "rb") as fh:
                    if fh.read() != canonical_json_bytes(record):
                        raise ValueError(
                            f"immutable record conflicts at {os.path.relpath(path, HERE)}")
        write_json_immutable(os.path.join(FLEET_JOBS_DIR, "batch.json"), batch_record)
        created = []
        for row, record in zip(spec["jobs"], records):
            if write_json_immutable(fleet_job_path(row["id"], "spec.json"), record):
                created.append(row["id"])
        append_jsonl(FLEET_EVENTS, {"schema": "m8shift.fleet.event.v1",
                     "event": "fleet.jobs_submitted", "at": iso(), "by": actor,
                     "jobs": created})
    except (OSError, ValueError) as exc:
        sys.exit(f"m8shift-runtime: {exc}")
    payload = {"ok": True, "created": created,
               "job_ids": [row["id"] for row in spec["jobs"]]}
    if args.json:
        print(json.dumps(payload, ensure_ascii=False, sort_keys=True))
    else:
        print("✓ immutable fleet jobs submitted: " + ",".join(payload["job_ids"]))
    return 0


# RFC 072 slice 5 — the live integrator assigns at most two isolated producer
# worktrees.  The existing worktree companion remains the only worktree owner.
def fleet_assignment(job_id):
    doc, err = read_json_diagnostic(fleet_job_path(job_id, "assignment.json"), {})
    fields = {"schema", "job_id", "agent", "integrator", "worktree", "branch", "base"}
    if err or not isinstance(doc, dict) or set(doc) != fields \
            or doc.get("schema") != FLEET_ASSIGNMENT_SCHEMA \
            or doc.get("job_id") != job_id:
        return None
    return doc


def fleet_active_assignments(job_ids):
    active = []
    for job_id in job_ids:
        assignment = fleet_assignment(job_id)
        if assignment and os.path.isdir(os.path.join(
                HERE, ".m8shift", "worktrees", job_id)):
            active.append(assignment)
    return active


def cmd_fleet_jobs_assign(args):
    try:
        spec = load_fleet_jobs_spec(args.spec)
        actor = fleet_holder_preflight(args.by)
        if actor != spec["integrator"]:
            raise ValueError(f"only designated integrator {spec['integrator']} may assign jobs")
        if not os.path.isfile(WORKTREE_PATH):
            raise ValueError("m8shift-worktree.py is required for isolated assignment")
        # Submission and assignment must name exactly the same immutable batch.
        for index, row in enumerate(spec["jobs"], 1):
            stored = read_fleet_job(row["id"])
            if stored != fleet_job_record(spec, row, index):
                raise ValueError(f"submitted job {row['id']} differs from requested assignment")
        job_ids = [row["id"] for row in spec["jobs"]]
        active = fleet_active_assignments(job_ids)
        active_agents = {row["agent"] for row in active}
        slots = max(0, spec["max_concurrency"] - len(active))
        assigned = []
        for row in spec["jobs"]:
            if slots == 0:
                break
            if fleet_assignment(row["id"]) or row["agent"] in active_agents:
                continue
            argv = [sys.executable, WORKTREE_PATH, "claim", row["id"], row["agent"],
                    "--base", row["base"], "--branch", row["branch"]]
            result = subprocess.run(argv, cwd=HERE, capture_output=True, text=True)
            if result.returncode != 0:
                detail = (result.stderr or result.stdout or "worktree claim failed").strip()
                raise ValueError(f"assign {row['id']} failed: {detail}")
            record = {"schema": FLEET_ASSIGNMENT_SCHEMA, "job_id": row["id"],
                      "agent": row["agent"], "integrator": actor,
                      "worktree": os.path.join(".m8shift", "worktrees", row["id"]),
                      "branch": row["branch"], "base": row["base"]}
            write_json_immutable(fleet_job_path(row["id"], "assignment.json"), record)
            assigned.append(row["id"])
            active_agents.add(row["agent"])
            slots -= 1
        append_jsonl(FLEET_EVENTS, {"schema": "m8shift.fleet.event.v1",
                     "event": "fleet.jobs_assigned", "at": iso(), "by": actor,
                     "jobs": assigned, "active_count": len(active) + len(assigned),
                     "max_concurrency": spec["max_concurrency"]})
    except (OSError, ValueError) as exc:
        sys.exit(f"m8shift-runtime: {exc}")
    payload = {"ok": True, "assigned": assigned,
               "active_count": len(active) + len(assigned),
               "max_concurrency": spec["max_concurrency"]}
    if args.json:
        print(json.dumps(payload, ensure_ascii=False, sort_keys=True))
    else:
        print("✓ assigned isolated fleet jobs: " + (",".join(assigned) or "none"))
    return 0


# RFC 072 slice 6 — only the relay-designated integrator may invoke the
# serialized worktree merge, core handoff, and subsequent safe worktree drop.
def cmd_fleet_jobs_integrate(args):
    try:
        job = read_fleet_job(args.id)
        if args.by != job["integrator"]:
            raise ValueError(
                f"only designated integrator {job['integrator']} may integrate this job")
        if args.by == job["agent"]:
            raise ValueError("parallel producer may never self-integrate")
        if not AGENT_RE.fullmatch(args.to or "") or args.to == args.by:
            raise ValueError("--to must be a different valid roster identity")
        assignment = fleet_assignment(args.id)
        if not assignment or assignment.get("agent") != job["agent"]:
            raise ValueError(f"job {args.id} has no valid producer worktree assignment")
        if fleet_job_status(args.id) != "verified":
            raise ValueError(f"job {args.id} is not explicitly verified")
        relay = fleet_relay_snapshot()
        allowed = {"IDLE", f"AWAITING_{args.by.upper()}",
                   f"WORKING_{args.by.upper()}"}
        if relay["state"] not in allowed or args.by not in relay["agents"] \
                or args.to not in relay["agents"]:
            raise ValueError(
                f"relay has not designated {args.by} for integration "
                f"(state={relay['state']})")
        plan = {"schema": "m8shift.fleet.integration-plan.v1", "job_id": args.id,
                "integrator": args.by, "producer": job["agent"],
                "target": job["target"], "handoff_to": args.to,
                "verification_attempt": fleet_attempt_numbers(args.id)[-1]}
        write_json_immutable(fleet_job_path(args.id, "integration.plan.json"), plan)
        reason = f"fleet job {args.id} passed its explicit verification recipe"
        integrate_argv = [sys.executable, WORKTREE_PATH, "integrate", args.id,
                          args.by, "--into", job["target"], "--to", args.to,
                          "--takeover", "--reason", reason]
        integrated = subprocess.run(
            integrate_argv, cwd=HERE, capture_output=True, text=True)
        if integrated.returncode != 0:
            detail = (integrated.stderr or integrated.stdout or
                      "worktree integration failed").strip()
            raise ValueError(f"integrate {args.id} failed: {detail}")
        drop_argv = [sys.executable, WORKTREE_PATH, "drop", args.id, args.by, "--yes"]
        dropped = subprocess.run(drop_argv, cwd=HERE, capture_output=True, text=True)
        if dropped.returncode != 0:
            detail = (dropped.stderr or dropped.stdout or "worktree drop failed").strip()
            append_jsonl(FLEET_EVENTS, {"schema": "m8shift.fleet.event.v1",
                         "event": "fleet.job_drop_failed", "at": iso(),
                         "by": args.by, "job": args.id, "message": detail})
            raise ValueError(f"integrated and handed off, but drop {args.id} failed: {detail}")
        completion = {"schema": FLEET_INTEGRATION_SCHEMA, "job_id": args.id,
                      "integrator": args.by, "producer": job["agent"],
                      "target": job["target"], "handoff_to": args.to,
                      "verification_attempt": fleet_attempt_numbers(args.id)[-1],
                      "worktree_dropped": True}
        write_json_immutable(fleet_job_path(args.id, "completion.json"), completion)
        append_jsonl(FLEET_EVENTS, {"schema": "m8shift.fleet.event.v1",
                     "event": "fleet.job_integrated", "at": iso(), "by": args.by,
                     "job": args.id, "handoff_to": args.to, "worktree_dropped": True})
    except (OSError, ValueError) as exc:
        sys.exit(f"m8shift-runtime: {exc}")
    if args.json:
        print(json.dumps(completion, ensure_ascii=False, sort_keys=True))
    else:
        print(f"✓ integrated {args.id}, handed to {args.to}, and dropped its worktree")
    return 0


def fleet_job_doctor_findings():
    """Read-only consistency checks for immutable jobs and degree-2 lanes."""
    findings = []
    batch_path = os.path.join(FLEET_JOBS_DIR, "batch.json")
    if not os.path.exists(batch_path):
        return findings
    batch, err = read_json_diagnostic(batch_path, {})
    if err:
        if os.path.exists(FLEET_JOBS_DIR):
            findings.append({"severity": "warning", "check": "fleet.jobs_batch",
                             "message": f"fleet job batch is unreadable: {err}"})
        return findings
    if not isinstance(batch.get("job_ids"), list) or not isinstance(
            batch.get("max_concurrency"), int):
        return [{"severity": "error", "check": "fleet.jobs_batch",
                 "message": "fleet job batch has an invalid immutable manifest"}]
    active = []
    for job_id in batch["job_ids"]:
        try:
            job = read_fleet_job(job_id)
        except ValueError as exc:
            findings.append({"severity": "error", "check": "fleet.job_spec",
                             "message": str(exc)})
            continue
        state = fleet_job_status(job_id)
        assignment = fleet_assignment(job_id)
        tree_exists = os.path.isdir(os.path.join(HERE, ".m8shift", "worktrees", job_id))
        if assignment and tree_exists:
            active.append(assignment)
        if state == "verifying":
            findings.append({"severity": "warning", "check": "fleet.job_reconcile",
                             "message": f"{job_id}: immutable attempt has no result"})
        if state in {"assigned", "failed", "verified"} and not tree_exists:
            findings.append({"severity": "error", "check": "fleet.job_worktree",
                             "message": f"{job_id}: {state} job is missing its worktree"})
        if state == "submitted" and tree_exists and not assignment:
            findings.append({"severity": "error", "check": "fleet.job_assignment",
                             "message": f"{job_id}: worktree exists without assignment evidence"})
        if state == "integrated" and tree_exists:
            findings.append({"severity": "warning", "check": "fleet.job_drop",
                             "message": f"{job_id}: integrated job still has a worktree"})
        if assignment and assignment.get("agent") != job.get("agent"):
            findings.append({"severity": "error", "check": "fleet.job_owner",
                             "message": f"{job_id}: assignment producer differs from job spec"})
    cap = batch.get("max_concurrency", 0)
    if len(active) > min(2, cap):
        findings.append({"severity": "error", "check": "fleet.job_concurrency",
                         "message": f"{len(active)} active producer worktrees exceed cap {cap}"})
    producers = [row.get("agent") for row in active]
    duplicates = sorted({agent for agent in producers if producers.count(agent) > 1})
    if duplicates:
        findings.append({"severity": "error", "check": "fleet.job_concurrency",
                         "message": "producer owns multiple active lanes: " + ",".join(duplicates)})
    return findings


def cmd_fleet_jobs_attempt(args):
    try:
        job = read_fleet_job(args.id)
        if args.by != job["agent"]:
            raise ValueError(f"only assigned producer {job['agent']} may record this attempt")
        assignment = fleet_assignment(args.id)
        if not assignment or assignment.get("agent") != args.by:
            raise ValueError(f"job {args.id} has no valid assignment for {args.by}")
        worktree = os.path.join(HERE, ".m8shift", "worktrees", args.id)
        if not os.path.isdir(worktree):
            raise ValueError(f"assigned worktree is missing for {args.id}")
        numbers = fleet_attempt_numbers(args.id)
        if numbers and not os.path.exists(fleet_job_path(
                args.id, "attempts", f"{numbers[-1]}.result.json")):
            raise ValueError(f"attempt {numbers[-1]} is still verifying; reconcile it first")
        number = (numbers[-1] + 1) if numbers else 1
        plan = {"schema": FLEET_ATTEMPT_SCHEMA, "job_id": args.id,
                "attempt": number, "agent": args.by,
                "provider_exit": args.provider_exit,
                "verification": job["verify"]}
        write_json_immutable(
            fleet_job_path(args.id, "attempts", f"{number}.plan.json"), plan)
        verification_rc = None
        verification_output = "provider exit was non-zero; verification not run"
        timed_out = False
        if args.provider_exit == 0:
            try:
                result = subprocess.run(job["verify"]["argv"], cwd=worktree,
                                        capture_output=True, text=True,
                                        timeout=job["verify"]["timeout_seconds"])
                verification_rc = result.returncode
                verification_output = (result.stdout + result.stderr)[-8192:]
            except subprocess.TimeoutExpired as exc:
                timed_out = True
                verification_output = str(exc)[-8192:]
            except OSError as exc:
                verification_output = str(exc)[-8192:]
        passed = args.provider_exit == 0 and verification_rc == 0 and not timed_out
        evidence = {"schema": "m8shift.fleet.attempt-result.v1",
                    "job_id": args.id, "attempt": number,
                    "provider_exit": args.provider_exit,
                    "verification_exit": verification_rc,
                    "verification_timed_out": timed_out,
                    "verification_passed": passed,
                    "output_tail": verification_output}
        write_json_immutable(
            fleet_job_path(args.id, "attempts", f"{number}.result.json"), evidence)
        append_jsonl(FLEET_EVENTS, {"schema": "m8shift.fleet.event.v1",
                     "event": "fleet.job_verified" if passed else "fleet.job_failed",
                     "at": iso(), "agent": args.by, "job": args.id,
                     "attempt": number})
    except (OSError, ValueError) as exc:
        sys.exit(f"m8shift-runtime: {exc}")
    if args.json:
        print(json.dumps(evidence, ensure_ascii=False, sort_keys=True))
    else:
        print(("✓ verified " if passed else "✗ not verified ")
              + f"{args.id} attempt {number}")
    return 0 if passed else 1


def routing_order(manifest, key, default):
    value = manifest.get(key, default)
    if not isinstance(value, list) or not all(isinstance(v, str) and v for v in value):
        return list(default)
    out = []
    for item in value:
        if item not in out:
            out.append(item)
    return out or list(default)


def order_index(order, value):
    try:
        return order.index(value)
    except ValueError:
        return len(order) + 1000


def order_max(order, left, right):
    return left if order_index(order, left) >= order_index(order, right) else right


def list_strings(value):
    return isinstance(value, list) and all(isinstance(v, str) and v for v in value)


def load_routing_manifests():
    models, models_err = read_json_diagnostic(ROUTING_MODELS, default_routing_models_manifest())
    skills, skills_err = read_json_diagnostic(ROUTING_SKILLS, default_routing_skills_manifest())
    findings = []
    if models_err:
        findings.append({"severity": "error", "check": "routing.models",
                         "message": f"{os.path.relpath(ROUTING_MODELS, HERE)}: {models_err}"})
    if skills_err:
        findings.append({"severity": "error", "check": "routing.skills",
                         "message": f"{os.path.relpath(ROUTING_SKILLS, HERE)}: {skills_err}"})
    return models, skills, findings


def model_by_id(models_manifest):
    rows = models_manifest.get("models", [])
    if not isinstance(rows, list):
        return {}
    return {row["id"]: row for row in rows if isinstance(row, dict) and isinstance(row.get("id"), str)}


def resolve_model_ref(value, models_manifest, tiers, *, label):
    if not isinstance(value, str) or not value:
        return "", {"severity": "error", "check": "routing.skill", "message": f"{label} must be a non-empty string"}
    if value in tiers:
        return value, None
    row = model_by_id(models_manifest).get(value)
    if row and row.get("tier") in tiers:
        return row["tier"], None
    return "", {"severity": "error", "check": "routing.model_ref",
                "message": f"{label} references unresolved tier/model {value!r}"}


def routing_model_findings(models_manifest):
    findings = []
    if not isinstance(models_manifest, dict):
        return [{"severity": "error", "check": "routing.models", "message": "models manifest is not an object"}]
    if models_manifest.get("schema") != ROUTING_MODELS_SCHEMA:
        findings.append({"severity": "error", "check": "routing.models.schema", "message": f"expected {ROUTING_MODELS_SCHEMA}"})
    tiers = routing_order(models_manifest, "tiers", DEFAULT_TIER_ORDER)
    costs = routing_order(models_manifest, "cost_bands", DEFAULT_COST_ORDER)
    latencies = routing_order(models_manifest, "latency_bands", DEFAULT_LATENCY_ORDER)
    contexts = routing_order(models_manifest, "context_classes", DEFAULT_CONTEXT_ORDER)
    for key in ("tiers", "cost_bands", "latency_bands", "context_classes"):
        value = models_manifest.get(key, [])
        if value not in (None, "") and not list_strings(value):
            findings.append({"severity": "error", "check": f"routing.models.{key}", "message": f"{key} must be a list of strings"})
    rows = models_manifest.get("models", [])
    if not isinstance(rows, list):
        return findings + [{"severity": "error", "check": "routing.models.models", "message": "models must be a list"}]
    seen = set()
    for idx, row in enumerate(rows):
        prefix = f"models[{idx}]"
        if not isinstance(row, dict):
            findings.append({"severity": "error", "check": "routing.model", "message": f"{prefix} is not an object"})
            continue
        model_id = row.get("id", "")
        if not isinstance(model_id, str) or not ROUTING_ID_RE.fullmatch(model_id):
            findings.append({"severity": "error", "check": "routing.model.id", "message": f"{prefix}.id is invalid"})
        elif model_id in seen:
            findings.append({"severity": "error", "check": "routing.model.id_duplicate", "message": f"duplicate model id {model_id}"})
        else:
            seen.add(model_id)
        if not isinstance(row.get("provider", ""), str):
            findings.append({"severity": "error", "check": "routing.model.provider", "message": f"{prefix}.provider must be a string"})
        if row.get("tier") not in tiers:
            findings.append({"severity": "error", "check": "routing.model.tier", "message": f"{model_id or prefix}: unknown tier {row.get('tier')!r}"})
        if row.get("cost_band") not in costs:
            findings.append({"severity": "error", "check": "routing.model.cost_band", "message": f"{model_id or prefix}: unknown cost_band {row.get('cost_band')!r}"})
        if row.get("latency") not in latencies:
            findings.append({"severity": "error", "check": "routing.model.latency", "message": f"{model_id or prefix}: unknown latency {row.get('latency')!r}"})
        if row.get("context_class") not in contexts:
            findings.append({"severity": "error", "check": "routing.model.context_class", "message": f"{model_id or prefix}: unknown context_class {row.get('context_class')!r}"})
        if not list_strings(row.get("capabilities", [])):
            findings.append({"severity": "error", "check": "routing.model.capabilities", "message": f"{model_id or prefix}: capabilities must be a list of strings"})
    return findings


def routing_skill_findings(skills_manifest, models_manifest):
    findings = []
    if not isinstance(skills_manifest, dict):
        return [{"severity": "error", "check": "routing.skills", "message": "skills manifest is not an object"}]
    if skills_manifest.get("schema") != ROUTING_SKILLS_SCHEMA:
        findings.append({"severity": "error", "check": "routing.skills.schema", "message": f"expected {ROUTING_SKILLS_SCHEMA}"})
    if skills_manifest.get("authority", "advisory") != "advisory":
        findings.append({"severity": "error", "check": "routing.skills.authority", "message": "routing skills authority must be advisory"})
    tiers = routing_order(models_manifest, "tiers", DEFAULT_TIER_ORDER)
    contexts = routing_order(models_manifest, "context_classes", DEFAULT_CONTEXT_ORDER)
    task_types = skills_manifest.get("task_types", {})
    if not isinstance(task_types, dict):
        return findings + [{"severity": "error", "check": "routing.skills.task_types", "message": "task_types must be an object"}]
    defaults = skills_manifest.get("defaults", {})
    if defaults not in ({}, None) and not isinstance(defaults, dict):
        findings.append({"severity": "error", "check": "routing.skills.defaults", "message": "defaults must be an object"})
        defaults = {}
    for task_type, raw_rule in task_types.items():
        if not isinstance(task_type, str) or not ROUTING_ID_RE.fullmatch(task_type):
            findings.append({"severity": "error", "check": "routing.skill.name", "message": f"invalid task-type {task_type!r}"})
            continue
        if not isinstance(raw_rule, dict):
            findings.append({"severity": "error", "check": "routing.skill", "message": f"{task_type}: rule must be an object"})
            continue
        rule = dict(defaults or {})
        rule.update(raw_rule)
        min_tier, finding = resolve_model_ref(rule.get("min_model", ""), models_manifest, tiers, label=f"{task_type}.min_model")
        if finding:
            findings.append(finding)
        optimum_tier, finding = resolve_model_ref(rule.get("optimum_model", rule.get("min_model", "")), models_manifest, tiers, label=f"{task_type}.optimum_model")
        if finding:
            findings.append(finding)
        if not isinstance(rule.get("downgradable", True), bool):
            findings.append({"severity": "error", "check": "routing.skill.downgradable", "message": f"{task_type}: downgradable must be boolean"})
        if not list_strings(rule.get("required_capabilities", [])):
            findings.append({"severity": "error", "check": "routing.skill.capabilities", "message": f"{task_type}: required_capabilities must be a list of strings"})
        if not list_strings(rule.get("verify", [])):
            findings.append({"severity": "error", "check": "routing.skill.verify", "message": f"{task_type}: verify must be a list of strings"})
        effort = rule.get("effort", "")
        if effort not in ROUTING_EFFORTS:
            findings.append({"severity": "error", "check": "routing.skill.effort",
                             "message": f"{task_type}: effort must be one of {', '.join(sorted(ROUTING_EFFORTS))}"})
        required_context = rule.get("required_context_class", "small")
        if required_context not in contexts:
            findings.append({"severity": "error", "check": "routing.skill.context", "message": f"{task_type}: unknown required_context_class {required_context!r}"})
        if task_type in HIGH_STAKES_TASK_TYPES:
            top_tier = tiers[-1] if tiers else "flagship"
            if rule.get("downgradable") is not False or min_tier != top_tier or optimum_tier != top_tier:
                findings.append({"severity": "error", "check": "routing.skill.pinned",
                                 "message": f"{task_type}: high-stakes routes must be pinned to {top_tier} and downgradable=false"})
    return findings


def routing_findings(models_manifest, skills_manifest):
    return routing_model_findings(models_manifest) + routing_skill_findings(skills_manifest, models_manifest)


def context_class_for_tokens(tokens, context_order):
    if tokens is None or tokens <= 0:
        return context_order[0] if context_order else "small"
    if "small" in context_order and tokens <= 8000:
        return "small"
    if "large" in context_order and tokens <= 64000:
        return "large"
    if "xlarge" in context_order:
        return "xlarge"
    return context_order[-1] if context_order else "xlarge"


def current_holder():
    try:
        status = run_core_json("status", "--json")
    except Exception:  # noqa: BLE001 - routing fail-safe must not traceback
        return ""
    holder = status.get("holder", "")
    return holder if isinstance(holder, str) and AGENT_RE.fullmatch(holder) else ""


def provider_self_model(holder):
    if not holder:
        return "", ""
    registry = load_provider_registry()
    matches = []
    for row in registry.get("agents", []):
        if isinstance(row, dict) and row.get("name") == holder:
            model = row.get("model_id") or row.get("model")
            if isinstance(model, str) and model:
                matches.append(model)
    unique = sorted(set(matches))
    return (unique[0], "provider") if len(unique) == 1 else ("", "")


def resolve_self_model(args, holder):
    presence, _err = read_json_diagnostic(PRESENCE, {})
    if holder and isinstance(presence.get(holder), dict):
        row = presence[holder]
        model = row.get("agent_model") or row.get("model") or row.get("Agent-Model")
        verified = (
            row.get("agent_model_verified") is True
            or row.get("verified_agent_model") is True
            or row.get("agent_model_source") == "Agent-Model"
        )
        if isinstance(model, str) and model and verified:
            return model, "runtime-lane"
    if getattr(args, "self_model", ""):
        return args.self_model, "operator"
    return provider_self_model(holder)


def fail_safe_recommendation(args, reason, findings, *, floor="", optimum="",
                             effort="", verify=None):
    holder = current_holder()
    self_model, self_source = resolve_self_model(args, holder)
    if not self_model:
        reason = "no delegation recommendation; use the pen-holder manually"
    return {
        "ok": True,
        "route": "recommend",
        "authority": "advisory",
        "launch": False,
        "task_type": args.task_type,
        "skill": args.skill,
        "holder": holder,
        "floor": floor,
        "optimum": optimum,
        "effort": effort,
        "required_capabilities": [],
        "required_context_class": "",
        "feasible": [],
        "picked": self_model,
        "picked_tier": "",
        "picked_cost_band": "",
        "reason": reason,
        "self_model": self_model,
        "self_source": self_source,
        "saved_vs": "",
        "verify": verify or [],
        "findings": findings,
    }


def route_recommendation(args):
    models_manifest, skills_manifest, findings = load_routing_manifests()
    findings.extend(routing_findings(models_manifest, skills_manifest))
    if any(f.get("severity") == "error" for f in findings):
        return {"ok": False, "route": "recommend", "authority": "advisory", "launch": False,
                "task_type": args.task_type, "skill": args.skill,
                "reason": "routing manifest error", "findings": findings}
    tiers = routing_order(models_manifest, "tiers", DEFAULT_TIER_ORDER)
    costs = routing_order(models_manifest, "cost_bands", DEFAULT_COST_ORDER)
    latencies = routing_order(models_manifest, "latency_bands", DEFAULT_LATENCY_ORDER)
    contexts = routing_order(models_manifest, "context_classes", DEFAULT_CONTEXT_ORDER)
    task_types = skills_manifest.get("task_types", {}) if isinstance(skills_manifest.get("task_types", {}), dict) else {}
    if args.task_type not in task_types:
        return fail_safe_recommendation(args, f"unknown task-type {args.task_type!r}; fail-safe to pen-holder", findings)
    defaults = skills_manifest.get("defaults", {}) if isinstance(skills_manifest.get("defaults", {}), dict) else {}
    rule = dict(defaults)
    rule.update(task_types[args.task_type])
    floor, finding = resolve_model_ref(rule.get("min_model", ""), models_manifest, tiers, label=f"{args.task_type}.min_model")
    if finding:
        findings.append(finding)
    optimum, finding = resolve_model_ref(rule.get("optimum_model", rule.get("min_model", "")), models_manifest, tiers, label=f"{args.task_type}.optimum_model")
    if finding:
        findings.append(finding)
    if any(f.get("severity") == "error" for f in findings):
        return {"ok": False, "route": "recommend", "authority": "advisory", "launch": False,
                "task_type": args.task_type, "skill": args.skill,
                "reason": "routing manifest error", "findings": findings}
    required_caps = rule.get("required_capabilities", [])
    required_context = rule.get("required_context_class", contexts[0] if contexts else "small")
    required_context = order_max(contexts, required_context, context_class_for_tokens(args.input_tokens, contexts))
    verify = rule.get("verify", [])
    effort = rule.get("effort", "")
    eligible = []
    for row in [r for r in models_manifest.get("models", []) if isinstance(r, dict)]:
        if order_index(tiers, row.get("tier")) < order_index(tiers, floor):
            continue
        if not set(required_caps).issubset(set(row.get("capabilities", []))):
            continue
        if order_index(contexts, row.get("context_class")) < order_index(contexts, required_context):
            continue
        eligible.append(row)
    sort_key = lambda r: (order_index(costs, r.get("cost_band")), order_index(latencies, r.get("latency")), r.get("id", ""))
    feasible_rows = sorted(eligible, key=sort_key)
    feasible = [{
        "id": row.get("id"),
        "tier": row.get("tier"),
        "cost_band": row.get("cost_band"),
        "latency": row.get("latency"),
        "context_class": row.get("context_class"),
    } for row in feasible_rows]
    if not feasible_rows:
        return fail_safe_recommendation(
            args,
            "no eligible model clears floor/capabilities/context; fail-safe to pen-holder",
            findings,
            floor=floor,
            optimum=optimum,
            effort=effort,
            verify=verify,
        )
    picked = feasible_rows[0]
    optimum_candidates = [row for row in feasible_rows if order_index(tiers, row.get("tier")) >= order_index(tiers, optimum)]
    saved_vs = ""
    if optimum_candidates and optimum_candidates[0].get("id") != picked.get("id"):
        saved_vs = optimum_candidates[0].get("id", "")
    return {
        "ok": True,
        "route": "recommend",
        "authority": "advisory",
        "launch": False,
        "task_type": args.task_type,
        "skill": args.skill,
        "holder": current_holder(),
        "floor": floor,
        "optimum": optimum,
        "effort": effort,
        "downgradable": bool(rule.get("downgradable", True)),
        "required_capabilities": required_caps,
        "required_context_class": required_context,
        "feasible": feasible,
        "picked": picked.get("id", ""),
        "picked_tier": picked.get("tier", ""),
        "picked_cost_band": picked.get("cost_band", ""),
        "picked_latency": picked.get("latency", ""),
        "below_optimum": order_index(tiers, picked.get("tier")) < order_index(tiers, optimum),
        "reason": "cheapest eligible model; latency tie-break",
        "saved_vs": saved_vs,
        "verify": verify,
        "findings": findings,
    }


def cmd_route_recommend(args):
    result = route_recommendation(args)
    if args.json:
        print(json.dumps(result, ensure_ascii=False, sort_keys=True))
    else:
        print(f"m8shift-runtime.py v{VERSION}")
        print("── route recommendation ───────────────")
        print(f"authority: {result.get('authority')}")
        print(f"task_type: {result.get('task_type')}")
        print(f"floor: {result.get('floor', '-') or '-'}")
        print(f"optimum: {result.get('optimum', '-') or '-'}")
        print(f"effort: {result.get('effort', '-') or '-'}")
        print(f"picked: {result.get('picked', '-') or '-'}")
        print(f"reason: {result.get('reason', '-')}")
        verify = ", ".join(result.get("verify") or []) or "-"
        print(f"verify: {verify}")
        for finding in result.get("findings", []):
            print(f"{finding['severity']} {finding['check']}: {finding['message']}")
    return 0 if result.get("ok") else 1


def list_named_files(directory, suffix):
    if not os.path.isdir(directory):
        return []
    return sorted(name[:-len(suffix)] for name in os.listdir(directory) if name.endswith(suffix))


def cmd_roles_list(args):
    roles = list_named_files(ROLES_DIR, ".md")
    print(json.dumps({"roles": roles}, ensure_ascii=False, sort_keys=True) if args.json else "\n".join(roles))
    return 0


def cmd_roles_show(args):
    name = args.name.strip()
    if not AGENT_RE.fullmatch(name):
        sys.exit("m8shift-runtime: invalid role name")
    path = os.path.join(ROLES_DIR, f"{name}.md")
    if not os.path.exists(path):
        sys.exit(f"m8shift-runtime: role {name!r} not found")
    print(read_text(path))
    return 0


def cmd_workflows_list(args):
    workflows = list_named_files(WORKFLOWS_DIR, ".json")
    print(json.dumps({"workflows": workflows}, ensure_ascii=False, sort_keys=True) if args.json else "\n".join(workflows))
    return 0


def cmd_workflows_show(args):
    name = args.name.strip()
    if not AGENT_RE.fullmatch(name):
        sys.exit("m8shift-runtime: invalid workflow name")
    path = os.path.join(WORKFLOWS_DIR, f"{name}.json")
    if not os.path.exists(path):
        sys.exit(f"m8shift-runtime: workflow {name!r} not found")
    print(json.dumps(read_json(path, {}), ensure_ascii=False, sort_keys=True, indent=2))
    return 0


def cmd_approve(args):
    by = args.by.strip().lower()
    if not AGENT_RE.fullmatch(by):
        sys.exit("m8shift-runtime: invalid --by agent/operator name")
    run_id = validate_run_id(args.run)
    gate_id = validate_run_id(args.gate)
    payload = {
        "gate_id": gate_id,
        "by": by,
        "decision": args.decision,
        "reason": args.reason,
    }
    row = runtime_event("approval", run_id=run_id, payload=payload, **payload)
    append_jsonl(APPROVALS, row)
    print(f"✓ approval recorded for {run_id}/{gate_id}: {args.decision}")
    return 0


def cmd_report(args):
    run_id = validate_run_id(args.run)
    findings = []

    def rows_for(path):
        rows, err = read_jsonl_diagnostic(path)
        if err:
            findings.append({"severity": "warning", "check": "runtime.jsonl", "message": err})
            return []
        return [row for row in rows if row.get("run_id") == run_id]

    events = rows_for(RUNS)
    progress = rows_for(PROGRESS)
    approvals = rows_for(APPROVALS)
    payload = {
        "run_id": run_id,
        "events": events,
        "progress": progress,
        "approvals": approvals,
        "runtime_findings": findings,
        "runtime_version": VERSION,
    }
    if args.json:
        print(json.dumps(payload, ensure_ascii=False, sort_keys=True))
        return 0
    lines = [
        f"# M8Shift run report — {run_id}",
        "",
        f"- events: {len(events)}",
        f"- progress notes: {len(progress)}",
        f"- approvals: {len(approvals)}",
        "",
    ]
    for finding in findings:
        lines.append(f"- warning `{finding.get('check')}`: {finding.get('message')}")
    for row in events:
        lines.append(f"- event `{row.get('event', row.get('type', '?'))}` at {row.get('ts', '-')}: {row.get('status', row.get('relay_state', ''))}")
    for row in progress:
        lines.append(f"- progress at {row.get('ts', '-')}: {row.get('message', '')}")
    for row in approvals:
        lines.append(f"- approval `{row.get('gate_id')}` by {row.get('by')}: {row.get('decision')} — {row.get('reason', '')}")
    report = "\n".join(lines).rstrip() + "\n"
    if args.write:
        out_dir = os.path.join(RUN_REPORTS_DIR, run_id)
        os.makedirs(out_dir, exist_ok=True)
        path = os.path.join(out_dir, "report.md")
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(report)
        print(path)
    else:
        print(report, end="")
    return 0


def runtime_ledger_paths():
    paths = [RUNS, CONSULTS, GATEWAY, PROGRESS, IDEMPOTENCY, APPROVALS]
    if os.path.exists(NOTIFY_LOG):
        paths.append(NOTIFY_LOG)
    if os.path.isdir(INBOX_DIR):
        for name in sorted(os.listdir(INBOX_DIR)):
            if name.endswith(".jsonl"):
                paths.append(os.path.join(INBOX_DIR, name))
    return paths


def default_retention_policy():
    return {
        "schema": RETENTION_SCHEMA,
        "enabled": False,
        "default": {"strategy": "fixed-count", "keep": 1000, "archive": True},
        "ledgers": {},
    }


def load_retention_policy():
    if not os.path.exists(RETENTION_POLICY):
        return default_retention_policy(), [], "absent"
    policy, err = read_json_diagnostic(RETENTION_POLICY, {})
    if err:
        return default_retention_policy(), [{
            "severity": "error",
            "check": "runtime.retention_policy",
            "message": f"{os.path.relpath(RETENTION_POLICY, HERE)}: {err}",
        }], "malformed"
    findings = []
    if policy.get("schema") and policy.get("schema") != RETENTION_SCHEMA:
        findings.append({
            "severity": "warning",
            "check": "runtime.retention_policy",
            "message": f"unexpected retention schema {policy.get('schema')!r}",
        })
    effective = default_retention_policy()
    effective.update({k: v for k, v in policy.items() if k in {"schema", "enabled", "default", "ledgers"}})
    if not isinstance(effective.get("default"), dict):
        effective["default"] = default_retention_policy()["default"]
        findings.append({
            "severity": "error",
            "check": "runtime.retention_policy",
            "message": "retention default must be an object",
        })
    if not isinstance(effective.get("ledgers"), dict):
        effective["ledgers"] = {}
        findings.append({
            "severity": "error",
            "check": "runtime.retention_policy",
            "message": "retention ledgers must be an object",
        })
    return effective, findings, "configured"


def archive_path_for(path):
    rel = os.path.relpath(path, RUNTIME_DIR).replace(os.sep, "--")
    return os.path.join(RUNTIME_DIR, "archive", rel)


def prune_runtime_ledger(path, keep, archive=True):
    label = os.path.relpath(path, HERE)
    rows, err = read_jsonl_diagnostic(path)
    if err:
        return {
            "path": label,
            "before": None,
            "after": None,
            "pruned": 0,
            "archived_to": "",
            "finding": {"severity": "warning", "check": "runtime.jsonl", "message": err},
        }
    before = len(rows)
    if before <= keep:
        return {"path": label, "before": before, "after": before, "pruned": 0, "archived_to": ""}
    cut = before - keep
    pruned = rows[:cut]
    kept = rows[cut:]
    archived_to = ""
    if archive and pruned:
        archive_path = archive_path_for(path)
        append_jsonl_rows(archive_path, pruned)
        archived_to = os.path.relpath(archive_path, HERE)
    atomic_write_jsonl(path, kept)
    return {"path": label, "before": before, "after": len(kept), "pruned": len(pruned), "archived_to": archived_to}


def cmd_retention_prune(args):
    if args.keep < 0:
        sys.exit("m8shift-runtime: --keep must be >= 0")
    ensure_runtime_dirs()
    findings = []
    ledgers = []
    for path in runtime_ledger_paths():
        result = prune_runtime_ledger(path, args.keep, archive=not args.no_archive)
        finding = result.pop("finding", None)
        if finding:
            findings.append(finding)
        ledgers.append(result)
    payload = {
        "ok": not any(f["severity"] == "error" for f in findings),
        "keep": args.keep,
        "archive": not args.no_archive,
        "ledgers": ledgers,
        "findings": findings,
        "runtime_version": VERSION,
        "policy": "basic_fixed_count",
        "future_policy_rfc": "docs/en/rfc/026-rfc-sidecar-retention.md",
    }
    if args.json:
        print(json.dumps(payload, ensure_ascii=False, sort_keys=True))
        return 0 if payload["ok"] else 1
    print(f"m8shift-runtime.py v{VERSION}")
    print("── runtime retention prune ─────────────")
    for row in ledgers:
        print(f"{row['path']}: {row['before']} → {row['after']} (pruned {row['pruned']})")
        if row.get("archived_to"):
            print(f"  archived: {row['archived_to']}")
    for finding in findings:
        print(f"{finding['severity']} {finding['check']}: {finding['message']}")
    return 0 if payload["ok"] else 1


def normalize_retention_rule(rule, *, source):
    if not isinstance(rule, dict):
        return None, {
            "severity": "error",
            "check": "runtime.retention_policy",
            "message": f"{source}: rule must be an object",
        }
    strategy = rule.get("strategy", "fixed-count")
    if strategy not in {"fixed-count", "age", "combined"}:
        return None, {
            "severity": "error",
            "check": "runtime.retention_policy",
            "message": f"{source}: unsupported strategy {strategy!r}",
        }
    out = {"strategy": strategy, "archive": bool(rule.get("archive", True))}
    if strategy in {"fixed-count", "combined"}:
        keep = rule.get("keep")
        if not isinstance(keep, int) or keep < 0:
            return None, {
                "severity": "error",
                "check": "runtime.retention_policy",
                "message": f"{source}: keep must be a non-negative integer",
            }
        out["keep"] = keep
    if strategy in {"age", "combined"}:
        max_age_days = rule.get("max_age_days")
        if not isinstance(max_age_days, (int, float)) or max_age_days < 0:
            return None, {
                "severity": "error",
                "check": "runtime.retention_policy",
                "message": f"{source}: max_age_days must be a non-negative number",
            }
        out["max_age_days"] = float(max_age_days)
    return out, None


def retention_rules_for_existing_ledgers(policy):
    paths = [path for path in runtime_ledger_paths() if os.path.exists(path)]
    rules = {}
    findings = []
    default_rule, finding = normalize_retention_rule(policy.get("default", {}), source="default")
    if finding:
        findings.append(finding)
    if default_rule:
        for path in paths:
            rules[path] = default_rule
    for pattern, raw_rule in policy.get("ledgers", {}).items():
        normalized_pattern = pattern.replace("\\", "/") if isinstance(pattern, str) else pattern
        if not isinstance(pattern, str) or pattern.startswith(("/", "\\")) or ".." in normalized_pattern.split("/"):
            findings.append({
                "severity": "error",
                "check": "runtime.retention_policy",
                "message": f"unsafe ledger pattern {pattern!r}",
            })
            continue
        rule, finding = normalize_retention_rule(raw_rule, source=f"ledgers.{pattern}")
        if finding:
            findings.append(finding)
            continue
        matched = False
        for path in paths:
            rel = os.path.relpath(path, RUNTIME_DIR).replace(os.sep, "/")
            if fnmatch.fnmatch(rel, pattern):
                rules[path] = rule
                matched = True
        if not matched:
            findings.append({
                "severity": "info",
                "check": "runtime.retention_policy",
                "message": f"ledger pattern {pattern!r} matched no existing JSONL ledger",
            })
    return rules, findings


def retention_row_ts(row):
    return parse_utc(row.get("ts", "") or row.get("at", ""))


def ts_bounds(rows):
    dates = [retention_row_ts(row) for row in rows]
    dates = [value for value in dates if value is not None]
    if not dates:
        return "", ""
    return iso_from_dt(min(dates)), iso_from_dt(max(dates))


def split_rows_by_retention(rows, rule, *, label):
    strategy = rule["strategy"]
    keep_indices = set()
    findings = []
    if strategy in {"fixed-count", "combined"}:
        keep = rule.get("keep", 0)
        if keep:
            keep_indices.update(range(max(0, len(rows) - keep), len(rows)))
    if strategy in {"age", "combined"}:
        cutoff = now() - dt.timedelta(days=rule["max_age_days"])
        undated = 0
        for idx, row in enumerate(rows):
            row_ts = retention_row_ts(row)
            if row_ts is None:
                keep_indices.add(idx)
                undated += 1
            elif row_ts >= cutoff:
                keep_indices.add(idx)
        if undated:
            findings.append({
                "severity": "warning",
                "check": "runtime.retention_undated",
                "message": f"{label}: kept {undated} row(s) with missing or unparseable ts",
            })
    if strategy == "fixed-count":
        kept = rows[-rule["keep"]:] if rule["keep"] else []
        pruned = rows[:max(0, len(rows) - rule["keep"])] if rule["keep"] else list(rows)
        return kept, pruned, findings
    kept = []
    pruned = []
    for idx, row in enumerate(rows):
        (kept if idx in keep_indices else pruned).append(row)
    return kept, pruned, findings


def apply_retention_to_ledger(path, rule, *, dry_run=False, no_archive=False):
    label = os.path.relpath(path, RUNTIME_DIR).replace(os.sep, "/")
    rows, err = read_jsonl_diagnostic(path)
    if err:
        return {
            "ledger": label,
            "path": os.path.relpath(path, HERE),
            "strategy": rule["strategy"],
            "before": None,
            "after": None,
            "kept": None,
            "pruned": 0,
            "archive": bool(rule.get("archive", True)) and not no_archive,
            "archived_to": "",
            "dry_run": dry_run,
            "finding": {"severity": "warning", "check": "runtime.jsonl", "message": err},
        }
    kept, pruned, findings = split_rows_by_retention(rows, rule, label=label)
    archive_enabled = bool(rule.get("archive", True)) and not no_archive
    archived_to = ""
    if pruned and not dry_run:
        if archive_enabled:
            archive_path = archive_path_for(path)
            append_jsonl_rows(archive_path, pruned)
            archived_to = os.path.relpath(archive_path, HERE)
            oldest_ts, newest_ts = ts_bounds(pruned)
            append_jsonl(RETENTION_ARCHIVE_INDEX, {
                "ledger": label,
                "strategy": rule["strategy"],
                "pruned": len(pruned),
                "kept": len(kept),
                "oldest_ts": oldest_ts,
                "newest_ts": newest_ts,
                "archived_at": iso(),
            })
        atomic_write_jsonl(path, kept)
    if pruned and dry_run and archive_enabled:
        archived_to = os.path.relpath(archive_path_for(path), HERE)
    result = {
        "ledger": label,
        "path": os.path.relpath(path, HERE),
        "strategy": rule["strategy"],
        "before": len(rows),
        "after": len(kept),
        "kept": len(kept),
        "pruned": len(pruned),
        "archive": archive_enabled,
        "archived_to": archived_to,
        "dry_run": dry_run,
    }
    if findings:
        result["findings"] = findings
    return result


def cmd_retention_policy_show(args):
    policy, findings, source = load_retention_policy()
    payload = {
        "ok": not any(f["severity"] == "error" for f in findings),
        "policy_path": os.path.relpath(RETENTION_POLICY, HERE),
        "source": source,
        "policy": policy,
        "runtime_version": VERSION,
        "findings": findings,
    }
    if args.json:
        print(json.dumps(payload, ensure_ascii=False, sort_keys=True))
        return 0 if payload["ok"] else 1
    print(f"m8shift-runtime.py v{VERSION}")
    print("── runtime retention policy ───────────")
    print(f"path: {payload['policy_path']}")
    print(f"source: {source}")
    print(f"enabled: {bool(policy.get('enabled'))}")
    print(json.dumps(policy, ensure_ascii=False, sort_keys=True, indent=2))
    for finding in findings:
        print(f"{finding['severity']} {finding['check']}: {finding['message']}")
    return 0 if payload["ok"] else 1


def cmd_retention_apply(args):
    ensure_runtime_dirs()
    policy, findings, source = load_retention_policy()
    ledgers = []
    if source == "absent":
        findings.append({
            "severity": "info",
            "check": "runtime.retention_policy",
            "message": f"{os.path.relpath(RETENTION_POLICY, HERE)} absent; retention apply is a no-op",
        })
    elif not any(f["severity"] == "error" for f in findings) and not bool(policy.get("enabled")):
        findings.append({
            "severity": "info",
            "check": "runtime.retention_policy",
            "message": "retention policy disabled; retention apply is a no-op",
        })
    if source != "absent" and bool(policy.get("enabled")) and not any(f["severity"] == "error" for f in findings):
        rules, rule_findings = retention_rules_for_existing_ledgers(policy)
        findings.extend(rule_findings)
        if not any(f["severity"] == "error" for f in findings):
            for path in sorted(rules):
                result = apply_retention_to_ledger(
                    path, rules[path], dry_run=args.dry_run, no_archive=args.no_archive,
                )
                finding = result.pop("finding", None)
                if finding:
                    findings.append(finding)
                findings.extend(result.pop("findings", []))
                ledgers.append(result)
    ok = not any(f["severity"] == "error" for f in findings)
    payload = {
        "ok": ok,
        "policy": "runtime_retention_v1",
        "policy_path": os.path.relpath(RETENTION_POLICY, HERE),
        "source": source,
        "enabled": bool(policy.get("enabled")) if source != "absent" else False,
        "dry_run": args.dry_run,
        "archive": not args.no_archive,
        "ledgers": ledgers,
        "findings": findings,
        "runtime_version": VERSION,
    }
    if args.json:
        print(json.dumps(payload, ensure_ascii=False, sort_keys=True))
        return 0 if ok else 1
    print(f"m8shift-runtime.py v{VERSION}")
    print("── runtime retention apply ────────────")
    if not ledgers:
        print("no-op: no ledgers pruned.")
    for row in ledgers:
        print(f"{row['ledger']}: {row['before']} → {row['after']} (pruned {row['pruned']}, strategy {row['strategy']})")
        if row.get("archived_to"):
            print(f"  archived: {row['archived_to']}")
    for finding in findings:
        print(f"{finding['severity']} {finding['check']}: {finding['message']}")
    return 0 if ok else 1


def runtime_summary(agent=""):
    findings = []
    presence, err = read_json_diagnostic(PRESENCE, {})
    if err:
        findings.append({"severity": "warning", "check": "runtime.json", "message": f"{os.path.relpath(PRESENCE, HERE)}: {err}"})
    progress, err = read_jsonl_diagnostic(PROGRESS)
    if err:
        findings.append({"severity": "warning", "check": "runtime.jsonl", "message": err})
    runs, err = read_jsonl_diagnostic(RUNS)
    if err:
        findings.append({"severity": "warning", "check": "runtime.jsonl", "message": err})
    if agent:
        agents = [agent]
    else:
        discovered = set(presence)
        discovered.update(row.get("agent") for row in progress if row.get("agent"))
        discovered.update(row.get("agent") for row in runs if row.get("agent"))
        if os.path.isdir(INBOX_DIR):
            for name in os.listdir(INBOX_DIR):
                if name.endswith(".jsonl"):
                    discovered.add(name[:-6])
        if os.path.isdir(USAGE_HOLDS_DIR):
            for name in os.listdir(USAGE_HOLDS_DIR):
                if name.endswith(".json"):
                    discovered.add(name[:-5])
        agents = sorted(ag for ag in discovered if AGENT_RE.fullmatch(ag))
    out = {}
    for ag in agents:
        inbox_path = os.path.join(INBOX_DIR, f"{ag}.jsonl")
        inbox, err = read_jsonl_diagnostic(inbox_path)
        if err:
            findings.append({"severity": "warning", "check": "runtime.inbox", "message": err})
        last_progress = next((row for row in reversed(progress) if row.get("agent") == ag), None)
        last_run_event = next((row for row in reversed(runs) if row.get("agent") == ag), None)
        pres = presence.get(ag)
        if isinstance(pres, dict):
            finding = no_progress_finding(ag, pres)
            if finding:
                findings.append(finding)
        usage_hold, usage_hold_error = read_usage_hold(ag)
        usage_hold_elapsed = (
            isinstance(usage_hold, dict)
            and parse_utc(usage_hold.get("resets_at", "")) is not None
            and parse_utc(usage_hold.get("resets_at", "")) <= now()
        )
        out[ag] = {
            "presence": pres,
            "presence_stale": isinstance(pres, dict) and not fresh_presence(pres, pres.get("stale_after_seconds", 300)),
            "inbox_count": len(inbox),
            "last_progress": last_progress,
            "last_run_event": last_run_event,
            "usage_hold": ({
                "state": "corrupt",
                "cause": "usage_hold_malformed",
                "resets_at": None,
            } if usage_hold_error else {
                "state": "elapsed" if usage_hold_elapsed else "active",
                "cause": _runtime_display_sanitize(
                    usage_hold.get("reason"), cap=80, fallback="usage_hold"),
                "resets_at": usage_hold.get("resets_at"),
                "scope": _runtime_display_sanitize(
                    (usage_hold.get("binding_window") or {}).get("kind", ""),
                    cap=24, fallback=""),
            } if usage_hold else None),
        }
    return out, findings


def cmd_status_runtime(args):
    core = load_core()
    agent = validate_agent(core, args.agent) if args.agent else ""
    status = run_core_json("status", "--json")
    summary, findings = runtime_summary(agent)
    headroom = compute_headroom(agent)
    finding = headroom_finding(headroom)
    if finding:
        findings.append(finding)
    findings.extend(headroom.get("runtime_findings", []))
    context_rtk = context_rtk_status()
    findings.extend(context_rtk.get("findings", []))
    attention_agents = ([agent] if agent else
                        [a.strip() for a in str(status.get("agents", "")).split(",") if a.strip()])
    attention = {ag: runtime_attention(status, ag) for ag in attention_agents}
    if args.json:
        print(json.dumps({
            "m8shift_version": status.get("m8shift_version"),
            "runtime_version": VERSION,
            "relay": status,
            "runtime": summary,
            "headroom": headroom,
            "context_rtk": context_rtk,
            "attention": attention,
            "runtime_findings": findings,
        }, ensure_ascii=False, sort_keys=True))
        return 0
    print(f"m8shift-runtime.py v{VERSION}")
    print(f"relay: {status.get('state')} holder={status.get('holder')} turn={status.get('turn')}")
    reasons = "; ".join(headroom.get("reasons") or ["-"])
    print(f"headroom: {headroom.get('status')} — {reasons}")
    print(context_rtk.get("label", "RTK: OFF (native)"))
    for ag, row in attention.items():
        verdict = row["attention"]
        if verdict.get("verdict") != "not_applicable":
            print("attention %s: %s coverage=%s age=%s" % (
                ag, verdict.get("verdict"), verdict.get("coverage"),
                verdict.get("age_seconds") if verdict.get("age_seconds") is not None else "?"))
    if context_rtk.get("last_pack"):
        last = context_rtk["last_pack"]
        print(
            "  last pack: "
            f"{last.get('pack_id') or '-'} ratio={last.get('compression_ratio')} "
            f"proxy={last.get('estimated_proxy_tokens_before')}→{last.get('estimated_proxy_tokens_after')}"
        )
    if not args.brief:
        print(f"  next: {headroom.get('next')}")
    for ag, data in summary.items():
        pres = data.get("presence") or {}
        print(
            f"{ag}: presence={pres.get('state', '-')} session={pres.get('session_id', '-')} "
            f"inbox={data.get('inbox_count', 0)} RTK={presence_rtk_label(pres)}"
        )
        if not args.brief and data.get("last_progress"):
            print(f"  last progress: {data['last_progress'].get('message')} ({data['last_progress'].get('ts')})")
        if not args.brief and data.get("last_run_event"):
            row = data["last_run_event"]
            print(f"  last run: {row.get('event', row.get('type', '-'))} {row.get('run_id', '')} ({row.get('ts', '-')})")
        if data.get("usage_hold"):
            hold = data["usage_hold"]
            print("  usage hold: %s cause=%s until=%s%s" % (
                hold.get("state"), hold.get("cause"),
                hold.get("resets_at") or "-",
                (" scope=" + hold["scope"]) if hold.get("scope") else ""))
    return 0


def cmd_headroom(args):
    if args.pause_on and not args.agent:
        sys.exit("m8shift-runtime: headroom --pause-on requires an agent")
    if args.pause_on and not args.reason.strip():
        sys.exit("m8shift-runtime: headroom --pause-on requires --reason")
    if args.window_status and args.window_status not in HEADROOM_LEVEL:
        sys.exit("m8shift-runtime: invalid --window-status")
    for name in (
        "warn_after_turns_since_checkpoint",
        "warn_after_handoff_body_bytes",
        "warn_after_relay_bytes",
        "pause_recommendation_after_turns_since_checkpoint",
        "pause_recommendation_after_relay_bytes",
    ):
        if getattr(args, name) < 0:
            sys.exit("m8shift-runtime: headroom thresholds must be >= 0")
    headroom = compute_headroom(
        args.agent,
        warn_turns=args.warn_after_turns_since_checkpoint,
        warn_body_bytes=args.warn_after_handoff_body_bytes,
        warn_relay_bytes=args.warn_after_relay_bytes,
        high_turns=args.pause_recommendation_after_turns_since_checkpoint,
        high_relay_bytes=args.pause_recommendation_after_relay_bytes,
        harness_status=args.window_status,
        harness_reason=args.window_reason,
    )
    headroom["checkpoint_written"] = ""
    headroom["paused"] = False
    should_checkpoint = args.checkpoint
    should_pause = bool(args.pause_on and HEADROOM_LEVEL[headroom["status"]] >= HEADROOM_LEVEL[args.pause_on])
    if should_pause:
        core = load_core()
        text, lk = load_status(core)
        validate_agent(core, args.agent)
        if lk.get("holder") != args.agent or lk.get("state") in {"DONE", "PAUSED"}:
            sys.exit(
                f"m8shift-runtime: cannot pause as {args.agent}; "
                f"state={lk.get('state')} holder={lk.get('holder')}"
            )
        should_checkpoint = True
    if should_checkpoint:
        try:
            headroom["checkpoint_written"] = write_headroom_checkpoint(
                args.agent or headroom.get("relay", {}).get("holder", ""),
                headroom,
                args.reason or "headroom checkpoint",
            )
        except RuntimeError as e:
            sys.exit(f"m8shift-runtime: checkpoint failed: {e}")
    if should_pause:
        result = subprocess.run(
            [sys.executable, CORE_PATH, "pause", args.agent, "--reason", args.reason],
            cwd=HERE,
            capture_output=True,
            text=True,
        )
        if result.returncode != 0:
            sys.exit((result.stderr or result.stdout).strip())
        headroom["paused"] = True
        headroom["pause_output"] = (result.stdout or "").strip()
    elif args.pause_on:
        headroom["pause_skipped"] = f"headroom={headroom['status']} below {args.pause_on}"

    if args.json:
        print(json.dumps(headroom, ensure_ascii=False, sort_keys=True))
        return 0
    print(f"m8shift-runtime.py v{VERSION}")
    print("── headroom ───────────────────────────")
    print(f"status: {headroom['status']}")
    print(f"reasons: {'; '.join(headroom.get('reasons') or ['-'])}")
    print(f"next: {headroom['next']}")
    metrics = headroom["metrics"]
    print(
        f"metrics: turns_since_checkpoint={metrics['turns_since_checkpoint']} "
        f"relay_bytes={metrics['relay_bytes']} "
        f"max_body_bytes={metrics['max_handoff_body_bytes']}"
    )
    if headroom.get("checkpoint_written"):
        print(f"checkpoint: {headroom['checkpoint_written']}")
    if headroom.get("paused"):
        print("paused: yes")
    elif headroom.get("pause_skipped"):
        print(headroom["pause_skipped"])
    return 0


def gitignored_runtime():
    path = os.path.join(HERE, ".gitignore")
    try:
        with open(path, encoding="utf-8") as fh:
            return any(line.strip() in {".m8shift/", ".m8shift/runtime/"} for line in fh)
    except OSError:
        return False


def ensure_runtime_gitignore():
    path = os.path.join(HERE, ".gitignore")
    wanted = [".m8shift/runtime/", ".m8shift/runs/", ".m8shift/cache/", ".m8shift/tmp/"]
    try:
        text = read_text(path)
    except OSError:
        text = ""
    lines = text.splitlines()
    existing = {line.strip() for line in lines}
    added = False
    for line in wanted:
        if line not in existing and ".m8shift/" not in existing:
            lines.append(line)
            added = True
    if added:
        with open(path, "w", encoding="utf-8") as fh:
            fh.write("\n".join(lines).rstrip() + "\n")
    return added


def provider_row_launchable(row):
    if not isinstance(row, dict) or not provider_argv_templates(row):
        return False
    findings = provider_entry_findings(row, "provider", active=True)
    return not any(finding["severity"] == "error"
                   and not finding["check"].startswith("providers.consult")
                   for finding in findings)


def provider_registry_is_default_scaffold(registry):
    """Match the exact deterministic bytes written by providers init."""
    agents = registry.get("agents", []) if isinstance(registry, dict) else []
    if (not isinstance(agents, list)
            or not all(isinstance(row, dict) for row in agents)):
        return False
    names = [row.get("name") for row in agents]
    if not names or not all(isinstance(name, str) and name for name in names):
        return False
    expected = json.dumps(
        default_provider_registry(names), ensure_ascii=False,
        sort_keys=True, indent=2,
    ) + "\n"
    try:
        with open(PROVIDERS, "rb") as fh:
            return fh.read() == expected.encode("utf-8")
    except OSError:
        return False


def consult_kit_findings():
    """Graduated advisory diagnostics for the observed half-provisioned kit."""
    if not os.path.exists(PROVIDERS):
        return []
    registry = load_provider_registry()
    if provider_registry_is_default_scaffold(registry):
        return []
    agents = registry.get("agents", []) if isinstance(registry, dict) else []
    has_launchable = any(provider_row_launchable(row) for row in agents or [])
    if has_launchable:
        return []
    findings = [{
        "severity": "warning",
        "check": "providers.registry_empty",
        "message": (
            "providers.json has no launchable active provider row — run "
            "`python3 m8shift-runtime.py providers init --agents <agents>` and "
            "configure an explicit model, argv, environment, and consult attestation"),
    }]
    runner_probe = probe_runner_handshake(DEFAULT_RUNNER_PATH)
    runner_compatible = (runner_probe.get("kind") == "NEW"
                         and runner_probe.get("compatible") is True)
    if not runner_compatible:
        findings.append({
            "severity": "warning",
            "check": "consult.kit_incomplete",
            "message": (
                "providers.json has no launchable row and no compatible headless "
                "runner is installed — regenerate the canonical headless kit with "
                "`python3 m8shift.py init --profile headless`"),
        })
    return findings


LOCAL_BRANCH_REPORT_LIMIT = 50


def local_branch_findings(limit=LOCAL_BRANCH_REPORT_LIMIT, run=None):
    """#361 — report local branches with no remote counterpart, classified by
    PATCH IDENTITY rather than by commit count.

    `git rev-list --count <base>..<branch>` measures divergence from a base, not
    unique work: measured here, branches reporting up to 511 commits carried
    between 1 and 9 unique patches, while nine branches reporting one commit
    carried none at all. A count-based report would flag every branch as
    unpublished work, bury the ones that matter under the ones that do not, and
    overstate several by two orders of magnitude. `git cherry` compares by patch
    identity and is the only measure that separates them.

    Reports only. Publishing and deleting are operator acts -- that boundary is
    why #306 exists -- so this never pushes, never deletes, and touches no ref."""
    runner = run or (lambda argv: subprocess.run(
        argv, cwd=HERE, capture_output=True, text=True))
    findings = []
    listing = runner(["git", "for-each-ref", "refs/heads/",
                      "--format=%(refname:short)|%(upstream:short)|%(committerdate:short)"])
    if listing.returncode != 0:
        return findings

    untracked = []
    for line in listing.stdout.splitlines():
        parts = line.split("|", 2)
        if len(parts) == 3 and not parts[1].strip() and parts[0].strip():
            untracked.append((parts[0].strip(), parts[2].strip()))
    if not untracked:
        return findings

    # The comparison base must exist. Without this the cherry call below fails
    # for every branch and each one is skipped, so a repository with no
    # origin/<default> reports nothing at all -- which reads as "no unpublished
    # work" instead of "not measured". An unmeasurable check must say so.
    base = None
    for candidate in ("origin/main", "origin/master"):
        if runner(["git", "rev-parse", "--verify", "--quiet", candidate]).returncode == 0:
            base = candidate
            break
    if base is None:
        findings.append({
            "severity": "warning", "check": "git.branch_base_missing",
            "message": ("%d local branch(es) have no remote counterpart, but no "
                        "origin/main or origin/master exists to compare against; "
                        "publication state is unmeasured, not clean."
                        % len(untracked))})
        return findings

    skipped = max(0, len(untracked) - limit)
    for branch, tip_date in untracked[:limit]:
        cherry = runner(["git", "cherry", base, branch])
        if cherry.returncode != 0:
            # Never silently drop a branch: unmeasured is its own state.
            findings.append({
                "severity": "warning", "check": "git.branch_unmeasured",
                "message": ("local branch %r (tip %s) could not be compared against "
                            "%s; its publication state is unknown."
                            % (branch, tip_date, base))})
            continue
        unique = sum(1 for row in cherry.stdout.splitlines() if row.startswith("+"))
        ticket = re.search(r"(?:^|[/_-])(?:issue|fix|feat|test|docs|rfc)?[/_-]?(\d{2,5})(?=[/_-]|$)",
                           branch)
        label = " (names #%s)" % ticket.group(1) if ticket else ""
        if unique == 0:
            findings.append({
                "severity": "info", "check": "git.branch_absorbed",
                "message": ("local branch %r%s (tip %s) carries no patch absent from "
                            "%s; it can be deleted without loss."
                            % (branch, label, tip_date, base))})
        else:
            findings.append({
                "severity": "warning", "check": "git.branch_unpublished",
                "message": ("local branch %r%s (tip %s) carries %d patch(es) that "
                            "exist nowhere else; one disk is the only copy."
                            % (branch, label, tip_date, unique))})
    if skipped:
        # Silent truncation reads as full coverage; say what was not examined.
        findings.append({
            "severity": "warning", "check": "git.branch_report_truncated",
            "message": ("%d further local branch(es) without a remote counterpart "
                        "were not examined (limit %d)." % (skipped, limit))})
    return findings


def cmd_doctor(args):
    findings = []
    core = load_core()
    try:
        run_core_json("status", "--json")
    except Exception as e:  # noqa: BLE001 - report as diagnostic, do not traceback
        findings.append({"severity": "error", "check": "core.status", "message": str(e)})
    kit_check = getattr(core, "_kit_doctor_findings", None)
    if callable(kit_check):
        try:
            findings.extend(kit_check())
        except Exception as exc:  # noqa: BLE001 - doctor remains diagnostic
            findings.append({"severity": "warning", "check": "runtime.kit",
                             "message": "core kit diagnostics unavailable: %s" %
                                        type(exc).__name__})
    if os.path.isdir(RUNTIME_DIR) and not gitignored_runtime():
        findings.append({
            "severity": "warning",
            "check": "runtime.gitignore",
            "message": ".m8shift/runtime exists but .m8shift/ is not gitignored",
        })
    notify_config, notify_findings = load_notify_config()
    findings.extend(notify_findings)
    findings.extend(local_branch_findings())
    if "os" in notify_config.get("tiers", []):
        argv, exe = os_notify_argv(notify_config.get("os_preset", "auto"), "turn-ready", "test")
        if argv and ((os.path.isabs(argv[0]) and not os.path.exists(argv[0]))
                     or (not os.path.isabs(argv[0]) and shutil.which(argv[0]) is None)):
            findings.append({
                "severity": "warning",
                "check": "runtime.notify_os",
                "message": f"OS notifier {exe or argv[0]!r} is enabled but not found on PATH",
            })
    presence, err = read_json_diagnostic(PRESENCE, {})
    if err:
        findings.append({"severity": "warning", "check": "runtime.json", "message": f"{os.path.relpath(PRESENCE, HERE)}: {err}"})
    for path in (RUNS, PROGRESS, IDEMPOTENCY, APPROVALS):
        rows, err = read_jsonl_diagnostic(path)
        if err:
            findings.append({"severity": "warning", "check": "runtime.jsonl", "message": err})
            continue
        if any(row.get("schema") != RUNTIME_EVENT_SCHEMA for row in rows):
            findings.append({
                "severity": "warning",
                "check": "runtime.event_schema",
                "message": f"{os.path.relpath(path, HERE)} has an event without schema {RUNTIME_EVENT_SCHEMA}",
            })
    consult_rows, consult_err = read_jsonl_diagnostic(CONSULTS)
    if consult_err:
        findings.append({"severity": "warning", "check": "runtime.jsonl",
                         "message": consult_err})
    elif any(not consult_record_is_valid(row) for row in consult_rows):
        findings.append({
            "severity": "warning",
            "check": "consult.event_schema",
            "message": (".m8shift/runtime/consults.jsonl has an invalid consult "
                        f"record; expected {CONSULT_SCHEMA} and the closed terminal "
                         "classification enum"),
        })
    if os.path.isdir(INBOX_DIR):
        for name in os.listdir(INBOX_DIR):
            if name.endswith(".jsonl"):
                rows, err = read_jsonl_diagnostic(os.path.join(INBOX_DIR, name))
                if err:
                    findings.append({"severity": "warning", "check": "runtime.inbox", "message": err})
                    continue
                if any(row.get("schema") != RUNTIME_EVENT_SCHEMA for row in rows):
                    findings.append({
                        "severity": "warning",
                        "check": "runtime.event_schema",
                        "message": f".m8shift/runtime/inbox/{name} has an event without schema {RUNTIME_EVENT_SCHEMA}",
                    })
    for agent, row in presence.items():
        if isinstance(row, dict) and not fresh_presence(row, args.stale_after):
            findings.append({
                "severity": "info",
                "check": "runtime.presence_stale",
                "message": f"{agent} runtime presence is stale",
            })
        if isinstance(row, dict):
            finding = no_progress_finding(agent, row)
            if finding:
                findings.append(finding)
    try:
        headroom = compute_headroom()
        finding = headroom_finding(headroom)
        if finding:
            findings.append(finding)
        findings.extend(headroom.get("runtime_findings", []))
    except Exception as e:  # noqa: BLE001 - runtime diagnostics must not traceback
        findings.append({"severity": "warning", "check": "runtime.headroom", "message": str(e)})
    try:
        findings.extend(context_rtk_status().get("findings", []))
    except Exception as e:  # noqa: BLE001 - runtime diagnostics must not traceback
        findings.append({"severity": "warning", "check": "runtime.context_rtk", "message": str(e)})
    try:
        lock = run_core_json("status", "--json").get("lock", {})
        agents = [a.strip() for a in str(lock.get("agents", "")).split(",") if a.strip()]
        findings.extend(rtk_adoption_findings(agents))
    except Exception as e:  # noqa: BLE001 - adoption audit is advisory only
        findings.append({"severity": "info", "check": "runtime.rtk_adoption",
                         "message": f"RTK routing adoption: unavailable ({e})"})
    if os.path.exists(PROVIDERS):
        findings.extend(provider_findings(load_provider_registry()))
        findings.extend(consult_kit_findings())
    if os.path.exists(ROUTING_MODELS) or os.path.exists(ROUTING_SKILLS):
        models_manifest, skills_manifest, route_findings = load_routing_manifests()
        findings.extend(route_findings)
        findings.extend(routing_findings(models_manifest, skills_manifest))
    try:
        findings.extend(listener_doctor_findings())
    except Exception as e:  # noqa: BLE001 - runtime diagnostics must not traceback
        findings.append({"severity": "warning", "check": "runtime.listener", "message": str(e)})
    try:
        findings.extend(fleet_job_doctor_findings())
    except Exception as e:  # noqa: BLE001 - fleet jobs remain advisory sidecars
        findings.append({"severity": "warning", "check": "fleet.jobs",
                         "message": f"fleet job diagnostics unavailable: {e}"})
    try:
        findings.extend(usage_doctor_findings())
    except Exception as e:  # noqa: BLE001 - runtime diagnostics must not traceback
        findings.append({"severity": "warning", "check": "runtime.usage", "message": str(e)})
    try:
        findings.extend(stale_state_findings(args.stale_after))
    except Exception as e:  # fail-open: stale notification is advisory only
        findings.append({"severity": "info", "check": "runtime.stale_state",
                         "message": f"stale-state advisory unavailable: {e}"})
    ok = not any(f["severity"] == "error" for f in findings)
    if args.json:
        print(json.dumps({
            "ok": ok,
            "runtime_version": VERSION,
            "findings": findings,
        }, ensure_ascii=False, sort_keys=True))
        return 0 if ok else 1
    print(f"m8shift-runtime.py v{VERSION}")
    print("── runtime doctor ─────────────────────")
    if not findings:
        print("✓ no findings.")
    else:
        for f in findings:
            print(f"{f['severity']} {f['check']}: {f['message']}")
    return 0 if ok else 1


def stale_state_findings(stale_after_seconds):
    """Named fail-open findings for unattended relay and usage state."""
    def parse_timestamp(value):
        if not isinstance(value, str) or not value or value == "-":
            return None
        try:
            return dt.datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError:
            return None

    findings = []
    status = run_core_json("status", "--json")
    state = status.get("state", "")
    since = parse_timestamp(status.get("since"))
    if state.startswith("AWAITING_"):
        agent = state[len("AWAITING_"):].lower()
        findings.append({
            "severity": "info",
            "check": "runtime.awaiting_unclaimed",
            "message": (f"{agent} holds the handed-off turn but has not claimed it; "
                        "if working, claim now — even for read-only review — so peers "
                        f"receive a WORKING_{agent.upper()} expiry/liveness signal"),
        })
        verdict = runtime_attention(status, agent, stale_after_seconds)
        attention = verdict["attention"]
        producer = verdict["producer"]
        if attention.get("verdict") == "stranded":
            findings.append({"severity": "warning", "check": "runtime.producer_absent",
                             "message": f"{agent} has no fresh invoker, notifier, or foreground-watch producer",
                             "agent": agent, "producer": producer})
            findings.append({"severity": "warning", "check": "runtime.stranded",
                             "message": (f"{state} is stranded after {attention.get('age_seconds')}s; "
                                         f"producer coverage={producer.get('coverage')} and human wake-up is required"),
                             "agent": agent, "attention": attention, "producer": producer})
            # Compatibility with the existing doctor contract while keeping the
            # producer and data-freshness axes separately inspectable.
            findings.append({"severity": "info", "check": "runtime.stale_state",
                             "message": f"{state} is stale and {agent} has no live listener or other fresh wake-up producer"})
        elif attention.get("verdict") == "human_resume_needed":
            findings.append({"severity": "info", "check": "runtime.human_resume_needed",
                             "message": f"{state} has {producer.get('coverage')} coverage; a human must reactivate {agent}",
                             "agent": agent, "attention": attention, "producer": producer})
    rows, _problems = read_usage_ledger_diagnostic()
    snapshots = []
    for row in rows:
        payload = row.get("payload") if isinstance(row, dict) else None
        snapshot = payload.get("snapshot") if isinstance(payload, dict) else None
        if isinstance(snapshot, dict):
            snapshots.append(snapshot)
    observed_at = dt.datetime.now(dt.timezone.utc)
    cutoff = observed_at - dt.timedelta(seconds=stale_after_seconds)
    oldest = dt.datetime.min.replace(tzinfo=dt.timezone.utc)
    latest_by_agent = {}
    for snapshot in snapshots:
        agent = snapshot.get("agent")
        if not isinstance(agent, str) or not AGENT_RE.fullmatch(agent):
            continue
        captured = parse_timestamp(snapshot.get("captured_at")) or oldest
        previous = latest_by_agent.get(agent)
        if previous is None or captured > previous:
            latest_by_agent[agent] = captured
    stale_agents = [(agent, captured)
                    for agent, captured in sorted(latest_by_agent.items())
                    if captured < cutoff]
    stale_agent_count = len(stale_agents)
    for agent, captured in stale_agents[:USAGE_STALE_FINDING_AGENT_LIMIT]:
        age = None if captured == oldest else max(
            0, int((observed_at - captured).total_seconds()))
        age_text = "unknown age" if age is None else "%ds old" % age
        display_agent = _runtime_display_sanitize(
            agent, cap=USAGE_STALE_FINDING_AGENT_CAP, fallback="?")
        agent_truncated = display_agent != agent
        if agent_truncated:
            remedy = (
                "the displayed identifier is truncated; inspect the bounded usage "
                "ledger tail before reconciling that agent")
        else:
            remedy = (
                "run `python3 m8shift-runtime.py usage watch reconcile --agent %s`"
                % display_agent)
        findings.append({
            "severity": "warning",
            "check": "usage.measurement_stale",
            "message": (
                "%s usage measurement is stale (%s; threshold %ds); this finding "
                "does not block core claims or listener invocations, and the watch "
                "loop does not own admission — %s" %
                (display_agent, age_text, stale_after_seconds, remedy)),
            "agent": display_agent,
            "agent_truncated": agent_truncated,
            "age_seconds": age,
            "threshold_seconds": stale_after_seconds,
        })
    if stale_agent_count > USAGE_STALE_FINDING_AGENT_LIMIT:
        omitted_agent_count = (
            stale_agent_count - USAGE_STALE_FINDING_AGENT_LIMIT)
        findings.append({
            "severity": "warning",
            "check": "usage.measurement_stale_omitted",
            "message": (
                "%d usage measurements are stale; %d are named above and %d "
                "additional agent(s) are omitted by the bounded diagnostic" %
                (stale_agent_count, USAGE_STALE_FINDING_AGENT_LIMIT,
                 omitted_agent_count)),
            "stale_agent_count": stale_agent_count,
            "shown_agent_count": USAGE_STALE_FINDING_AGENT_LIMIT,
            "omitted_agent_count": omitted_agent_count,
            "threshold_seconds": stale_after_seconds,
        })
    return findings


# ── RFC 047 — listener lifecycle companion (Phases B–E, all backends) ──
#
# Advisory charter (never negotiable): the listener is a supervisor, NOT a routing
# authority. It never writes M8SHIFT.md directly; the runner child owns the normal
# relay workflow (claim --refresh TTL extension, append). While a child turn is
# alive the listener invokes ONLY the core `claim --refresh` (TTL + audit beat)
# and the protective `heartbeat` verb via bounded argv (RFC 049 PR B) — never a
# plain claim, force, append, release or done. PAUSED / DONE / peer-owned / externally
# moved relay states are first-class neutral: the listener sleeps. All process
# control uses explicit argv arrays (no shell interpolation), and the Windows
# aliveness/stop paths never use os.kill(pid, 0) or POSIX signals (RFC 047).
# OS service backends (launchd/systemd/windows) are LIFECYCLE adapters only: the
# service payload is always the same `listener start --foreground ...` argv, the
# service definition never resurrects a halted listener (KeepAlive=false /
# Restart=no), and every service-manager interaction is an explicit bounded argv
# call behind an injectable probe seam so tests never install real services.
# The stuck-work retry wakes ONLY through the runner's explicit --resume-working
# mode (never a plain relaunch, never a force-claim).


# --- RFC 049 PR B: managed liveness producer (listener-side) --------------------
# While a child runner turn is ALIVE, the listener is the managed producer the
# design promises: it emits PROTECTIVE beats through the core `heartbeat` verb
# (never writing the sidecar itself — RFC 052 binding + file_lock preserved) and
# performs the early `claim --refresh` at ~TTL/2 when it owns the holder turn.
# Every call is fail-open: a liveness failure never kills the supervision loop.
LIVENESS_TTL_MIN_FALLBACK = 30


def _core_ttl_minutes():
    try:
        core = load_core()
        return int(getattr(core, "TTL_MIN", LIVENESS_TTL_MIN_FALLBACK))
    except Exception:
        return LIVENESS_TTL_MIN_FALLBACK


def listener_liveness_tick(agent, cadence_s, run=None, lock_fields=None,
                           now_utc=None, instance_env=None):
    """One liveness tick during a live child turn. Returns a STRUCTURED result
    (Codex PR-B review B1 — refresh and heartbeat outcomes are independent;
    a refresh failure or exception NEVER suppresses the heartbeat attempt):

        {"working_window": bool,
         "refresh_attempted": bool, "refresh_ok": bool, "refresh_error": str|None,
         "heartbeat_attempted": bool, "heartbeat_ok": bool,
         "heartbeat_error": str|None}

    `run`, `lock_fields` and `now_utc` are injectable for deterministic tests."""
    result = {"working_window": False,
              "refresh_attempted": False, "refresh_ok": False,
              "refresh_error": None,
              "heartbeat_attempted": False, "heartbeat_ok": False,
              "heartbeat_error": None}
    lk = lock_fields() if lock_fields is not None else read_relay_lock_fields()
    if not lk or lk.get("state") != "WORKING_%s" % agent.upper() \
            or lk.get("holder") != agent:
        return result                    # neutral: nothing to protect
    result["working_window"] = True
    runner = run or (lambda argv: subprocess.run(
        argv, cwd=HERE, env=instance_env,
        capture_output=True, text=True, timeout=30))
    expires = parse_utc(lk.get("expires") or "")
    now_dt = now_utc or now()
    if expires is not None and (expires - now_dt).total_seconds() \
            < (_core_ttl_minutes() * 60) / 2:
        # A1: refresh EARLY (~TTL/2), never at the deadline — in its OWN try.
        result["refresh_attempted"] = True
        try:
            r = runner([sys.executable, CORE_PATH, "claim", agent, "--refresh"])
            result["refresh_ok"] = getattr(r, "returncode", 1) == 0
            if not result["refresh_ok"]:
                result["refresh_error"] = "rc=%s" % getattr(r, "returncode", "?")
        except Exception as exc:         # noqa: BLE001 — fail-open by contract
            result["refresh_error"] = exc.__class__.__name__
    # The protective beat is attempted UNCONDITIONALLY within the window.
    result["heartbeat_attempted"] = True
    try:
        r = runner([sys.executable, CORE_PATH, "heartbeat", agent,
                    "--source", "runtime-listener",
                    "--cadence-seconds", str(int(cadence_s))])
        result["heartbeat_ok"] = getattr(r, "returncode", 1) == 0
        if not result["heartbeat_ok"]:
            result["heartbeat_error"] = "rc=%s" % getattr(r, "returncode", "?")
    except Exception as exc:             # noqa: BLE001 — fail-open by contract
        result["heartbeat_error"] = exc.__class__.__name__
    return result


def supervise_child_with_liveness(proc, agent, poll_s, say, instance_env=None):
    """Wait for a child runner while emitting liveness (RFC 049 PR B): a
    protective beat every min(poll, 60)s and the early refresh at ~TTL/2.
    Returns the child's exit code. Logging contract (Codex PR-B review H2):
    a missing WORKING window is a NEUTRAL skip (never a failure warning);
    refresh and heartbeat failures log once per CONTINUOUS failure episode per
    category, and a success resets that category's suppression so a later
    regression is visible again. Supervision itself is always fail-open."""
    cadence = max(1, min(int(poll_s or 5), 60))
    episode = {"refresh": False, "heartbeat": False}
    next_beat = time.monotonic()        # first beat immediately: the child may
    while True:                         # outlive the pen well before cadence*2
        rc = proc.poll()
        if rc is not None:
            return rc
        if time.monotonic() >= next_beat:
            try:
                res = listener_liveness_tick(agent, cadence, instance_env=instance_env)
            except Exception as exc:    # noqa: BLE001 — belt: never kill supervision
                res = None
                if not episode["heartbeat"]:
                    say(f"{agent}: liveness tick crashed ({exc.__class__.__name__}) "
                        "— supervision continues without it.")
                    episode["heartbeat"] = True
            if res is not None and res["working_window"]:
                for cat in ("refresh", "heartbeat"):
                    if not res[f"{cat}_attempted"]:
                        continue
                    if res[f"{cat}_ok"]:
                        episode[cat] = False          # success re-arms the log
                    elif not episode[cat]:
                        say(f"{agent}: {cat} failed ({res[f'{cat}_error']}) — "
                            "supervision continues; will log again after a success.")
                        episode[cat] = True
            next_beat = time.monotonic() + cadence
        time.sleep(min(1.0, cadence))


def listener_backoff(consecutive_failures, base=LISTENER_BACKOFF_BASE_S, cap=LISTENER_MAX_BACKOFF_S):
    """RFC 047 bounded failure backoff ladder: 20 → 40 → 80 → 160 → 300 (capped).

    Pure and sleep-free so it is unit-testable without waiting; the loop owns the
    actual sleep. Zero/negative failure counts mean no backoff. The exponent is
    clamped so a corrupted sidecar counter cannot force a huge-int computation.
    """
    if consecutive_failures <= 0:
        return 0
    cap = max(1, int(cap))
    exponent = min(int(consecutive_failures) - 1, 32)
    return int(min(base * (2 ** exponent), cap))


def validate_listener_agent(raw):
    agent = (raw or "").strip().lower()
    if not AGENT_RE.fullmatch(agent):
        sys.exit(f"m8shift-runtime: invalid agent name {raw!r}")
    return agent


def listener_paths(agent):
    return {
        "pid": os.path.join(LISTENERS_DIR, f"{agent}.pid"),
        "state": os.path.join(LISTENERS_DIR, f"{agent}.json"),
        "plan": os.path.join(LISTENERS_DIR, f"{agent}.plan.json"),
        "start_lock": os.path.join(LISTENERS_DIR, f"{agent}.start.lock"),
        "log": os.path.join(LISTENER_LOGS_DIR, f"{agent}-listener.log"),
    }


_LISTENER_START_THREAD_LOCKS = {}
_LISTENER_START_THREAD_LOCKS_GUARD = threading.Lock()


def acquire_listener_start_transaction(agent):
    """Take the per-lane startup transaction without a stale-file lease.

    The kernel lock is released when the process exits, including an abrupt
    crash.  The process-local lock covers concurrent callers in one embedded
    runtime, where platform file-lock ownership can otherwise be process-wide.
    """
    os.makedirs(LISTENERS_DIR, mode=0o700, exist_ok=True)
    path = listener_paths(agent)["start_lock"]
    reject_symlinked_runtime_path(path)
    with _LISTENER_START_THREAD_LOCKS_GUARD:
        thread_lock = _LISTENER_START_THREAD_LOCKS.setdefault(
            os.path.realpath(path), threading.Lock())
    if not thread_lock.acquire(blocking=False):
        sys.exit(f"m8shift-runtime: listener startup transaction for {agent!r} "
                 "is already active; wait for that start to publish or refuse")
    fd = None
    try:
        flags = os.O_RDWR | os.O_CREAT
        if hasattr(os, "O_NOFOLLOW"):
            flags |= os.O_NOFOLLOW
        fd = os.open(path, flags, 0o600)
        os.chmod(path, 0o600)
        if os.name == "nt":  # pragma: no cover - exercised on Windows hosts
            import msvcrt
            if os.fstat(fd).st_size == 0:
                os.write(fd, b"\0")
            os.lseek(fd, 0, os.SEEK_SET)
            msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except (BlockingIOError, OSError):
        if fd is not None:
            os.close(fd)
        thread_lock.release()
        sys.exit(f"m8shift-runtime: listener startup transaction for {agent!r} "
                 "is already active; wait for that start to publish or refuse")
    return thread_lock, fd


def release_listener_start_transaction(transaction):
    if not transaction:
        return
    thread_lock, fd = transaction
    try:
        if os.name == "nt":  # pragma: no cover - exercised on Windows hosts
            import msvcrt
            os.lseek(fd, 0, os.SEEK_SET)
            msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
        else:
            import fcntl
            fcntl.flock(fd, fcntl.LOCK_UN)
    finally:
        os.close(fd)
        thread_lock.release()


@contextlib.contextmanager
def listener_start_transaction(agent, *, enabled=True):
    """Release the startup transaction on every return and exception path."""
    transaction = acquire_listener_start_transaction(agent) if enabled else None
    try:
        yield
    finally:
        release_listener_start_transaction(transaction)


def _path_is_within(path, root):
    try:
        return os.path.commonpath(
            (_canonical_root(path), _canonical_root(root))) == _canonical_root(root)
    except (OSError, ValueError):
        return False


def _path_relay_root(path):
    start = path if os.path.isdir(path) else os.path.dirname(path)
    return _relay_root_at_or_above(start)


def listener_root_metadata(profile, runner_path):
    """Return authoritative root provenance or fail before runtime writes."""
    profile_path = profile.get("_profile_path") or RELAY_PATH
    profile_root = _path_relay_root(profile_path)
    protocol_root = _path_relay_root(RELAY_PATH)
    runtime_root = _path_relay_root(RUNTIME_DIR)
    core_root = _path_relay_root(CORE_PATH)
    runner_root = _path_relay_root(runner_path)
    checks = {
        "profile": profile_root,
        "protocol": protocol_root,
        "runtime": runtime_root,
        "core": core_root,
        "runner": runner_root,
    }
    for role, observed in checks.items():
        if observed != HERE:
            shown = observed or _canonical_root(
                profile_path if role == "profile" else
                runner_path if role == "runner" else "")
            raise SystemExit(
                "m8shift-runtime: mixed relay roots refused before launch: "
                f"{role} resolves to {shown!r}, selected project root is "
                f"{HERE!r}; use --project-root or M8SHIFT_ROOT and install "
                "the versioned companions in that relay")
    for role, path in (
            ("profile", profile_path),
            ("runner", runner_path),
            ("protocol", RELAY_PATH),
            ("runtime", RUNTIME_DIR),
            ("core", CORE_PATH)):
        if not _path_is_within(path, HERE):
            raise SystemExit(
                "m8shift-runtime: mixed relay roots refused before launch: "
                f"{role} path {os.path.realpath(path)!r} escapes selected "
                f"project root {HERE!r}")
    workspace_root = _canonical_root(profile["workspace_root"])
    if not os.path.isdir(workspace_root):
        raise SystemExit(
            "m8shift-runtime: workspace_root is not an existing directory: "
            f"{workspace_root!r}")
    return {
        # Keep the old project_root aliases for existing clients.  The explicit
        # relay_root name prevents a provider workspace from being mistaken for
        # the authority that owns M8SHIFT.md and runtime sidecars.
        "project_root": HERE,
        "root_provenance": ROOT_PROVENANCE,
        "relay_root": HERE,
        "relay_root_provenance": ROOT_PROVENANCE,
        "workspace_root": workspace_root,
        "workspace_root_provenance": profile["workspace_root_provenance"],
        "profile_root": profile_root,
        "protocol_root": protocol_root,
        "runtime_root": runtime_root,
        "runner_root": runner_root,
        "roots_consistent": True,
    }


def listener_log_line(msg):
    print(f"[m8shift-listener] {iso()} {msg}", flush=True)


def listener_emit(agent, msg, owns_log=False):
    """One loop log line. A detached/service-payload listener OWNS its log file and
    appends to it directly, applying writer-side rotation at write time (RFC 047);
    an interactive foreground loop keeps printing to the operator's stdout. On any
    log-file OSError the line falls back to stdout so it is never lost silently."""
    if owns_log:
        path = listener_paths(agent)["log"]
        try:
            os.makedirs(LISTENER_LOGS_DIR, exist_ok=True)
            rotate_listener_log(path)
            with open(path, "a", encoding="utf-8") as fh:
                fh.write(f"[m8shift-listener] {iso()} {msg}\n")
            return
        except OSError:
            pass
    listener_log_line(msg)


def read_relay_lock_fields(include_text=False):
    """Read-only LOCK snapshot for the listener loop.

    Returns the LOCK fields as a dict, or None when the relay file or its markers
    are missing/unreadable. The listener never writes the relay; a missing or
    invalid relay while polling is neutral (wait, never launch, never repair).
    """
    try:
        with open(RELAY_PATH, encoding="utf-8") as fh:
            text = fh.read()
    except OSError:
        return None
    if RELAY_LOCK_BEGIN not in text or RELAY_LOCK_END not in text:
        return None
    body = text[text.index(RELAY_LOCK_BEGIN) + len(RELAY_LOCK_BEGIN):text.index(RELAY_LOCK_END)]
    fields = {}
    for line in body.splitlines():
        m = re.match(r"([a-z_]+):\s*(.*)$", line.strip())
        if m:
            fields[m.group(1)] = m.group(2).strip()
    return (fields, text) if include_text else fields


def macos_protected_folder(project_dir=None, home=None):
    """RFC 047 macOS protected-folder heuristic on SYNTHETIC-testable paths.

    True when the project sits under a TCC-protected user folder (~/Documents,
    ~/Desktop, ~/Downloads, iCloud Drive under ~/Library/Mobile Documents or any
    com~apple~CloudDocs path). launchd LaunchAgents frequently get `Operation not
    permitted` / getcwd failures there. Pure path logic — never calls launchd —
    and always derived from expanduser("~") (or an injected home for tests).
    """
    project = os.path.realpath(project_dir or HERE)
    if "com~apple~clouddocs" in project.replace(os.sep, "/").lower():
        return True
    base_home = os.path.realpath(home or os.path.expanduser("~"))
    for name in MACOS_PROTECTED_FOLDERS:
        base = os.path.join(base_home, name)
        if project == base or project.startswith(base + os.sep):
            return True
    return False


def listener_backend_probe(problems=None):
    """Backend-selection facts, with the injectable seam (RFC 047 Phase D).

    M8SHIFT_LISTENER_BACKEND_PROBE may hold a JSON object overriding any probed
    key — tests force a deterministic host without touching a real service
    manager. Probed facts: platform, launchctl/systemctl/schtasks availability,
    gui_session (no SSH markers), user_session (XDG_RUNTIME_DIR present), and the
    macOS protected_folder heuristic. With `problems` (doctor mode) an invalid
    injection is reported as a finding message instead of exiting.
    """
    if os.name == "nt":  # pragma: no cover - exercised only on Windows hosts
        platform = "windows"
    elif sys.platform == "darwin":
        platform = "darwin"
    elif sys.platform.startswith("linux"):
        platform = "linux"
    else:
        platform = "other"
    ssh = bool(os.environ.get("SSH_CONNECTION") or os.environ.get("SSH_TTY"))
    xdg = os.environ.get("XDG_RUNTIME_DIR", "")
    facts = {
        "platform": platform,
        "launchctl": shutil.which("launchctl") is not None,
        "systemctl": shutil.which("systemctl") is not None,
        "schtasks": platform == "windows",
        "gui_session": not ssh,
        "user_session": bool(xdg) and os.path.isdir(xdg),
        "protected_folder": platform == "darwin" and macos_protected_folder(),
    }
    raw = os.environ.get(LISTENER_BACKEND_PROBE_ENV, "")
    if raw:
        try:
            overrides = json.loads(raw)
        except json.JSONDecodeError:
            overrides = None
        if not isinstance(overrides, dict):
            msg = f"{LISTENER_BACKEND_PROBE_ENV} must be a JSON object of probe overrides"
            if problems is None:
                sys.exit(f"m8shift-runtime: {msg}")
            problems.append(msg)
        else:
            facts.update(overrides)
    return facts


def select_listener_backend(requested, facts):
    """RFC 047 Phase D backend selection → (backend, fallback_reason).

    Pure decision over (injectable) probe facts, so the whole matrix is testable
    without a service manager. An EXPLICIT service-backend request also degrades
    to `local` — with a visible reason — when the session cannot host it (wrong
    platform/binary, no GUI session for launchd, no user session for systemd): a
    service that can never bootstrap is worse than a portable local detach.
    `auto` picks the platform service backend when clearly suitable; a macOS
    protected-folder project makes auto choose local (doctor also warns), while
    an explicit `launchd` request there proceeds — operator's explicit choice.
    """
    if requested == "local":
        return "local", ""
    darwin_ok = facts.get("platform") == "darwin" and facts.get("launchctl")
    linux_ok = facts.get("platform") == "linux" and facts.get("systemctl")
    win_ok = facts.get("platform") == "windows" and facts.get("schtasks")
    if requested == "launchd":
        if not darwin_ok:
            return "local", "launchd/launchctl is not available on this host"
        if not facts.get("gui_session"):
            return "local", ("no GUI session (SSH or agent session): a gui/<uid> "
                             "LaunchAgent cannot be bootstrapped")
        return "launchd", ""
    if requested == "systemd":
        if not linux_ok:
            return "local", "systemd/systemctl is not available on this host"
        if not facts.get("user_session"):
            return "local", "no systemd user session (XDG_RUNTIME_DIR is missing)"
        return "systemd", ""
    if requested == "windows":
        if not win_ok:
            return "local", "schtasks is not available on this host"
        return "windows", ""
    # auto: safest suitable OS service backend, else local with a printed reason.
    if darwin_ok:
        if facts.get("protected_folder"):
            return "local", ("project is under a macOS protected folder — launchd would "
                             "likely be denied access; use --backend local or grant the "
                             "service permission")
        if not facts.get("gui_session"):
            return "local", "no GUI session available for a launchd LaunchAgent"
        return "launchd", ""
    if linux_ok:
        if not facts.get("user_session"):
            return "local", "no systemd user session available"
        return "systemd", ""
    if win_ok:  # pragma: no cover - exercised only on Windows hosts
        return "windows", ""
    return "local", "no OS service backend is available on this host"


def listener_service_label(agent):
    """Stable service identity per project+agent: sanitized project directory name
    plus a short path hash (two projects sharing a basename must not collide in
    the user's service namespace)."""
    base = re.sub(r"[^a-z0-9-]+", "-", os.path.basename(HERE).lower()).strip("-") or "project"
    digest = hashlib.sha256(HERE.encode("utf-8")).hexdigest()[:8]
    return f"ai.m8shift.{base}-{digest}.{agent}"


def listener_child_argv(args, agent, runner_path, profile=None, *, service_payload=False):
    """The supervised foreground loop as one explicit argv array.

    This IS the service payload for every backend — `listener start --foreground
    ...` — so listener semantics NEVER change per backend (RFC 047): only the
    lifecycle wrapper around this argv differs. `--service-payload` marks a loop
    started by an OS service manager (owns its log/pid files itself).
    """
    argv = [
        sys.executable, SELF_PATH, "--project-root", HERE,
        "listener", "start",
        "--agent", agent, "--foreground", "--backend", "local",
        "--poll-interval", str(args.poll_interval),
        "--max-retries", str(args.max_retries),
        "--max-backoff", str(args.max_backoff),
        "--runner", runner_path,
    ]
    if args.cmd_file:
        argv += ["--cmd-file", os.path.abspath(args.cmd_file)]
    if args.provider:
        argv.append("--provider")
    if profile is not None:
        # The detached/service payload re-loads the operator profile.  Carry the
        # canonical workspace selected by its parent so a profile edit cannot
        # redirect a provider between plan and launch.
        argv += ["--workspace-root-snapshot", profile["workspace_root"]]
    if getattr(args, "notify_only", False):
        argv.append("--notify-only")
    if getattr(args, "allow_ephemeral_runner", False):
        # #283: the child re-runs `listener start --foreground`, so a refusal the
        # parent accepted would fire again there and kill the lane at birth. An
        # escape hatch that does not survive the re-exec is not an escape hatch.
        argv.append("--allow-ephemeral-runner")
    if args.max_ticks:
        argv += ["--max-ticks", str(args.max_ticks)]
    if service_payload:
        argv.append("--service-payload")
    return argv


def launchd_plist_doc(label, child_argv, workdir, log_path):
    """LaunchAgent definition (RFC 047 Phase D), as a plistlib-serializable dict.

    KeepAlive is ALWAYS False: launchd must never resurrect a listener that
    halted itself after max retries — the persisted halted sidecar is the
    authority, and an auto-respawn would erase the retry guarantee.
    """
    return {
        "Label": label,
        "ProgramArguments": list(child_argv),
        "WorkingDirectory": workdir,
        "RunAtLoad": True,
        "KeepAlive": False,
        "StandardOutPath": log_path,
        "StandardErrorPath": log_path,
    }


def systemd_quote(arg):
    """Quote one ExecStart argument for a systemd unit: double-quote when needed,
    escape backslash/quote, and double % (systemd specifier) everywhere."""
    arg = arg.replace("%", "%%")
    if arg and not re.search(r'[\s"\'\\;]', arg):
        return arg
    return '"' + arg.replace("\\", "\\\\").replace('"', '\\"') + '"'


def systemd_unit_text(label, child_argv, workdir, log_path):
    """User unit text (RFC 047 Phase D). Restart=no keeps the retry guarantee in
    the listener: max-retries/halted live in the listener sidecar and systemd
    must not overrule them by resurrecting the process. (The RFC's alternative —
    Restart=on-failure bounded by StartLimit* — is deliberately not used: no
    restart is strictly safer and a halted loop already stays resident.)"""
    exec_start = " ".join(systemd_quote(a) for a in child_argv)
    return (
        "[Unit]\n"
        f"Description=M8Shift listener ({label})\n"
        "\n"
        "[Service]\n"
        "Type=exec\n"
        f"WorkingDirectory={systemd_quote(workdir)}\n"
        f"ExecStart={exec_start}\n"
        "Restart=no\n"
        f"StandardOutput=append:{log_path}\n"
        f"StandardError=append:{log_path}\n"
    )


def windows_task_command(child_argv):
    """One /TR command string for `schtasks` (guarded by os.name at install time).

    schtasks cannot take an argv array, so the payload argv is joined with the
    documented Windows quoting rules (subprocess.list2cmdline) — still no shell
    interpolation of our own; the string is handed to schtasks as ONE argv item.
    """
    return subprocess.list2cmdline(child_argv)


def backend_install_plan(backend, agent, args, runner_path, profile=None):
    """GENERATE (never install) one service backend's definition + argv steps.

    Pure content generation: tests assert plist/unit text without bootstrapping
    anything. Generated definitions land under .m8shift/runtime/listeners/ and
    are removed by `listener stop`. Each install/uninstall step is an explicit
    bounded argv; `required: False` steps are best-effort (e.g. a pre-bootstrap
    bootout of a leftover service).
    """
    label = listener_service_label(agent)
    log_path = listener_paths(agent)["log"]
    child = listener_child_argv(
        args, agent, runner_path, profile, service_payload=True)
    if backend == "launchd":
        service_file = os.path.join(LISTENERS_DIR, f"{label}.plist")
        content = plistlib.dumps(
            launchd_plist_doc(label, child, HERE, log_path), fmt=plistlib.FMT_XML,
        ).decode("utf-8")
        uid = os.getuid() if hasattr(os, "getuid") else 0
        domain = f"gui/{uid}"
        install = [
            {"argv": ["launchctl", "bootout", f"{domain}/{label}"], "required": False},
            {"argv": ["launchctl", "bootstrap", domain, service_file], "required": True},
        ]
        uninstall = [
            {"argv": ["launchctl", "bootout", f"{domain}/{label}"], "required": False},
        ]
    elif backend == "systemd":
        unit = f"{label}.service"
        service_file = os.path.join(LISTENERS_DIR, unit)
        content = systemd_unit_text(label, child, HERE, log_path)
        install = [
            {"argv": ["systemctl", "--user", "link", service_file], "required": True},
            {"argv": ["systemctl", "--user", "start", unit], "required": True},
        ]
        uninstall = [
            {"argv": ["systemctl", "--user", "stop", unit], "required": False},
            {"argv": ["systemctl", "--user", "disable", unit], "required": False},
        ]
    elif backend == "windows":
        service_file = os.path.join(LISTENERS_DIR, f"{label}.task.json")
        command = windows_task_command(child)
        content = json.dumps({
            "schema": LISTENER_BACKEND_SCHEMA,
            "task_name": label,
            "schedule": "ONCE",
            "command": command,
        }, ensure_ascii=False, sort_keys=True, indent=2) + "\n"
        install = [
            {"argv": ["schtasks", "/Create", "/F", "/SC", "ONCE", "/ST", "00:00",
                      "/TN", label, "/TR", command], "required": True},
            {"argv": ["schtasks", "/Run", "/TN", label], "required": True},
        ]
        uninstall = [
            {"argv": ["schtasks", "/End", "/TN", label], "required": False},
            {"argv": ["schtasks", "/Delete", "/TN", label, "/F"], "required": False},
        ]
    else:
        sys.exit(f"m8shift-runtime: no service plan for backend {backend!r}")
    return {
        "backend": backend,
        "label": label,
        "service_file": service_file,
        "content": content,
        "child_argv": child,
        "install": install,
        "uninstall": uninstall,
    }


def run_service_argv(argv):
    """Run one bounded service-manager argv → '' on success, else a one-line
    error detail (never raises; used for both required and best-effort steps)."""
    try:
        r = subprocess.run(argv, capture_output=True, text=True, timeout=60)
    except (OSError, subprocess.TimeoutExpired) as e:
        return f"{argv[0]}: {e}"
    if r.returncode == 0:
        return ""
    msg = (r.stderr or r.stdout or "").strip().splitlines()
    detail = msg[0] if msg else ""
    return f"{' '.join(argv)} → rc={r.returncode}" + (f": {detail}" if detail else "")


def probe_service_backend(plan):
    """Read-only health probe: installation success is not startup success."""
    backend = plan["backend"]
    label = plan["label"]
    if backend == "launchd":
        uid = os.getuid() if hasattr(os, "getuid") else 0
        argv = ["launchctl", "print", f"gui/{uid}/{label}"]
    elif backend == "systemd":
        argv = ["systemctl", "--user", "is-active", f"{label}.service"]
    elif backend == "windows":
        argv = ["schtasks", "/Query", "/TN", label, "/FO", "LIST", "/V"]
    else:
        return {"healthy": False, "terminal": True, "exit_code": None,
                "detail": "unsupported service backend"}
    try:
        result = subprocess.run(argv, capture_output=True, text=True, timeout=60)
    except (OSError, subprocess.TimeoutExpired) as exc:
        return {"healthy": False, "terminal": True, "exit_code": None,
                "detail": "%s health probe failed: %s" % (argv[0], type(exc).__name__)}
    output = "\n".join(part for part in (result.stdout, result.stderr) if part).strip()
    first = output.splitlines()[0].strip() if output else ""
    if backend == "launchd":
        pid = re.search(r"(?m)^\s*pid\s*=\s*([1-9][0-9]*)\s*$", output)
        exited = re.search(r"(?mi)^\s*last exit (?:code|status)\s*=\s*(-?[0-9]+)\s*$",
                           output)
        exit_code = int(exited.group(1)) if exited else None
        healthy = result.returncode == 0 and pid is not None and exit_code in (None, 0)
        return {"healthy": healthy,
                "terminal": healthy or result.returncode != 0 or exit_code not in (None, 0),
                "exit_code": exit_code,
                "detail": "launchctl health rc=%s pid=%s exit=%s" %
                          (result.returncode, pid.group(1) if pid else "-",
                           exit_code if exit_code is not None else "-")}
    if backend == "systemd":
        state = first.casefold()
        healthy = result.returncode == 0 and state == "active"
        return {"healthy": healthy,
                "terminal": healthy or state in {"failed", "inactive", "deactivating"}
                            or result.returncode not in (0, 3),
                "exit_code": None,
                "detail": "systemd health rc=%s state=%s" %
                          (result.returncode, first or "unknown")}
    running = bool(re.search(r"(?mi)^\s*status\s*:\s*running\s*$", output))
    return {"healthy": result.returncode == 0 and running,
            "terminal": True, "exit_code": None,
            "detail": "task health rc=%s running=%s" %
                      (result.returncode, "true" if running else "false")}


def wait_for_service_backend(plan, timeout=LISTENER_START_OBSERVE_TIMEOUT_S):
    """Wait boundedly for asynchronous service startup, never infer health."""
    deadline = time.monotonic() + max(0.0, float(timeout))
    while True:
        health = probe_service_backend(plan)
        if health["healthy"] or health["terminal"] or time.monotonic() >= deadline:
            return health
        time.sleep(0.05)


def service_start_failure_message(plan, health, facts):
    message = ("%s service %s did not become healthy: %s" %
               (plan["backend"], plan["label"], health["detail"]))
    if (plan["backend"] == "launchd" and health.get("exit_code") == 78
            and facts.get("platform") == "darwin" and facts.get("protected_folder")):
        message += (". exit 78 may indicate macOS TCC denied background access "
                    "to the protected project folder; use the local backend or "
                    "grant appropriate service access")
    return message


def listener_backend_record_path(agent):
    return os.path.join(LISTENERS_DIR, f"{agent}.backend.json")


def read_listener_backend_record(agent):
    doc, err = read_json_diagnostic(listener_backend_record_path(agent), {})
    if err or not isinstance(doc, dict) or doc.get("schema") != LISTENER_BACKEND_SCHEMA:
        return {}
    return doc


def write_listener_backend_record(agent, doc):
    os.makedirs(LISTENERS_DIR, exist_ok=True)
    path = listener_backend_record_path(agent)
    tmp = f"{path}.tmp.{os.getpid()}"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(doc, fh, ensure_ascii=False, sort_keys=True, indent=2)
        fh.write("\n")
    os.replace(tmp, path)


def install_service_backend(agent, plan, facts=None):
    """Write the generated definition, record it, then drive the service manager
    with the plan's explicit argv steps. A required-step failure is persisted in
    the backend record (`doctor` → listener.backend_failed): the operator must
    be able to see WHY the service is absent, not just that it is."""
    os.makedirs(LISTENERS_DIR, exist_ok=True)
    os.makedirs(LISTENER_LOGS_DIR, exist_ok=True)
    with open(plan["service_file"], "w", encoding="utf-8") as fh:
        fh.write(plan["content"])
    record = {
        "schema": LISTENER_BACKEND_SCHEMA,
        "agent": agent,
        "backend": plan["backend"],
        "label": plan["label"],
        "service_file": os.path.relpath(plan["service_file"], HERE),
        "installed_at": iso(),
        "uninstall": plan["uninstall"],
        "last_error": "",
    }
    write_listener_backend_record(agent, record)
    for step in plan["install"]:
        detail = run_service_argv(step["argv"])
        if detail and step.get("required", True):
            record["last_error"] = detail[:300]
            write_listener_backend_record(agent, record)
            print(f"m8shift-runtime: {plan['backend']} service install failed: {detail}",
                  file=sys.stderr)
            return 1
    health = wait_for_service_backend(plan)
    if not health["healthy"]:
        detail = service_start_failure_message(plan, health, facts or {})
        record["last_error"] = detail[:300]
        write_listener_backend_record(agent, record)
        print("m8shift-runtime: " + detail, file=sys.stderr)
        return 1
    return 0


def uninstall_service_backend(agent, record):
    """Best-effort service teardown for `listener stop`: run the recorded
    uninstall argv steps, then remove the generated definition + record.
    The definition is only ever deleted INSIDE .m8shift/runtime/listeners/
    (path-containment guard against a tampered record)."""
    for step in record.get("uninstall") or []:
        argv = step.get("argv") if isinstance(step, dict) else None
        if isinstance(argv, list) and argv and all(isinstance(a, str) and a for a in argv):
            run_service_argv(argv)
    service_file = record.get("service_file", "")
    if isinstance(service_file, str) and service_file:
        path = service_file if os.path.isabs(service_file) else os.path.join(HERE, service_file)
        if os.path.realpath(path).startswith(os.path.realpath(LISTENERS_DIR) + os.sep):
            try:
                os.unlink(path)
            except OSError:
                pass
    try:
        os.unlink(listener_backend_record_path(agent))
    except OSError:
        pass


def backend_service_state(record):
    """Read-only service-manager query for `listener status`: 'loaded',
    'not-loaded', or 'unknown'. Queries only when the current (probe-injectable)
    platform can host the recorded backend, so status never blocks on — or
    touches — a foreign service manager."""
    facts = listener_backend_probe(problems=[])
    backend = record.get("backend", "")
    label = record.get("label", "")
    if not label:
        return "unknown"
    if backend == "launchd" and facts.get("platform") == "darwin" and facts.get("launchctl"):
        uid = os.getuid() if hasattr(os, "getuid") else 0
        argv = ["launchctl", "print", f"gui/{uid}/{label}"]
    elif backend == "systemd" and facts.get("platform") == "linux" and facts.get("systemctl"):
        argv = ["systemctl", "--user", "is-active", f"{label}.service"]
    elif backend == "windows" and facts.get("platform") == "windows" and facts.get("schtasks"):
        argv = ["schtasks", "/Query", "/TN", label]  # pragma: no cover - Windows hosts
    else:
        return "unknown"
    return "loaded" if run_service_argv(argv) == "" else "not-loaded"


def listener_start_observe_timeout(restoring=False):
    """Return the bounded wait for a detached listener state file.

    Normal starts keep the stable product timeout. A restored plan may use a
    test/operator override; invalid, non-finite and non-positive values fail
    back to the stable bound rather than disabling observation.
    """
    if not restoring:
        return LISTENER_START_OBSERVE_TIMEOUT_S
    raw = os.environ.get(LISTENER_RESTORE_TIMEOUT_ENV, "").strip()
    if not raw:
        return LISTENER_START_OBSERVE_TIMEOUT_S
    try:
        value = float(raw)
    except (TypeError, ValueError):
        return LISTENER_START_OBSERVE_TIMEOUT_S
    return value if math.isfinite(value) and value > 0 else LISTENER_START_OBSERVE_TIMEOUT_S


def listener_log_threshold():
    """Writer-side rotation threshold in bytes: 5 MiB by default (RFC 047),
    injectable via M8SHIFT_LISTENER_LOG_MAX_BYTES so tests rotate at a tiny
    size. Invalid/non-positive injections fall back to the default."""
    raw = os.environ.get(LISTENER_LOG_MAX_ENV, "")
    if raw:
        try:
            value = int(raw)
        except ValueError:
            value = 0
        if value > 0:
            return value
    return LISTENER_LOG_MAX_BYTES


def rotate_listener_log(path, max_bytes=None, keep=LISTENER_LOG_KEEP):
    """Bounded writer-side rotation: <log> → <log>.1 → … → <log>.<keep>, oldest
    generation dropped. Called by the OWNING writer at write time only (RFC 047);
    runs.jsonl is explicitly exempt — it is the runtime ledger and only the
    `retention` commands may prune it. Returns True when a rotation happened."""
    if os.path.basename(path) == "runs.jsonl":
        return False
    limit = max_bytes if max_bytes else listener_log_threshold()
    try:
        if os.path.getsize(path) < limit:
            return False
    except OSError:
        return False
    for gen in range(keep, 0, -1):
        src = path if gen == 1 else f"{path}.{gen - 1}"
        if not os.path.exists(src):
            continue
        try:
            os.replace(src, f"{path}.{gen}")
        except OSError:
            return False
    return True


def listener_starters():
    """Agents configured with start_on_idle=true → {agent: source}, discovered in
    operator profile files (.m8shift/providers/*.json with the listener profile
    schema) and persisted listener state sidecars. Feeds the at-most-one-starter
    guard in `listener start` and doctor's listener.multiple_starters (RFC 047)."""
    starters = {}
    if os.path.isdir(LISTENER_PROFILES_DIR):
        for name in sorted(os.listdir(LISTENER_PROFILES_DIR)):
            if not name.endswith(".json"):
                continue
            doc, err = read_json_diagnostic(os.path.join(LISTENER_PROFILES_DIR, name), {})
            if err or not isinstance(doc, dict) or doc.get("schema") != LISTENER_PROFILE_SCHEMA:
                continue
            agent = doc.get("agent", "")
            if (isinstance(agent, str) and AGENT_RE.fullmatch(agent)
                    and doc.get("start_on_idle") is True):
                starters.setdefault(agent, f".m8shift/providers/{name}")
    if os.path.isdir(LISTENERS_DIR):
        for name in sorted(os.listdir(LISTENERS_DIR)):
            if not name.endswith(".json") or name.endswith(".backend.json"):
                continue
            agent = name[:-5]
            if not AGENT_RE.fullmatch(agent):
                continue
            doc = read_listener_state(agent)
            if doc.get("schema") == LISTENER_STATE_SCHEMA and doc.get("start_on_idle") is True:
                starters.setdefault(agent, f".m8shift/runtime/listeners/{name}")
    return starters


def script_version(path):
    """Parse `VERSION = "..."` from a core/companion script head; '' if unknown."""
    try:
        with open(path, encoding="utf-8") as fh:
            text = fh.read(65536)
    except OSError:
        return ""
    m = re.search(r'^VERSION\s*=\s*"([^"]+)"', text, re.M)
    return m.group(1) if m else ""


def listener_doctor_findings():
    """RFC 047 Phase E — advisory, read-only listener diagnostics for `doctor`.

    Emits the RFC Phase-2 table: listener.not_installed / dead / backend_failed /
    protected_folder / version_skew / repeated_non_completion / halted /
    multiple_starters, plus the rotation companion listener.log_too_large.
    Never mutates any file and never queries a service manager (the probe seam
    supplies host facts; an invalid probe injection becomes a finding).
    """
    findings = []
    probe_problems = []
    facts = listener_backend_probe(probe_problems)
    for msg in probe_problems:
        findings.append({"severity": "warning", "check": "listener.backend_probe", "message": msg})
    states, pid_agents = {}, set()
    if os.path.isdir(LISTENERS_DIR):
        for name in sorted(os.listdir(LISTENERS_DIR)):
            if name.endswith(".backend.json"):
                agent = name[:-len(".backend.json")]
                record = read_listener_backend_record(agent)
                if record.get("last_error"):
                    findings.append({
                        "severity": "warning",
                        "check": "listener.backend_failed",
                        "message": (f"{agent}: {record.get('backend', 'service')} backend "
                                    f"failed: {record['last_error']}"),
                    })
            elif name.endswith(".pid"):
                agent = name[:-4]
                pid_agents.add(agent)
                exists, pid = read_listener_pid(agent)
                if exists and (pid is None or not listener_pid_alive(pid)):
                    findings.append({
                        "severity": "warning",
                        "check": "listener.dead",
                        "message": (f"{agent}: listener pid file exists but the process is "
                                    "gone — `listener status --repair` or `listener start`"),
                    })
            elif name.endswith(".json"):
                agent = name[:-5]
                doc = read_listener_state(agent)
                if doc.get("schema") == LISTENER_STATE_SCHEMA:
                    states[agent] = doc
    repeated = set()
    current_session = current_relay_session()
    observed_at = now()
    def current_failure_evidence(row, timestamp_key):
        session = row.get("session_id") or row.get("session")
        timestamp = parse_utc(row.get(timestamp_key, ""))
        return bool(current_session and session == current_session and timestamp
                    and 0 <= (observed_at - timestamp).total_seconds() <= 300)

    rows, err = read_jsonl_diagnostic(RUNS)
    recent_runs = [row for row in rows if isinstance(row, dict)
                   and row.get("event") == "run.ended"
                   and current_failure_evidence(row, "ts")] if not err else []
    latest_runs = {}
    for row in recent_runs:
        latest_runs[row.get("agent", "")] = row
    for agent, doc in sorted(states.items()):
        phase = doc.get("phase", "")
        fails = doc.get("consecutive_failures")
        fails = fails if isinstance(fails, int) and fails >= 0 else 0
        evidence_current = current_failure_evidence(doc, "updated_at")
        if not evidence_current and (phase == "halted" or fails >= LISTENER_REPEATED_NON_COMPLETION_N):
            findings.append({"severity": "info", "check": "listener.historical_state",
                             "message": f"{agent}: recorded listener failures are stale, "
                                        "unbound or from another session; no current failure is inferred"})
        last_run = latest_runs.get(agent)
        if (last_run and parse_utc(last_run["ts"]) >=
                (parse_utc(doc.get("updated_at", "")) or dt.datetime.min.replace(tzinfo=dt.timezone.utc))
                and last_run.get("status") != "non_completion"):
            fails = 0
        if phase == "halted" and evidence_current:
            findings.append({
                "severity": "warning",
                "check": "listener.halted",
                "message": (f"{agent}: listener persisted a halted phase "
                            f"({doc.get('reason') or 'max retries reached'}) — inspect logs, "
                            "then clear explicitly with `listener start --restart`"),
            })
        elif fails >= LISTENER_REPEATED_NON_COMPLETION_N and evidence_current:
            repeated.add(agent)
            findings.append({
                "severity": "warning",
                "check": "listener.repeated_non_completion",
                "message": (f"{agent}: {fails} consecutive failed turns "
                            f"(last: {doc.get('last_classification') or 'unknown'}) — inspect "
                            "the provider prompt/profile and the relay status"),
            })
        recorded = doc.get("runtime_version", "")
        if isinstance(recorded, str) and recorded and recorded != VERSION:
            findings.append({
                "severity": "warning",
                "check": "listener.version_skew",
                "message": (f"{agent}: listener state was written by runtime {recorded} "
                            f"but this companion is {VERSION} — restart the listener"),
            })
    # Trailing consecutive non_completion runs in the runtime ledger (per agent).
    if not err:
        streaks, closed = {}, set()
        for row in reversed(recent_runs):
            if row.get("event") != "run.ended":
                continue
            agent = row.get("agent") or ""
            if not agent or agent in closed:
                continue
            if row.get("status") == "non_completion":
                streaks[agent] = streaks.get(agent, 0) + 1
            else:
                closed.add(agent)
        for agent, streak in sorted(streaks.items()):
            if streak >= LISTENER_REPEATED_NON_COMPLETION_N and agent not in repeated:
                findings.append({
                    "severity": "warning",
                    "check": "listener.repeated_non_completion",
                    "message": (f"{agent}: last {streak} runs in runs.jsonl ended "
                                "non_completion — the provider exits without completing "
                                "its relay turn"),
                })
    # not_installed: headless-configured agents (provider registry or a listener
    # profile file) that have neither a listener state nor a pid file.
    configured = {}
    if os.path.exists(PROVIDERS):
        for row in load_provider_registry().get("agents", []) or []:
            if not isinstance(row, dict):
                continue
            name = row.get("name", "")
            if (isinstance(name, str) and AGENT_RE.fullmatch(name)
                    and row.get("mode") in ("headless", "hybrid")):
                configured.setdefault(name, f"providers.json mode={row.get('mode')}")
    if os.path.isdir(LISTENER_PROFILES_DIR):
        for name in sorted(os.listdir(LISTENER_PROFILES_DIR)):
            if not name.endswith(".json"):
                continue
            doc, perr = read_json_diagnostic(os.path.join(LISTENER_PROFILES_DIR, name), {})
            if perr or not isinstance(doc, dict) or doc.get("schema") != LISTENER_PROFILE_SCHEMA:
                continue
            agent = doc.get("agent", "")
            if isinstance(agent, str) and AGENT_RE.fullmatch(agent):
                configured.setdefault(agent, f".m8shift/providers/{name}")
    for agent, source in sorted(configured.items()):
        if agent not in states and agent not in pid_agents:
            findings.append({
                "severity": "warning",
                "check": "listener.not_installed",
                "message": (f"{agent}: headless provider is configured ({source}) but no "
                            "listener has ever been started — `listener start --agent "
                            f"{agent} ...`"),
            })
    # version skew between the shipped scripts themselves (core / runner / runtime).
    for path, what in ((CORE_PATH, "core m8shift.py"),
                       (DEFAULT_RUNNER_PATH, "runner examples/headless_runner.py")):
        version = script_version(path)
        if version and version != VERSION:
            findings.append({
                "severity": "warning",
                "check": "listener.version_skew",
                "message": (f"{what} is {version} but m8shift-runtime.py is {VERSION} — "
                            "update the matching companions together"),
            })
    if facts.get("platform") == "darwin" and facts.get("protected_folder"):
        findings.append({
            "severity": "warning",
            "check": "listener.protected_folder",
            "message": ("project sits under a macOS user-protected folder; a launchd "
                        "LaunchAgent may be denied access (Operation not permitted) — "
                        "use `listener start --backend local` or grant the service access"),
        })
    starters = listener_starters()
    if len(starters) > 1:
        detail = ", ".join(f"{agent} ({source})" for agent, source in sorted(starters.items()))
        findings.append({
            "severity": "warning",
            "check": "listener.multiple_starters",
            "message": f"more than one agent is configured with start_on_idle=true: {detail} "
                       "— leave only one IDLE starter (RFC 047)",
        })
    threshold = listener_log_threshold()
    if os.path.isdir(LISTENER_LOGS_DIR):
        for name in sorted(os.listdir(LISTENER_LOGS_DIR)):
            if not name.endswith("-listener.log"):
                continue
            try:
                size = os.path.getsize(os.path.join(LISTENER_LOGS_DIR, name))
            except OSError:
                continue
            if size >= threshold:
                findings.append({
                    "severity": "info",
                    "check": "listener.log_too_large",
                    "message": (f".m8shift/runtime/logs/{name} is {size} bytes "
                                f"(rotation threshold {threshold}) — the owning listener "
                                "rotates it at its next write"),
                })
    return findings


def listener_profile_findings(doc, agent):
    """Validate a m8shift.listener.profile.v1 document; returns problem strings."""
    if not isinstance(doc, dict):
        return ["profile must be a JSON object"]
    problems = []
    if doc.get("schema") != LISTENER_PROFILE_SCHEMA:
        problems.append(f"schema must be {LISTENER_PROFILE_SCHEMA}")
    prof_agent = doc.get("agent", "")
    if not isinstance(prof_agent, str) or not AGENT_RE.fullmatch(prof_agent):
        problems.append("agent must match [a-z][a-z0-9_-]*")
    elif agent and prof_agent != agent:
        problems.append(f"profile agent {prof_agent!r} does not match --agent {agent!r}")
    argv = doc.get("argv")
    if isinstance(argv, str):
        problems.append("argv must be an argv array, not a shell string")
    elif not isinstance(argv, list) or not argv or not all(isinstance(a, str) and a for a in argv):
        problems.append("argv must be a non-empty JSON array of non-empty strings")
    cwd_present = "cwd" in doc
    cwd = doc.get("cwd", ".")
    workspace_present = "workspace_root" in doc
    workspace = doc.get("workspace_root", "")
    if cwd_present and (not isinstance(cwd, str) or not cwd):
        problems.append("cwd must be a non-empty string path")
    if workspace_present and (not isinstance(workspace, str) or not workspace):
        problems.append("workspace_root must be a non-empty string path")
    if not cwd_present and not workspace_present:
        # A legacy profile may omit cwd, which has always meant the relay root.
        cwd = "."
    configured_workspace = workspace if workspace_present else cwd
    if isinstance(configured_workspace, str) and configured_workspace:
        workspace_abs = (configured_workspace if os.path.isabs(configured_workspace)
                         else os.path.join(HERE, configured_workspace))
        if not os.path.isdir(workspace_abs):
            key = "workspace_root" if workspace_present else "cwd"
            problems.append(f"{key} is not an existing directory: {configured_workspace}")
    if (workspace_present and cwd_present and isinstance(cwd, str) and cwd
            and isinstance(workspace, str) and workspace):
        cwd_abs = _canonical_root(cwd if os.path.isabs(cwd)
                                  else os.path.join(HERE, cwd))
        workspace_abs = _canonical_root(workspace if os.path.isabs(workspace)
                                        else os.path.join(HERE, workspace))
        if cwd_abs != workspace_abs:
            problems.append("cwd and workspace_root must resolve to the same directory")
    env_allow = doc.get("env_allowlist", [])
    if env_allow in (None, ""):
        env_allow = []
    if not isinstance(env_allow, list) or not all(
            isinstance(v, str) and ENV_RE.fullmatch(v) for v in env_allow):
        problems.append("env_allowlist must be a list of environment variable names")
    if not isinstance(doc.get("start_on_idle", False), bool):
        problems.append("start_on_idle must be a boolean (default false)")
    agent_model = doc.get("agent_model", "")
    if not isinstance(agent_model, str) or (agent_model and not MODEL_ID_RE.fullmatch(agent_model)):
        problems.append("agent_model must be a valid 1-128 character model id")
    provider = doc.get("provider", "")
    if (provider and (not isinstance(provider, str)
                      or not PROVIDER_TOKEN_RE.fullmatch(provider))):
        problems.append("provider must be a valid provider adapter id")
    review_delivery = doc.get("review_delivery", "none")
    if review_delivery not in ("none", "artifact"):
        problems.append("review_delivery must be none or artifact (default none)")
    return problems


def normalize_listener_profile(doc, source, profile_path=""):
    # `cwd` is the v1 compatibility spelling.  A new explicit
    # `workspace_root` makes the external-instance boundary inspectable without
    # granting that workspace any relay or sidecar authority.
    workspace_key = "workspace_root" if "workspace_root" in doc else "cwd"
    workspace = doc.get(workspace_key, ".") or "."
    workspace_abs = _canonical_root(
        workspace if os.path.isabs(workspace) else os.path.join(HERE, workspace))
    profile = {
        "schema": LISTENER_PROFILE_SCHEMA,
        "agent": doc.get("agent", ""),
        "argv": list(doc.get("argv") or []),
        "cwd": workspace_abs,
        "workspace_root": workspace_abs,
        "workspace_root_provenance": "profile.%s" % workspace_key,
        "env_allowlist": list(doc.get("env_allowlist") or []),
        "start_on_idle": bool(doc.get("start_on_idle", False)),
        "agent_model": doc.get("agent_model", "") or "",
        "provider": (doc.get("provider", "")
                     or (doc.get("provider_row") or {}).get("provider", "")),
        "review_delivery": doc.get("review_delivery", "none") or "none",
        "source": source,
        "_profile_path": profile_path or RELAY_PATH,
    }
    # Runtime-only source material for RFC 077 Slice D.  It is never serialized
    # into listener state or plans; routed argv still goes through the single
    # RFC 070 compiler instead of editing already-rendered flags.
    if isinstance(doc.get("provider_row"), dict):
        profile["provider_row"] = dict(doc["provider_row"])
    return profile


def load_listener_profile(args, agent):
    """Load and validate the provider profile BEFORE any process work (RFC 047)."""
    if getattr(args, "notify_only", False) and not args.cmd_file and not args.provider:
        return normalize_listener_profile({
            "schema": LISTENER_PROFILE_SCHEMA, "agent": agent,
            "argv": [sys.executable, "-c", "pass"], "cwd": ".",
            "env_allowlist": [], "start_on_idle": False, "agent_model": "",
        }, "notify-only")
    if bool(args.cmd_file) == bool(args.provider):
        sys.exit("m8shift-runtime: listener start requires exactly one of --cmd-file or --provider")
    if args.cmd_file:
        path = os.path.abspath(args.cmd_file)
        if not os.path.exists(path):
            sys.exit(f"m8shift-runtime: listener profile not found: {args.cmd_file}")
        doc, err = read_json_diagnostic(path, {})
        if err:
            sys.exit(f"m8shift-runtime: cannot read listener profile {args.cmd_file}: {err}")
        source = os.path.relpath(path, HERE)
    else:
        row = provider_by_name(agent)
        if not row:
            sys.exit(f"m8shift-runtime: no provider entry for {agent} in .m8shift/providers.json")
        errors = [f for f in provider_entry_findings(row, agent) if f["severity"] == "error"]
        if errors:
            sys.exit(f"m8shift-runtime: provider entry for {agent} is invalid: "
                     + "; ".join(f["message"] for f in errors))
        if (not getattr(args, "notify_only", False)
                and row.get("mode") == "interactive"):
            sys.exit(
                f"m8shift-runtime: provider entry for {agent} has mode="
                f"{row.get('mode', '') or 'unset'} and cannot be launched by a headless "
                "listener (provider_mode_interactive); configure a separate mode=headless "
                "or mode=hybrid/local entry and its documented permission allowlist"
            )
        argv_template, _platform = select_provider_argv(row)
        if not argv_template:
            sys.exit(f"m8shift-runtime: provider entry for {agent} has no argv (nothing to launch headlessly)")
        try:
            argv = provider_launch_argv(row, PROMPT_MARKER)
        except ValueError as exc:
            sys.exit(f"m8shift-runtime: provider entry for {agent} is invalid: {exc}")
        doc = {
            "schema": LISTENER_PROFILE_SCHEMA,
            "agent": agent,
            "argv": list(argv),
            "cwd": ".",
            "env_allowlist": row.get("env_allowlist") or [],
            "start_on_idle": False,
            "agent_model": row.get("model", ""),
            "provider": row.get("provider", ""),
            "provider_row": dict(row),
        }
        source = os.path.relpath(PROVIDERS, HERE)
    problems = listener_profile_findings(doc, agent)
    if problems:
        sys.exit(f"m8shift-runtime: invalid listener profile ({source}):\n  - "
                 + "\n  - ".join(problems))
    profile = normalize_listener_profile(
        doc, source, path if args.cmd_file else PROVIDERS)
    expected_workspace = getattr(args, "workspace_root_snapshot", "")
    if expected_workspace:
        expected_workspace = _canonical_root(expected_workspace)
        if expected_workspace != profile["workspace_root"]:
            sys.exit(
                "m8shift-runtime: listener workspace root changed since plan; "
                "refusing before mutation")
    return profile


def new_listener_run_id(agent):
    stamp = dt.datetime.now(dt.timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    return f"{stamp}-{agent}-{uuid.uuid4().hex[:8]}"


def probe_runner_handshake(runner_path, timeout=RUNNER_HANDSHAKE_TIMEOUT_S):
    """Return NEW/LEGACY/BROKEN/ABSENT with at most 4 KiB retained output.

    The probe invokes only the runner itself with ``--handshake``. It never
    renders or launches a provider command. Stderr is discarded so a broken
    runner cannot inject durable diagnostics through the listener.
    """
    try:
        runner_stat = os.stat(runner_path)
    except FileNotFoundError:
        return {"kind": "ABSENT", "signature_id": "runner_absent"}
    except OSError as exc:
        return {"kind": "BROKEN", "signature_id": "runner_stat_error",
                "exception_type": type(exc).__name__}
    if not stat.S_ISREG(runner_stat.st_mode):
        return {"kind": "BROKEN", "signature_id": "runner_not_regular"}
    try:
        with open(runner_path, "rb") as runner_fh:
            runner_fh.read(1)
    except OSError as exc:
        return {"kind": "BROKEN", "signature_id": "runner_unreadable",
                "exception_type": type(exc).__name__}
    retained = bytearray()
    oversized = [False]
    try:
        proc = subprocess.Popen(
            [sys.executable, runner_path, "--handshake"],
            cwd=HERE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
    except OSError as exc:
        return {"kind": "BROKEN", "signature_id": "runner_handshake_launch_error",
                "exception_type": type(exc).__name__}

    def drain():
        try:
            while True:
                chunk = proc.stdout.read(1024)
                if not chunk:
                    break
                room = RUNNER_HANDSHAKE_LIMIT + 1 - len(retained)
                if room > 0:
                    retained.extend(chunk[:room])
                if len(retained) > RUNNER_HANDSHAKE_LIMIT:
                    oversized[0] = True
        finally:
            try:
                proc.stdout.close()
            except OSError:
                pass

    reader = threading.Thread(target=drain, daemon=True)
    reader.start()
    try:
        rc = proc.wait(timeout=min(max(float(timeout), 0.1), 10.0))
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.wait()
        reader.join(timeout=1.0)
        return {"kind": "BROKEN", "signature_id": "runner_handshake_timeout"}
    reader.join(timeout=1.0)
    if reader.is_alive():
        return {"kind": "BROKEN", "signature_id": "runner_handshake_drain_timeout"}
    raw = bytes(retained)
    if rc == 2 and not raw:
        return {"kind": "LEGACY", "signature_id": "runner_legacy"}
    if rc != 0:
        return {"kind": "BROKEN", "signature_id": "runner_handshake_exit"}
    if oversized[0]:
        return {"kind": "BROKEN", "signature_id": "runner_handshake_oversized"}
    first = raw.splitlines()[0] if raw.splitlines() else b""
    try:
        doc = json.loads(first.decode("utf-8", errors="strict"))
    except (UnicodeDecodeError, json.JSONDecodeError, ValueError):
        return {"kind": "BROKEN", "signature_id": "runner_handshake_malformed"}
    if not isinstance(doc, dict) or doc.get("schema") != RUNNER_HANDSHAKE_SCHEMA:
        return {"kind": "BROKEN", "signature_id": "runner_handshake_schema"}
    capabilities = doc.get("capabilities")
    options = doc.get("options")
    if not isinstance(capabilities, list) or not all(isinstance(x, str) for x in capabilities):
        return {"kind": "BROKEN", "signature_id": "runner_handshake_capabilities"}
    if not isinstance(options, list) or not all(isinstance(x, str) for x in options):
        return {"kind": "BROKEN", "signature_id": "runner_handshake_options"}
    missing_capabilities = sorted(RUNNER_REQUIRED_CAPABILITIES - set(capabilities))
    missing_options = sorted(RUNNER_REQUIRED_OPTIONS - set(options))
    if missing_capabilities or missing_options:
        return {"kind": "NEW", "compatible": False,
                "signature_id": "runner_handshake_incompatible",
                "missing_capabilities": missing_capabilities,
                "missing_options": missing_options}
    return {"kind": "NEW", "compatible": True,
            "signature_id": "runner_handshake_compatible",
            "version": doc.get("version", "") if isinstance(doc.get("version"), str) else ""}


def require_runner_handshake(runner_path):
    """Refuse non-compatible runners with stable, non-output-derived messages."""
    result = probe_runner_handshake(runner_path)
    provision = ("provision from a verified kit with `./m8shift.py init --profile "
                 "headless --with-runtime --companion-source <verified-kit>`")
    kind = result["kind"]
    if kind == "ABSENT":
        sys.exit("m8shift-runtime: headless runner is absent; " + provision)
    if kind == "LEGACY":
        sys.exit("m8shift-runtime: legacy headless runner has no compatibility handshake; "
                 + provision)
    if kind == "BROKEN":
        sys.exit("m8shift-runtime: headless runner handshake is broken (%s); %s"
                 % (result["signature_id"], provision))
    if not result.get("compatible"):
        sys.exit("m8shift-runtime: headless runner capabilities are incompatible; " + provision)
    return result


def listener_runner_argv(agent, profile, runner_path, run_id, resume_working=False,
                         selected_pin=None):
    """One bounded runner turn as an explicit argv array (never a shell string).

    The listener supervises the RUNNER; the runner supervises the provider and is
    the one-shot classifier (RFC 047 Phase A exit codes). RFC 028 markers in the
    provider argv are rendered here without shell interpolation. A stuck-work
    retry sets `resume_working`: the runner gets --resume-working (the ONLY way
    this listener ever wakes an own WORKING lock) and the rendered prompt tells
    the provider it already holds the pen — finish and append, do not claim.
    """
    prompt_template = (
        LISTENER_REVIEW_PROMPT if profile.get("review_delivery") == "artifact"
        else LISTENER_RESUME_PROMPT if resume_working else LISTENER_TURN_PROMPT
    )
    prompt = prompt_template.format(agent=agent, agent_upper=agent.upper())
    agent_model = profile.get("agent_model", "")
    if selected_pin is not None:
        row = profile.get("provider_row")
        if not isinstance(row, dict):
            raise ValueError("model-line routing requires a managed provider profile")
        if selected_pin.provider != row.get("provider"):
            raise ValueError("routed model pin changes the managed provider")
        row = dict(row)
        row["model"] = selected_pin.model
        row["profile"] = selected_pin.profile
        row["effort"] = selected_pin.effort
        provider_argv = provider_launch_argv(row, prompt, run_id)
        agent_model = selected_pin.model
    else:
        provider_argv = render_argv_template(
            profile["argv"], agent=agent, prompt=prompt, run_id=run_id,
        )
    # Normalized listener profiles always carry workspace_root.  Keep the
    # legacy cwd fallback for narrow in-process integrations that compile an
    # argv from a pre-normalized profile.
    workspace_root = profile.get("workspace_root", profile.get("cwd", HERE))
    argv = [
        sys.executable, runner_path, agent, "--once",
        "--m8shift", RELAY_PATH,
        "--m8shift-py", CORE_PATH,
        "--runtime-dir", RUNTIME_DIR,
        "--run-id", run_id,
        "--cwd", workspace_root,
    ]
    if profile["env_allowlist"]:
        argv += ["--env-allowlist", ",".join(profile["env_allowlist"])]
    if profile["start_on_idle"]:
        argv.append("--start-on-idle")
    if agent_model:
        argv += ["--agent-model", agent_model]
    if profile.get("provider"):
        argv += ["--provider", profile["provider"]]
    if profile.get("review_delivery") == "artifact":
        argv += ["--review-delivery", "artifact"]
    if resume_working:
        argv.append("--resume-working")
    argv += ["--cmd", *provider_argv]
    return argv


def read_listener_state(agent):
    doc, err = read_json_diagnostic(listener_paths(agent)["state"], {})
    if err or not isinstance(doc, dict):
        return {}
    return doc


def current_relay_session():
    """#370 — the relay session this runtime is looking at, or "" if unreadable.

    A listener that does not record which relay it serves cannot be told from one
    serving another; measured on this machine, five listener processes were read
    as competing on one relay when not one of them watched it. The agent name is
    the most legible thing on a `ps` line and the least decisive."""
    # read_relay_lock_fields, not load_core(): this runs on every state write, and
    # loading the whole core to learn one field is both expensive and side-effect
    # bearing -- doing so broke an unrelated fleet-upgrade preflight, which is how
    # the cost was found. This reader is the one the listener loop already uses:
    # a plain file read that returns None rather than exiting when there is no
    # relay here.
    fields = read_relay_lock_fields()
    if not isinstance(fields, dict):
        return ""
    return str(fields.get("session", "") or "")


def write_listener_state(agent, *, phase, consecutive_failures,
                         last_run_id="", last_classification="", reason="",
                         start_on_idle=False, notify_only=False,
                         review_delivery="none",
                         generation="", process_pid=None):
    os.makedirs(LISTENERS_DIR, exist_ok=True)
    if last_classification not in LISTENER_CLASSIFICATIONS:
        last_classification = ""
    previous = read_listener_state(agent)
    last_successful_run = previous.get("last_successful_run", "")
    if last_classification == "success" and last_run_id:
        last_successful_run = last_run_id
    doc = {
        "schema": LISTENER_STATE_SCHEMA,
        "agent": agent,
        "phase": phase,
        "consecutive_failures": consecutive_failures,
        "last_run_id": last_run_id,
        "last_classification": last_classification,
        "last_successful_run": last_successful_run,
        # start_on_idle is persisted so listener_starters()/doctor can enforce the
        # at-most-one-starter rule; runtime_version feeds listener.version_skew.
        "start_on_idle": bool(start_on_idle),
        "notify_only": bool(notify_only),
        "review_delivery": review_delivery if review_delivery == "artifact" else "none",
        "runtime_version": VERSION,
        # #370: the relay this lane serves, and when it started. Written here so
        # an existing state file without them is distinguishable from a current
        # one -- absence is reported, never migrated away silently.
        "session": current_relay_session(),
    }
    timestamp = iso()
    has_process_identity = bool(generation) and isinstance(process_pid, int) and process_pid > 0
    identity_changed = has_process_identity and (
        generation != previous.get("generation")
        or process_pid != previous.get("process_pid")
    )
    previous_started_at = previous.get("started_at") or ""
    doc["first_started_at"] = previous.get("first_started_at") or previous_started_at or timestamp
    doc["started_at"] = timestamp if identity_changed else previous_started_at or timestamp
    doc["updated_at"] = timestamp
    if has_process_identity:
        doc["generation"] = generation
        doc["process_pid"] = process_pid
    if reason:
        doc["reason"] = reason
    path = listener_paths(agent)["state"]
    tmp = f"{path}.tmp.{os.getpid()}"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(doc, fh, ensure_ascii=False, sort_keys=True, indent=2)
        fh.write("\n")
    os.replace(tmp, path)
    return doc


def read_listener_identity(agent):
    """Return ``(exists, pid, generation)``; legacy integer files have no cookie.

    The cookie binds the pid file to the state file. It is not a portable OS
    process-start identity and cannot detect PID reuse by itself.
    """
    path = listener_paths(agent)["pid"]
    try:
        with open(path, encoding="utf-8") as fh:
            raw = fh.read().strip()
    except FileNotFoundError:
        return False, None, ""
    except OSError:
        return True, None, ""
    try:
        if raw.startswith("{"):
            identity = json.loads(raw)
            pid = identity.get("pid")
            generation = identity.get("generation", "")
            if not isinstance(generation, str):
                generation = ""
        else:
            pid, generation = int(raw), ""
    except (ValueError, json.JSONDecodeError, AttributeError):
        return True, None, ""
    return True, pid if isinstance(pid, int) and not isinstance(pid, bool) and pid > 0 else None, generation


def read_listener_pid(agent):
    """Compatibility projection of :func:`read_listener_identity`."""
    exists, pid, _generation = read_listener_identity(agent)
    return exists, pid


def write_listener_pid(agent, pid, generation=""):
    os.makedirs(LISTENERS_DIR, exist_ok=True)
    path = listener_paths(agent)["pid"]
    tmp = f"{path}.tmp.{os.getpid()}"
    with open(tmp, "w", encoding="utf-8") as fh:
        if generation:
            json.dump({"pid": pid, "generation": generation}, fh,
                      ensure_ascii=False, sort_keys=True)
            fh.write("\n")
        else:
            fh.write(f"{pid}\n")
    os.replace(tmp, path)


def remove_listener_pid(agent):
    try:
        os.unlink(listener_paths(agent)["pid"])
        return True
    except OSError:
        return False


def remove_own_listener_pid(agent):
    """Self-cleanup on clean loop exit: only the pid file naming THIS process."""
    exists, pid = read_listener_pid(agent)
    if exists and pid == os.getpid():
        remove_listener_pid(agent)


def windows_pid_alive(pid):  # pragma: no cover - exercised only on Windows hosts
    """Windows aliveness probe via `tasklist` argv — never os.kill(pid, 0) (RFC 047)."""
    try:
        probe = subprocess.run(
            ["tasklist", "/FI", f"PID eq {int(pid)}", "/NH", "/FO", "CSV"],
            capture_output=True, text=True, timeout=15,
        )
    except (OSError, subprocess.TimeoutExpired):
        return False
    return f'"{int(pid)}"' in (probe.stdout or "")


def listener_pid_alive(pid):
    """Backend aliveness probe: POSIX signal-0; Windows tasklist (no os.kill there)."""
    if not isinstance(pid, int) or pid <= 0:
        return False
    if os.name == "nt":  # pragma: no cover - exercised only on Windows hosts
        return windows_pid_alive(pid)
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return False
    return True


def listener_process_identity(pid):
    """Bind one live pid incarnation to the group a detached listener owns.

    The start reference distinguishes pid reuse. POSIX additionally records the
    process group because listener shutdown signals that group, not merely the
    numeric pid. An unavailable component yields no identity: callers that need
    reuse-safe authority to signal must then fail closed.
    """
    start_ref = fleet_process_start_ref(pid)
    if not start_ref:
        return None
    if os.name == "nt":  # pragma: no cover - exercised only on Windows hosts
        return (start_ref, None)
    try:
        pgid = os.getpgid(pid)
    except (ProcessLookupError, PermissionError, OSError):
        return None
    # start_new_session=True promises pid == pgid. If that invariant is not
    # corroborated, we have no authority to target a group named by this pid.
    return (start_ref, pgid) if pgid == pid else None


def _posix_signal_group_or_pid(pid, sig):
    """Signal the process group led by `pid`; fall back to the single process only
    when the pid is alive but not a group leader. Never guesses another group."""
    try:
        os.killpg(pid, sig)
        return True
    except ProcessLookupError:
        if not listener_pid_alive(pid):
            return False  # group and leader already gone
    except (PermissionError, OSError):
        pass
    try:
        os.kill(pid, sig)
        return True
    except OSError:
        return False


_LISTENER_IDENTITY_UNCHECKED = object()


def listener_terminate_group(pid, grace,
                             expected_identity=_LISTENER_IDENTITY_UNCHECKED):
    """RFC 047 stop contract: TERM the WHOLE process group, wait `grace`, then KILL.

    Windows path uses `taskkill /PID <pid> /T /F` as an explicit argv subprocess —
    no POSIX signals and no os.kill aliveness probes on Windows. Returns True when
    the supervised pid is confirmed dead. When an expected process identity is
    supplied, revalidate it immediately before the first signal and refuse a
    missing or changed identity; the pid may have been reused since its last probe.
    """
    if expected_identity is not _LISTENER_IDENTITY_UNCHECKED:
        if not expected_identity \
                or listener_process_identity(pid) != expected_identity:
            return False
    if os.name == "nt":  # pragma: no cover - exercised only on Windows hosts
        try:
            subprocess.run(["taskkill", "/PID", str(int(pid)), "/T", "/F"],
                           capture_output=True, text=True, timeout=30)
        except (OSError, subprocess.TimeoutExpired):
            return False
        deadline = time.monotonic() + max(1.0, grace)
        while time.monotonic() < deadline:
            if not listener_pid_alive(pid):
                return True
            time.sleep(0.2)
        return not listener_pid_alive(pid)
    _posix_signal_group_or_pid(pid, signal.SIGTERM)
    deadline = time.monotonic() + max(0.0, grace)
    while time.monotonic() < deadline:
        if not listener_pid_alive(pid):
            break
        time.sleep(0.1)
    # Always follow with a group KILL so a TERM-ignoring grandchild cannot outlive
    # its leader; signalling an already-empty group is a harmless no-op.
    _posix_signal_group_or_pid(pid, signal.SIGKILL)
    deadline = time.monotonic() + 5.0
    while time.monotonic() < deadline:
        if not listener_pid_alive(pid):
            return True
        time.sleep(0.05)
    return not listener_pid_alive(pid)


def listener_run_classification(run_id):
    """Read the runner's own classification for `run_id` from the runs ledger.

    Companion-side read of `.m8shift/runtime/runs.jsonl` only — never the relay.
    Returns "" when the ledger has no run.ended row (e.g. stub/foreign runners).
    """
    rows, err = read_jsonl_diagnostic(RUNS)
    if err:
        return ""
    for row in reversed(rows):
        if row.get("run_id") == run_id and row.get("event") == "run.ended":
            status = row.get("status") or row.get("verification_status") or ""
            return status if status in LISTENER_CLASSIFICATIONS else ""
    return ""


def listener_run_provider_terminal(run_id):
    """Return normalized provider terminal metadata from one immutable run row."""
    rows, err = read_jsonl_diagnostic(RUNS)
    if err:
        return None
    for row in reversed(rows):
        if row.get("run_id") == run_id and row.get("event") == "run.ended":
            terminal = row.get("provider_terminal")
            return dict(terminal) if isinstance(terminal, dict) else None
    return None


def review_input_from_relay(lock, text):
    """Return the current closed-turn fingerprint used by reviewer artifacts."""
    try:
        turn = int(str(lock.get("turn", "")).strip())
    except (TypeError, ValueError):
        return None
    for match in REVIEW_TURN_BLOCK_RE.finditer(text or ""):
        if int(match.group("number")) == turn:
            return {
                "state": lock.get("state", ""),
                "holder": lock.get("holder", ""),
                "turn": str(turn),
                "turn_sha256": hashlib.sha256(
                    match.group(0).encode("utf-8")).hexdigest(),
            }
    return None


def review_artifact_path(run_id):
    return os.path.join(REVIEW_ARTIFACT_DIR, "%s.json" % run_id)


def review_artifact_summary(doc):
    """Validate one private artifact without surfacing provider text as diagnostics."""
    required = {"schema", "created_at", "run_id", "agent", "provider",
                "agent_model", "input", "output"}
    if not isinstance(doc, dict) or set(doc) != required:
        return None
    if doc.get("schema") != REVIEW_ARTIFACT_SCHEMA:
        return None
    if (not isinstance(doc.get("run_id"), str) or not SESSION_RE.fullmatch(doc["run_id"])
            or not isinstance(doc.get("agent"), str) or not AGENT_RE.fullmatch(doc["agent"])
            or not isinstance(doc.get("provider"), str)
            or not isinstance(doc.get("agent_model"), str)):
        return None
    input_snapshot = doc.get("input")
    output = doc.get("output")
    if (not isinstance(input_snapshot, dict)
            or set(input_snapshot) != {"state", "holder", "turn", "turn_sha256"}
            or not all(isinstance(input_snapshot.get(key), str)
                       for key in ("state", "holder", "turn", "turn_sha256"))
            or not input_snapshot["turn"].isdigit()
            or not re.fullmatch(r"[0-9a-f]{64}", input_snapshot["turn_sha256"])):
        return None
    # #360: the closed set gains the truncation record. It stays closed -- an
    # unknown key is still a refusal -- and the record is validated as strictly as
    # the rest: a truncation that under-reports its original is indistinguishable
    # from no truncation at all.
    if (not isinstance(output, dict)
            or set(output) != REVIEW_ARTIFACT_OUTPUT_KEYS
            or not isinstance(output.get("text"), str)
            or not isinstance(output.get("bytes"), int)
            or not isinstance(output.get("lines"), int)
            or not isinstance(output.get("truncated"), bool)
            or isinstance(output.get("original_bytes"), bool)
            or isinstance(output.get("original_lines"), bool)
            or not isinstance(output.get("original_bytes"), int)
            or not isinstance(output.get("original_lines"), int)
            or output["original_bytes"] < output["bytes"]
            or output["original_lines"] < output["lines"]
            or (output["truncated"] is False
                and output["original_bytes"] != output["bytes"])
            or not re.fullmatch(r"[0-9a-f]{64}", output.get("sha256", ""))):
        return None
    encoded = output["text"].encode("utf-8")
    if (not output["text"].strip() or len(encoded) > REVIEW_ARTIFACT_MAX_BYTES
            or output["bytes"] != len(encoded)
            or output["lines"] != len(output["text"].splitlines())
            or hashlib.sha256(encoded).hexdigest() != output["sha256"]):
        return None
    return {
        "run_id": doc["run_id"],
        "agent": doc["agent"],
        "input": dict(input_snapshot),
        "output_sha256": output["sha256"],
        "output_bytes": output["bytes"],
        "output_lines": output["lines"],
        "text": output["text"],
    }


def review_artifact_evaluation(run_id, lock=None, text=None):
    """Return missing/invalid/stale/fresh plus redacted reviewer metadata."""
    path = review_artifact_path(run_id)
    try:
        if os.path.islink(REVIEW_ARTIFACT_DIR) or os.path.islink(path):
            return {"status": "invalid", "fresh": False}
        size = os.path.getsize(path)
        if size < 1 or size > REVIEW_ARTIFACT_MAX_BYTES + 16 * 1024:
            return {"status": "invalid", "fresh": False}
        with open(path, encoding="utf-8") as fh:
            doc = json.load(fh)
    except FileNotFoundError:
        return {"status": "missing", "fresh": False}
    except (OSError, UnicodeDecodeError, json.JSONDecodeError):
        return {"status": "invalid", "fresh": False}
    artifact = review_artifact_summary(doc)
    if artifact is None or artifact["run_id"] != run_id:
        return {"status": "invalid", "fresh": False}
    if lock is None or text is None:
        try:
            core = load_core()
            text, lock = load_status(core)
        except (SystemExit, Exception):
            return {"status": "invalid", "fresh": False}
    current = review_input_from_relay(lock, text)
    fresh = bool(current and current.get("turn") == artifact["input"]["turn"]
                 and current.get("turn_sha256") == artifact["input"]["turn_sha256"])
    return {
        "status": "fresh" if fresh else "stale",
        "fresh": fresh,
        "artifact": artifact,
        "current_input": current or {},
    }


def review_delivery_pending_for(agent, run_id, classification, lock, text):
    """A delivered artifact suppresses only the same agent/input wake-up."""
    if classification != "review_delivered_pending" or not run_id:
        return False
    evaluation = review_artifact_evaluation(run_id, lock, text)
    artifact = evaluation.get("artifact") or {}
    return bool(evaluation.get("fresh") and artifact.get("agent") == agent)


def cmd_review_delivery_status(args):
    run_id = validate_run_id(args.run)
    result = review_artifact_evaluation(run_id)
    artifact = result.get("artifact") or {}
    payload = {
        "run_id": run_id,
        "status": result["status"],
        "fresh": bool(result.get("fresh")),
        "artifact": {key: artifact[key] for key in
                     ("run_id", "agent", "input", "output_sha256", "output_bytes", "output_lines")
                     if key in artifact},
        "current_input": result.get("current_input") or {},
    }
    if args.json:
        print(json.dumps(payload, ensure_ascii=False, sort_keys=True))
    else:
        print("review delivery %s: %s" % (run_id, result["status"]))
        if artifact:
            print("agent: %s  bytes: %s  sha256: %s" % (
                artifact["agent"], artifact["output_bytes"], artifact["output_sha256"]))
    return 0 if result.get("fresh") else 1


def cmd_review_delivery_consume(args):
    core = load_core()
    text, lock = load_status(core)
    agent = validate_agent(core, args.by)
    if lock.get("state") != "WORKING_%s" % agent.upper() or lock.get("holder") != agent:
        sys.exit("m8shift-runtime: review delivery consume requires the live WORKING pen of --by")
    result = review_artifact_evaluation(validate_run_id(args.run), lock, text)
    if not result.get("fresh"):
        sys.exit("m8shift-runtime: review artifact is not fresh; re-read the relay and request a new review")
    sys.stdout.write(result["artifact"]["text"])
    if not result["artifact"]["text"].endswith("\n"):
        sys.stdout.write("\n")
    return 0


def validate_provider_rate_limit_terminal(terminal, provider):
    """Validate the runner's normalized, transcript-free rate-limit evidence."""
    required = {
        "provider", "scope", "resets_at", "timezone", "evidence_id", "returncode",
    }
    if not isinstance(terminal, dict) or set(terminal) != required:
        return None, "provider terminal metadata has invalid fields"
    if terminal.get("provider") != provider or not PROVIDER_TOKEN_RE.fullmatch(
            terminal.get("provider", "")):
        return None, "provider terminal metadata does not match the listener profile"
    if terminal.get("scope") not in {"weekly", "session_5h"}:
        return None, "provider terminal scope is unsupported"
    if terminal.get("evidence_id") != "openai_codex_usage_limit_v1":
        return None, "provider terminal evidence id is unsupported"
    if (not isinstance(terminal.get("returncode"), int)
            or isinstance(terminal.get("returncode"), bool)
            or terminal["returncode"] == 0):
        return None, "provider terminal returncode is invalid"
    if not isinstance(terminal.get("timezone"), str) or not terminal["timezone"]:
        return None, "provider terminal timezone is missing"
    reset = parse_utc(terminal.get("resets_at", ""))
    observed = now()
    if reset is None or reset <= observed:
        return None, "provider terminal reset is invalid or not in the future"
    if reset > observed + dt.timedelta(
            seconds=PROVIDER_RATE_LIMIT_MAX_HORIZON_S):
        return None, "provider_rate_limited_reset_over_horizon"
    return {
        "kind": terminal["scope"],
        "resets_at": terminal["resets_at"],
    }, None


def listener_completed_invocations(agent):
    """Count durable completed managed invocations for the checkpoint ordinal."""
    rows, err = read_jsonl_diagnostic(RUNS)
    if err:
        return 0
    return sum(
        1 for row in rows
        if row.get("event") == "run.ended" and row.get("agent") == agent
    )


def listener_route_switches(session, agent):
    """Recover the highest immutable switch ordinal for this session/lane."""
    if not isinstance(session, str) or not SESSION_RE.fullmatch(session):
        return 0
    directory = os.path.join(
        RUNTIME_DIR, "model-line-routing", session, "decisions")
    try:
        names = sorted(name for name in os.listdir(directory) if name.endswith(".json"))
    except OSError:
        return 0
    highest = 0
    for name in names:
        row, err = read_json_diagnostic(os.path.join(directory, name), {})
        ordinal = row.get("switch_ordinal") if not err and isinstance(row, dict) else None
        if (row.get("agent") == agent and isinstance(ordinal, int)
                and not isinstance(ordinal, bool) and ordinal >= 0):
            highest = max(highest, ordinal)
    return highest


def listener_plan_profile(profile):
    """Return the bounded, non-secret profile fields safe to persist in a plan."""
    return {key: profile[key] for key in
            ("schema", "agent", "argv", "cwd", "workspace_root",
             "workspace_root_provenance", "env_allowlist", "start_on_idle",
             "agent_model", "review_delivery")}


def listener_file_identity(path, schema, role, *, allow_unavailable=False):
    """Pin one restart input without following a final symlink."""
    absolute = os.path.abspath(path)
    try:
        info = os.lstat(absolute)
    except FileNotFoundError:
        if allow_unavailable:
            return {
                "schema": schema,
                "path": os.path.relpath(absolute, HERE),
                "sha256": "",
                "status": "missing",
            }
        sys.exit(f"m8shift-runtime: listener {role} is missing; "
                 "run a new explicit listener start to validate a replacement")
    except OSError as exc:
        sys.exit(f"m8shift-runtime: cannot inspect listener {role} "
                 f"({exc.__class__.__name__})")
    if stat.S_ISLNK(info.st_mode):
        if allow_unavailable:
            return {
                "schema": schema,
                "path": os.path.relpath(absolute, HERE),
                "sha256": "",
                "status": "symlinked",
            }
        sys.exit(f"m8shift-runtime: listener {role} must not be a symlink; "
                 "run a new explicit listener start with a regular file")
    if not stat.S_ISREG(info.st_mode):
        sys.exit(f"m8shift-runtime: listener {role} must be a regular file")
    try:
        digest = sha256_file(absolute)
    except (OSError, ValueError) as exc:
        sys.exit(f"m8shift-runtime: cannot hash listener {role} "
                 f"({exc.__class__.__name__})")
    return {
        "schema": schema,
        "path": os.path.relpath(absolute, HERE),
        "sha256": digest,
        "status": "validated",
    }


def listener_profile_identity(profile, args):
    if getattr(args, "cmd_file", ""):
        identity = listener_file_identity(
            os.path.abspath(args.cmd_file), LISTENER_PROFILE_IDENTITY_SCHEMA,
            "profile")
        identity["source_kind"] = "cmd_file"
        return identity
    if getattr(args, "provider", False):
        identity = listener_file_identity(
            PROVIDERS, LISTENER_PROFILE_IDENTITY_SCHEMA, "provider registry")
        identity["source_kind"] = "provider_registry"
        return identity
    # notify-only has no external provider profile. Pin the normalized bounded
    # profile itself so replay still has a versioned identity contract.
    return {
        "schema": LISTENER_PROFILE_IDENTITY_SCHEMA,
        "source_kind": "notify_only",
        "path": "",
        "sha256": hashlib.sha256(
            canonical_json_bytes(listener_plan_profile(profile))).hexdigest(),
    }


def listener_backend_identity(requested, effective, facts):
    platform = facts.get("platform")
    if platform not in ("darwin", "linux", "windows", "other"):
        platform = "other"
    return {
        "schema": LISTENER_BACKEND_IDENTITY_SCHEMA,
        "requested": requested,
        "effective": effective,
        "facts": {
            "platform": platform,
            "launchctl": bool(facts.get("launchctl")),
            "systemctl": bool(facts.get("systemctl")),
            "schtasks": bool(facts.get("schtasks")),
            "gui_session": bool(facts.get("gui_session")),
            "user_session": bool(facts.get("user_session")),
            "protected_folder": bool(facts.get("protected_folder")),
        },
    }


def build_listener_plan(agent, profile, runner_path, args, backend,
                        fallback_reason="", backend_facts=None):
    paths = listener_paths(agent)
    roots = listener_root_metadata(profile, runner_path)
    max_retries = args.max_retries
    profile_doc = listener_plan_profile(profile)
    plan = {
        "schema": LISTENER_PLAN_SCHEMA,
        "agent": agent,
        "backend": backend,
        "backend_requested": args.backend,
        "backend_identity": listener_backend_identity(
            args.backend, backend, backend_facts or listener_backend_probe()),
        "backend_fallback_reason": fallback_reason,
        "mode": ("notify_only" if getattr(args, "notify_only", False) else
                 "foreground" if args.foreground else "detached"),
        "foreground": bool(args.foreground),
        "notify_only": bool(getattr(args, "notify_only", False)),
        "profile": profile_doc,
        "profile_source": profile["source"],
        "profile_identity": listener_profile_identity(profile, args),
        "runner": os.path.relpath(runner_path, HERE),
        "runner_identity": listener_file_identity(
            runner_path, LISTENER_EXECUTABLE_IDENTITY_SCHEMA, "runner executable",
            allow_unavailable=bool(args.dry_run)),
        "runner_exists": os.path.isfile(runner_path),
        "runner_handshake": {"status": "not_probed", "reason": "dry_run"},
        "runner_argv_preview": ([] if getattr(args, "notify_only", False) else
                                listener_runner_argv(agent, profile, runner_path, "RUN_ID")),
        "poll_interval_seconds": args.poll_interval,
        "max_ticks": args.max_ticks,
        "max_retries": max_retries,
        "max_backoff_seconds": args.max_backoff,
        "backoff_ladder_seconds": [listener_backoff(n, cap=args.max_backoff)
                                   for n in range(1, max_retries + 1)],
        "pid_file": os.path.relpath(paths["pid"], HERE),
        "state_file": os.path.relpath(paths["state"], HERE),
        "log_file": os.path.relpath(paths["log"], HERE),
        "runtime_version": VERSION,
    }
    plan.update(roots)
    if backend in LISTENER_SERVICE_BACKENDS and not args.foreground:
        # Dry-run inspection of the WOULD-BE service install: rendered definition
        # plus the exact bounded argv steps — nothing is written or bootstrapped.
        service = backend_install_plan(backend, agent, args, runner_path, profile)
        plan["service"] = {
            "label": service["label"],
            "service_file": os.path.relpath(service["service_file"], HERE),
            "content": service["content"],
            "install_argv": [step["argv"] for step in service["install"]],
            "uninstall_argv": [step["argv"] for step in service["uninstall"]],
        }
    return plan


def spawn_detached_listener(args, agent, runner_path, backend, profile):
    """Local backend detach: stdlib process primitives only (RFC 047 Phase C).

    POSIX detaches with start_new_session=True (child pid == pgid, so stop can
    killpg the whole tree). Windows uses the documented creationflags and relies
    on `taskkill /T` for stop. stdout/stderr are appended to the listener log.
    """
    os.makedirs(LISTENERS_DIR, exist_ok=True)
    os.makedirs(LISTENER_LOGS_DIR, exist_ok=True)
    child_argv = listener_child_argv(args, agent, runner_path, profile)
    env = os.environ.copy()
    env[LISTENER_DETACHED_ENV] = "1"
    generation = uuid.uuid4().hex
    env[LISTENER_GENERATION_ENV] = generation
    popen_kwargs = {
        "stdin": subprocess.DEVNULL,
        "cwd": HERE,
        "env": env,
    }
    if os.name == "nt":  # pragma: no cover - exercised only on Windows hosts
        popen_kwargs["creationflags"] = (
            getattr(subprocess, "DETACHED_PROCESS", 0x00000008)
            | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0x00000200)
            | getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)
        )
    else:
        popen_kwargs["start_new_session"] = True
    log_path = listener_paths(agent)["log"]
    with open(log_path, "ab") as log_fh:
        popen_kwargs["stdout"] = log_fh
        popen_kwargs["stderr"] = log_fh
        proc = subprocess.Popen(child_argv, **popen_kwargs)
    # Capture identity while this Popen still names the child incarnation. If
    # the platform cannot corroborate it, failed-start cleanup later refuses to
    # signal by pid; an unmanaged lane warning is safer than killing a stranger.
    process_identity = listener_process_identity(proc.pid)
    write_listener_pid(agent, proc.pid, generation)
    return proc.pid, process_identity


def run_listener_loop(agent, profile, runner_path, *, poll, max_ticks, max_retries,
                      max_backoff, owns_log=False, notify_only=False, generation=""):
    """The RFC 047 listener loop — one bounded runner turn per wake, zero model spend
    while it is not this agent's turn.

    Decision table per tick (LOCK is read READ-ONLY; the listener never edits it):
      DONE                                          → clean stop (exit 0)
      AWAITING_<agent>                              → launch exactly ONE runner turn
      IDLE + profile.start_on_idle                  → launch exactly ONE runner turn
      WORKING_<agent> (holder==agent) + previous
        run classified stuck_working + budget left  → launch ONE runner turn WITH
                                                      --resume-working (the runner's
                                                      explicit finish-the-held-turn
                                                      mode; never a plain relaunch,
                                                      never a force-claim); with the
                                                      budget exhausted → persist
                                                      phase=halted instead
      PAUSED / AWAITING_<peer> / WORKING_<peer> /
        IDLE without starter / missing relay        → sleep (first-class neutral)
    Runner exit mapping: 0 resets the failure counter; 1 and 5 increment it;
    2 is an argparse-only terminal refusal; 3 (external_transition) and
    4 (suspended) leave it unchanged. At --max-retries
    the loop persists phase=halted, stays resident, and launches nothing more; a
    restarted listener reloads the sidecar and honors an existing halt until an
    explicit `listener start --restart`.
    """
    me_awaiting = f"AWAITING_{agent.upper()}"
    me_working = f"WORKING_{agent.upper()}"
    instance_env = listener_managed_instance_env(agent, generation)
    persisted = read_listener_state(agent)
    phase = persisted.get("phase") if persisted.get("phase") in LISTENER_PHASES else "polling"
    fails = persisted.get("consecutive_failures")
    fails = fails if isinstance(fails, int) and fails >= 0 else 0
    last_run_id = persisted.get("last_run_id") if isinstance(persisted.get("last_run_id"), str) else ""
    last_classification = (persisted.get("last_classification")
                           if persisted.get("last_classification") in
                           LISTENER_CLASSIFICATIONS else "")
    reason = persisted.get("reason") if isinstance(persisted.get("reason"), str) else ""

    def say(msg):
        listener_emit(agent, msg, owns_log)

    if phase == "backoff":
        phase = "polling"  # backoff timers are not resumed across restarts
    if phase != "halted":
        reason = ""
    else:
        say(f"{agent}: persisted halted phase found ({reason or 'max retries reached'}) — "
            "supervising without launches; clear it with `listener start --restart`.")
    usage_throttled = False
    usage_watch_next = 0.0
    usage_watch_episode = ""
    active_pin_override = None

    def save():
        write_listener_state(agent, phase=phase, consecutive_failures=fails,
                             last_run_id=last_run_id,
                             last_classification=last_classification, reason=reason,
                             start_on_idle=profile["start_on_idle"],
                             notify_only=notify_only,
                             review_delivery=profile.get("review_delivery", "none"),
                             generation=generation,
                             process_pid=os.getpid())

    def notify_halt(state, holder, message="", prompt=""):
        """Notify once at the transition; durable event dedup covers observers."""
        message = message or (
            "%s has a resident halted listener; operator action is required (%s)" % (
                state, reason or "listener_halted"))
        kwargs = {"state": state, "holder": holder}
        if prompt:
            kwargs["prompt"] = prompt
        return emit_notification_nonfatal(agent, "blocked", message, **kwargs)

    save()
    ticks = 0
    try:
        while True:
            if max_ticks and ticks >= max_ticks:
                say(f"{agent}: max ticks reached ({max_ticks}) — leaving the loop.")
                return 0
            ticks += 1
            if phase == "halted":
                time.sleep(poll)  # resident so status/logs stay inspectable; never launches
                continue
            relay_snapshot = read_relay_lock_fields(include_text=True)
            if relay_snapshot is None:
                # #372: a relay being written, or momentarily invalid, is neutral --
                # waiting is right and that behaviour is unchanged. A relay whose
                # ROOT no longer exists is not coming back, and waiting on it is a
                # process reporting a lane it cannot possibly serve. One such
                # listener was found polling a deleted directory for 1 day 23 hours;
                # nothing in `ps` distinguished it from a live lane.
                if not os.path.isdir(HERE):
                    say(f"{agent}: relay root {HERE} no longer exists — "
                        "the lane it served is gone; exiting rather than polling it.")
                    return 0
                time.sleep(poll)  # missing/invalid relay is neutral: wait, never repair
                continue
            lk, relay_text = relay_snapshot
            state = lk.get("state", "")
            if state == "DONE":
                say(f"{agent}: relay session is DONE — stopping cleanly.")
                save()
                return 0
            # Any resident listener may observe and locally notify a stranded
            # peer lane. Dedup keeps the 20s poll from spamming configured tiers.
            maybe_notify_stranded(lk)
            # The invoking managed listener owns only its desired dead collector.
            # Never probe/start from a notify-only lane or turn this into admission.
            if not notify_only and time.monotonic() >= usage_watch_next:
                usage_watch_next = time.monotonic() + 300.0
                watch_result = listener_usage_watch_tick(agent)
                if watch_result == "started" or watch_result != usage_watch_episode:
                    usage_watch_episode = watch_result
                    if watch_result == "started":
                        say(f"{agent}: usage.watch_restarted: dead desired-running "
                            "collector restarted; measurement recovery is not yet proven.")
                    elif watch_result in {"invalid", "stale", "degraded", "legacy", "unavailable"}:
                        say(f"{agent}: usage.watch_{watch_result}: collector requires "
                            "inspection; run `usage watch reconcile --agent "
                            f"{agent}`; admission remains fail-open.")
            wake = ""
            if state == me_awaiting:
                wake = "awaiting_turn"
            elif state == "IDLE" and profile["start_on_idle"]:
                wake = "idle_start"
            elif (state == me_working and lk.get("holder", "") == agent
                    and last_classification == "stuck_working"):
                # RFC 047 stuck-work retry: the previous run for this lane ended
                # holding the pen without an append. Relaunch ONE bounded runner
                # turn in the runner's EXPLICIT --resume-working mode (finish the
                # held turn; no claim, never a force-claim) — but only while the
                # retry budget remains; otherwise persist halted without launching.
                if fails >= max_retries:
                    phase = "halted"
                    reason = f"max_retries_after_{last_classification or 'failure'}"
                    say(f"{agent}: own WORKING lock is still stuck with the retry budget "
                        f"exhausted ({fails}/{max_retries}) — HALTED without launching. "
                        "The relay is left for operator recovery; clear with "
                        "`listener start --restart`.")
                    save()
                    notify_halt(state, lk.get("holder", ""))
                    continue
                wake = "stuck_retry"
            if not wake:
                # PAUSED, AWAITING_<peer>, WORKING_<peer>, a WORKING_<agent> lock this
                # listener did not classify as stuck, and IDLE without starter
                # permission are all neutral: sleep. Never launch on WORKING_<peer>.
                if phase != "polling":
                    phase = "polling"
                    save()
                time.sleep(poll)
                continue
            if (profile.get("review_delivery") == "artifact"
                    and wake in {"awaiting_turn", "idle_start"}
                    and review_delivery_pending_for(
                        agent, last_run_id, last_classification, lk, relay_text)):
                # The runner has delivered a verifiable artifact for this exact
                # input turn.  Keep polling for a genuinely new turn, but never
                # burn quota by re-running the same reviewer or pretend the relay
                # advanced before a coordinator consumes it.
                phase = "polling"
                if reason != "review_delivery_pending":
                    reason = "review_delivery_pending"
                    say(f"{agent}: reviewer artifact {last_run_id} is fresh for this "
                        "input turn; awaiting coordinator consumption without relaunch.")
                    save()
                time.sleep(poll)
                continue
            if notify_only:
                # Durable human wake-up, explicitly without provider invocation.
                emit_notification_nonfatal(
                    agent, "turn-ready",
                    "%s is ready for %s; human reactivation is required" % (state, agent),
                    state=state, holder=lk.get("holder", ""))
                phase = "polling"
                save()
                time.sleep(poll)
                continue
            hold, hold_error = read_usage_hold(agent)
            gate_hold = hold
            if (hold and not hold_error
                    and str(hold.get("reason", "")).startswith(
                        "provider_rate_limited:")):
                reset = parse_utc(hold.get("resets_at", ""))
                if reset is not None and now() >= reset:
                    # The sidecar may remain visible as elapsed until cleanup,
                    # but its provider-owned deadline can no longer gate work.
                    gate_hold = None
                if (reset is not None
                        and now() >= reset + dt.timedelta(
                            seconds=PROVIDER_RATE_LIMIT_MARGIN_S)):
                    cleared, clear_error = clear_usage_hold(agent)
                    if clear_error:
                        hold_error = clear_error
                    elif cleared:
                        append_usage_action_event(
                            "usage.hold.auto_released", agent, {
                                "reason": "provider_reset_elapsed",
                                "resets_at": hold.get("resets_at"),
                                "clock_margin_seconds":
                                    PROVIDER_RATE_LIMIT_MARGIN_S,
                            })
                        say(f"{agent}: elapsed provider usage hold sidecar cleared "
                            f"after the {PROVIDER_RATE_LIMIT_MARGIN_S}s cleanup margin.")
                        hold = None
                        gate_hold = None
            elif hold and not hold_error:
                reset = parse_utc(hold.get("resets_at", ""))
                if reset is not None and now() >= reset:
                    gate_hold = None
            usage_hold_state = ("corrupt" if hold_error else
                                "active" if gate_hold else "clear")
            if gate_hold or hold_error:
                if not usage_throttled:
                    detail = (f"malformed target hold ({hold_error})"
                              if hold_error else
                              f"active target hold until {gate_hold.get('resets_at', '-')}")
                    say(f"{agent}: usage throttle blocks listener launch: {detail}; "
                        "peer listeners remain unaffected.")
                usage_throttled = True
                if phase != "polling":
                    phase = "polling"
                    save()
                time.sleep(poll)
                continue
            if usage_throttled:
                say(f"{agent}: usage throttle cleared; listener launch gate re-opened.")
                usage_throttled = False
            run_id = new_listener_run_id(agent)
            resume = wake == "stuck_retry"
            if not resume:
                # RFC 077 Slice D: the hold gate above has priority zero.  Only
                # now, while the relay is non-WORKING and before provider argv is
                # compiled, persist the durable attempt checkpoint and consume
                # the fixture-only policy.  The controller verifies relay-byte
                # invariance and never invokes an adapter or the core.
                boundary_result = None
                boundary_module = os.path.join(
                    HERE, "examples", "model_line_budget_adapter", "listener.py")
                try:
                    if (os.path.isfile(boundary_module)
                            and isinstance(profile.get("provider_row"), dict)):
                        from examples.model_line_budget_adapter.listener import (
                            perform_listener_boundary,
                        )
                        boundary_result = perform_listener_boundary(
                            root=HERE,
                            relay_path=RELAY_PATH,
                            runtime_dir=RUNTIME_DIR,
                            agent=agent,
                            active_model=(active_pin_override.model
                                          if active_pin_override is not None
                                          else profile.get("agent_model")
                                          or "unconfigured-model"),
                            run_id=run_id,
                            completed_invocations=listener_completed_invocations(agent),
                            switches_completed=listener_route_switches(
                                lk.get("session", ""), agent),
                            managed_provider=profile["provider_row"].get("provider"),
                            usage_hold=usage_hold_state,
                            generation=generation,
                            process_pid=os.getpid(),
                        )
                except (ImportError, OSError, ValueError) as exc:
                    phase = "halted"
                    clean_reason = getattr(exc, "reason_code", "")
                    reason = ("model_line_%s" % clean_reason if clean_reason
                              else "model_line_boundary_invalid")
                    if clean_reason:
                        say(f"{agent}: safe-boundary policy requested clean halt "
                            f"({clean_reason}) — HALTED before provider launch.")
                    else:
                        say(f"{agent}: safe-boundary routing failed closed "
                            f"({type(exc).__name__}; {reason}) — HALTED before "
                            "provider launch.")
                    save()
                    notify_halt(state, lk.get("holder", ""))
                    continue
                if (boundary_result is not None
                        and boundary_result.plan.action == "clean_halt"):
                    phase = "halted"
                    reason = "model_line_%s" % boundary_result.plan.reason_code
                    say(f"{agent}: safe-boundary policy requested clean halt "
                        f"({boundary_result.plan.reason_code}) — HALTED before provider launch.")
                    save()
                    notify_halt(state, lk.get("holder", ""))
                    continue
                if (boundary_result is not None
                        and boundary_result.plan.action == "route_next_invocation"):
                    active_pin_override = boundary_result.selected_pin
                    say(f"{agent}: safe-boundary policy selected an operator-declared "
                        f"RFC 070 pin for invocation "
                        f"{boundary_result.plan.applies_to_invocation}.")
            # #320: reserve before the expensive work, but ONLY for a lane that
            # will author a turn. A notify-only lane wakes a human and a
            # review-delivery lane produces an artifact the coordinator must
            # consume -- neither writes a turn, and holding the pen for them is
            # the daemon dependency requirement 6 forbids. Both exclusions come
            # from tests that failed the first attempt, not from design.
            reserved = False
            reserved_turn = ""
            authors_a_turn = not notify_only and not (
                (profile.get("review_delivery") or "none") == "artifact")
            if not resume and authors_a_turn:
                ok, why = reserve_turn_before_launch(agent, instance_env)
                if not ok:
                    say(f"{agent}: this turn is reserved elsewhere "
                        f"({(why.splitlines()[0][:100] if why else 'claim refused')}) "
                        "— not launching.")
                    time.sleep(poll)
                    continue
                reserved = True
                reserved_turn = str(lk.get("turn", ""))
                resume = True  # the pen is ours; the child must not claim again
            argv = listener_runner_argv(
                agent, profile, runner_path, run_id,
                resume_working=resume,
                selected_pin=(None if resume else active_pin_override),
            )
            say(f"{agent}: state={state} ({wake}) → launching one runner turn"
                f"{' (resume-working)' if resume else ''}, run {run_id}.")
            launch_env = instance_env
            if resume and not reserved:
                held_instance = lk.get("holder_instance") or ""
                if held_instance and held_instance != instance_env["M8SHIFT_INSTANCE"]:
                    phase = "halted"
                    reason = "holder_instance_mismatch"
                    say(f"{agent}: held work belongs to another instance; "
                        "HALTED without launching or taking over its identity.")
                    save()
                    notify_halt(state, lk.get("holder", ""))
                    continue
                if not held_instance:
                    # Legacy held windows have no instance credential. Adding
                    # a new one at resume would make the child's append foreign.
                    launch_env = dict(os.environ)
                    launch_env.pop("M8SHIFT_INSTANCE", None)
                    launch_env.pop("M8SHIFT_INSTANCE_MODE", None)
            try:
                child = subprocess.Popen(argv, cwd=HERE, env=launch_env)
            except OSError as e:
                say(f"{agent}: runner launch failed ({type(e).__name__}; "
                    "listener_runner_launch_error).")
                child = None
            if child is None:
                rc = 5
            else:
                # RFC 049 PR B: the listener is the managed liveness producer
                # while the child turn runs (protective beats + early refresh).
                rc = supervise_child_with_liveness(child, agent, poll, say, launch_env)
            # One release point for every non-appending exit: launch failure, run
            # failure, HALT. It acts only on our own unadvanced hold, so a turn the
            # provider actually authored is never undone.
            if reserved and release_unused_reservation(agent, reserved_turn, instance_env):
                say(f"{agent}: reservation released — the reserved turn was not "
                    "authored, so the pen is back where another producer can take it.")
            last_run_id = run_id
            ledger_classification = listener_run_classification(run_id)
            last_classification = (ledger_classification
                                   or LISTENER_RUNNER_EXITS.get(rc, "runner_crash"))
            if last_classification == "provider_rate_limited":
                terminal = listener_run_provider_terminal(run_id)
                binding, terminal_error = validate_provider_rate_limit_terminal(
                    terminal, profile.get("provider", ""))
                if terminal_error:
                    phase = "halted"
                    reason = (
                        terminal_error
                        if terminal_error == "provider_rate_limited_reset_over_horizon"
                        else "provider_rate_limited_reset_unknown")
                    say(f"{agent}: provider rate-limit evidence failed closed "
                        f"({terminal_error}); HALTED after one invocation.")
                    save()
                    notify_halt(
                        state, lk.get("holder", ""),
                        ("provider rate limit reset exceeds the 8-day safety "
                         "horizon; operator action is required"
                         if reason == "provider_rate_limited_reset_over_horizon"
                         else "provider rate limit reset is unknown; "
                              "operator action is required"))
                    continue
                _placed, hold_row, hold_error = post_usage_hold(
                    agent,
                    binding,
                    "provider_rate_limited:%s:%s" % (
                        terminal["provider"], terminal["evidence_id"]),
                    ".m8shift/runtime/runs.jsonl#%s/%s" % (
                        run_id, terminal["evidence_id"]),
                )
                if hold_error or hold_row is None:
                    phase = "halted"
                    reason = "provider_rate_limited_hold_failed"
                    say(f"{agent}: provider rate-limit hold could not be applied "
                        f"({hold_error or 'no hold record'}); HALTED after one invocation.")
                    save()
                    notify_halt(
                        state, lk.get("holder", ""),
                        "provider rate-limit hold failed; operator action is required")
                    continue
                phase = "polling"
                reason = "provider_rate_limited:%s" % hold_row["resets_at"]
                save()
                message = (
                    f"{agent}: provider rate limited ({terminal['scope']}); "
                    f"usage hold active until {hold_row['resets_at']}; sidecar "
                    f"cleanup uses a {PROVIDER_RATE_LIMIT_MARGIN_S}s clock margin; "
                    "retries unchanged.")
                say(message)
                emit_notification_nonfatal(
                    agent, "blocked", message,
                    state=state, holder=lk.get("holder", ""))
                time.sleep(poll)
                continue
            if last_classification == "provider_rate_limited_reset_unknown":
                phase = "halted"
                reason = "provider_rate_limited_reset_unknown"
                say(f"{agent}: provider rate limited but its reset could not be "
                    "normalized; HALTED after one invocation without consuming retries.")
                save()
                notify_halt(
                    state, lk.get("holder", ""),
                    "provider rate limit reset is unknown; operator action is required")
                continue
            if ((rc == 2 and not ledger_classification)
                    or last_classification in {"environment_blocked",
                                               "approval_required",
                                               "headless_permission_refused"}):
                fails += 1
                phase = "halted"
                notification_message = ""
                notification_prompt = ""
                if rc == 2 and not ledger_classification:
                    last_classification = "runner_refused_argv"
                    reason = "runner_refused_argv"
                    say(f"{agent}: runner refused its argv (runner_refused_argv); "
                        "HALTED after one attempt. Provision a compatible runner, then "
                        "clear with `listener start --restart`.")
                elif last_classification == "environment_blocked":
                    reason = "environment_blocked:write_probe_denied"
                    message = ENVIRONMENT_BLOCKED_NOTIFICATIONS["write_probe_denied"]
                    say(f"{agent}: {message}")
                    notification_message = message
                    notification_prompt = message
                elif last_classification == "approval_required":
                    reason = "approval_required:provider_permission_allowlist"
                    message = APPROVAL_REQUIRED_NOTIFICATION
                    say(f"{agent}: {message}")
                    notification_message = message
                    notification_prompt = message
                else:
                    reason = ("headless_permission_refused:"
                              "provider_permission_allowlist")
                    message = HEADLESS_PERMISSION_REFUSED_NOTIFICATION
                    say(f"{agent}: {message}")
                    notification_message = message
                    notification_prompt = message
                save()
                notify_halt(state, lk.get("holder", ""),
                            notification_message, notification_prompt)
                continue
            if rc == 0:
                fails = 0
                phase = "polling"
                if last_classification == "review_delivered_pending":
                    reason = "review_delivery_pending"
                    say(f"{agent}: run {run_id} delivered a reviewer artifact; "
                        "relay remains unchanged and coordinator consumption is pending.")
                else:
                    reason = ""
                    say(f"{agent}: run {run_id} succeeded ({last_classification}); failure counter reset.")
                save()
                time.sleep(poll)
                continue
            if rc in (3, 4):
                # external_transition / suspended never burn the retry budget (RFC 047).
                phase = "polling"
                say(f"{agent}: run {run_id} was neutral ({last_classification}); counter unchanged.")
                save()
                time.sleep(poll)
                continue
            fails += 1
            if fails >= max_retries:
                phase = "halted"
                reason = f"max_retries_after_{last_classification or 'failure'}"
                say(f"{agent}: run {run_id} failed ({last_classification}); {fails}/{max_retries} — "
                    "HALTED. The relay is left for operator recovery; no force-claim is ever attempted.")
                save()
                notify_halt(state, lk.get("holder", ""))
                continue
            phase = "backoff"
            delay = listener_backoff(fails, cap=max_backoff)
            say(f"{agent}: run {run_id} failed ({last_classification}); {fails}/{max_retries} — "
                f"backing off {delay}s.")
            save()
            time.sleep(delay)
    finally:
        remove_own_listener_pid(agent)


def listener_restore_relative_path(raw, role):
    if not isinstance(raw, str) or not raw or os.path.isabs(raw):
        sys.exit(f"m8shift-runtime: persisted listener {role} path is invalid")
    normalized = os.path.normpath(raw)
    if normalized == ".." or normalized.startswith(".." + os.sep):
        sys.exit(f"m8shift-runtime: persisted listener {role} path escapes the relay root")
    absolute = os.path.abspath(os.path.join(HERE, normalized))
    if not _path_is_within(absolute, HERE):
        sys.exit(f"m8shift-runtime: persisted listener {role} path escapes the relay root")
    return absolute


def verify_listener_plan_identity(identity, schema, role):
    if not isinstance(identity, dict) or identity.get("schema") != schema:
        sys.exit(
            "m8shift-runtime: persisted listener plan lacks versioned identity "
            f"for {role}; run a new explicit listener start with the original options")
    digest = identity.get("sha256")
    if not isinstance(digest, str) or not LISTENER_SHA256_RE.fullmatch(digest):
        sys.exit(f"m8shift-runtime: persisted listener {role} digest is invalid")
    absolute = listener_restore_relative_path(identity.get("path"), role)
    current = listener_file_identity(absolute, schema, role)
    if current["path"] != identity["path"] or current["sha256"] != digest:
        sys.exit(
            f"m8shift-runtime: listener {role} identity changed since the persisted "
            "plan; replay refused before mutation — run a new explicit listener "
            "start to validate the replacement")
    return absolute


def read_listener_restore_plan(agent):
    path = listener_paths(agent)["plan"]
    try:
        info = os.lstat(path)
    except FileNotFoundError:
        sys.exit(f"m8shift-runtime: no persisted listener plan for {agent!r}")
    except OSError as exc:
        sys.exit("m8shift-runtime: cannot inspect persisted listener plan "
                 f"({exc.__class__.__name__})")
    if stat.S_ISLNK(info.st_mode) or not stat.S_ISREG(info.st_mode):
        sys.exit("m8shift-runtime: persisted listener plan must be a regular non-symlink file")
    plan, error = read_json_diagnostic(path, {})
    if error or not isinstance(plan, dict):
        sys.exit("m8shift-runtime: persisted listener plan is unreadable or malformed")
    if plan.get("schema") != LISTENER_PLAN_SCHEMA or plan.get("agent") != agent:
        sys.exit("m8shift-runtime: persisted listener plan schema or agent does not match")
    profile = plan.get("profile")
    if not isinstance(profile, dict) or profile.get("schema") != LISTENER_PROFILE_SCHEMA:
        sys.exit("m8shift-runtime: persisted listener plan profile is invalid")
    if plan.get("backend_requested") not in LISTENER_BACKENDS:
        sys.exit("m8shift-runtime: persisted listener requested backend is invalid")
    if plan.get("backend") not in ("local",) + LISTENER_SERVICE_BACKENDS:
        sys.exit("m8shift-runtime: persisted listener effective backend is invalid")
    backend_identity = plan.get("backend_identity")
    if (not isinstance(backend_identity, dict)
            or backend_identity.get("schema") != LISTENER_BACKEND_IDENTITY_SCHEMA):
        sys.exit(
            "m8shift-runtime: persisted listener plan lacks versioned backend facts; "
            "run a new explicit listener start with the original options")
    numeric = (
        ("poll_interval_seconds", (int, float), lambda value: math.isfinite(value) and value > 0),
        ("max_ticks", (int,), lambda value: value >= 0),
        ("max_retries", (int,), lambda value: value >= 1),
        ("max_backoff_seconds", (int,), lambda value: value >= 1),
    )
    for key, kinds, valid in numeric:
        value = plan.get(key)
        if isinstance(value, bool) or not isinstance(value, kinds) or not valid(value):
            sys.exit(f"m8shift-runtime: persisted listener {key} is invalid")
    if not isinstance(plan.get("foreground"), bool) or not isinstance(
            plan.get("notify_only"), bool):
        sys.exit("m8shift-runtime: persisted listener launch mode is incomplete")
    return plan


def apply_listener_restore_plan(args, agent, plan):
    conflicting = []
    for supplied, label in (
            (bool(args.cmd_file), "--cmd-file"),
            (bool(args.provider), "--provider"),
            (bool(args.notify_only), "--notify-only"),
            (bool(args.foreground), "--foreground"),
            (bool(args.runner), "--runner"),
            (args.backend is not None, "--backend"),
            (args.poll_interval is not None, "--poll-interval"),
            (args.max_ticks is not None, "--max-ticks"),
            (args.max_retries is not None, "--max-retries"),
            (args.max_backoff is not None, "--max-backoff"),
            (bool(args.service_payload), "--service-payload"),
            (bool(args.workspace_root_snapshot), "--workspace-root-snapshot")):
        if supplied:
            conflicting.append(label)
    if conflicting:
        sys.exit("m8shift-runtime: --from-plan restores launch configuration and "
                 "cannot be combined with " + ", ".join(conflicting))

    runner_identity = plan.get("runner_identity")
    runner_path = verify_listener_plan_identity(
        runner_identity, LISTENER_EXECUTABLE_IDENTITY_SCHEMA, "runner executable")
    if plan.get("runner") != runner_identity.get("path"):
        sys.exit("m8shift-runtime: persisted listener runner path contradicts its identity")

    profile_identity = plan.get("profile_identity")
    if (not isinstance(profile_identity, dict)
            or profile_identity.get("schema") != LISTENER_PROFILE_IDENTITY_SCHEMA
            or not isinstance(profile_identity.get("sha256"), str)
            or not LISTENER_SHA256_RE.fullmatch(profile_identity.get("sha256", ""))):
        sys.exit(
            "m8shift-runtime: persisted listener plan lacks versioned identity for "
            "profile; run a new explicit listener start with the original options")
    source_kind = profile_identity.get("source_kind")
    if source_kind == "cmd_file":
        args.cmd_file = verify_listener_plan_identity(
            profile_identity, LISTENER_PROFILE_IDENTITY_SCHEMA, "profile")
        args.provider = False
        args.notify_only = False
    elif source_kind == "provider_registry":
        provider_path = verify_listener_plan_identity(
            profile_identity, LISTENER_PROFILE_IDENTITY_SCHEMA, "provider registry")
        if provider_path != os.path.abspath(PROVIDERS):
            sys.exit("m8shift-runtime: persisted provider registry path is not canonical")
        args.cmd_file = ""
        args.provider = True
        args.notify_only = False
    elif source_kind == "notify_only":
        if profile_identity.get("path") != "":
            sys.exit("m8shift-runtime: persisted notify-only profile identity is invalid")
        expected = hashlib.sha256(
            canonical_json_bytes(plan["profile"])).hexdigest()
        if expected != profile_identity["sha256"]:
            sys.exit("m8shift-runtime: persisted notify-only profile identity changed")
        args.cmd_file = ""
        args.provider = False
        args.notify_only = True
    else:
        sys.exit("m8shift-runtime: persisted listener profile source kind is invalid")

    args.backend = plan["backend_requested"]
    args.poll_interval = plan["poll_interval_seconds"]
    args.max_ticks = plan["max_ticks"]
    args.max_retries = plan["max_retries"]
    args.max_backoff = plan["max_backoff_seconds"]
    args.foreground = plan["foreground"]
    args.runner = runner_path
    return runner_path


def validate_listener_restore_candidate(saved, candidate):
    exact_keys = (
        "agent", "backend", "backend_requested", "backend_identity", "mode",
        "foreground", "notify_only", "profile", "profile_identity", "runner",
        "runner_identity", "poll_interval_seconds", "max_ticks", "max_retries",
        "max_backoff_seconds", "project_root", "root_provenance", "relay_root",
        "relay_root_provenance", "workspace_root", "workspace_root_provenance",
        "profile_root", "protocol_root", "runtime_root", "runner_root",
        "roots_consistent",
    )
    changed = [key for key in exact_keys if saved.get(key) != candidate.get(key)]
    if changed:
        sys.exit(
            "m8shift-runtime: persisted listener plan no longer matches validated "
            "profile, roots, backend facts, or launch policy (%s); replay refused "
            "before mutation — run a new explicit listener start" % ", ".join(changed))


def should_reap_after_failed_start(observed, died_on_its_own):
    """#370 — whether a start that could not observe its lane must kill the pid.

    Never when our own wait loop watched the process die: the OS may have handed
    that number to something else in the meantime, and the signal would land on a
    stranger. Only a process still alive and still unobservable is ours to reap."""
    if observed:
        return False
    return not died_on_its_own


def ephemeral_worktree_root(path):
    """#283 — the linked git worktree a path sits in, or "" when it sits in none.

    A lane pinned to a worktree destroys itself later: `git worktree prune` and
    cleanup scripts remove them as routine hygiene, and the listener dies at its
    next tick. One lane sat HALTED for seven days and twenty hours for exactly
    this, and nothing warned at the moment the choice was made -- which is the only
    moment the choice can still be changed.

    The signature is precise: a linked worktree's `.git` is a FILE containing
    `gitdir: <...>/worktrees/<name>`, where the main working tree's `.git` is a
    directory. Anything else -- no `.git`, an unreadable one, a plain repository --
    is not a worktree and must not be reported as one."""
    current = os.path.realpath(path)
    if not os.path.isdir(current):
        current = os.path.dirname(current)
    while current and current != os.path.dirname(current):
        marker = os.path.join(current, ".git")
        if os.path.isdir(marker):
            return ""  # main working tree reached first: not a worktree
        if os.path.isfile(marker):
            try:
                with open(marker, encoding="utf-8") as fh:
                    body = fh.read(4096).strip()
            except OSError:
                return ""
            if body.startswith("gitdir:") and "/worktrees/" in body.replace(os.sep, "/"):
                return current
            return ""
        current = os.path.dirname(current)
    return ""


def cmd_listener_start(args):
    restore_plan = None
    agent = validate_listener_agent(args.agent)
    if getattr(args, "from_plan", False):
        restore_plan = read_listener_restore_plan(agent)
        apply_listener_restore_plan(args, agent, restore_plan)
    else:
        if args.backend is None:
            args.backend = "auto"
        if args.poll_interval is None:
            args.poll_interval = LISTENER_DEFAULT_POLL_S
        if args.max_ticks is None:
            args.max_ticks = 0
        if args.max_retries is None:
            args.max_retries = LISTENER_DEFAULT_MAX_RETRIES
        if args.max_backoff is None:
            args.max_backoff = LISTENER_MAX_BACKOFF_S
    # Codex PR-B review M3: float("nan")/float("inf") passed the <=0 check and
    # crashed int() deep inside supervision — validate finiteness up front.
    _poll = getattr(args, "poll_interval", None)
    if _poll is not None and (isinstance(_poll, bool)
                              or not isinstance(_poll, (int, float))
                              or not math.isfinite(_poll) or _poll <= 0):
        sys.exit("m8shift-runtime: --poll-interval must be a finite number > 0.")
    if args.poll_interval <= 0:
        sys.exit("m8shift-runtime: --poll-interval must be > 0 (fractional seconds allowed)")
    if args.max_ticks < 0:
        sys.exit("m8shift-runtime: --max-ticks must be >= 0")
    if args.max_retries < 1:
        sys.exit("m8shift-runtime: --max-retries must be >= 1")
    if args.max_backoff < 1:
        sys.exit("m8shift-runtime: --max-backoff must be >= 1")
    facts = listener_backend_probe()
    backend, fallback_reason = select_listener_backend(args.backend, facts)
    profile = load_listener_profile(args, agent)
    runner_path = os.path.abspath(args.runner) if args.runner else DEFAULT_RUNNER_PATH
    listener_root_metadata(profile, runner_path)
    if profile["start_on_idle"]:
        # RFC 047 at-most-one-starter: refusing here (not just warning) keeps two
        # IDLE starters from ever racing the first turn. Doctor also reports the
        # misconfiguration as listener.multiple_starters.
        others = sorted(a for a in listener_starters() if a != agent)
        if others:
            sys.exit("m8shift-runtime: at most one agent may start from IDLE (RFC 047): "
                     f"{agent!r} requests start_on_idle=true but "
                     f"{', '.join(repr(a) for a in others)} is already configured as the "
                     "starter — leave only one starter profile")
    if args.dry_run:
        # Validation-only: do not execute even the runner handshake. The plan
        # records that omission and writes NO pid, state, log, or service file.
        plan = build_listener_plan(
            agent, profile, runner_path, args, backend, fallback_reason, facts)
        if restore_plan is not None:
            validate_listener_restore_candidate(restore_plan, plan)
        print(json.dumps({"dry_run": True,
                          "restored_from_plan": restore_plan is not None,
                          "plan": plan},
                         ensure_ascii=False, sort_keys=True, indent=2))
        return 0
    # Compatibility is a strict preflight for every executable mode, including
    # notify-only. It runs before pid repair, service installation, state
    # creation, or any listener/provider launch.
    require_runner_handshake(runner_path)
    persisted_plan = build_listener_plan(
        agent, profile, runner_path, args, backend, fallback_reason, facts)
    if restore_plan is not None:
        validate_listener_restore_candidate(restore_plan, persisted_plan)
    persisted_plan["runner_handshake"] = {
        "status": "compatible",
        "reason": "validated_before_install",
    }
    supervised = os.environ.get(LISTENER_DETACHED_ENV) == "1" or args.service_payload
    # A detached/service child must not overwrite the parent operator plan with
    # its internal foreground/local payload. Replay likewise preserves the exact
    # validated plan it consumed.
    if fallback_reason:
        # RFC 047: the fallback must be VISIBLE — never silently downgrade.
        print(f"backend {args.backend} → local: {fallback_reason}")
    # #283: refuse at ARMING time, the only moment the choice can still change.
    # The halt itself always behaved correctly -- failed closed, ran nothing, wrote
    # the reason -- but it arrived a week later, on a lane that had already stopped
    # answering. A worktree is temporary by construction; pinning a long-lived
    # service to one builds a lane that destroys itself.
    resolved_runner = os.path.realpath(runner_path) if runner_path else ""
    if resolved_runner and not getattr(args, "allow_ephemeral_runner", False):
        worktree = ephemeral_worktree_root(resolved_runner)
        if worktree:
            sys.exit(
                f"m8shift-runtime: the runner {resolved_runner} lives inside the git "
                f"worktree {worktree}, which routine cleanup (`git worktree prune`) "
                "removes; the lane would die at its next tick, silently, hours or "
                "days later. Point --runner at a path outside any worktree, or pass "
                "--allow-ephemeral-runner to accept a lane with a known expiry.")
    return _run_listener_start_transaction(
        args, agent, restore_plan, supervised, profile, persisted_plan,
        runner_path, backend, facts)


def _run_listener_start_transaction(args, agent, restore_plan, supervised, profile,
                                    persisted_plan, runner_path, backend, facts):
    with listener_start_transaction(agent, enabled=not supervised):
        outcome = _run_listener_start_locked(
            args, agent, restore_plan, supervised, profile, persisted_plan,
            runner_path, backend, facts)
    # A foreground listener must release startup ownership before its lifetime loop.
    return outcome() if callable(outcome) else outcome


def _run_listener_start_locked(args, agent, restore_plan, supervised, profile,
                               persisted_plan, runner_path, backend, facts):
    if not supervised:
        exists, pid = read_listener_pid(agent)
        # #370: restored after an adversarial review showed the removal was wrong.
        # The guard just below reads the PID FILE, so deleting that file -- by a
        # cleanup script, or by `status --repair` on a file wrongly judged stale --
        # lets a second lane start for the same agent. This one reads the PROCESS
        # TABLE and catches exactly that case. They are not two recognitions of one
        # condition: they read different evidence and cover different failures, so
        # this runs only when the pid file has nothing live to say.
        if not (exists and pid and listener_pid_alive(pid)) \
                and not getattr(args, "restart", False) \
                and not getattr(args, "force", False) \
                and not getattr(args, "dry_run", False):
            rivals = [e for e in (listener_process_census() or [])
                      if e["scope"] == "this_relay" and e["agent"] == agent
                      and e["pid"] != os.getpid()]
            if rivals:
                pids = ", ".join(str(e["pid"]) for e in rivals)
                sys.exit(f"m8shift-runtime: agent {agent!r} already has a listener "
                         f"process on this relay (pid {pids}) even though no live pid "
                         "file names it; use --restart to replace it, --force to run "
                         "a second one deliberately, or `listener list` to see every "
                         "lane.")
        if exists and pid and listener_pid_alive(pid):
            if not args.restart:
                sys.exit(f"m8shift-runtime: listener for {agent!r} is already running "
                         f"(pid {pid}); stop it first or rerun with --restart")
            if not listener_terminate_group(pid, 10.0):
                sys.exit(f"m8shift-runtime: could not stop the running listener (pid {pid}) for --restart")
            remove_listener_pid(agent)
            print(f"replaced running listener for {agent} (pid {pid}).")
        elif exists:
            shown = pid if pid is not None else "invalid"
            print(f"stale listener pid file for {agent} (pid {shown} is not alive) — repairing before start.")
            remove_listener_pid(agent)
        if args.restart:
            # --restart is the explicit operator act that clears a persisted halt.
            write_listener_state(agent, phase="polling", consecutive_failures=0,
                                 last_run_id="", last_classification="", reason="",
                                 start_on_idle=profile["start_on_idle"],
                                 notify_only=getattr(args, "notify_only", False),
                                 review_delivery=profile.get("review_delivery", "none"))
    if restore_plan is None and not supervised:
        # A refused attempt against a live lane must not replace its last valid
        # restart contract. Persist only after lifecycle preflight succeeds.
        write_json_atomic(listener_paths(agent)["plan"], persisted_plan)
    if args.foreground:
        # The loop always records its own pid: for a local detach this is the same
        # value the parent already wrote; for an OS-service payload there IS no
        # parent, so this write is the only source of pid truth for status/stop.
        generation = (os.environ.get(LISTENER_GENERATION_ENV, "")
                      or uuid.uuid4().hex)
        write_listener_pid(agent, os.getpid(), generation)
        return lambda: run_listener_loop(
            agent, profile, runner_path,
            poll=args.poll_interval, max_ticks=args.max_ticks,
            max_retries=args.max_retries, max_backoff=args.max_backoff,
            owns_log=supervised, notify_only=getattr(args, "notify_only", False),
            generation=generation)
    paths = listener_paths(agent)
    if backend in LISTENER_SERVICE_BACKENDS:
        # OS service lifecycle (RFC 047 Phase D): generate the definition under
        # .m8shift/runtime/listeners/, then drive the service manager with the
        # plan's explicit argv steps. The payload is the SAME foreground loop.
        plan = backend_install_plan(backend, agent, args, runner_path, profile)
        rc = install_service_backend(agent, plan, facts)
        if rc != 0:
            return rc
        print(f"✓ listener installed for {agent} (backend {backend}, service {plan['label']})")
        print(f"  service: {os.path.relpath(plan['service_file'], HERE)}")
        print(f"  log:     {os.path.relpath(paths['log'], HERE)}")
        print(f"  state:   {os.path.relpath(paths['state'], HERE)}")
        return 0
    pid, spawned_identity = spawn_detached_listener(
        args, agent, runner_path, backend, profile)
    # #370: the detached child writes the state file, so this command used to
    # report success roughly a second before the lane it started was observable.
    # A caller reading the state immediately was racing it -- measured at rc 0 in
    # 0.48s with the file appearing ~1s later. Announcing an intention as an
    # outcome is the defect this project keeps removing elsewhere, so wait,
    # bounded, and say plainly when the lane does not appear.
    observed = False
    died_on_its_own = False
    observe_timeout = listener_start_observe_timeout(restore_plan is not None)
    deadline = time.monotonic() + observe_timeout
    while time.monotonic() < deadline:
        if os.path.exists(paths["state"]):
            observed = True
            break
        if not listener_pid_alive(pid):
            # It died by itself. Killing this pid now would be killing whatever
            # the OS has since given the number to, not our child.
            died_on_its_own = True
            break
        time.sleep(0.05)
    if not observed:
        # Returning a failure while the launched process survives manufactures the
        # duplicate this command exists to prevent: the caller retries, and the
        # first process eventually writes its state. Either the lane is up and we
        # say so, or it is stopped and we say that.
        if not should_reap_after_failed_start(observed, died_on_its_own):
            remove_listener_pid(agent)
            print(f"m8shift-runtime: listener for {agent} (pid {pid}) exited before it "
                  "could record any state; nothing is left running — check "
                  "`listener logs`.", file=sys.stderr)
            return 1
        reaped = listener_terminate_group(
            pid, getattr(args, "grace", 10.0),
            expected_identity=spawned_identity)
        if not reaped and not listener_pid_alive(pid):
            # Gone is reaped. Reporting "a lane may be running unmanaged" for a pid
            # that is demonstrably dead announces a worse situation than the real
            # one, and sends an operator hunting a process that does not exist.
            reaped = True
        if reaped:
            remove_listener_pid(agent)
        print(f"m8shift-runtime: listener for {agent} was launched (pid {pid}) but its "
              f"state did not appear within {observe_timeout:g}s; "
              + ("the process was stopped so no unmanaged lane is left behind"
                 if reaped else
                 f"AND pid {pid} could not be stopped — a lane may be running "
                 "unmanaged; stop it by pid before retrying")
              + " — check `listener logs`.", file=sys.stderr)
        return 1
    print(f"✓ listener started for {agent} (pid {pid}, backend {backend}, detached)")
    print(f"  log:   {os.path.relpath(paths['log'], HERE)}")
    print(f"  state: {os.path.relpath(paths['state'], HERE)}")
    return 0


def cmd_listener_stop(args):
    if args.grace < 0:
        sys.exit("m8shift-runtime: --grace must be >= 0")
    # #370: --all and --pid reach lanes the pid file cannot. `stop --agent X`
    # terminates exactly the one pid recorded, so a second listener for the same
    # agent survives it and stays invisible; that behaviour is deliberately
    # UNCHANGED so the difference stays observable.
    if not args.agent and not getattr(args, "all", False) and not getattr(args, "pid", None):
        sys.exit("m8shift-runtime: listener stop needs --agent, --all or --pid")
    if getattr(args, "all", False) or getattr(args, "pid", None):
        census = listener_process_census()
        if census is None:
            sys.exit("m8shift-runtime: this host exposes no argv census; "
                     "--all and --pid cannot enumerate lanes")
        census_degraded = bool(getattr(census, "degraded", False))
        if census_degraded and getattr(args, "all", False):
            print("m8shift-runtime: argv census is DEGRADED because `ps -axww` "
                  "failed and the fallback may truncate lane identity; stop --all "
                  "will stop every resolved local lane but cannot certify this "
                  "relay clean", file=sys.stderr)
        local = [e for e in census if e["scope"] == "this_relay"]
        if getattr(args, "pid", None):
            targets = [e for e in local if e["pid"] == args.pid]
            if not targets:
                foreign = [e for e in census if e["pid"] == args.pid]
                if foreign:
                    sys.exit(f"m8shift-runtime: pid {args.pid} serves "
                             f"{foreign[0]['root'] or 'an unresolvable root'}, not this "
                             "relay; refusing to stop another instance's lane")
                sys.exit(f"m8shift-runtime: no listener pid {args.pid} on this relay")
        else:
            targets = local
        unresolved = [e for e in census if e["scope"] == "unresolvable"]
        if unresolved and not getattr(args, "pid", None):
            # Silence here is the worst outcome: the operator believes the relay is
            # clean while a lane it could not place keeps taking turns. Refusing to
            # kill an unidentified process is right; refusing quietly is not.
            print(f"m8shift-runtime: {len(unresolved)} listener process(es) could not "
                  "be placed on any relay and were NOT stopped — this relay may not "
                  "be clean:", file=sys.stderr)
            for entry in unresolved:
                print(f"  pid {entry['pid']}  agent {entry['agent'] or '?'}  "
                      f"({entry['reason'] or 'unknown'}) — inspect it, then "
                      f"`listener stop --pid {entry['pid']}` if it is yours",
                      file=sys.stderr)
        # rc stays 0 when every RESOLVED target on this relay was stopped under a
        # complete census. The command's authority is this relay, and a third-party
        # process nobody can place must not poison a deploy loop that waits for rc
        # 0. The warning is on stderr, where it is read, not in the exit status,
        # where it blocks. A degraded census is different: its missing identity may
        # belong to this relay, so --all must not certify the cleanup with rc 0.
        if not targets:
            print("no listener process on this relay (nothing to stop).")
            return 1 if census_degraded and getattr(args, "all", False) else 0
        rc = 0
        for entry in targets:
            if listener_terminate_group(entry["pid"], args.grace):
                print(f"✓ listener stopped (pid {entry['pid']}, agent "
                      f"{entry['agent'] or '?'}).")
            else:
                print(f"m8shift-runtime: listener pid {entry['pid']} did not die "
                      "after TERM/KILL", file=sys.stderr)
                rc = 1
        if census_degraded and getattr(args, "all", False):
            rc = 1
        return rc
    agent = validate_listener_agent(args.agent)
    rc = 0
    exists, pid = read_listener_pid(agent)
    if not exists:
        print(f"no listener pid file for {agent} (nothing to stop).")
    elif pid is None:
        remove_listener_pid(agent)
        print(f"removed malformed listener pid file for {agent}.")
    elif not listener_pid_alive(pid):
        remove_listener_pid(agent)
        print(f"stale listener pid file removed for {agent} (pid {pid} was already dead).")
    elif not listener_terminate_group(pid, args.grace):
        print(f"m8shift-runtime: listener pid {pid} did not die after TERM/KILL; "
              "pid file kept for inspection", file=sys.stderr)
        rc = 1
    else:
        remove_listener_pid(agent)  # only after confirmed death
        print(f"✓ listener stopped for {agent} (pid {pid}, process group terminated).")
    # RFC 047 Phase D: stop also tears down an installed OS-service definition —
    # generated files under .m8shift/runtime/listeners/ are removed by stop, even
    # when the process/pid side had nothing left to kill.
    record = read_listener_backend_record(agent)
    if record:
        uninstall_service_backend(agent, record)
        print(f"✓ removed {record.get('backend', 'service')} definition for {agent} "
              f"({record.get('service_file', '') or record.get('label', '')}).")
    return rc


def _listener_row_root(argv):
    """Best-effort relay root for one `listener start` argv.

    The agent name is the most legible thing on a `ps` line and the least
    decisive: five listener processes on one machine were read as competing on one
    relay when not one of them watched it. What determines the relay served is the
    root buried in --project-root, --cmd-file or --runner. Returns "" when none of
    them is present, which is itself reportable -- unresolvable is not local."""
    for index, item in enumerate(argv):
        if item == "--project-root" and index + 1 < len(argv):
            return os.path.realpath(argv[index + 1])
        if item.startswith("--project-root="):
            return os.path.realpath(item.split("=", 1)[1])
    saw_relative = False
    for flag in ("--cmd-file", "--runner"):
        for index, item in enumerate(argv):
            value = ""
            if item == flag and index + 1 < len(argv):
                value = argv[index + 1]
            elif item.startswith(flag + "="):
                value = item.split("=", 1)[1]
            if not value:
                continue
            if not os.path.isabs(value):
                # `ps` gives no cwd, so a relative path cannot be resolved from
                # here. That is a distinct cause from "no root argument at all"
                # and must not share its label.
                saw_relative = True
                continue
            # <root>/examples/headless_runner.py, <root>/.m8shift/providers/x.json
            path = os.path.dirname(os.path.realpath(value))
            while path and path != os.path.dirname(path):
                if os.path.isfile(os.path.join(path, "M8SHIFT.md")):
                    return os.path.realpath(path)
                path = os.path.dirname(path)
            saw_relative = True  # an absolute path that resolves to no relay
    return "relative" if saw_relative else ""


def _listener_row_agent(argv):
    for index, item in enumerate(argv):
        if item == "--agent" and index + 1 < len(argv):
            return argv[index + 1]
        if item.startswith("--agent="):
            return item.split("=", 1)[1]
    return ""


def listener_process_census(rows=None):
    """#370 — every `listener start` process on this host, classified BY THE RELAY
    IT POLLS rather than by the agent name it advertises.

    Returns None when the host cannot expose an argv census (the same contract as
    fleet_upgrade_process_rows, which this reuses rather than duplicating: two
    recognitions of one signature diverge)."""
    rows = fleet_upgrade_process_rows() if rows is None else rows
    if rows is None:
        return None
    census_degraded = bool(getattr(rows, "degraded", False))
    degradation_reason = getattr(rows, "degradation_reason", "")
    here = os.path.realpath(HERE)
    census = []
    for row in rows:
        argv = row.get("argv") or []
        if not any(str(a).endswith("m8shift-runtime.py") for a in argv):
            continue
        if "listener" not in argv or "start" not in argv:
            continue
        root = _listener_row_root(argv)
        reason = ""
        if root == "relative":
            root, scope = "", "unresolvable"
            reason = "root_path_not_absolute_or_no_relay_above_it"
        elif not root:
            scope = "unresolvable"
            # A truncated `ps` line loses --runner entirely and looks exactly like
            # a command that never carried a root. Distinguishing them matters:
            # one is a lane we cannot place, the other may be a lane on THIS relay
            # that stop --all would skip.
            reason = "no_root_argument"
        elif root == here:
            scope = "this_relay"
        else:
            scope = "other_relay"
        census.append({"pid": row.get("pid"), "agent": _listener_row_agent(argv),
                       "root": root, "scope": scope, "reason": reason})
    return ProcessCensusRows(
        census, degraded=census_degraded,
        degradation_reason=degradation_reason)


def cmd_listener_list(args):
    """#370 — enumerate every lane, including ones this instance did not start.

    `listener status --agent X` reads one state file and one pid file, so a second
    listener for the same agent is invisible to it and survives `stop --agent X`.
    This walks the process table instead, so a duplicate that never wrote a state
    file is still found."""
    census = listener_process_census()
    session = current_relay_session()
    if census is None:
        print("listener list: this host exposes no argv census; "
              "running lanes cannot be enumerated (state files only).")
    elif (getattr(census, "degraded", False)
          and not getattr(args, "json", False)):
        print("listener list: argv census is DEGRADED; `ps -axww` failed and "
              "fallback output may have truncated lane identity.")
    rows = []
    for entry in sorted(census or [], key=lambda e: (e["scope"], e["agent"], e["pid"] or 0)):
        rows.append(entry)
    states = []
    if os.path.isdir(LISTENERS_DIR):
        for name in sorted(os.listdir(LISTENERS_DIR)):
            if not name.endswith(".json") or name.endswith(".plan.json"):
                continue
            doc, err = read_json_diagnostic(os.path.join(LISTENERS_DIR, name), {})
            if err or not isinstance(doc, dict):
                continue
            states.append(doc)
    if getattr(args, "json", False):
        print(json.dumps({"schema": "m8shift.listener.list.v1",
                          "relay_root": os.path.realpath(HERE),
                          "relay_session": session,
                          "census_available": census is not None,
                          "census_degraded": bool(
                              getattr(census, "degraded", False)),
                          "census_degradation_reason": str(
                              getattr(census, "degradation_reason", "")),
                          "processes": rows, "states": states,
                          "tombstones": [
                              {"agent": str(d.get("agent", "")),
                               "updated_at": d.get("updated_at", ""),
                               "session": str(d.get("session", "") or ""),
                               "process_pid": d.get("process_pid")}
                              for d in states
                              if str(d.get("agent", "")) and str(d.get("agent", "")) not in
                              {e["agent"] for e in rows if e["scope"] == "this_relay"}]},
                         indent=2, sort_keys=True))
        return 0
    local = [r for r in rows if r["scope"] == "this_relay"]
    print(f"relay {os.path.realpath(HERE)} (session {session or 'unknown'})")
    print(f"  running lanes on THIS relay: {len(local)}")
    for entry in local:
        print(f"    pid {entry['pid']}  agent {entry['agent'] or '?'}")
    elsewhere = [r for r in rows if r["scope"] != "this_relay"]
    if elsewhere:
        print(f"  listener processes serving ANOTHER relay or unresolvable: {len(elsewhere)}")
        for entry in elsewhere:
            where = entry["root"] or "root unresolvable from argv"
            print(f"    pid {entry['pid']}  agent {entry['agent'] or '?'}  -> {where}")
        print("  these are not this relay's lanes; stopping them would touch "
              "another instance's work.")
    # The process table is amnesiac: a lane killed by SIGKILL or the OOM killer
    # leaves it instantly and without trace. Its state file is the tombstone -- the
    # only evidence that a lane ran here and did not stop cleanly. A census alone
    # would report a clean relay over the remains of a violent death.
    live_agents = {entry["agent"] for entry in local}
    tombstones = []
    for doc in states:
        name = str(doc.get("agent", ""))
        if not name or name in live_agents:
            continue
        recorded = str(doc.get("session", "") or "")
        tombstones.append((name, doc.get("updated_at", "?"), recorded,
                           doc.get("process_pid")))
    if tombstones:
        print(f"  state without a live process: {len(tombstones)}")
        for name, seen, recorded, recorded_pid in sorted(tombstones):
            if not recorded and recorded_pid is None:
                why = "no session and no pid recorded — unattributable"
            elif recorded and session and recorded != session:
                why = f"recorded session {recorded} is not this relay's"
            else:
                why = "the process is gone; it did not stop cleanly or was reaped"
            print(f"    agent {name}  last seen {seen}  ({why})")
    duplicates = {}
    for entry in local:
        duplicates.setdefault(entry["agent"], []).append(entry["pid"])
    for agent, pids in sorted(duplicates.items()):
        if len(pids) > 1:
            print(f"  DUPLICATE: agent {agent!r} has {len(pids)} lanes on this relay "
                  f"(pids {', '.join(str(p) for p in pids)}); "
                  "`listener stop --agent` reaches only the recorded one.")
    return 0


def cmd_listener_status(args):
    agent = validate_listener_agent(args.agent)
    paths = listener_paths(agent)
    exists, pid, pid_generation = read_listener_identity(agent)
    alive = bool(pid) and listener_pid_alive(pid)
    if not exists:
        pid_status = "dead"
    elif alive:
        pid_status = "alive"
    else:
        pid_status = "stale"
    doc, state_err = read_json_diagnostic(paths["state"], {})
    doc = doc if isinstance(doc, dict) else {}
    phase = doc.get("phase") if doc.get("phase") in LISTENER_PHASES else ""
    generation_matches = load_core().listener_generation_matches(
        alive, pid_generation, doc, pid)
    row = load_core().listener_snapshot(
        "", "", {
            "pid_status": pid_status, "process_resident": alive,
            "sidecar_valid": bool(doc) and not state_err,
            "generation_matches": generation_matches, "phase": phase,
            "notify_only": bool(doc.get("notify_only")),
            "reason": doc.get("reason", ""),
        }, {}, {}, now_utc=dt.datetime.now(dt.timezone.utc))
    halted = bool(doc) and not state_err and phase == "halted"
    repaired = False
    if args.repair and pid_status == "stale":
        repaired = remove_listener_pid(agent)
        if repaired:
            pid_status = "dead"
    status_label = row["lifecycle"]
    fails = doc.get("consecutive_failures")
    fails = fails if isinstance(fails, int) and fails >= 0 else 0
    # RFC 047 Phase D visibility: when an OS-service backend is installed, status
    # names it and reports the (read-only queried) service state.
    record = read_listener_backend_record(agent)
    backend = record.get("backend", "") if record else "local"
    service_state = backend_service_state(record) if record else ""
    backend_configured = bool(record) or bool(doc)
    # A resident foreground/local process says nothing about what happens when its
    # parent exits. Only an installed lifecycle backend carries that guarantee.
    survives_parent_exit = bool(record)
    notify_only = bool(doc.get("notify_only"))
    can_invoke_agent = row["coverage"] == "invoker"
    can_notify = row["coverage"] == "notifier"
    last_successful_run = doc.get("last_successful_run", "")
    review_delivery = doc.get("review_delivery", "none")
    review_pending = False
    if review_delivery == "artifact":
        snapshot = read_relay_lock_fields(include_text=True)
        if snapshot is not None:
            review_pending = review_delivery_pending_for(
                agent, doc.get("last_run_id", ""),
                doc.get("last_classification", ""), *snapshot)
    plan_doc, plan_err = read_json_diagnostic(paths["plan"], {})
    if plan_err or not isinstance(plan_doc, dict):
        plan_doc = {}
    # #370: a lane that cannot name the relay it serves, or names another one, is
    # not healthy -- it is unattributable or orphaned. Reported, never migrated
    # away: a state file rewritten to look current would hide exactly the case
    # that took two days to notice.
    recorded_session = str(doc.get("session", "") or "")
    relay_session = current_relay_session()
    if doc and not state_err and "process_pid" not in doc:
        attribution = "unattributable"
    elif doc and not state_err and recorded_session and relay_session \
            and recorded_session != relay_session:
        attribution = "orphaned"
    elif doc and not state_err and not recorded_session:
        attribution = "unattributable"
    else:
        attribution = "current" if doc and not state_err else ""
    payload = {
        "agent": agent,
        "status": status_label,
        "attribution": attribution,
        "recorded_session": recorded_session,
        "relay_session": relay_session,
        "started_at": doc.get("started_at", ""),
        "pid": pid,
        "pid_status": pid_status,
        "process_resident": alive,
        "phase": phase,
        "halted": halted,
        "backend": backend,
        "service_state": service_state,
        "service_label": record.get("label", "") if record else "",
        "service_file": record.get("service_file", "") if record else "",
        "service_error": record.get("last_error", "") if record else "",
        "backend_configured": backend_configured,
        "survives_parent_exit": survives_parent_exit,
        "can_invoke_agent": can_invoke_agent,
        "can_notify": can_notify,
        "notify_only": notify_only,
        "review_delivery": review_delivery,
        "review_delivery_pending": review_pending,
        "coverage": row["coverage"],
        "attention": row["attention"],
        "cause": row.get("cause", ""),
        "last_successful_run": last_successful_run,
        "consecutive_failures": fails,
        "last_run_id": doc.get("last_run_id", ""),
        "last_classification": doc.get("last_classification", ""),
        "updated_at": doc.get("updated_at", ""),
        "reason": doc.get("reason", ""),
        "repaired": repaired,
        "pid_file": os.path.relpath(paths["pid"], HERE),
        "state_file": os.path.relpath(paths["state"], HERE),
        "log_file": os.path.relpath(paths["log"], HERE),
        "plan_file": os.path.relpath(paths["plan"], HERE),
        "project_root": plan_doc.get("project_root", HERE),
        "root_provenance": plan_doc.get("root_provenance", ROOT_PROVENANCE),
        "relay_root": plan_doc.get("relay_root", HERE),
        "relay_root_provenance": plan_doc.get("relay_root_provenance", ROOT_PROVENANCE),
        "workspace_root": plan_doc.get("workspace_root", ""),
        "workspace_root_provenance": plan_doc.get("workspace_root_provenance", ""),
        "profile_root": plan_doc.get("profile_root", ""),
        "protocol_root": plan_doc.get("protocol_root", HERE),
        "runtime_root": plan_doc.get("runtime_root", HERE),
        "runner_root": plan_doc.get("runner_root", ""),
        "roots_consistent": plan_doc.get("roots_consistent", False),
        "runtime_version": VERSION,
    }
    if args.json:
        print(json.dumps(payload, ensure_ascii=False, sort_keys=True))
        return 0
    where = f" (pid {pid}, process {'resident' if alive else 'gone'})" if exists else ""
    print(f"listener {agent}: {status_label}{where}")
    if payload["attribution"] == "orphaned":
        print(f"  ORPHANED: recorded session {payload['recorded_session']} is not "
              f"this relay's {payload['relay_session']}; this lane serves another "
              "relay and cannot advance this one.")
    elif payload["attribution"] == "unattributable":
        print("  UNATTRIBUTABLE: the state records no session"
              + ("" if "process_pid" in doc else " and no process id")
              + "; which process, if any, it describes cannot be established.")
    print(
        f"  relay root: {payload['relay_root']} "
        f"(provenance={payload['relay_root_provenance']}, "
        f"consistent={str(payload['roots_consistent']).lower()})")
    if payload["workspace_root"]:
        print(f"  workspace root: {payload['workspace_root']} "
              f"(provenance={payload['workspace_root_provenance']})")
    print(f"  capability: can_invoke_agent={str(can_invoke_agent).lower()} "
          f"can_notify={str(can_notify).lower()} "
          f"survives_parent_exit={str(survives_parent_exit).lower()} "
          f"backend_configured={str(backend_configured).lower()} "
          f"last_successful_run={last_successful_run or '-'}")
    if record:
        line = f"  backend: {backend}  service: {service_state or 'unknown'} ({record.get('label', '')})"
        print(line)
        if record.get("last_error"):
            print(f"  service error: {record['last_error']}")
    if phase:
        print(f"  phase: {phase}  consecutive_failures: {fails}")
    if doc.get("last_run_id") or doc.get("last_classification"):
        print(f"  last run: {doc.get('last_run_id') or '-'} "
              f"classification={doc.get('last_classification') or '-'} "
              f"updated={doc.get('updated_at') or '-'}")
    if review_pending:
        print("  reviewer artifact: delivered and fresh; awaiting coordinator consumption")
    if halted:
        print(f"  reason: {doc.get('reason') or 'max retries reached'}")
        print(f"  clear with: python3 m8shift-runtime.py listener start --agent {agent} --restart ...")
    if pid_status == "stale":
        print("  stale pid file — repair with `listener status --repair`, `listener stop`, "
              "or a fresh `listener start`.")
    if repaired:
        print("  ✓ stale pid file removed.")
    if args.repair and pid_status == "alive":
        print("  listener is alive; nothing to repair.")
    return 0


def cmd_listener_logs(args):
    agent = validate_listener_agent(args.agent)
    if args.tail < 1:
        sys.exit("m8shift-runtime: --tail must be >= 1")
    path = listener_paths(agent)["log"]
    try:
        with open(path, encoding="utf-8", errors="replace") as fh:
            lines = fh.read().splitlines()
    except OSError:
        sys.exit(f"m8shift-runtime: no listener log for {agent} at {os.path.relpath(path, HERE)}")
    for line in lines[-args.tail:]:
        print(line)
    return 0


# ── RFC 040 PR A — read-only usage snapshots (Phase 2 slice) ──
#
# Advisory charter (never negotiable, mirrors the listener charter): the usage
# companion OBSERVES provider session usage, it never routes and never pauses.
# PR A is strictly read-only with respect to the relay: it never writes
# M8SHIFT.md or LOCK, never calls core pause/resume/cooldown, never queues a
# cooperative WORKING_* interrupt, and never launches a provider. Adapters run
# as explicit argv arrays only (no shell strings) with a bounded timeout and a
# capped stdout; M8Shift itself never opens the network — an adapter is a local
# CLI or a local fixture/status file. Raw adapter output is never stored
# verbatim: only normalized m8shift.usage.snapshot.v1 fields plus an optional
# size-capped redacted excerpt reach the sidecars. Unknown usage is fail-open:
# status "unknown", exit 0, warning finding. Exit codes 30/40 are advisory
# automation hints, nothing more (RFC 040, "PR A scope").

USAGE_DIR = os.path.join(PROJECT_DIR, "usage")
USAGE_ADAPTERS = os.path.join(USAGE_DIR, "adapters.json")
USAGE_FIXTURES_DIR = os.path.join(USAGE_DIR, "fixtures")
USAGE_BUDGET = os.path.join(USAGE_DIR, "budget.json")            # Slice 4: opt-in, absent by default
USAGE_BUDGET_EXAMPLE = os.path.join(USAGE_DIR, "budget.example.json")
USAGE_LEDGER = os.path.join(RUNTIME_DIR, "usage.jsonl")
USAGE_ERRORS = os.path.join(RUNTIME_DIR, "usage-adapter-errors.jsonl")
USAGE_ADVISORIES_DIR = os.path.join(RUNTIME_DIR, "usage-advisories")
USAGE_ADVISORY_SCHEMA = "m8shift.usage.advisory.v1"
USAGE_ADVISORY_LATCH_SCHEMA = "m8shift.usage.advisory-latch.v1"
USAGE_ADAPTERS_SCHEMA = "m8shift.usage.adapters.v1"
USAGE_BUDGET_SCHEMA = "m8shift.usage.budget.v1"
USAGE_BUDGET_MAX_CAP = 10 ** 12             # a trillion tokens: above any real plan, below float-overflow risk
USAGE_SNAPSHOT_SCHEMA = "m8shift.usage.snapshot.v1"
USAGE_FIXTURE_SCHEMA = "m8shift.usage.fixture.v1"
# #363: mirrors the adapter's own bound. A record of what was dropped must not
# itself become unbounded input.
USAGE_MAX_DROPPED_WINDOWS = 10
USAGE_ADAPTER_KINDS = ("cli_json", "fixture", "jsonl_scan")
USAGE_PROVENANCE = ("official", "local_estimate", "proxy_reported",
                    "historical_estimate", "manual", "unknown")
USAGE_MEASUREMENT_STATES = ("measured", "degraded", "unavailable")
USAGE_MEASUREMENT_REASON_RE = re.compile(r"[a-z0-9][a-z0-9_.-]{0,79}\Z")
USAGE_SELECTION_VALUE_RE = re.compile(r"[a-z0-9][a-z0-9_.-]{0,39}\Z")
USAGE_SELECTION_METHOD_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._/-]{0,159}\Z")
USAGE_SELECTION_VERSION_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,39}\Z")
USAGE_MEASUREMENT_UNDECLARED = (
    "measurement is not declared; legacy success semantics retained"
)
USAGE_NAME_RE = re.compile(r"[a-z0-9][a-z0-9_-]{0,63}\Z")
USAGE_SHA256_RE = re.compile(r"[0-9a-f]{64}\Z")
USAGE_ADAPTER_KEYS = {"//", "name", "agent", "provider", "kind", "command",
                      "fixture_path", "scan_roots", "timeout_s", "enabled", "sha256"}
USAGE_TIMEOUT_MIN_S = 1
USAGE_TIMEOUT_MAX_S = 60
USAGE_TIMEOUT_DEFAULT_S = 10
USAGE_MAX_STDOUT_BYTES = 262144
USAGE_RAW_EXCERPT_MAX_CHARS = 240
USAGE_ERRORS_KEEP = 200
# ── RFC 040 Phase 3 Slice 2 — jsonl_scan adapter bounds ──
# The built-in `jsonl_scan` kind sums an operator's LOCAL agent-session JSONL token
# integers into rolling windows (a SPENT/reporting source: used only, limit null,
# so it can never gate — fail-open by design). Aggregate token integers ONLY; the
# parsers never read message content. These caps are enforced on every scan so a
# misconfigured root cannot walk an unbounded tree or open stale/huge files.
USAGE_SCAN_MAX_FILES = 2000                     # hard cap on *.jsonl files opened per run
USAGE_SCAN_MAX_CANDIDATES = 50000               # hard cap on *.jsonl candidates lstat'd (bounds enumeration)
USAGE_SCAN_MAX_FILE_BYTES = 64 * 1024 * 1024    # skip any single file larger than this
USAGE_SCAN_HORIZON_DAYS = 8                      # skip files whose mtime predates the widest window + margin
USAGE_SCAN_SKIP_RATIO = 0.5                     # >50% unparseable lines in a usage file => schema-drift diagnostic
USAGE_SCAN_MAX_DEPTH = 4                         # bounded search depth for a version-tolerant usage object
USAGE_SCAN_PROVIDERS = ("claude", "codex")
USAGE_SCAN_WINDOWS = (("session_5h", dt.timedelta(hours=5)),
                      ("weekly", dt.timedelta(days=7)))
# Recognized non-negative-integer token fields (Claude's four + version-tolerant
# Codex aliases). Summed per usage object; message content is never touched.
USAGE_SCAN_TOKEN_FIELDS = ("input_tokens", "output_tokens",
                           "cache_creation_input_tokens", "cache_read_input_tokens",
                           "cached_input_tokens", "reasoning_output_tokens")
USAGE_SCAN_USAGE_KEYS = ("usage", "token_usage", "tokens", "token_count")
# Content-bearing keys the version-tolerant Codex finder must NEVER recurse into:
# a usage-like object nested inside prompt/response text would otherwise leak a
# content-derived number into the aggregate (Codex PR #50 review, blocker 1).
USAGE_SCAN_CONTENT_KEYS = frozenset((
    "content", "text", "prompt", "response", "input", "output", "messages", "parts"))
USAGE_WARN_THRESHOLD_DEFAULT = 0.80
USAGE_LIMIT_THRESHOLD_DEFAULT = 1.0
USAGE_STALE_AFTER_MINUTES_DEFAULT = 30
# PR A advisory exit codes (read-only surface only; RFC 040 "PR A scope"):
# 0 ok/unknown (fail-open), 12 adapter/config error, 30 near_limit advisory,
# 40 limit_hit advisory. Precedence: 40 > 30 > 12 > 0.
USAGE_EXIT_OK = 0
USAGE_EXIT_CONFIG = 12
USAGE_EXIT_NEAR_LIMIT = 30
USAGE_EXIT_LIMIT_HIT = 40
# Redaction for the optional raw excerpt: token/key-shaped runs never reach the
# sidecars (no existing runtime redaction helper to reuse; patterns mirror the
# context companion's redact-before-store intent).
USAGE_REDACT_PATTERNS = (
    re.compile(r"(?i)\b(?:sk|rk|pk)-[A-Za-z0-9_-]{8,}"),
    re.compile(r"(?i)bearer\s+[A-Za-z0-9._~+/=-]{8,}"),
    re.compile(r"(?i)\b(?:api[_-]?key|access[_-]?key|token|secret|password|authorization|credential)\b\s*[:=]\s*\S+"),
    re.compile(r"\b[A-Za-z0-9+/_-]{32,}={0,2}\b"),
)
# ── RFC 040 PR B — guard/watch/wait/resume constants ──
USAGE_HOLD_LEGACY = os.path.join(RUNTIME_DIR, "usage-hold.json")
USAGE_HOLDS_DIR = os.path.join(RUNTIME_DIR, "usage-holds")
USAGE_HOLD_SCHEMA = "m8shift.usage.hold.v2"
USAGE_HOLD_LEGACY_SCHEMA = "m8shift.usage.hold.v1"
USAGE_HOLD_MAX_BYTES = 64 * 1024
USAGE_HOLD_SOURCE = "usage-monitor"
USAGE_CORE_TIMEOUT_S = 30
USAGE_WATCH_INTERVAL_DEFAULT_S = 60.0
USAGE_WAIT_INTERVAL_DEFAULT_S = 30.0
# PR B uses the RFC 040 GENERAL exit-code table (the PR A 0/12/30/40 advisory
# mapping applies to the five read-only commands ONLY): 0 ok, 10 near_limit
# advisory, 11 limit_hit (hold recommended/applied), 12 working-holder
# advisory, 20 unknown (fail-open), 30 adapter/config/policy error, 40
# malformed usage sidecar, 64 CLI usage error, 70 apply-time I/O failure,
# 75 wait still held. Precedence: 40 > 64 > 30 > 70 > 12 > 11 > 10 > 20 > 0.
USAGE_GUARD_EXIT_OK = 0
USAGE_GUARD_EXIT_WARN = 10
USAGE_GUARD_EXIT_HOLD = 11
USAGE_GUARD_EXIT_WORKING = 12
USAGE_GUARD_EXIT_UNKNOWN = 20
USAGE_GUARD_EXIT_ERROR = 30
USAGE_GUARD_EXIT_MALFORMED = 40
USAGE_GUARD_EXIT_USAGE = 64
USAGE_GUARD_EXIT_IO = 70
USAGE_WAIT_EXIT_STILL_HELD = 75
USAGE_GUARD_PRECEDENCE = (40, 64, 30, 70, 12, 11, 10, 20, 0)
USAGE_VERDICT_ORDER = ("limit_hit", "near_limit", "unknown", "ok")
USAGE_VERDICT_EXIT = {"limit_hit": USAGE_GUARD_EXIT_HOLD,
                      "near_limit": USAGE_GUARD_EXIT_WARN,
                      "unknown": USAGE_GUARD_EXIT_UNKNOWN,
                      "ok": USAGE_GUARD_EXIT_OK}
# The core cmd_cooldown LOCK-note signature; recognizing it is how the guard
# family distinguishes a usage cooldown from a plain operator pause.
USAGE_COOLDOWN_NOTE_RE = re.compile(r"cooldown until (\S+) for ([a-z][a-z0-9_-]*|any): ")


def default_usage_adapters():
    return {
        "schema": USAGE_ADAPTERS_SCHEMA,
        "generated_by": f"m8shift-runtime.py {VERSION}",
        "adapters": [
            {
                "//": ("Disabled by default: built-in aggregate-only scan of local Claude Code "
                       "session logs. Set `scan_roots` to your paths and enabled:true. "
                       "Spent/reporting source only (used tokens, no limit): local_estimate, "
                       "never message content, never an official quota gate."),
                "name": "claude-jsonl-scan",
                "agent": "claude",
                "provider": "claude",
                "kind": "jsonl_scan",
                "scan_roots": ["~/.claude/projects"],
                "timeout_s": USAGE_TIMEOUT_DEFAULT_S,
                "enabled": False,
            },
            {
                "//": ("Disabled by default: Claude OAuth/subscription quota adapter. When "
                       "enabled, the referenced script reads its own Keychain credential in "
                       "memory and emits m8shift.usage.fixture.v1 with per-window used_ratio. "
                       "M8Shift never reads the Keychain and never opens the socket itself."),
                "name": "claude-quota-keychain",
                "agent": "claude",
                "provider": "anthropic-claude",
                "kind": "cli_json",
                "command": ["python3", "examples/usage-adapters/claude-oauth-usage.py"],
                "timeout_s": USAGE_TIMEOUT_DEFAULT_S,
                "enabled": False,
            },
            {
                "//": ("Disabled by default: built-in aggregate-only scan of local Codex session "
                       "logs. Set `scan_roots` to your paths and enabled:true. Spent/reporting "
                       "source only: local_estimate, never message content, never an official "
                       "quota gate."),
                "name": "codex-jsonl-scan",
                "agent": "codex",
                "provider": "codex",
                "kind": "jsonl_scan",
                "scan_roots": ["~/.codex/sessions", "~/.codex/archived_sessions"],
                "timeout_s": USAGE_TIMEOUT_DEFAULT_S,
                "enabled": False,
            },
            {
                "//": ("Disabled by default: Codex CLI app-server rate-limit adapter. "
                       "When enabled, the referenced script talks to the local Codex "
                       "app-server over stdio, calls initialize then account/rateLimits/read, "
                       "and emits aggregate m8shift.usage.fixture.v1 ratios only. M8Shift "
                       "never talks to provider APIs itself."),
                "name": "codex-ratelimits",
                "agent": "codex",
                "provider": "openai-codex",
                "kind": "cli_json",
                "command": ["python3", "examples/usage-adapters/codex-ratelimits.py"],
                "timeout_s": USAGE_TIMEOUT_DEFAULT_S,
                "enabled": False,
            },
            {
                "//": ("Disabled by default (#335): Antigravity's own local language "
                       "server quota summary. The explicit gemini- bucketId prefix selects "
                       "one of the endpoint's two model groups; the adapter records that "
                       "selection, RPC method, and client version in the normalized receipt. "
                       "It reads the CSRF token in memory and emits only aggregate official "
                       "weekly/5h ratios. M8Shift never receives the token or raw response."),
                "name": "agy-antigravity-quota",
                "agent": "agy",
                "provider": "google-antigravity",
                "kind": "cli_json",
                "command": ["python3", "examples/usage-adapters/antigravity-quota.py",
                            "--bucket-prefix", "gemini-"],
                "timeout_s": USAGE_TIMEOUT_DEFAULT_S,
                "enabled": False,
            },
            {
                "//": ("Disabled by default (#103/#316): tokscale vendor-quota relay "
                       "with legacy local-spend compatibility. Point the placeholder "
                       "command at YOUR local tokscale install. The default "
                       "`tokscale usage --json` path emits ratio-native windows with "
                       "proxy_reported provenance (vendor data through a disclosed "
                       "extra hop), while old spend-total overrides remain "
                       "local_estimate. The legacy adapter name is retained for "
                       "configuration compatibility. The reference script "
                       "REFUSES submit/autosubmit/login argv (RFC 052: usage data "
                       "never leaves the machine through M8Shift)."),
                "name": "tokscale-spend",
                "agent": "claude",
                "provider": "tokscale-local",
                "kind": "cli_json",
                "command": ["python3", "examples/usage-adapters/tokscale-spend.py"],
                "timeout_s": USAGE_TIMEOUT_DEFAULT_S,
                "enabled": False,
            },
        ],
    }


def sample_usage_fixture(agent):
    """Obviously synthetic m8shift.usage.fixture.v1 sample (round numbers, epoch-ish dates)."""
    return {
        "schema": USAGE_FIXTURE_SCHEMA,
        "agent": agent,
        "provenance": "manual",
        "captured_at": "2026-01-01T00:00:00Z",
        "used_tokens": 12500,
        "limit_tokens": 100000,
        "windows": [
            {"kind": "session_5h", "resets_at": "2026-01-01T05:00:00Z",
             "used": 12500, "limit": 100000},
            {"kind": "weekly", "resets_at": "2026-01-08T00:00:00Z",
             "used": 50000, "limit": 1000000},
        ],
    }


def usage_timeout_s(entry):
    value = entry.get("timeout_s", USAGE_TIMEOUT_DEFAULT_S)
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return float(USAGE_TIMEOUT_DEFAULT_S)
    if not (USAGE_TIMEOUT_MIN_S <= value <= USAGE_TIMEOUT_MAX_S):
        return float(USAGE_TIMEOUT_DEFAULT_S)
    return float(value)


def usage_adapter_entry_findings(entry, prefix, seen):
    findings = []
    if not isinstance(entry, dict):
        return [{"severity": "error", "check": "usage.adapter",
                 "message": f"{prefix} is not an object"}]
    name = entry.get("name", "")
    if not isinstance(name, str) or not USAGE_NAME_RE.fullmatch(name):
        findings.append({"severity": "error", "check": "usage.name",
                         "message": f"{prefix}.name is invalid"})
    elif name in seen:
        findings.append({"severity": "error", "check": "usage.name_duplicate",
                         "message": f"duplicate adapter name {name}"})
    if isinstance(name, str):
        seen.add(name)
    label = name or prefix
    agent = entry.get("agent", "")
    if not isinstance(agent, str) or not AGENT_RE.fullmatch(agent):
        findings.append({"severity": "error", "check": "usage.agent",
                         "message": f"{label}: agent is invalid"})
    provider = entry.get("provider", "")
    if provider not in (None, "") and not isinstance(provider, str):
        findings.append({"severity": "error", "check": "usage.provider",
                         "message": f"{label}: provider must be a string"})
    kind = entry.get("kind", "")
    if kind not in USAGE_ADAPTER_KINDS:
        findings.append({"severity": "error", "check": "usage.kind",
                         "message": f"{label}: kind must be one of {', '.join(USAGE_ADAPTER_KINDS)}"})
    command = entry.get("command")
    if kind == "cli_json" or command is not None:
        if isinstance(command, str):
            findings.append({"severity": "error", "check": "usage.command_string",
                             "message": f"{label}: command must be an argv array, not a shell string"})
        elif not isinstance(command, list) or not command or not all(isinstance(v, str) and v for v in command):
            findings.append({"severity": "error", "check": "usage.command",
                             "message": f"{label}: command must be a non-empty list of non-empty strings"})
        else:
            exe = command[0]
            if not os.path.isabs(exe) and ("/" in exe or "\\" in exe):
                findings.append({"severity": "error", "check": "usage.command_path",
                                 "message": f"{label}: command[0] must be a bare PATH program or an absolute path"})
    if kind == "fixture":
        fixture_path = entry.get("fixture_path", "")
        if not isinstance(fixture_path, str) or not fixture_path.strip():
            findings.append({"severity": "error", "check": "usage.fixture_path",
                             "message": f"{label}: fixture kind requires a non-empty fixture_path"})
    if kind == "jsonl_scan":
        # RFC 040 Phase 3 Slice 2: opt-in local scan. scan_roots is operator-set with
        # NO default (nothing scans until an explicit root is given AND enabled:true).
        scan_roots = entry.get("scan_roots")
        if not isinstance(scan_roots, list) or not scan_roots \
                or not all(isinstance(r, str) and r.strip() for r in scan_roots):
            findings.append({"severity": "error", "check": "usage.scan_roots",
                             "message": f"{label}: jsonl_scan requires a non-empty "
                                        "scan_roots list of directory strings"})
        if provider not in USAGE_SCAN_PROVIDERS:
            findings.append({"severity": "error", "check": "usage.provider",
                             "message": f"{label}: jsonl_scan provider must be one of "
                                        f"{', '.join(USAGE_SCAN_PROVIDERS)}"})
    timeout = entry.get("timeout_s", USAGE_TIMEOUT_DEFAULT_S)
    if isinstance(timeout, bool) or not isinstance(timeout, (int, float)) \
            or not (USAGE_TIMEOUT_MIN_S <= timeout <= USAGE_TIMEOUT_MAX_S):
        findings.append({"severity": "error", "check": "usage.timeout",
                         "message": f"{label}: timeout_s must be a number between "
                                    f"{USAGE_TIMEOUT_MIN_S} and {USAGE_TIMEOUT_MAX_S}"})
    enabled = entry.get("enabled", False)
    if not isinstance(enabled, bool):
        findings.append({"severity": "error", "check": "usage.enabled",
                         "message": f"{label}: enabled must be a boolean"})
    pin = entry.get("sha256", "")
    if pin not in (None, "") and (not isinstance(pin, str) or not USAGE_SHA256_RE.fullmatch(pin.lower())):
        findings.append({"severity": "error", "check": "usage.sha256",
                         "message": f"{label}: sha256 must be a 64-hex-character digest"})
    for key in sorted(set(entry) - USAGE_ADAPTER_KEYS):
        findings.append({"severity": "warning", "check": "usage.unknown_key",
                         "message": f"{label}: unknown key {key!r} ignored"})
    return findings


def usage_config_findings(doc):
    findings = []
    if not isinstance(doc, dict):
        return [{"severity": "error", "check": "usage.schema",
                 "message": "usage adapters config is not a JSON object"}], []
    if doc.get("schema") != USAGE_ADAPTERS_SCHEMA:
        findings.append({"severity": "error", "check": "usage.schema",
                         "message": f"expected schema {USAGE_ADAPTERS_SCHEMA}"})
    adapters = doc.get("adapters")
    if not isinstance(adapters, list):
        return findings + [{"severity": "error", "check": "usage.adapters",
                            "message": "adapters must be a list"}], []
    seen = set()
    for idx, entry in enumerate(adapters):
        findings.extend(usage_adapter_entry_findings(entry, f"adapters[{idx}]", seen))
    entries = [entry for entry in adapters if isinstance(entry, dict)]
    return findings, entries


def load_usage_config():
    """Returns (entries, findings, config_error). Missing/invalid file => config_error."""
    doc, err = read_json_diagnostic(USAGE_ADAPTERS, {})
    if err:
        return [], [{"severity": "error", "check": "usage.config",
                     "message": f"{os.path.relpath(USAGE_ADAPTERS, HERE)}: {err}"}], True
    if not doc:
        return [], [{"severity": "error", "check": "usage.config",
                     "message": "missing .m8shift/usage/adapters.json (run: usage init)"}], True
    findings, entries = usage_config_findings(doc)
    return entries, findings, any(f["severity"] == "error" for f in findings)


def load_usage_budgets():
    """RFC 040 Phase 3 Slice 4: read the OPT-IN operator budget. Returns
    ({agent: {window_kind: positive_int_cap}}, findings). Absent => ({}, []) so
    nothing changes by default; a malformed budget is IGNORED (fail-safe: a bad
    budget must never invent a limit), with a warning finding. Only positive
    integer caps survive; anything else is skipped."""
    if not os.path.exists(USAGE_BUDGET):
        return {}, []
    doc, err = read_json_diagnostic(USAGE_BUDGET, {})
    rel = os.path.relpath(USAGE_BUDGET, HERE)
    if err or not isinstance(doc, dict):
        return {}, [{"severity": "warning", "check": "usage.budget",
                     "message": f"{rel}: unreadable or not an object; ignored"}]
    budgets = {}
    for entry in doc.get("budgets", []) if isinstance(doc.get("budgets"), list) else []:
        if not isinstance(entry, dict):
            continue
        agent = entry.get("agent")
        windows = entry.get("windows")
        if not isinstance(agent, str) or not AGENT_RE.fullmatch(agent or "") \
                or not isinstance(windows, dict):
            continue
        caps = {}
        for kind, cap in windows.items():
            if isinstance(kind, str) and kind and isinstance(cap, int) \
                    and not isinstance(cap, bool) and 0 < cap <= USAGE_BUDGET_MAX_CAP:
                caps[kind] = cap
        if caps:
            budgets[agent] = caps
    findings = [] if budgets or not doc.get("budgets") else [{
        "severity": "warning", "check": "usage.budget",
        "message": f"{rel}: no usable positive-integer window caps; ignored"}]
    return budgets, findings


def redact_usage_excerpt(text, cap=USAGE_RAW_EXCERPT_MAX_CHARS):
    out = text or ""
    for pattern in USAGE_REDACT_PATTERNS:
        out = pattern.sub("[REDACTED]", out)
    out = " ".join(out.split())
    return out[:cap]


def _usage_int_or_none(value, field, warnings):
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        warnings.append(f"{field} must be a non-negative integer; ignored")
        return None
    return value


def _usage_iso_or_none(value, field, warnings):
    if value in (None, ""):
        return None
    if isinstance(value, str) and parse_utc(value):
        return value
    warnings.append(f"{field} must be UTC ISO 8601 (YYYY-MM-DDTHH:MM:SSZ); ignored")
    return None


def _usage_safe_ratio(used, limit):
    """`used / limit` as a finite float, or None when the magnitude overflows a
    float (an implausibly large `used`, e.g. 10**400, must fail open — the ratio
    math must never crash the snapshot). Callers skip a None ratio."""
    try:
        ratio = used / limit
    except (OverflowError, ZeroDivisionError):
        return None
    return ratio if math.isfinite(ratio) else None


def _usage_ratio_or_none(value, field, warnings):
    """RFC 040 Phase 3: an optional per-window `used_ratio` — the fraction of the
    window's limit already consumed, for official sources that report a
    percent/ratio rather than absolute token counts. A float in [0, 1]; anything
    else is ignored (never coerced) with a warning. Booleans are not ratios."""
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        warnings.append(f"{field} must be a number in [0, 1]; ignored")
        return None
    ratio = float(value)
    # NaN/Inf slip past < / > comparisons (all NaN comparisons are False) and would
    # serialize as non-standard JSON; reject any non-finite value outright.
    if not math.isfinite(ratio):
        warnings.append(f"{field} must be a finite number in [0, 1]; ignored")
        return None
    if ratio < 0 or ratio > 1:
        warnings.append(f"{field} must be in [0, 1]; ignored")
        return None
    return ratio


def _usage_measurement_or_none(value, warnings):
    """Validate the optional adapter-observation contract from #313.

    Legacy fixtures omit it and keep byte-identical snapshots.  New adapters
    can state whether they actually measured quota, decoded only a degraded
    response, or could not observe the provider at all.  Reasons are bounded
    machine tokens, never exception text or provider response content.
    """
    if value is None:
        warnings.append(USAGE_MEASUREMENT_UNDECLARED)
        return None
    if not isinstance(value, dict):
        warnings.append("measurement must be an object; ignored")
        return None
    state = value.get("state")
    reason = value.get("reason")
    if state not in USAGE_MEASUREMENT_STATES:
        warnings.append("measurement.state must be measured, degraded, or unavailable; ignored")
        return None
    if reason is not None and (not isinstance(reason, str)
                               or not USAGE_MEASUREMENT_REASON_RE.fullmatch(reason)):
        warnings.append("measurement.reason must be a bounded machine token; ignored")
        return None
    if state == "degraded" and not reason:
        warnings.append("measurement.reason is required when state is degraded; ignored")
        return None
    if state == "measured" and reason is not None:
        warnings.append("measurement.reason is not allowed when state is measured; ignored")
        return None
    return {"state": state, "reason": reason}


def _usage_remaining_ratio(used_ratio):
    """Quota left for a schema-valid cumulative provider ratio.

    Keep the derivation in the producer so every machine consumer receives both
    meanings and never has to guess whether a percentage is spent or remaining.
    Four decimals matches the existing decision-ratio precision while avoiding
    binary-float display drift (for example, 0.33 always becomes 0.67).
    """
    if isinstance(used_ratio, bool) or not isinstance(used_ratio, (int, float)):
        return None
    try:
        ratio = float(used_ratio)
    except (OverflowError, ValueError):
        return None
    if not math.isfinite(ratio) or ratio < 0 or ratio > 1:
        return None
    return round(1.0 - ratio, 4)


def _usage_selection_or_none(value, warnings):
    """Normalize a bounded, identity-free adapter selection receipt (#335)."""
    if value is None:
        return None
    if not isinstance(value, dict):
        warnings.append("selection must be an object; ignored")
        return None
    if set(value) != {"strategy", "value", "source_method", "client_version"}:
        warnings.append("selection must contain only strategy, value, source_method, and client_version; ignored")
        return None
    strategy = value.get("strategy")
    selected = value.get("value")
    method = value.get("source_method")
    version = value.get("client_version")
    if strategy != "bucket_id_prefix" \
            or not isinstance(selected, str) \
            or not USAGE_SELECTION_VALUE_RE.fullmatch(selected) \
            or not isinstance(method, str) \
            or not USAGE_SELECTION_METHOD_RE.fullmatch(method) \
            or not isinstance(version, str) \
            or not USAGE_SELECTION_VERSION_RE.fullmatch(version):
        warnings.append("selection contains an invalid bounded receipt field; ignored")
        return None
    return {"strategy": strategy, "value": selected,
            "source_method": method, "client_version": version}


def normalize_usage_snapshot(doc, *, agent, adapter_name, kind, raw_text="",
                             include_raw_excerpt=False, budget=None):
    """Normalize one m8shift.usage.fixture.v1 document to the pinned
    m8shift.usage.snapshot.v1 shape (RFC 040 "PR A snapshot schema bytes").
    Returns (snapshot, warnings); snapshot is None only on unusable input.

    RFC 040 Phase 3 Slice 4: `budget` (an optional {window_kind: cap} map from the
    operator's `.m8shift/usage/budget.json`) lets a spent-only source GATE by
    supplying the missing `limit` for a window that has `used` but no limit. It is
    applied ONLY to non-official snapshots (official data wins, rule 9) and never
    overrides a limit that is already present — a budget cap is always an estimate,
    never presented as official quota."""
    warnings = []
    if not isinstance(doc, dict):
        return None, ["adapter output is not a JSON object"]
    # A failed observation cannot supply numbers, including the top-level token
    # fallback or budget-derived ratios. Apply the same floor at ledger reads.
    doc = load_core().usage_observed_snapshot(doc)
    schema = doc.get("schema")
    if schema not in (None, USAGE_FIXTURE_SCHEMA):
        return None, [f"unsupported input schema {schema!r} (expected {USAGE_FIXTURE_SCHEMA})"]
    if schema is None:
        warnings.append(f"input does not declare schema {USAGE_FIXTURE_SCHEMA}")
    doc_agent = doc.get("agent")
    if isinstance(doc_agent, str) and doc_agent and doc_agent != agent:
        warnings.append(f"input agent {doc_agent!r} differs from adapter agent {agent!r}; adapter config wins")
    provenance = doc.get("provenance", "unknown")
    if provenance not in USAGE_PROVENANCE:
        warnings.append(f"unknown provenance {provenance!r}; recorded as \"unknown\"")
        provenance = "unknown"
    measurement = _usage_measurement_or_none(doc.get("measurement"), warnings)
    selection = _usage_selection_or_none(doc.get("selection"), warnings)
    captured_at = _usage_iso_or_none(doc.get("captured_at"), "captured_at", warnings) or iso()
    used_tokens = _usage_int_or_none(doc.get("used_tokens"), "used_tokens", warnings)
    limit_tokens = _usage_int_or_none(doc.get("limit_tokens"), "limit_tokens", warnings)
    raw_windows = doc.get("windows", [])
    if raw_windows in (None, ""):
        raw_windows = []
    if not isinstance(raw_windows, list):
        warnings.append("windows must be a list; ignored")
        raw_windows = []
    windows = []
    for idx, win in enumerate(raw_windows):
        if not isinstance(win, dict):
            warnings.append(f"windows[{idx}] is not an object; dropped")
            continue
        wkind = win.get("kind")
        if not isinstance(wkind, str) or not wkind:
            warnings.append(f"windows[{idx}].kind must be a non-empty string; window dropped")
            continue
        w_used = _usage_int_or_none(win.get("used"), f"windows[{idx}].used", warnings)
        w_limit = _usage_int_or_none(win.get("limit"), f"windows[{idx}].limit", warnings)
        w_ratio = _usage_ratio_or_none(win.get("used_ratio"), f"windows[{idx}].used_ratio", warnings)
        # RFC 040 Phase 3 honesty rule: a percent/ratio is never a token count.
        # A window carrying BOTH used_ratio and a non-null used/limit is unit-mixed
        # and is REJECTED (dropped, never coerced) so neither value can be misread.
        if w_ratio is not None and (w_used is not None or w_limit is not None):
            warnings.append(f"windows[{idx}] carries both used_ratio and used/limit "
                            "tokens (unit-mixed); window dropped")
            continue
        window = {
            "kind": wkind,
            "resets_at": _usage_iso_or_none(win.get("resets_at"), f"windows[{idx}].resets_at", warnings),
            "used": w_used,
            "limit": w_limit,
        }
        # Optional provider-safe model attribution.  Some providers expose a
        # model-specific window alongside the aggregate account windows.  Keep
        # the short label so an exhausted model window is not mistaken for a
        # missing aggregate window by status/top readers.
        model = win.get("model")
        if isinstance(model, str) and model and len(model) <= 80 \
                and all(ord(ch) >= 32 and ord(ch) != 127 for ch in model):
            window["model"] = model
        elif model is not None:
            warnings.append(f"windows[{idx}].model must be a printable string up to 80 characters; ignored")
        # Additive: `used_ratio` appears ONLY on ratio-native windows, so token-only
        # snapshots stay byte-identical to the shipped v1 output.
        if w_ratio is not None:
            window["used_ratio"] = w_ratio
        windows.append(window)
    # Slice 4: an operator budget supplies a missing `limit` so a spent-only source
    # can gate — estimate only, never on an official snapshot, never an override.
    if budget and provenance != "official":
        for window in windows:
            cap = budget.get(window["kind"])
            if window["used"] is not None and window["limit"] is None \
                    and "used_ratio" not in window \
                    and isinstance(cap, int) and not isinstance(cap, bool) \
                    and 0 < cap <= USAGE_BUDGET_MAX_CAP:
                window["limit"] = cap
                # The gate is now driven by an operator guess: downgrade the
                # structured provenance so the canonical field cannot outrank it.
                provenance = "local_estimate"
                warnings.append(f"windows[{window['kind']}].limit filled from the "
                                "operator budget (local_estimate; not official quota)")
    # RFC 051 Part A: record WHICH window produced `decision_ratio` (the argmax), so a
    # read-only display (the core) can echo "which window / when it resets" WITHOUT
    # recomputing every ratio and re-deriving the argmax. `attributions` mirrors the
    # ratio-computation order EXACTLY — token windows first (file order), then
    # ratio-native windows (file order) — so `[r for r, _ in attributions]` is
    # byte-identical to the previously-shipped `ratios`, and the tie rule (amendment E)
    # is the deterministic FIRST max in that order. A token window's ratio is used/limit
    # via the safe-ratio helper; a ratio-native window's is its used_ratio directly.
    attributions = []  # (ratio, window) pairs, in ratio-computation order
    for w in windows:
        if w["used"] is not None and isinstance(w["limit"], int) and w["limit"] > 0:
            r = _usage_safe_ratio(w["used"], w["limit"])
            if r is not None:
                attributions.append((r, w))
    # Ratio-native windows contribute their used_ratio directly — no token math.
    for w in windows:
        if w.get("used_ratio") is not None:
            attributions.append((w["used_ratio"], w))
    ratios = [r for r, _ in attributions]
    decision_window = None
    if attributions:
        peak = max(ratios)
        for r, w in attributions:
            if r == peak:            # first max in computation order wins (amendment E)
                decision_window = {"kind": w["kind"], "resets_at": w["resets_at"]}
                break
    elif used_tokens is not None and isinstance(limit_tokens, int) and limit_tokens > 0:
        top = _usage_safe_ratio(used_tokens, limit_tokens)
        if top is not None:
            ratios = [top]           # top-level fallback → decision_window stays null
    decision_ratio = round(max(ratios), 4) if ratios else None

    # Usage semantics: ratio-native machine surfaces carry BOTH the authoritative
    # vendor-cumulative consumption and the actionable remaining quota.  Do not
    # manufacture quota percentages from token-only/local-accumulation windows.
    for w in windows:
        normalized_ratio = w.get("used_ratio")
        remaining_ratio = _usage_remaining_ratio(normalized_ratio)
        if remaining_ratio is not None:
            w["used_ratio"] = round(float(normalized_ratio), 4)
            w["remaining_ratio"] = remaining_ratio

    # Weekly is the full decision window and therefore the primary presentation
    # value; 5h is secondary.  The legacy decision_ratio remains the max across
    # windows so guard/threshold behaviour stays unchanged.
    primary_window = next(
        (w for preferred in ("weekly", "session_5h") for w in windows
         if w.get("kind") == preferred and w.get("remaining_ratio") is not None),
        None,
    )
    if primary_window is None:
        primary_window = next(
            (w for w in windows if w.get("remaining_ratio") is not None), None)
    primary_used_ratio = primary_window.get("used_ratio") if primary_window else None
    primary_remaining_ratio = (primary_window.get("remaining_ratio")
                               if primary_window else None)
    primary_window_kind = primary_window.get("kind") if primary_window else None
    known = {"schema", "agent", "provenance", "captured_at", "used_tokens",
             "limit_tokens", "windows", "measurement", "selection", "dropped"}
    for key in sorted(set(doc) - known):
        warnings.append(f"unknown input key {key!r} ignored")
    snapshot = {
        "schema": USAGE_SNAPSHOT_SCHEMA,
        "agent": agent,
        "source": {"adapter": adapter_name, "kind": kind, "provenance": provenance},
        "captured_at": captured_at,
        "used_tokens": used_tokens,
        "limit_tokens": limit_tokens,
        "decision_ratio": decision_ratio,
        # Additive/optional (RFC 051 Part A): the window that produced decision_ratio,
        # or null on top-level/unknown fallback. Existing readers ignore this field.
        "decision_window": decision_window,
        "windows": windows,
    }
    # #363: carry the dropped-window record through, additively, exactly like
    # selection and measurement above. Without this the adapter records why a
    # gauge is missing and nothing downstream ever sees it, so top still shows a
    # gauge that is simply not there. Bounded and shape-checked: an adapter is
    # third-party output, so an unusable record is dropped rather than trusted.
    raw_dropped = doc.get("dropped")
    if isinstance(raw_dropped, list) and raw_dropped:
        clean_dropped = []
        for row in raw_dropped[:USAGE_MAX_DROPPED_WINDOWS]:
            if not isinstance(row, dict) or set(row) != {"kind", "reason"}:
                continue
            kind_value, reason_value = row["kind"], row["reason"]
            if kind_value is not None and not isinstance(kind_value, str):
                continue
            if not isinstance(reason_value, str) or not reason_value:
                continue
            clean_dropped.append({"kind": kind_value, "reason": reason_value})
        if len(clean_dropped) != len(raw_dropped[:USAGE_MAX_DROPPED_WINDOWS]):
            warnings.append("adapter reported unusable dropped-window rows; they were discarded")
        if clean_dropped:
            snapshot["dropped"] = clean_dropped
    if selection is not None:
        snapshot["source"]["selection"] = selection
    if measurement is not None:
        snapshot["measurement"] = measurement
    if primary_window is not None:
        snapshot.update({
            "used_ratio": primary_used_ratio,
            "remaining_ratio": primary_remaining_ratio,
            "usage_window": primary_window_kind,
        })
    if include_raw_excerpt and raw_text:
        snapshot["raw_excerpt_redacted"] = redact_usage_excerpt(raw_text)
    return snapshot, warnings


def classify_usage_ratio(ratio, warn_threshold, limit_threshold):
    if ratio is None:
        return "unknown"
    if ratio >= limit_threshold:
        return "limit_hit"
    if ratio >= warn_threshold:
        return "near_limit"
    return "ok"


def usage_exit_code(classifications, had_adapter_error):
    """PR A advisory precedence: 40 > 30 > 12 > 0 (unknown/ok are fail-open 0)."""
    if "limit_hit" in classifications:
        return USAGE_EXIT_LIMIT_HIT
    if "near_limit" in classifications:
        return USAGE_EXIT_NEAR_LIMIT
    if had_adapter_error:
        return USAGE_EXIT_CONFIG
    return USAGE_EXIT_OK


def trim_usage_errors_ledger(keep=USAGE_ERRORS_KEEP):
    """Bound the adapter-error sidecar to its last `keep` raw lines (bytes preserved)."""
    try:
        with open(USAGE_ERRORS, encoding="utf-8") as fh:
            lines = [line for line in fh.read().splitlines() if line.strip()]
    except OSError:
        return
    if len(lines) <= keep:
        return
    reject_symlinked_runtime_path(USAGE_ERRORS)
    tmp = f"{USAGE_ERRORS}.tmp.{os.getpid()}"
    with open(tmp, "w", encoding="utf-8") as fh:
        fh.write("\n".join(lines[-keep:]) + "\n")
    os.replace(tmp, USAGE_ERRORS)


def record_usage_adapter_error(adapter_name, agent, message):
    row = runtime_event(
        "usage.adapter_error",
        agent=agent if isinstance(agent, str) and AGENT_RE.fullmatch(agent or "") else "",
        payload={"adapter": adapter_name, "message": redact_usage_excerpt(message),
                 "exit_code": USAGE_EXIT_CONFIG},
    )
    append_jsonl(USAGE_ERRORS, row)
    trim_usage_errors_ledger()


def usage_normalization_finding(adapter_name, message):
    """Keep contract disclosures distinct from ordinary fixture validation."""
    check = "usage.measurement_undeclared" \
        if message == USAGE_MEASUREMENT_UNDECLARED else "usage.normalize"
    return {"severity": "warning", "check": check,
            "message": f"{adapter_name}: {message}"}


def run_usage_adapter_bounded(argv, timeout, cap, env=None):
    """USAGE-1 (Codex review): bounded subprocess capture that NEVER materializes
    unbounded adapter stdout in memory. Binary pipes + reader threads accumulate at
    most cap+1 bytes each; the process is killed on stdout overflow or timeout.

    Returns (returncode, stdout_bytes, stderr_bytes, overflowed, timed_out);
    returncode is None when the process was killed before exiting on its own."""
    proc = subprocess.Popen(argv, cwd=HERE, stdout=subprocess.PIPE,
                            stderr=subprocess.PIPE, stdin=subprocess.DEVNULL,
                            env=env,
                            shell=False)
    buffers = {"out": b"", "err": b""}
    overflow = threading.Event()

    def reader(stream, key):
        buf = bytearray()
        try:
            while True:
                chunk = stream.read(65536)
                if not chunk:
                    break
                take = cap + 1 - len(buf)
                if take > 0:
                    buf += chunk[:take]
                if len(buf) > cap:
                    overflow.set()          # stop accumulating; the main loop kills
                    break
        except (OSError, ValueError):
            pass
        buffers[key] = bytes(buf)

    threads = [threading.Thread(target=reader, args=(proc.stdout, "out"), daemon=True),
               threading.Thread(target=reader, args=(proc.stderr, "err"), daemon=True)]
    for t in threads:
        t.start()
    deadline = time.monotonic() + timeout
    timed_out = False
    while proc.poll() is None:
        if overflow.is_set():
            proc.kill()
            break
        if time.monotonic() > deadline:
            timed_out = True
            proc.kill()
            break
        time.sleep(0.05)
    proc.wait()
    for t in threads:
        t.join(timeout=5)
    for stream in (proc.stdout, proc.stderr):
        try:
            stream.close()
        except (OSError, ValueError):
            pass
    return proc.returncode, buffers["out"], buffers["err"], overflow.is_set(), timed_out


def _run_usage_adapter_io(entry):
    """Read one ENABLED fixture/cli_json adapter. Bounded, argv-only, no shell, no
    network by M8Shift itself. Returns (doc, raw_text, error_message)."""
    kind = entry.get("kind")
    if kind == "fixture":
        path = entry.get("fixture_path", "")
        if not os.path.isabs(path):
            path = os.path.join(HERE, path)
        try:
            if os.path.getsize(path) > USAGE_MAX_STDOUT_BYTES:
                return None, "", "fixture exceeds the size cap"
            raw = read_text(path)
        except OSError as e:
            return None, "", f"fixture unreadable: {e}"
        try:
            return json.loads(raw), raw, ""
        except json.JSONDecodeError as e:
            return None, raw, f"fixture is not valid JSON: {e}"
    argv = list(entry.get("command") or [])
    exe = argv[0]
    resolved = exe if os.path.isabs(exe) else shutil.which(exe)
    if not resolved or not os.path.exists(resolved):
        return None, "", f"executable {exe!r} not found"
    pin = (entry.get("sha256") or "").lower()
    if pin:
        try:
            digest = sha256_file(os.path.realpath(resolved))
        except (OSError, ValueError) as e:
            return None, "", f"cannot hash executable for identity pin: {e}"
        if digest != pin:
            return None, "", "adapter identity mismatch (sha256 pin); refusing to run"
    timeout = usage_timeout_s(entry)

    # RFC 067: Isolation environnementale par défaut fermée (fail-closed)
    # Socle commun pour permettre le fonctionnement normal sans héritage abusif
    base_keys = ["HOME", "PATH", "LANG", "LC_ALL", "LC_CTYPE", "TERM", "USER"]
    env_keys = entry.get("env_allowlist", [])
    if not isinstance(env_keys, list) or not all(
            isinstance(name, str) for name in env_keys):
        return None, "", "env_allowlist unsupported format: must be a list of strings"
    
    child_env = {k: os.environ[k] for k in base_keys + env_keys if k in os.environ}

    try:
        rc, out_b, err_b, overflowed, timed_out = run_usage_adapter_bounded(
            [resolved] + argv[1:], timeout, USAGE_MAX_STDOUT_BYTES, env=child_env)
    except OSError as e:
        return None, "", f"adapter failed to start: {e}"
    if overflowed:
        # Cap-specific finding: the output is discarded, never parsed (USAGE-1).
        return None, "", (f"adapter stdout exceeded the {USAGE_MAX_STDOUT_BYTES}-byte cap; "
                          "process killed, output discarded")
    if timed_out:
        return None, "", f"adapter timed out after {timeout:g}s"
    stdout = out_b.decode("utf-8", errors="replace")
    stderr = err_b.decode("utf-8", errors="replace")
    if rc != 0:
        return None, stdout, f"adapter exited {rc}: {redact_usage_excerpt(stderr or stdout)}"
    try:
        return json.loads(stdout), stdout, ""
    except json.JSONDecodeError as e:
        return None, stdout, f"adapter stdout is not valid JSON: {e}"


def _usage_scan_sum_tokens(obj):
    """Sum the recognized non-negative-integer token fields of a usage-like object.
    Prefers an explicit `total_tokens` when present (avoids double-counting a Codex
    component+total shape). Returns None when no token integer is found. Reads only
    integer values — never strings."""
    if not isinstance(obj, dict):
        return None
    total = obj.get("total_tokens")
    if isinstance(total, int) and not isinstance(total, bool) and total >= 0:
        return total
    subtotal = 0
    found = False
    for field in USAGE_SCAN_TOKEN_FIELDS:
        value = obj.get(field)
        if isinstance(value, int) and not isinstance(value, bool) and value >= 0:
            subtotal += value
            found = True
    return subtotal if found else None


def _usage_scan_claude_row(row):
    """Claude Code transcript row → (tokens, timestamp) or None. Reads ONLY
    message.usage's integer token fields and the top-level `timestamp`; it never
    reads message.content, message.model, or sessionId."""
    if not isinstance(row, dict):
        return None
    message = row.get("message")
    if not isinstance(message, dict):
        return None
    tokens = _usage_scan_sum_tokens(message.get("usage"))
    if tokens is None:
        return None
    return tokens, row.get("timestamp")


def _usage_scan_find_usage(obj, depth=0):
    """Bounded, version-tolerant search for a usage-like object (the Codex row shape
    is not pinned here). Inspects only dict keys and integer values — it never reads
    string content — and recurses at most USAGE_SCAN_MAX_DEPTH levels."""
    if depth > USAGE_SCAN_MAX_DEPTH or not isinstance(obj, dict):
        return None
    for key in USAGE_SCAN_USAGE_KEYS:
        child = obj.get(key)
        if isinstance(child, dict) and _usage_scan_sum_tokens(child) is not None:
            return child
    if _usage_scan_sum_tokens(obj) is not None:
        return obj
    for key, value in obj.items():
        # Never descend into content-bearing fields: a usage-like object nested in
        # prompt/response text must not contribute a content-derived number.
        if key in USAGE_SCAN_CONTENT_KEYS:
            continue
        if isinstance(value, dict):
            found = _usage_scan_find_usage(value, depth + 1)
            if found is not None:
                return found
    return None


def _usage_scan_codex_row(row):
    """Codex session row → (tokens, timestamp) or None. Best-effort / version-tolerant:
    finds a usage-like object near the top of the row and sums its integer token
    fields; reads only those integers and a top-level timestamp, never content."""
    if not isinstance(row, dict):
        return None
    usage = _usage_scan_find_usage(row)
    if usage is None:
        return None
    tokens = _usage_scan_sum_tokens(usage)
    if tokens is None:
        return None
    return tokens, row.get("timestamp") or row.get("ts") or row.get("time")


def _usage_scan_parse_ts(value):
    """Row timestamp → aware UTC datetime. Uses parse_utc first (strict `...Z`),
    then tolerates vendor fractional seconds and numeric offsets. None if unusable."""
    if not isinstance(value, str) or not value:
        return None
    parsed = parse_utc(value)
    if parsed is not None:
        return parsed
    text = re.sub(r"\.\d+", "", value.strip())          # drop fractional seconds
    parsed = parse_utc(text)
    if parsed is not None:
        return parsed
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        stamp = dt.datetime.fromisoformat(text)
    except ValueError:
        return None
    if stamp.tzinfo is None:
        stamp = stamp.replace(tzinfo=dt.timezone.utc)
    return stamp.astimezone(dt.timezone.utc)


def _usage_scan_roots(scan_roots):
    """Expand `~` and normalize operator scan roots to deduplicated absolute paths."""
    roots = []
    for raw in scan_roots:
        if not isinstance(raw, str) or not raw.strip():
            continue
        path = os.path.realpath(os.path.expanduser(raw.strip()))
        if path not in roots:
            roots.append(path)
    return roots


def scan_jsonl_usage(scan_roots, provider, now_dt, timeout_s=None):
    """Walk operator scan roots, sum agent-session token integers into rolling
    windows, and return (m8shift.usage.fixture.v1 doc, warnings). Bounded
    (files / candidates / bytes / mtime horizon / wall-clock deadline),
    version-tolerant (unparseable lines skipped and counted; abnormal skip ratio →
    diagnostic), aggregate-only (never reads message content), pure filesystem read
    that never follows symlinks and never writes."""
    parser = _usage_scan_claude_row if provider == "claude" else _usage_scan_codex_row
    boundaries = [(name, now_dt - delta) for name, delta in USAGE_SCAN_WINDOWS]
    widest = max(USAGE_SCAN_WINDOWS, key=lambda w: w[1])[0]
    horizon = now_dt - dt.timedelta(days=USAGE_SCAN_HORIZON_DAYS)
    deadline = (time.monotonic() + timeout_s) if timeout_s else None
    sums = {name: 0 for name, _ in USAGE_SCAN_WINDOWS}
    warnings = []
    files_scanned = 0
    candidates = 0
    stop = False
    cap_hit = candidate_cap_hit = deadline_hit = False
    drift_files = 0
    skipped_total = 0
    for root in _usage_scan_roots(scan_roots):
        if stop:
            break
        if not os.path.isdir(root):
            continue
        for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
            if stop:
                break
            dirnames.sort()                              # deterministic traversal
            for filename in sorted(filenames):
                if not filename.endswith(".jsonl"):
                    continue
                candidates += 1                          # counted BEFORE lstat: bounds enumeration
                if candidates > USAGE_SCAN_MAX_CANDIDATES:
                    candidate_cap_hit = stop = True
                    break
                if deadline is not None and time.monotonic() > deadline:
                    deadline_hit = stop = True
                    break
                if files_scanned >= USAGE_SCAN_MAX_FILES:
                    cap_hit = stop = True
                    break
                path = os.path.join(dirpath, filename)
                try:
                    info = os.lstat(path)
                except OSError:
                    continue
                if stat.S_ISLNK(info.st_mode) or not stat.S_ISREG(info.st_mode):
                    continue                             # only regular files, never symlinks
                if info.st_size > USAGE_SCAN_MAX_FILE_BYTES:
                    continue
                mtime = dt.datetime.fromtimestamp(info.st_mtime, tz=dt.timezone.utc)
                if mtime < horizon:
                    continue                             # too old to hold in-window rows; never opened
                files_scanned += 1
                lines_total = 0
                unparseable = 0
                usage_rows = 0
                try:
                    with open(path, encoding="utf-8", errors="replace") as fh:
                        for line in fh:
                            # honor the wall-clock deadline mid-file for large inputs
                            if deadline is not None and (lines_total & 0x1FFF) == 0 \
                                    and time.monotonic() > deadline:
                                deadline_hit = stop = True
                                break
                            line = line.strip()
                            if not line:
                                continue
                            lines_total += 1
                            try:
                                obj = json.loads(line)
                            except (json.JSONDecodeError, ValueError):
                                unparseable += 1
                                continue
                            if not isinstance(obj, dict):
                                unparseable += 1
                                continue
                            record = parser(obj)
                            if record is None:
                                continue                 # not a usage row (normal, not a skip)
                            tokens, ts_value = record
                            usage_rows += 1
                            when = _usage_scan_parse_ts(ts_value)
                            if when is None:
                                continue
                            for name, boundary in boundaries:
                                if boundary <= when <= now_dt:
                                    sums[name] += tokens
                except OSError:
                    continue
                if usage_rows and lines_total and unparseable / lines_total > USAGE_SCAN_SKIP_RATIO:
                    drift_files += 1
                    skipped_total += unparseable
    if cap_hit:
        warnings.append(f"reached the {USAGE_SCAN_MAX_FILES}-file scan cap; "
                        "usage totals are a lower bound")
    if candidate_cap_hit:
        warnings.append(f"reached the {USAGE_SCAN_MAX_CANDIDATES}-file enumeration cap; "
                        "usage totals are a lower bound")
    if deadline_hit:
        warnings.append(f"reached the {timeout_s:g}s scan deadline; "
                        "usage totals are a lower bound")
    if drift_files:
        warnings.append(f"{drift_files} JSONL file(s) had over "
                        f"{int(USAGE_SCAN_SKIP_RATIO * 100)}% unparseable lines "
                        f"(possible schema drift); {skipped_total} line(s) skipped")
    doc = {
        "schema": USAGE_FIXTURE_SCHEMA,
        "provenance": "local_estimate",
        "captured_at": iso(),
        "used_tokens": sums[widest],
        "limit_tokens": None,
        "windows": [{"kind": name, "used": sums[name], "resets_at": None}
                    for name, _ in USAGE_SCAN_WINDOWS],
    }
    return doc, warnings


def run_usage_jsonl_scan(entry):
    """RFC 040 Phase 3 Slice 2 dispatch: validate the jsonl_scan manifest fields, then
    run the bounded aggregate-only local scan. Returns (doc, "", error, warnings)."""
    provider = entry.get("provider") or ""
    provider = provider.strip().lower() if isinstance(provider, str) else ""
    if provider not in USAGE_SCAN_PROVIDERS:
        return None, "", ("jsonl_scan requires provider in "
                          f"{{{', '.join(USAGE_SCAN_PROVIDERS)}}}"), []
    roots = entry.get("scan_roots")
    if not isinstance(roots, list) or not roots \
            or not all(isinstance(r, str) and r.strip() for r in roots):
        return None, "", "jsonl_scan requires a non-empty scan_roots list of strings", []
    doc, warnings = scan_jsonl_usage(roots, provider, now(), timeout_s=usage_timeout_s(entry))
    return doc, "", "", warnings


def run_usage_adapter(entry):
    """Read one ENABLED adapter. Returns (doc, raw_text, error_message, scan_warnings);
    scan_warnings is non-empty only for the built-in jsonl_scan kind (cap-hit /
    schema-drift diagnostics), [] for fixture / cli_json."""
    if entry.get("kind") == "jsonl_scan":
        return run_usage_jsonl_scan(entry)
    doc, raw, error = _run_usage_adapter_io(entry)
    return doc, raw, error, []


def usage_agent_filter(raw):
    """Validated --agent filter. Returns (agent, error); agent '' means no filter."""
    if not raw:
        return "", None
    value = raw.strip().lower()
    if not AGENT_RE.fullmatch(value):
        return "", f"invalid agent name {raw!r}"
    return value, None


def selected_usage_entries(entries, agent_filter):
    matching = [e for e in entries
                if not agent_filter or e.get("agent") == agent_filter]
    enabled = [e for e in matching if e.get("enabled") is True]
    return enabled, len(matching) - len(enabled)


def print_usage_findings(findings):
    for f in findings:
        print(f"{f['severity']} {f['check']}: {f['message']}")


def default_usage_budget_example():
    """RFC 040 Phase 3 Slice 4 scaffold: an INACTIVE example. Only `budget.json`
    is loaded — rename this to `budget.json` to activate it. A budget supplies a
    missing window `limit` so a spent-only source (a jsonl_scan) can gate, always
    as a local_estimate, never presented as official quota."""
    return {
        "schema": USAGE_BUDGET_SCHEMA,
        "//": ("INACTIVE example. Rename this file to budget.json to activate. Caps "
               "are your plan's estimated per-window token allowance; they let a "
               "spent-only scan gate as local_estimate and NEVER override an "
               "official source's real limit."),
        "budgets": [
            {"agent": "claude", "windows": {"session_5h": 100000, "weekly": 500000}},
        ],
    }


def cmd_usage_init(args):
    scaffold_write_gate(args, "runtime usage init")
    created = []
    if write_json_if_missing(USAGE_ADAPTERS, default_usage_adapters()):
        created.append(".m8shift/usage/adapters.json")
    if write_json_if_missing(USAGE_BUDGET_EXAMPLE, default_usage_budget_example()):
        created.append(".m8shift/usage/budget.example.json")
    ensure_runtime_gitignore()
    if args.json:
        print(json.dumps({"created": created, "runtime_version": VERSION},
                         ensure_ascii=False, sort_keys=True))
        return USAGE_EXIT_OK
    if created:
        print(f"✓ usage scaffold ready ({len(created)} file(s) written; adapters stay disabled until edited).")
        for path in created:
            print(f"  {path}")
    else:
        print("✓ kept existing .m8shift/usage/ files (no clobber).")
    return USAGE_EXIT_OK


def cmd_usage_adapters_list(args):
    agent_filter, agent_err = usage_agent_filter(args.agent)
    if agent_err:
        print(f"m8shift-runtime: {agent_err}", file=sys.stderr)
        return USAGE_EXIT_CONFIG
    entries, findings, config_error = load_usage_config()
    rows = []
    for entry in entries:
        if agent_filter and entry.get("agent") != agent_filter:
            continue
        rows.append({
            "name": entry.get("name", ""),
            "agent": entry.get("agent", ""),
            "provider": entry.get("provider", ""),
            "kind": entry.get("kind", ""),
            "enabled": entry.get("enabled") is True,
            "timeout_s": usage_timeout_s(entry),
            "identity_pinned": bool(entry.get("sha256")),
        })
    if args.json:
        print(json.dumps({"adapters": rows, "findings": findings,
                          "ok": not config_error, "runtime_version": VERSION},
                         ensure_ascii=False, sort_keys=True))
        return USAGE_EXIT_CONFIG if config_error else USAGE_EXIT_OK
    if not rows and not findings:
        print("no usage adapters configured (run: usage init)")
    for row in rows:
        state = "enabled" if row["enabled"] else "disabled"
        pin = "pinned" if row["identity_pinned"] else "unpinned"
        print(f"{row['name']}  agent={row['agent']} kind={row['kind']} {state} {pin} timeout={row['timeout_s']:g}s")
    print_usage_findings(findings)
    return USAGE_EXIT_CONFIG if config_error else USAGE_EXIT_OK


def cmd_usage_adapters_check(args):
    agent_filter, agent_err = usage_agent_filter(args.agent)
    if agent_err:
        print(f"m8shift-runtime: {agent_err}", file=sys.stderr)
        return USAGE_EXIT_CONFIG
    entries, findings, config_error = load_usage_config()
    probed = []
    if not config_error:
        enabled, _skipped = selected_usage_entries(entries, agent_filter)
        for entry in enabled:
            name = entry.get("name", "")
            doc, _raw, err, scan_warnings = run_usage_adapter(entry)
            if err:
                record_usage_adapter_error(name, entry.get("agent", ""), err)
                findings.append({"severity": "error", "check": "usage.probe",
                                 "message": f"{name}: {err}"})
                probed.append({"name": name, "ok": False})
                continue
            snapshot, warnings = normalize_usage_snapshot(
                doc, agent=entry.get("agent", ""), adapter_name=name,
                kind=entry.get("kind", ""))
            if snapshot is None:
                record_usage_adapter_error(name, entry.get("agent", ""), warnings[0])
                findings.append({"severity": "error", "check": "usage.probe",
                                 "message": f"{name}: {warnings[0]}"})
                probed.append({"name": name, "ok": False})
                continue
            for message in warnings:
                findings.append(usage_normalization_finding(name, message))
            for message in scan_warnings:
                findings.append({"severity": "warning", "check": "usage.scan",
                                 "message": f"{name}: {message}"})
            measurement = snapshot.get("measurement") \
                if isinstance(snapshot.get("measurement"), dict) else None
            state = measurement.get("state") if measurement else None
            if state in ("degraded", "unavailable"):
                reason = measurement.get("reason")
                detail = f" ({reason})" if reason else ""
                findings.append({
                    "severity": "error", "check": f"usage.{state}",
                    "message": (f"{name}: usage measurement {state}{detail}; "
                                "adapter probe did not establish a usable reading"),
                })
                probed.append({"name": name, "ok": False,
                               "measurement": measurement})
            else:
                row = {"name": name, "ok": True}
                if measurement is not None:
                    row["measurement"] = measurement
                probed.append(row)
    ok = not any(f["severity"] == "error" for f in findings)
    if args.json:
        print(json.dumps({"ok": ok, "probed": probed, "findings": findings,
                          "runtime_version": VERSION},
                         ensure_ascii=False, sort_keys=True))
        return USAGE_EXIT_OK if ok else USAGE_EXIT_CONFIG
    if not findings:
        print("✓ usage adapters config OK"
              + (f" ({len(probed)} enabled adapter(s) probed)" if probed else " (no enabled adapters probed)"))
    print_usage_findings(findings)
    return USAGE_EXIT_OK if ok else USAGE_EXIT_CONFIG


def collect_usage_snapshots(agent_filter, warn_threshold, limit_threshold,
                            include_raw_excerpt):
    """Shared PR A/PR B snapshot collection: runs the enabled adapters and appends
    each normalized snapshot to the ledger. Returns
    (results, findings, had_adapter_error, skipped_disabled, config_error)."""
    entries, findings, config_error = load_usage_config()
    if config_error:
        return [], findings, False, 0, True
    budgets, budget_findings = load_usage_budgets()      # Slice 4: opt-in, absent => {}
    findings.extend(budget_findings)
    enabled, skipped_disabled = selected_usage_entries(entries, agent_filter)
    results = []
    had_adapter_error = False
    for entry in enabled:
        name = entry.get("name", "")
        agent = entry.get("agent", "")
        doc, raw, err, scan_warnings = run_usage_adapter(entry)
        if err:
            had_adapter_error = True
            record_usage_adapter_error(name, agent, err)
            findings.append({"severity": "error", "check": "usage.adapter",
                             "message": f"{name}: {err}"})
            continue
        snapshot, warnings = normalize_usage_snapshot(
            doc, agent=agent, adapter_name=name, kind=entry.get("kind", ""),
            raw_text=raw, include_raw_excerpt=include_raw_excerpt,
            budget=budgets.get(agent))
        if snapshot is None:
            had_adapter_error = True
            record_usage_adapter_error(name, agent, warnings[0])
            findings.append({"severity": "error", "check": "usage.adapter",
                             "message": f"{name}: {warnings[0]}"})
            continue
        ledger_rows, ledger_findings = read_usage_ledger_diagnostic()
        findings.extend(ledger_findings)
        previous = latest_usage_snapshots(ledger_rows, []).get(agent)
        for reset in detect_usage_resets(previous, snapshot):
            append_jsonl(USAGE_LEDGER, runtime_event(
                "usage.reset_detected", agent=agent, payload=reset))
            findings.append({
                "severity": "warning", "check": "usage.reset_detected",
                "message": (f"{agent}: {reset['window']} cumulative vendor usage "
                            f"resynced {reset['previous_used_ratio']:g} -> "
                            f"{reset['used_ratio']:g}"
                            + (" (out-of-band reset)" if reset["out_of_band"] else "")),
            })
        append_jsonl(USAGE_LEDGER, runtime_event(
            "usage.snapshot", agent=agent, payload={"snapshot": snapshot}))
        classification = classify_usage_ratio(
            snapshot["decision_ratio"], warn_threshold, limit_threshold)
        if classification == "unknown":
            findings.append({"severity": "warning", "check": "usage.unknown",
                             "message": f"{name}: usage unknown for {agent}; fail-open (no pause)"})
        for message in warnings:
            findings.append(usage_normalization_finding(name, message))
        # jsonl_scan diagnostics (cap-hit / schema-drift) travel back with the doc.
        for message in scan_warnings:
            findings.append({"severity": "warning", "check": "usage.scan",
                             "message": f"{name}: {message}"})
        results.append({"adapter": name, "classification": classification,
                        "snapshot": snapshot})
    if not enabled:
        findings.append({"severity": "warning", "check": "usage.no_adapter",
                         "message": "no enabled usage adapter matched; usage unknown (fail-open)"})
    return results, findings, had_adapter_error, skipped_disabled, False


def detect_usage_resets(previous, current):
    """Describe authoritative cumulative ratios that moved backwards.

    Remaining quota may increase only at a reset.  A provider value is
    authoritative, so we resync immediately rather than forcing local monotonic
    accumulation.  An unchanged reset timestamp makes the reset out-of-band
    (for example, an operator-triggered full account reset).
    """
    if not isinstance(previous, dict) or not isinstance(current, dict):
        return []
    previous_source = previous.get("source") or {}
    current_source = current.get("source") or {}
    if previous_source.get("provenance") != "official" \
            or current_source.get("provenance") != "official":
        return []

    def by_kind(snapshot):
        windows = snapshot.get("windows")
        if not isinstance(windows, list):
            return {}
        return {w.get("kind"): w for w in windows
                if isinstance(w, dict) and isinstance(w.get("kind"), str)}

    before = by_kind(previous)
    events = []
    for kind, after in by_kind(current).items():
        prior = before.get(kind)
        if not isinstance(prior, dict):
            continue
        old = prior.get("used_ratio")
        new = after.get("used_ratio")
        if _usage_remaining_ratio(old) is None or _usage_remaining_ratio(new) is None:
            continue
        if new >= old:
            continue
        events.append({
            "schema": "m8shift.usage.reset-detected.v1",
            "window": kind,
            "previous_used_ratio": old,
            "used_ratio": new,
            "remaining_ratio": after.get("remaining_ratio"),
            "previous_resets_at": prior.get("resets_at"),
            "resets_at": after.get("resets_at"),
            "out_of_band": bool(after.get("resets_at"))
                           and prior.get("resets_at") == after.get("resets_at"),
        })
    return events


def cmd_usage_snapshot(args):
    agent_filter, agent_err = usage_agent_filter(args.agent)
    if agent_err:
        print(f"m8shift-runtime: {agent_err}", file=sys.stderr)
        return USAGE_EXIT_CONFIG
    results, findings, had_adapter_error, skipped_disabled, config_error = \
        collect_usage_snapshots(agent_filter, args.warn_threshold,
                                args.limit_threshold, args.raw_excerpt)
    if config_error:
        if args.json:
            print(json.dumps({"ok": False, "snapshots": [], "findings": findings,
                              "runtime_version": VERSION},
                             ensure_ascii=False, sort_keys=True))
        else:
            print_usage_findings(findings)
        return USAGE_EXIT_CONFIG
    code = usage_exit_code({r["classification"] for r in results}, had_adapter_error)
    if args.json:
        print(json.dumps({"ok": code in (USAGE_EXIT_OK, USAGE_EXIT_NEAR_LIMIT, USAGE_EXIT_LIMIT_HIT),
                          "exit_code": code, "snapshots": results,
                          "skipped_disabled": skipped_disabled, "findings": findings,
                          "runtime_version": VERSION},
                         ensure_ascii=False, sort_keys=True))
        return code
    for r in results:
        s = r["snapshot"]
        tokens = f"{s['used_tokens']}/{s['limit_tokens']}" \
            if s["used_tokens"] is not None and s["limit_tokens"] is not None else "-"
        print(f"{s['agent']}  {r['classification']}  {usage_remaining_display(s)} "
              f"tokens={tokens} "
              f"adapter={r['adapter']} captured={s['captured_at']}")
    print_usage_findings(findings)
    return code


def read_usage_ledger_diagnostic():
    """Tolerant usage.jsonl reader: malformed lines become warning findings, never crashes."""
    rows, findings = [], []
    try:
        with open(USAGE_LEDGER, encoding="utf-8") as fh:
            for n, line in enumerate(fh, 1):
                if not line.strip():
                    continue
                try:
                    row = json.loads(line)
                except (json.JSONDecodeError, RecursionError, ValueError) as e:
                    findings.append({"severity": "warning", "check": "usage.ledger",
                                     "message": f".m8shift/runtime/usage.jsonl:{n}: {e}"})
                    continue
                if isinstance(row, dict):
                    rows.append(row)
                else:
                    findings.append({"severity": "warning", "check": "usage.ledger",
                                     "message": f".m8shift/runtime/usage.jsonl:{n}: not a JSON object"})
    except FileNotFoundError:
        pass
    except OSError as e:
        findings.append({"severity": "warning", "check": "usage.ledger", "message": str(e)})
    return rows, findings


def latest_usage_snapshots(rows, findings):
    latest = {}
    core = load_core()
    for row in rows:
        if row.get("type") != "usage.snapshot":
            continue
        snapshot = (row.get("payload") or {}).get("snapshot") \
            if isinstance(row.get("payload"), dict) else None
        if not isinstance(snapshot, dict) or snapshot.get("schema") != USAGE_SNAPSHOT_SCHEMA:
            findings.append({"severity": "warning", "check": "usage.ledger",
                             "message": "usage.snapshot event without a valid "
                                        f"{USAGE_SNAPSHOT_SCHEMA} payload skipped"})
            continue
        agent = snapshot.get("agent")
        if not isinstance(agent, str) or not agent:
            findings.append({"severity": "warning", "check": "usage.ledger",
                             "message": "usage.snapshot event without agent skipped"})
            continue
        latest[agent] = core.usage_observed_snapshot(snapshot)  # last one wins
    return latest


def usage_ledger_report(agent_filter, warn_threshold, limit_threshold, stale_after_minutes):
    """Freshest ledger snapshot per agent, classified with staleness degradation
    (shared by `usage status` and the PR B guard family). Returns
    (report_rows, latest_snapshots_by_agent, findings)."""
    rows, findings = read_usage_ledger_diagnostic()
    latest = latest_usage_snapshots(rows, findings)
    if agent_filter:
        latest = {agent: snap for agent, snap in latest.items() if agent == agent_filter}
    stale_after_s = max(0, stale_after_minutes) * 60
    report = []
    for agent in sorted(latest):
        snapshot = latest[agent]
        captured = parse_utc(snapshot.get("captured_at", ""))
        age_s = int((now() - captured).total_seconds()) if captured else None
        stale = age_s is None or age_s > stale_after_s
        classification = classify_usage_ratio(
            snapshot.get("decision_ratio"), warn_threshold, limit_threshold)
        effective = classification
        measurement = snapshot.get("measurement")
        if not (isinstance(measurement, dict)
                and measurement.get("state") in USAGE_MEASUREMENT_STATES
                and (measurement.get("reason") is None
                     or (isinstance(measurement.get("reason"), str)
                         and USAGE_MEASUREMENT_REASON_RE.fullmatch(
                             measurement["reason"])))
                and (measurement.get("state") != "degraded"
                     or bool(measurement.get("reason")))
                and (measurement.get("state") != "measured"
                     or measurement.get("reason") is None)):
            measurement = None
        if stale:
            effective = "unknown"
            findings.append({"severity": "warning", "check": "usage.stale",
                             "message": f"{agent}: latest snapshot is stale "
                                        f"(older than {stale_after_minutes}m); "
                                        "treated as unknown (fail-open)"})
        elif classification == "unknown":
            state = measurement.get("state") if measurement else None
            reason = measurement.get("reason") if measurement else None
            if state in ("degraded", "unavailable"):
                detail = f" ({reason})" if reason else ""
                findings.append({
                    "severity": "warning", "check": f"usage.{state}",
                    "message": (f"{agent}: usage measurement {state}{detail}; "
                                "fail-open (no pause)"),
                })
            else:
                findings.append({"severity": "warning", "check": "usage.unknown",
                                 "message": f"{agent}: usage unknown; fail-open (no pause)"})
        report.append({
            "agent": agent,
            "adapter": (snapshot.get("source") or {}).get("adapter", ""),
            "captured_at": snapshot.get("captured_at", ""),
            "age_seconds": age_s,
            "stale": stale,
            "decision_ratio": snapshot.get("decision_ratio"),
            "used_ratio": snapshot.get("used_ratio"),
            "remaining_ratio": snapshot.get("remaining_ratio"),
            "usage_window": snapshot.get("usage_window"),
            "windows": snapshot.get("windows") if isinstance(snapshot.get("windows"), list) else [],
            "used_tokens": snapshot.get("used_tokens"),
            "limit_tokens": snapshot.get("limit_tokens"),
            "classification": effective,
            "measurement": measurement,
        })
    if not report:
        findings.append({"severity": "warning", "check": "usage.no_data",
                         "message": "no usage snapshots recorded; usage unknown (fail-open)"})
    return report, latest, findings


def usage_remaining_display(snapshot):
    """Primary weekly, secondary 5h remaining quota for human CLI surfaces."""
    windows = snapshot.get("windows") if isinstance(snapshot, dict) else None
    windows = windows if isinstance(windows, list) else []
    by_kind = {w.get("kind"): w for w in windows
               if isinstance(w, dict) and isinstance(w.get("kind"), str)}
    parts = []
    for kind, label in (("weekly", "weekly"), ("session_5h", "5h")):
        row = by_kind.get(kind)
        remaining = _usage_remaining_ratio(
            row.get("used_ratio") if isinstance(row, dict) else None)
        value = "n/a" if remaining is None else f"{round(remaining * 100):d}%"
        parts.append(f"{label} left {value}")
    return " - ".join(parts)


def cmd_usage_status(args):
    agent_filter, agent_err = usage_agent_filter(args.agent)
    if agent_err:
        print(f"m8shift-runtime: {agent_err}", file=sys.stderr)
        return USAGE_EXIT_CONFIG
    report, _latest, findings = usage_ledger_report(
        agent_filter, args.warn_threshold, args.limit_threshold, args.stale_after_minutes)
    code = usage_exit_code({row["classification"] for row in report}, False)
    if args.json:
        print(json.dumps({"ok": True, "exit_code": code, "agents": report,
                          "findings": findings, "runtime_version": VERSION},
                         ensure_ascii=False, sort_keys=True))
        return code
    print(f"m8shift-runtime.py v{VERSION}")
    print("── usage status (advisory, read-only) ─")
    for row in report:
        tokens = f"{row['used_tokens']}/{row['limit_tokens']}" \
            if row["used_tokens"] is not None and row["limit_tokens"] is not None else "-"
        freshness = "stale" if row["stale"] else "fresh"
        measurement = row.get("measurement") or {}
        measurement_text = measurement.get("state", "legacy-unknown")
        if measurement.get("reason"):
            measurement_text += f"({measurement['reason']})"
        print(f"{row['agent']}  {row['classification']}  {usage_remaining_display(row)} "
              f"tokens={tokens} "
              f"measurement={measurement_text} {freshness} "
              f"captured={row['captured_at'] or '-'}")
    print_usage_findings(findings)
    return code


# ── RFC 040 PR B — guard / watch / wait / resume (completes the usage block) ──
#
# PR B charter + #88 amendment: guard/watch/wait are read-only except that
# `--apply` may write one target record under usage-holds/ plus a usage.jsonl
# audit event. New applies NEVER transition the relay; only legacy singleton +
# global-cooldown recovery may call core `resume`. The companion never edits
# M8SHIFT.md/LOCK itself, never interrupts or force-claims a WORKING_* lock,
# never launches a provider, never opens the network, and NEVER resumes
# automatically — the only road back is an explicit `usage resume` invocation.
# Exit codes follow
# the RFC 040 GENERAL table (PR B constants above), not the PR A read-only
# mapping, which stays pinned to the five read-only commands.


def parse_usage_cooldown_note(note):
    """Recognize the core cooldown LOCK-note signature
    (`cooldown until <ISO> for <agent|any>: <reason>`). Returns
    {"until", "resume_for"} or None for any other note (operator pause)."""
    m = USAGE_COOLDOWN_NOTE_RE.match(note or "")
    if not m:
        return None
    return {"until": m.group(1), "resume_for": m.group(2)}


def usage_relay_snapshot():
    """Read-only relay view for the guard family (state/holder/turn/note).
    A missing or unreadable relay yields {} — callers degrade gracefully."""
    try:
        core = load_core()
        _, lk = load_status(core)
    except (SystemExit, Exception):
        return {}
    return {
        "state": lk.get("state", ""),
        "holder": lk.get("holder", ""),
        "turn": lk.get("turn", ""),
        "note": lk.get("note", ""),
    }


def run_core_command(argv_tail, timeout=USAGE_CORE_TIMEOUT_S):
    """PR B core interaction: an argv subprocess to the project's own m8shift.py
    beside this companion (resolved like the listener resolves its runner) —
    never a shell string, never an inlined core transition. Capture is bounded
    through the PR A adapter runner. Returns (returncode, stdout, stderr,
    error_message); returncode is None when the call never completed."""
    if not os.path.isfile(CORE_PATH):
        return None, "", "", f"missing core at {os.path.relpath(CORE_PATH, HERE)}"
    argv = [sys.executable, CORE_PATH] + [str(a) for a in argv_tail]
    try:
        rc, out_b, err_b, overflowed, timed_out = run_usage_adapter_bounded(
            argv, timeout, USAGE_MAX_STDOUT_BYTES)
    except OSError as e:
        return None, "", "", f"core call failed to start: {e}"
    if timed_out:
        return None, "", "", f"core call timed out after {timeout:g}s"
    if overflowed:
        return None, "", "", "core call stdout exceeded the byte cap"
    return (rc, out_b.decode("utf-8", errors="replace"),
            err_b.decode("utf-8", errors="replace"), "")


def core_argv_display(argv_tail):
    """Audit-friendly core argv for sidecar events (relative names only — the
    sidecars must never record host-specific absolute paths)."""
    return ["python3", "m8shift.py"] + [str(a) for a in argv_tail]


def usage_hold_path(agent):
    return os.path.join(USAGE_HOLDS_DIR, f"{agent}.json")


def validate_usage_hold_doc(doc, path, *, expected_agent="", legacy=False):
    rel = os.path.relpath(path, HERE)
    schema = USAGE_HOLD_LEGACY_SCHEMA if legacy else USAGE_HOLD_SCHEMA
    keys = {"schema", "agent", "placed_at", "resets_at", "reason",
            "source", "snapshot_ref"}
    if not legacy:
        keys.add("binding_window")
    if not isinstance(doc, dict) or set(doc) != keys or doc.get("schema") != schema:
        return f"{rel}: expected exact {schema} fields"
    agent = doc.get("agent")
    if not isinstance(agent, str) or not AGENT_RE.fullmatch(agent):
        return f"{rel}: agent is invalid"
    if expected_agent and agent != expected_agent:
        return f"{rel}: agent does not match target {expected_agent}"
    if not isinstance(doc.get("placed_at"), str) or not parse_utc(doc["placed_at"]):
        return f"{rel}: placed_at must be UTC ISO 8601 (YYYY-MM-DDTHH:MM:SSZ)"
    reset = doc.get("resets_at")
    if ((not legacy and (not isinstance(reset, str) or not parse_utc(reset)))
            or (legacy and reset is not None
                and (not isinstance(reset, str) or not parse_utc(reset)))):
        return f"{rel}: resets_at must be UTC ISO 8601 (YYYY-MM-DDTHH:MM:SSZ)" \
               + (" or null" if legacy else "")
    if doc.get("source") != USAGE_HOLD_SOURCE:
        return f"{rel}: source must be {USAGE_HOLD_SOURCE}"
    for field in ("reason", "snapshot_ref"):
        if not isinstance(doc.get(field), str) or not doc[field]:
            return f"{rel}: {field} must be a non-empty string"
    if not legacy:
        binding = doc.get("binding_window")
        if (not isinstance(binding, dict) or set(binding) != {"kind", "resets_at"}
                or not isinstance(binding.get("kind"), str) or not binding["kind"]
                or binding.get("resets_at") != doc.get("resets_at")
                or not parse_utc(binding.get("resets_at"))):
            return f"{rel}: binding_window is invalid"
    return None


def _read_usage_hold_path(path, *, expected_agent="", legacy=False):
    try:
        reject_symlinked_runtime_path(path)
        if os.name == "nt":  # pragma: no cover - Windows lacks openat dir_fd support
            st = os.lstat(path)
            if stat.S_ISLNK(st.st_mode) or not stat.S_ISREG(st.st_mode):
                return None, f"{os.path.relpath(path, HERE)}: hold is not a plain file"
            if st.st_size > USAGE_HOLD_MAX_BYTES:
                return None, f"{os.path.relpath(path, HERE)}: hold exceeds the size limit"
            with open(path, "rb") as fh:
                raw = fh.read(USAGE_HOLD_MAX_BYTES + 1)
            if len(raw) > USAGE_HOLD_MAX_BYTES:
                return None, f"{os.path.relpath(path, HERE)}: hold exceeds the size limit"
            doc = json.loads(raw.decode("utf-8"))
            validation = validate_usage_hold_doc(
                doc, path, expected_agent=expected_agent, legacy=legacy)
            return (None, validation) if validation else (doc, None)
        dir_flags = os.O_RDONLY
        if hasattr(os, "O_DIRECTORY"):
            dir_flags |= os.O_DIRECTORY
        if hasattr(os, "O_NOFOLLOW"):
            dir_flags |= os.O_NOFOLLOW
        dir_fd = os.open(os.path.dirname(path), dir_flags)
        try:
            file_flags = os.O_RDONLY
            if hasattr(os, "O_NOFOLLOW"):
                file_flags |= os.O_NOFOLLOW
            if hasattr(os, "O_NONBLOCK"):
                file_flags |= os.O_NONBLOCK
            fd = os.open(os.path.basename(path), file_flags, dir_fd=dir_fd)
            try:
                st = os.fstat(fd)
                if not stat.S_ISREG(st.st_mode):
                    return None, f"{os.path.relpath(path, HERE)}: hold is not a plain file"
                if st.st_size > USAGE_HOLD_MAX_BYTES:
                    return None, f"{os.path.relpath(path, HERE)}: hold exceeds the size limit"
                raw = os.read(fd, USAGE_HOLD_MAX_BYTES + 1)
            finally:
                os.close(fd)
        finally:
            os.close(dir_fd)
        if len(raw) > USAGE_HOLD_MAX_BYTES:
            return None, f"{os.path.relpath(path, HERE)}: hold exceeds the size limit"
        doc = json.loads(raw.decode("utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError, RecursionError,
            ValueError, SystemExit) as exc:
        return None, f"{os.path.relpath(path, HERE)}: unreadable or malformed ({exc.__class__.__name__})"
    if not isinstance(doc, dict):
        return None, f"{os.path.relpath(path, HERE)}: expected object"
    validation = validate_usage_hold_doc(
        doc, path, expected_agent=expected_agent, legacy=legacy)
    return (None, validation) if validation else (doc, None)


def atomic_write_usage_hold(agent, row):
    """Write one target record through a pinned, no-follow directory fd."""
    reject_symlinked_runtime_path(USAGE_HOLDS_DIR)
    os.makedirs(USAGE_HOLDS_DIR, exist_ok=True)
    reject_symlinked_runtime_path(USAGE_HOLDS_DIR)
    if os.name == "nt":  # pragma: no cover - Windows lacks openat dir_fd support
        atomic_write_json(usage_hold_path(agent), row)
        return
    dir_flags = os.O_RDONLY
    if hasattr(os, "O_DIRECTORY"):
        dir_flags |= os.O_DIRECTORY
    if hasattr(os, "O_NOFOLLOW"):
        dir_flags |= os.O_NOFOLLOW
    dir_fd = os.open(USAGE_HOLDS_DIR, dir_flags)
    tmp = f".{agent}.tmp.{os.getpid()}.{uuid.uuid4().hex}"
    target = f"{agent}.json"
    try:
        flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL
        if hasattr(os, "O_NOFOLLOW"):
            flags |= os.O_NOFOLLOW
        fd = os.open(tmp, flags, 0o600, dir_fd=dir_fd)
        try:
            data = (json.dumps(row, ensure_ascii=False, sort_keys=True, indent=2)
                    + "\n").encode("utf-8")
            with os.fdopen(fd, "wb", closefd=False) as fh:
                fh.write(data)
                fh.flush()
                os.fsync(fd)
        finally:
            os.close(fd)
        os.replace(tmp, target, src_dir_fd=dir_fd, dst_dir_fd=dir_fd)
    finally:
        try:
            os.unlink(tmp, dir_fd=dir_fd)
        except FileNotFoundError:
            pass
        os.close(dir_fd)


def unlink_usage_hold_path(path):
    reject_symlinked_runtime_path(path)
    if os.name == "nt":  # pragma: no cover - Windows lacks openat dir_fd support
        os.remove(path)
        return
    dir_flags = os.O_RDONLY
    if hasattr(os, "O_DIRECTORY"):
        dir_flags |= os.O_DIRECTORY
    if hasattr(os, "O_NOFOLLOW"):
        dir_flags |= os.O_NOFOLLOW
    dir_fd = os.open(os.path.dirname(path), dir_flags)
    try:
        os.unlink(os.path.basename(path), dir_fd=dir_fd)
    finally:
        os.close(dir_fd)


def read_usage_hold(agent=None):
    """Read one target hold, with a legacy-singleton fallback.

    New records are independently addressable, so malformed data fails closed
    only for the requested agent.  With no target, return a hold only when it is
    unambiguous; callers that need to clear one of several holds must pass
    ``--agent``.
    """
    if agent:
        path = usage_hold_path(agent)
        if os.path.lexists(path):
            return _read_usage_hold_path(path, expected_agent=agent)
        if os.path.lexists(USAGE_HOLD_LEGACY):
            hold, err = _read_usage_hold_path(
                USAGE_HOLD_LEGACY, expected_agent=agent, legacy=True)
            if err and "agent does not match target" in err:
                return None, None
            return hold, err
        return None, None
    records = []
    if os.path.lexists(USAGE_HOLD_LEGACY):
        hold, err = _read_usage_hold_path(USAGE_HOLD_LEGACY, legacy=True)
        if err:
            return None, err
        records.append(hold)
    if os.path.isdir(USAGE_HOLDS_DIR) and not os.path.islink(USAGE_HOLDS_DIR):
        for name in sorted(os.listdir(USAGE_HOLDS_DIR)):
            if not name.endswith(".json"):
                continue
            target = name[:-5]
            if not AGENT_RE.fullmatch(target):
                continue
            hold, err = _read_usage_hold_path(
                usage_hold_path(target), expected_agent=target)
            if err:
                return None, err
            records.append(hold)
    return (records[0], None) if len(records) == 1 else (None, None)


def usage_snapshot_ref(snapshot):
    adapter = (snapshot.get("source") or {}).get("adapter", "")
    return (".m8shift/runtime/usage.jsonl#"
            f"{snapshot.get('captured_at', '')}/{snapshot.get('agent', '')}/{adapter}")


def usage_binding_window(snapshot, limit_threshold):
    """Return the exact window that produced ``decision_ratio``.

    Applying a hold is refused unless the normalized ``decision_window`` maps
    back to a real at-limit window and names a future reset.  There is no
    fallback to an earlier unrelated window and no invented deadline.
    """
    binding = snapshot.get("decision_window")
    if (not isinstance(binding, dict) or set(binding) != {"kind", "resets_at"}
            or not isinstance(binding.get("kind"), str) or not binding["kind"]
            or not isinstance(binding.get("resets_at"), str)):
        return None, "snapshot has no valid decision_window binding"
    reset = parse_utc(binding["resets_at"])
    if not reset or reset <= now():
        return None, "decision_window reset is invalid or not in the future"
    decision_ratio = snapshot.get("decision_ratio")
    matched = False
    for win in snapshot.get("windows") or []:
        if not isinstance(win, dict):
            continue
        if win.get("kind") != binding["kind"] or win.get("resets_at") != binding["resets_at"]:
            continue
        ratio = win.get("used_ratio")
        if ratio is None:
            used, limit = win.get("used"), win.get("limit")
            ratio = _usage_safe_ratio(used, limit) if isinstance(limit, int) and limit > 0 else None
        if (isinstance(ratio, (int, float)) and not isinstance(ratio, bool)
                and math.isfinite(ratio) and ratio >= limit_threshold
                and isinstance(decision_ratio, (int, float))
                and round(float(ratio), 4) == round(float(decision_ratio), 4)):
            matched = True
            break
    if not matched:
        return None, "decision_window does not match the at-limit decision ratio"
    return {"kind": binding["kind"], "resets_at": binding["resets_at"]}, None


def post_usage_hold(agent, binding_window, reason, snapshot_ref):
    """Atomically place/extend one agent's hold; peer records are untouched."""
    resets_at = binding_window["resets_at"]
    existing, err = read_usage_hold(agent)
    if err:
        return False, None, err
    if existing and existing.get("agent") == agent:
        old = parse_utc(existing.get("resets_at") or "")
        new = parse_utc(resets_at or "")
        if not new or (old and old >= new):
            return False, existing, None
    row = {
        "schema": USAGE_HOLD_SCHEMA,
        "agent": agent,
        "placed_at": iso(),
        "resets_at": resets_at,
        "reason": reason,
        "source": USAGE_HOLD_SOURCE,
        "snapshot_ref": snapshot_ref,
        "binding_window": dict(binding_window),
    }
    try:
        path = usage_hold_path(agent)
        atomic_write_usage_hold(agent, row)
    except (OSError, SystemExit) as e:
        return False, None, f"cannot write {os.path.relpath(path, HERE)}: {e}"
    return True, row, None


def clear_usage_hold(agent):
    """Delete only *agent*'s hold, falling back to its legacy singleton."""
    path = usage_hold_path(agent)
    if not os.path.lexists(path):
        legacy, legacy_err = read_usage_hold(agent)
        if legacy_err:
            return False, legacy_err
        path = USAGE_HOLD_LEGACY if legacy else path
    if not os.path.exists(path):
        return False, None
    try:
        unlink_usage_hold_path(path)
    except (OSError, SystemExit) as e:
        return False, f"cannot remove {os.path.relpath(path, HERE)}: {e}"
    return True, None


def append_usage_action_event(event_type, agent, payload):
    """Audit append for --apply/resume ACTIONS (mandatory per RFC 040 PR B;
    guard verdicts alone are never recorded)."""
    append_jsonl(USAGE_LEDGER, runtime_event(event_type, agent=agent, payload=payload))


def usage_worst_verdict(report):
    present = {row["classification"] for row in report}
    for verdict in USAGE_VERDICT_ORDER:
        if verdict in present:
            return verdict
    return "unknown"


def usage_pick_code(codes):
    for code in USAGE_GUARD_PRECEDENCE:
        if code in codes:
            return code
    return USAGE_GUARD_EXIT_OK


def usage_apply_hold(agent, row, snapshot, relay, args):
    """Place a target-only admission hold for a ``limit_hit`` agent.

    The relay LOCK is deliberately read-only here: no global cooldown, no
    interrupt, no reroute.  A current target holder may finish its work; the
    hold is enforced at its next claim/listener boundary.
    """
    findings = []
    state = relay.get("state", "")
    ratio = row.get("decision_ratio")
    ratio_txt = "-" if ratio is None else f"{ratio:g}"
    reason = (f"{agent} usage limit_hit (decision_ratio {ratio_txt} >= "
              f"limit threshold {args.limit_threshold:g})")
    ref = usage_snapshot_ref(snapshot)
    binding_window, binding_error = usage_binding_window(
        snapshot, args.limit_threshold)

    def warn(check, message):
        findings.append({"severity": "warning", "check": check, "message": message})

    if binding_error:
        findings.append({
            "severity": "error", "check": "usage.no_binding_reset",
            "message": f"{agent} hit its limit but {binding_error}; refusing "
                       "without changing the hold or relay"})
        return USAGE_GUARD_EXIT_ERROR, None, findings
    # Serialize target-hold publication with core claim. If claim wins first,
    # the agent is already WORKING and may finish; if the hold wins first, the
    # claim's in-lock gate observes it and refuses the new window.
    try:
        core = load_core()
        with core.file_lock():
            _text, locked = load_status(core)
            state = locked.get("state", "")
            written, hold_row, io_err = post_usage_hold(
                agent, binding_window, reason, ref)
    except (OSError, SystemExit) as exc:
        findings.append({"severity": "error", "check": "usage.hold_io",
                         "message": f"cannot serialize target hold with claim: {exc}"})
        return USAGE_GUARD_EXIT_IO, None, findings
    if io_err:
        findings.append({"severity": "error", "check": "usage.hold_io", "message": io_err})
        return USAGE_GUARD_EXIT_IO, None, findings
    own_working = state == f"WORKING_{agent.upper()}"
    event_type = "usage.hold_advisory" if own_working else "usage.hold_placed"
    action = ("advisory_hold" if own_working
              else ("hold_placed" if written else "hold_already_active"))
    append_usage_action_event(event_type, agent, {
        "action": action,
        "relay_state_before": state, "relay_state_after": state,
        "hold": hold_row, "snapshot_ref": ref,
        "binding_window": binding_window, "core": None,
    })
    if own_working:
        warn("usage.working",
             f"{agent} already holds the pen: target-only hold "
             f"{'posted' if written else 'already active'}; current work may checkpoint "
             "and append, but no later claim or listener launch is admitted")
    elif state == f"AWAITING_{agent.upper()}":
        warn("usage.solo_open_required",
             f"{agent} is awaited and now throttled; relay routing is unchanged — "
             "peer advancement requires the separate RFC 066 solo-open mechanism")
    else:
        warn("usage.hold_placed",
             f"target-only usage hold {'placed' if written else 'already active'} for "
             f"{agent} until {binding_window['resets_at']}; relay stayed {state or '-'}")
    code = USAGE_GUARD_EXIT_WORKING if own_working else USAGE_GUARD_EXIT_HOLD
    return code, {"action": action, "until": binding_window["resets_at"],
                  "binding_window": binding_window, "written": written,
                  "hold": hold_row}, findings


def usage_guard_evaluate(args, agent_filter, *, apply_mode, snapshot_findings=None,
                         snapshot_error=False):
    """Shared PR B evaluation (the guard command and each watch tick).
    Returns (exit_code, payload)."""
    findings = list(snapshot_findings or [])
    relay = usage_relay_snapshot()
    hold, hold_err = read_usage_hold(agent_filter)
    if hold_err:
        findings.append({"severity": "error", "check": "usage.hold", "message": hold_err})
        return USAGE_GUARD_EXIT_MALFORMED, {
            "verdict": "unknown", "agents": [], "relay": relay, "hold": None,
            "applied": None, "findings": findings}
    report, latest, ledger_findings = usage_ledger_report(
        agent_filter, args.warn_threshold, args.limit_threshold, args.stale_after_minutes)
    findings.extend(ledger_findings)
    verdict = usage_worst_verdict(report)
    codes = [USAGE_VERDICT_EXIT[verdict]]
    if snapshot_error:
        codes.append(USAGE_GUARD_EXIT_ERROR)
    applied = None
    if apply_mode:
        if verdict == "limit_hit":
            apply_row = next(r for r in report if r["classification"] == "limit_hit")
            apply_code, applied, apply_findings = usage_apply_hold(
                apply_row["agent"], apply_row, latest.get(apply_row["agent"], {}),
                relay, args)
            findings.extend(apply_findings)
            codes.append(apply_code)
            hold, _refresh_err = read_usage_hold(agent_filter)  # refresh after a possible write
        else:
            findings.append({"severity": "warning", "check": "usage.apply",
                             "message": f"verdict is {verdict}: nothing applied "
                                        "(holds are placed on limit_hit only)"})
    return usage_pick_code(codes), {
        "verdict": verdict, "agents": report, "relay": relay, "hold": hold,
        "applied": applied, "findings": findings,
        "advisories": [advice for row in report
                       if (advice := usage_checkpoint_advice(
                           row, latest.get(row["agent"], {}))) is not None]}


def print_usage_guard_result(command, code, payload, json_mode):
    if json_mode:
        out = dict(payload)
        out["ok"] = code in (USAGE_GUARD_EXIT_OK, USAGE_GUARD_EXIT_WARN,
                             USAGE_GUARD_EXIT_HOLD, USAGE_GUARD_EXIT_WORKING,
                             USAGE_GUARD_EXIT_UNKNOWN)
        out["exit_code"] = code
        out["runtime_version"] = VERSION
        print(json.dumps(out, ensure_ascii=False, sort_keys=True), flush=True)
        return code
    relay_state = (payload.get("relay") or {}).get("state") or "-"
    print(f"{command}: verdict={payload['verdict']} relay={relay_state} exit={code}",
          flush=True)
    for row in payload["agents"]:
        freshness = "stale" if row["stale"] else "fresh"
        print(f"  {row['agent']}  {row['classification']}  {usage_remaining_display(row)} "
              f"{freshness} "
              f"captured={row['captured_at'] or '-'}")
    applied = payload.get("applied")
    if not payload.get("advisory_suppressed"):
        for advice in payload.get("advisories", []):
            print("  usage.advisory: " + usage_advisory_message(advice))
    if applied:
        print(f"  applied: {applied.get('action')}")
    print_usage_findings(payload["findings"])
    return code


def cmd_usage_guard(args):
    agent_filter, agent_err = usage_agent_filter(args.agent)
    if agent_err:
        print(f"m8shift-runtime: {agent_err}", file=sys.stderr)
        return USAGE_GUARD_EXIT_USAGE
    if args.apply and not agent_filter:
        print("m8shift-runtime: usage guard --apply requires --agent", file=sys.stderr)
        return USAGE_GUARD_EXIT_USAGE
    code, payload = usage_guard_evaluate(args, agent_filter, apply_mode=args.apply)
    return print_usage_guard_result("usage guard", code, payload, args.json)


def run_usage_watch_probe(argv, timeout):
    """Run one fresh probe process with a whole-process-group deadline."""
    result = run_consult_process(
        argv, HERE, os.environ.copy(), timeout, USAGE_MAX_STDOUT_BYTES)
    if result["timed_out"]:
        return None, "probe timed out after %gs" % timeout
    if result["truncated"]:
        return None, "probe output exceeded the bounded capture"
    try:
        payload = json.loads(result["stdout"].decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError, ValueError) as exc:
        return None, "probe returned malformed JSON: %s" % exc
    if not isinstance(payload, dict):
        return None, "probe returned a non-object JSON value"
    return payload, ""


def usage_watch_effective_tick_timeout(args):
    """#565: the snapshot deadline is independent of the poll cadence.

    A short --interval (tests, tight loops) must not shrink the time a fresh
    interpreter gets to produce one snapshot; an explicit --tick-timeout wins.
    """
    if args.tick_timeout > 0:
        return float(args.tick_timeout)
    return USAGE_WATCH_PROBE_TIMEOUT_S


def usage_watch_tick_probe(args, agent):
    timeout = usage_watch_effective_tick_timeout(args)
    argv = [sys.executable, SELF_PATH, "usage", "snapshot", "--json",
            "--warn-threshold", str(args.warn_threshold),
        "--limit-threshold", str(args.limit_threshold)]
    if agent:
        argv.extend(["--agent", agent])
    payload, error = run_usage_watch_probe(argv, timeout)
    if error:
        return False, [{"severity": "error", "check": "usage.watch_tick",
                        "message": error}]
    findings = payload.get("findings") if isinstance(payload.get("findings"), list) else []
    findings = list(findings)
    snapshots = payload.get("snapshots") if isinstance(payload.get("snapshots"), list) else []
    readable = []
    for row in snapshots:
        snapshot = row.get("snapshot") if isinstance(row, dict) else None
        measurement = snapshot.get("measurement") if isinstance(snapshot, dict) \
            and isinstance(snapshot.get("measurement"), dict) else None
        state = measurement.get("state") if measurement else None
        if not usage_measurement_arrived(snapshot):
            reason = measurement.get("reason") if measurement else None
            detail = f" ({reason})" if reason else ""
            findings.append({
                "severity": "warning", "check": "usage.watch_measurement",
                "message": (f"usage measurement {state or 'invalid'}{detail}; "
                            "counted as an unsuccessful watcher read"),
            })
        else:
            # A legacy snapshot has no measurement field and retains the
            # pre-#313 success semantics. New official adapters succeed only
            # with their validated `measured` state.
            readable.append(row)
    success = bool(payload.get("ok") and snapshots and readable)
    no_adapter = bool(payload.get("ok") and not payload.get("snapshots")
                      and any(row.get("check") == "usage.no_adapter"
                              for row in findings if isinstance(row, dict)))
    if no_adapter:
        # An intentionally empty adapter set is observable configuration, not a
        # failed read. Keep the watcher healthy without inventing usage data.
        return True, findings
    if not success:
        findings.append({
            "severity": "warning", "check": "usage.watch_read_unknown",
            "message": "fresh tick produced no successful adapter snapshot",
        })
    return success, findings


def usage_watch_adapter_probe(agent, timeout=USAGE_WATCH_PROBE_TIMEOUT_S):
    argv = [sys.executable, SELF_PATH, "usage", "adapters", "check",
        "--agent", agent, "--json"]
    payload, error = run_usage_watch_probe(argv, timeout)
    if error:
        return False, error
    probed = payload.get("probed") if isinstance(payload.get("probed"), list) else []
    ok = bool(payload.get("ok") and probed and all(row.get("ok") for row in probed))
    return ok, "fresh adapter probe succeeded" if ok else \
        "fresh adapter probe did not produce a successful enabled adapter read"


def update_owned_usage_watch(agent, lease_id, updates):
    try:
        token = acquire_usage_watch_lock(agent)
    except ValueError:
        return False
    try:
        watch, err = read_usage_watch(agent)
        if err or watch.get("lease_id") != lease_id or watch.get("pid") != os.getpid():
            return False
        watch.update(updates)
        atomic_write_json(usage_watch_path(agent), watch)
        return True
    finally:
        release_usage_watch_lock(agent, token)


def register_usage_watch(args, agent):
    token = acquire_usage_watch_lock(agent)
    try:
        watch, err = read_usage_watch(agent)
        if err:
            raise ValueError("usage watcher registry is malformed: %s" % err)
        managed = bool(args.managed_lease and watch.get("lease_id") == args.managed_lease
                       and watch.get("pid") == os.getpid())
        if managed:
            lease_id = args.managed_lease
            started = watch.get("started") or iso()
        else:
            decision = usage_watch_start_decision(watch, replace=args.replace)
            if not decision["allowed"]:
                raise ValueError(
                    "a live watcher is already registered for %s (pid %s); "
                    "use --replace to terminate it and adopt the lease" %
                    (agent, watch.get("pid")))
            if decision["action"] == "replace" and not usage_watch_terminate(
                    watch.get("pid"), watch.get("process_start_ref", "")):
                raise ValueError("registered watcher could not be stopped for replacement")
            lease_id = uuid.uuid4().hex
            started = iso()
        row = write_usage_watch(
            agent, mode="apply" if args.apply else "advisory",
            interval=args.interval, started=started, phase="running",
            lease_id=lease_id, tick_timeout=usage_watch_effective_tick_timeout(args),
            desired_state="running")
        row.update({"warn_threshold": args.warn_threshold,
                    "limit_threshold": args.limit_threshold,
                    "stale_after_minutes": args.stale_after_minutes})
        atomic_write_json(usage_watch_path(agent), row)
        return lease_id
    finally:
        release_usage_watch_lock(agent, token)


def cmd_usage_watch_stop(args, agent):
    try:
        token = acquire_usage_watch_lock(agent)
    except ValueError as exc:
        print("m8shift-runtime: %s" % exc, file=sys.stderr)
        return USAGE_GUARD_EXIT_ERROR
    try:
        watch, err = read_usage_watch(agent)
        if err:
            print("m8shift-runtime: usage watcher registry is malformed: %s" % err,
                  file=sys.stderr)
            return USAGE_GUARD_EXIT_MALFORMED
        pid = watch.get("pid")
        was_alive = isinstance(pid, int) and pid_alive(pid)
        stopped = not was_alive or usage_watch_terminate(
            pid, watch.get("process_start_ref", ""))
        if not stopped:
            print("m8shift-runtime: registered watcher did not stop", file=sys.stderr)
            return USAGE_GUARD_EXIT_ERROR
        if not watch:
            watch = {
                "schema": USAGE_WATCH_SCHEMA, "kind": "usage_watch",
                "agent": agent, "pid": None, "process_start_ref": "",
                "lease_id": "",
                "mode": "advisory", "interval": USAGE_WATCH_INTERVAL_DEFAULT_S,
                "desired_state": "stopped",
                "started": iso(), "last_tick": "", "last_success": "",
                "phase": "stopped", "stopped_at": iso(),
                "tick_timeout": USAGE_WATCH_PROBE_TIMEOUT_S,
                "consecutive_unknown": 0, "total_ticks": 0,
                "successful_ticks": 0, "success_rate": None,
            }
            atomic_write_json(usage_watch_path(agent), watch)
        else:
            watch.update({"phase": "stopped", "desired_state": "stopped",
                          "pid": None, "process_start_ref": "", "lease_id": "",
                          "stopped_at": iso()})
            atomic_write_json(usage_watch_path(agent), watch)
    finally:
        release_usage_watch_lock(agent, token)
    payload = {"ok": True, "action": "stopped", "agent": agent,
               "pid": pid, "was_alive": was_alive, "runtime_version": VERSION}
    if args.json:
        print(json.dumps(payload, ensure_ascii=False, sort_keys=True))
    else:
        print("usage watch stop: %s stopped%s" %
              (agent, " (already inactive)" if not was_alive else ""))
    return USAGE_GUARD_EXIT_OK


def usage_watch_registry_agents(agent_filter):
    if agent_filter:
        return [agent_filter]
    try:
        names = os.listdir(USAGE_WATCHERS_DIR)
    except OSError:
        return []
    return sorted(name[:-5] for name in names
                  if name.endswith(".json") and AGENT_RE.fullmatch(name[:-5]))


def default_usage_watch(agent, *, desired_state="running"):
    """Build a conservative lifecycle record without probing or signalling."""
    return {
        "schema": USAGE_WATCH_SCHEMA, "kind": "usage_watch", "agent": agent,
        "mode": "advisory", "interval": USAGE_WATCH_INTERVAL_DEFAULT_S,
        "tick_timeout": USAGE_WATCH_PROBE_TIMEOUT_S, "phase": "stopped",
        "desired_state": desired_state, "pid": None, "process_start_ref": "",
        "lease_id": "", "started": iso(), "last_tick": "", "last_success": "",
        "consecutive_unknown": 0, "total_ticks": 0, "successful_ticks": 0,
        "success_rate": None,
    }


def quarantine_usage_watch(agent):
    """Move a malformed derived registry aside and return its sidecar path."""
    path = usage_watch_path(agent)
    quarantine = "%s.malformed-%s-%s" % (
        path, dt.datetime.now(dt.timezone.utc).strftime("%Y%m%dT%H%M%SZ"),
        uuid.uuid4().hex)
    os.replace(path, quarantine)
    return quarantine


def usage_watch_residual_hold_finding(agent, args):
    hold, err = read_usage_hold(agent)
    if err or not hold:
        return None
    report, _latest, _findings = usage_ledger_report(
        agent, args.warn_threshold, args.limit_threshold, args.stale_after_minutes)
    if usage_worst_verdict(report) != "ok":
        return None
    return {"severity": "warning", "check": "usage.hold_residual",
            "message": ("%s has a residual hold after a fresh ok verdict; remedy: "
                        "usage resume --agent %s" % (agent, agent))}


def cmd_usage_watch_reconcile(args, agent_filter):
    findings = []
    results = []
    for agent in usage_watch_registry_agents(agent_filter):
        malformed_note = ""
        try:
            token = acquire_usage_watch_lock(agent)
        except ValueError as exc:
            findings.append({"severity": "error", "check": "usage.watch_lock",
                             "message": "%s: %s" % (agent, exc)})
            results.append({"agent": agent, "action": "busy",
                            "health": "unknown", "pid": None})
            continue
        try:
            watch, err = read_usage_watch(agent)
            if err:
                quarantine = quarantine_usage_watch(agent)
                watch = default_usage_watch(agent, desired_state="stopped")
                atomic_write_json(usage_watch_path(agent), watch)
                malformed_note = "%s quarantined as %s" % (err, os.path.basename(quarantine))
            if not watch:
                watch = default_usage_watch(agent)
            health = usage_watch_health(watch)
        finally:
            release_usage_watch_lock(agent, token)

        # Adapter subprocesses may block for their full deadline. Never hold the
        # registry transaction while probing external state.
        probe_ok = False
        probe_note = ""
        if health["status"] in ("stale", "degraded"):
            probe_ok, probe_note = usage_watch_adapter_probe(agent)

        try:
            token = acquire_usage_watch_lock(agent)
        except ValueError as exc:
            findings.append({"severity": "error", "check": "usage.watch_lock",
                             "message": "%s: %s" % (agent, exc)})
            results.append({"agent": agent, "action": "busy",
                            "health": health["status"], "pid": watch.get("pid")})
            continue
        try:
            watch, err = read_usage_watch(agent)
            if err:
                quarantine = quarantine_usage_watch(agent)
                watch = default_usage_watch(agent, desired_state="stopped")
                atomic_write_json(usage_watch_path(agent), watch)
                malformed_note = "%s quarantined as %s" % (err, os.path.basename(quarantine))
            health = usage_watch_health(watch)
            decision = usage_watch_reconcile_decision(
                watch, probe_ok=(probe_ok if health["status"] in ("stale", "degraded")
                                 else False))
            action = decision["action"]
            finding_check = decision.get("finding_check", "usage.watch_health")
            if malformed_note:
                action = "quarantined"
                findings.append({"severity": "warning", "check": "usage.watch_registry",
                                 "message": "%s: %s; watcher left durably stopped" %
                                 (agent, malformed_note)})
            elif action == "recycle":
                if not usage_watch_terminate(
                        watch.get("pid"), watch.get("process_start_ref", "")):
                    action = "investigate"
                    finding_check = "usage.watch_terminate_failed"
                    probe_note = "stale/degraded watcher could not be terminated"
                else:
                    watch = spawn_usage_watch(agent, watch)
                    action = "recycled"
            elif action == "start":
                watch = spawn_usage_watch(agent, watch)
                action = "started"
            elif action == "keep":
                action = "kept"
            elif action == "keep_stopped":
                action = "stopped"
            if action == "investigate":
                findings.append({"severity": "warning", "check": finding_check,
                                 "message": "%s: %s; %s" %
                                 (agent, health["finding"], probe_note or "probe unavailable")})
            results.append({"agent": agent, "action": action,
                            "health": health["status"], "pid": watch.get("pid")})
        finally:
            release_usage_watch_lock(agent, token)
        residual = usage_watch_residual_hold_finding(agent, args)
        if residual:
            findings.append(residual)
    payload = {"ok": not any(f["severity"] == "error" for f in findings),
               "watchers": results, "findings": findings,
               "runtime_version": VERSION}
    if args.json:
        print(json.dumps(payload, ensure_ascii=False, sort_keys=True))
    else:
        for row in results:
            print("usage watch reconcile: %s %s (health=%s pid=%s)" %
                  (row["agent"], row["action"], row["health"], row.get("pid") or "-"))
        print_usage_findings(findings)
    return USAGE_GUARD_EXIT_ERROR if not payload["ok"] else USAGE_GUARD_EXIT_OK


def cmd_usage_watch(args):
    agent_filter, agent_err = usage_agent_filter(args.agent)
    if agent_err:
        print(f"m8shift-runtime: {agent_err}", file=sys.stderr)
        return USAGE_GUARD_EXIT_USAGE
    action = args.watch_action or "run"
    if action == "stop":
        if not agent_filter:
            print("m8shift-runtime: usage watch stop requires --agent", file=sys.stderr)
            return USAGE_GUARD_EXIT_USAGE
        return cmd_usage_watch_stop(args, agent_filter)
    if action == "reconcile":
        return cmd_usage_watch_reconcile(args, agent_filter)
    if args.apply and not agent_filter:
        print("m8shift-runtime: usage watch --apply requires --agent", file=sys.stderr)
        return USAGE_GUARD_EXIT_USAGE
    if args.interval <= 0:
        print("m8shift-runtime: --interval must be > 0 (fractional seconds allowed)",
              file=sys.stderr)
        return USAGE_GUARD_EXIT_USAGE
    if args.max_ticks < 0:
        print("m8shift-runtime: --max-ticks must be >= 0", file=sys.stderr)
        return USAGE_GUARD_EXIT_USAGE
    if args.tick_timeout < 0:
        print("m8shift-runtime: --tick-timeout must be >= 0", file=sys.stderr)
        return USAGE_GUARD_EXIT_USAGE
    ticks = 0
    started = iso()
    last_tick = ""
    last_success = ""
    successful_ticks = 0
    consecutive_unknown = 0
    mode = "apply" if args.apply else "advisory"
    lifecycle_agent = agent_filter or ""
    lease_id = ""
    if lifecycle_agent:
        try:
            lease_id = register_usage_watch(args, lifecycle_agent)
        except ValueError as exc:
            print("m8shift-runtime: %s" % exc, file=sys.stderr)
            return USAGE_GUARD_EXIT_ERROR

    def stop_signal(_signum, _frame):
        raise SystemExit(0)

    if lifecycle_agent:
        for signame in ("SIGTERM", "SIGINT"):
            signum = getattr(signal, signame, None)
            if signum is not None:
                signal.signal(signum, stop_signal)
    try:
        while True:
            ticks += 1
            tick_success, snapshot_findings = usage_watch_tick_probe(args, agent_filter)
            last_tick = iso()
            if tick_success:
                last_success = iso()
                successful_ticks += 1
                consecutive_unknown = 0
            else:
                consecutive_unknown += 1
            code, payload = usage_guard_evaluate(
                args, agent_filter, apply_mode=args.apply,
                snapshot_findings=snapshot_findings,
                snapshot_error=not tick_success)
            payload["tick"] = ticks
            payload["watch_health"] = {
                "successful_ticks": successful_ticks, "total_ticks": ticks,
                "success_rate": successful_ticks / ticks,
                "consecutive_unknown": consecutive_unknown,
            }
            if lifecycle_agent:
                update_owned_usage_watch(lifecycle_agent, lease_id, {
                    "phase": "running", "last_tick": last_tick,
                    "last_success": last_success,
                    "consecutive_unknown": consecutive_unknown,
                    "total_ticks": ticks, "successful_ticks": successful_ticks,
                    "success_rate": successful_ticks / ticks,
                })
                persist_usage_checkpoint_advice(payload, lifecycle_agent, lease_id)
            # A watch tick that sees an ok verdict NEVER resumes anything (PR B
            # non-goal: no automatic resume; only `usage resume` may resume).
            print_usage_guard_result(f"usage watch tick {ticks}", code, payload, args.json)
            if args.max_ticks and ticks >= args.max_ticks:
                return code
            time.sleep(args.interval)
    finally:
        if lifecycle_agent:
            update_owned_usage_watch(lifecycle_agent, lease_id, {
                "phase": "stopped", "stopped_at": iso(),
                "last_tick": last_tick, "last_success": last_success,
                "consecutive_unknown": consecutive_unknown,
                "total_ticks": ticks, "successful_ticks": successful_ticks,
                "success_rate": successful_ticks / ticks if ticks else None,
            })


def cmd_usage_wait(args):
    agent_filter, agent_err = usage_agent_filter(args.agent)
    if agent_err:
        print(f"m8shift-runtime: {agent_err}", file=sys.stderr)
        return USAGE_GUARD_EXIT_USAGE
    if args.interval <= 0:
        print("m8shift-runtime: --interval must be > 0 (fractional seconds allowed)",
              file=sys.stderr)
        return USAGE_GUARD_EXIT_USAGE
    if args.max_ticks < 0:
        print("m8shift-runtime: --max-ticks must be >= 0", file=sys.stderr)
        return USAGE_GUARD_EXIT_USAGE
    ticks = 0
    while True:
        ticks += 1
        _hold, hold_err = read_usage_hold(agent_filter)
        if hold_err:
            print(f"m8shift-runtime: {hold_err}", file=sys.stderr)
            return USAGE_GUARD_EXIT_MALFORMED
        report, _latest, findings = usage_ledger_report(
            agent_filter, args.warn_threshold, args.limit_threshold,
            args.stale_after_minutes)
        verdict = usage_worst_verdict(report)
        released = verdict == "ok" or (verdict == "unknown" and not args.until_ok)
        if args.json:
            print(json.dumps({"tick": ticks, "verdict": verdict, "released": released,
                              "findings": findings, "runtime_version": VERSION},
                             ensure_ascii=False, sort_keys=True), flush=True)
        else:
            print(f"usage wait tick {ticks}: verdict={verdict}"
                  f"{' — released' if released else ''}", flush=True)
        if released:
            return USAGE_GUARD_EXIT_OK
        if args.max_ticks and ticks >= args.max_ticks:
            if not args.json:
                print(f"usage wait: still held after {ticks} tick(s) (exit 75)",
                      flush=True)
            return USAGE_WAIT_EXIT_STILL_HELD
        time.sleep(args.interval)


def cmd_usage_resume(args):
    agent_filter, agent_err = usage_agent_filter(args.agent)
    if agent_err:
        print(f"m8shift-runtime: {agent_err}", file=sys.stderr)
        return USAGE_GUARD_EXIT_USAGE
    findings = []
    hold, hold_err = read_usage_hold(agent_filter)
    if hold_err:
        print(f"m8shift-runtime: {hold_err}", file=sys.stderr)
        return USAGE_GUARD_EXIT_MALFORMED
    relay = usage_relay_snapshot()
    state = relay.get("state", "")
    cool = parse_usage_cooldown_note(relay.get("note", "")) if state == "PAUSED" else None
    agent = agent_filter
    if not agent and cool and cool["resume_for"] != "any":
        agent = cool["resume_for"]
    if not agent and hold:
        agent = hold.get("agent", "")
    if not agent:
        print("m8shift-runtime: cannot determine the agent to resume for; pass --agent",
              file=sys.stderr)
        return USAGE_GUARD_EXIT_USAGE
    # The verdict gate uses the hold's agent when a hold exists (the LIMITED
    # agent must have recovered), else the resume agent.
    gate_agent = hold.get("agent") if hold else agent
    report, _latest, ledger_findings = usage_ledger_report(
        gate_agent, args.warn_threshold, args.limit_threshold, args.stale_after_minutes)
    findings.extend(ledger_findings)
    verdict = usage_worst_verdict(report)

    def emit(code, action, extra=None):
        if args.json:
            out = {"ok": code in (USAGE_GUARD_EXIT_OK, USAGE_GUARD_EXIT_WARN,
                                  USAGE_GUARD_EXIT_HOLD),
                   "exit_code": code, "action": action, "agent": agent,
                   "gate_agent": gate_agent, "verdict": verdict, "relay": relay,
                   "hold": hold, "findings": findings, "runtime_version": VERSION}
            out.update(extra or {})
            print(json.dumps(out, ensure_ascii=False, sort_keys=True))
        else:
            print(f"usage resume: {action} (verdict={verdict}, exit={code})")
            print_usage_findings(findings)
        return code

    if verdict == "limit_hit":
        findings.append({"severity": "warning", "check": "usage.resume_refused",
                         "message": f"{gate_agent} is still limit_hit; hold and relay "
                                    "left untouched"})
        return emit(USAGE_GUARD_EXIT_HOLD, "refused_still_limit_hit")
    if verdict != "ok":
        findings.append({"severity": "warning", "check": "usage.resume_refused",
                         "message": f"{gate_agent} verdict is {verdict} (not ok); "
                                    "hold and relay left untouched"})
        return emit(USAGE_GUARD_EXIT_WARN, "refused_not_ok_yet")
    if cool:
        if cool["resume_for"] not in ("any", agent):
            findings.append({"severity": "error", "check": "usage.resume_mismatch",
                             "message": f"active usage cooldown is for "
                                        f"{cool['resume_for']}, not {agent}; refusing "
                                        "to steal the lane"})
            return emit(USAGE_GUARD_EXIT_ERROR, "refused_cooldown_for_other_agent")
        argv_tail = ["resume", agent, "--reason",
                     f"usage window ok for {gate_agent}; cleared by usage-monitor"]
        rc, _out, err_txt, run_err = run_core_command(argv_tail)
        if run_err or rc != 0:
            detail = run_err or redact_usage_excerpt(err_txt) or f"exit {rc}"
            findings.append({"severity": "error", "check": "usage.core_call",
                             "message": f"core resume call failed: {detail}"})
            return emit(USAGE_GUARD_EXIT_ERROR, "core_resume_failed")
        relay_after = usage_relay_snapshot()
        cleared, clear_err = clear_usage_hold(agent)
        if clear_err:
            findings.append({"severity": "error", "check": "usage.hold_io",
                             "message": clear_err})
            return emit(USAGE_GUARD_EXIT_IO, "hold_clear_failed")
        append_usage_action_event("usage.hold_cleared", agent, {
            "action": "resumed",
            "relay_state_before": state,
            "relay_state_after": relay_after.get("state", ""),
            "hold": hold, "hold_cleared": cleared,
            "snapshot_ref": (hold or {}).get("snapshot_ref"),
            "core": {"argv": core_argv_display(argv_tail), "returncode": rc},
        })
        findings.append({"severity": "warning", "check": "usage.resumed",
                         "message": f"relay resumed for {agent} "
                                    f"(state {relay_after.get('state', '')}); "
                                    "usage hold cleared"})
        return emit(USAGE_GUARD_EXIT_OK, "resumed", {"relay_after": relay_after})
    if hold:
        # Per-agent holds never pause the relay. Clear only this target record;
        # an operator pause is NEVER resumed by the usage monitor.
        cleared, clear_err = clear_usage_hold(agent)
        if clear_err:
            findings.append({"severity": "error", "check": "usage.hold_io",
                             "message": clear_err})
            return emit(USAGE_GUARD_EXIT_IO, "hold_clear_failed")
        append_usage_action_event("usage.hold_cleared", agent, {
            "action": "target_hold_cleared",
            "relay_state_before": state, "relay_state_after": state,
            "hold": hold, "hold_cleared": cleared,
            "snapshot_ref": hold.get("snapshot_ref"), "core": None,
        })
        findings.append({"severity": "warning", "check": "usage.hold_cleared",
                         "message": f"target-only usage hold cleared for {agent}; "
                                    "relay untouched"})
        return emit(USAGE_GUARD_EXIT_OK, "target_hold_cleared")
    return emit(USAGE_GUARD_EXIT_OK, "nothing_to_do")


def usage_doctor_findings():
    """Advisory usage-sidecar diagnostics for `doctor` (existence-guarded)."""
    findings = usage_advisory_doctor_findings()
    if os.path.lexists(USAGE_HOLD_LEGACY):
        _hold, hold_err = _read_usage_hold_path(USAGE_HOLD_LEGACY, legacy=True)
        if hold_err:
            findings.append({"severity": "warning", "check": "usage.hold",
                             "message": hold_err})
    if os.path.lexists(USAGE_HOLDS_DIR):
        if os.path.islink(USAGE_HOLDS_DIR) or not os.path.isdir(USAGE_HOLDS_DIR):
            findings.append({"severity": "warning", "check": "usage.hold",
                             "message": ".m8shift/runtime/usage-holds must be a plain directory"})
        else:
            for name in sorted(os.listdir(USAGE_HOLDS_DIR)):
                if not name.endswith(".json"):
                    continue
                target = name[:-5]
                path = os.path.join(USAGE_HOLDS_DIR, name)
                if not AGENT_RE.fullmatch(target):
                    findings.append({"severity": "warning", "check": "usage.hold",
                                     "message": f"{os.path.relpath(path, HERE)} has an invalid target name"})
                    continue
                _hold, hold_err = _read_usage_hold_path(
                    path, expected_agent=target)
                if hold_err:
                    findings.append({"severity": "warning", "check": "usage.hold",
                                     "message": hold_err})
    if os.path.exists(USAGE_ADAPTERS):
        doc, err = read_json_diagnostic(USAGE_ADAPTERS, {})
        if err:
            findings.append({"severity": "warning", "check": "usage.config",
                             "message": f"{os.path.relpath(USAGE_ADAPTERS, HERE)}: {err}"})
        else:
            config_findings, _entries = usage_config_findings(doc)
            findings.extend(config_findings)
            # #409: coverage is established by an arrived reading, not by a
            # declaration in adapters.json.  In particular, an enabled adapter
            # that keeps returning `unavailable` is the failure we need doctor
            # to name; treating configuration as evidence would hide it.
            status = run_core_json("status", "--json")
            lock = status.get("lock") if isinstance(status, dict) else None
            roster_field = status.get("agents", "") if isinstance(status, dict) else ""
            if not roster_field and isinstance(lock, dict):
                roster_field = lock.get("agents", "")
            roster = [agent.strip() for agent in str(roster_field).split(",")
                      if agent.strip()]
            rows, _ledger_findings = read_usage_ledger_diagnostic()
            arrived = set()
            for row in rows:
                if not isinstance(row, dict) or row.get("type") != "usage.snapshot":
                    continue
                payload = row.get("payload")
                snapshot = payload.get("snapshot") if isinstance(payload, dict) else None
                if not isinstance(snapshot, dict) \
                        or snapshot.get("schema") != USAGE_SNAPSHOT_SCHEMA:
                    continue
                agent = snapshot.get("agent")
                # Legacy normalized snapshots predate the explicit receipt and
                # retain their existing success semantics.  Once a receipt is
                # present, only `measured` is an arrived usable reading.
                if isinstance(agent, str) and agent \
                        and usage_measurement_arrived(snapshot):
                    arrived.add(agent)
            for agent in roster:
                if agent not in arrived:
                    findings.append({
                        "severity": "warning",
                        "check": "usage.measurement_missing",
                        "message": (f"{agent}: no successful usage measurement has "
                                    "ever arrived; adapter declarations and "
                                    "unavailable/degraded snapshots do not establish "
                                    "coverage"),
                    })
    if os.path.lexists(USAGE_WATCHERS_DIR):
        if (os.path.islink(USAGE_WATCHERS_DIR)
                or not os.path.isdir(USAGE_WATCHERS_DIR)):
            findings.append({
                "severity": "warning", "check": "usage.watch_registry",
                "message": ".m8shift/runtime/usage-watchers must be a plain directory",
            })
        else:
            for name in sorted(os.listdir(USAGE_WATCHERS_DIR)):
                if not name.endswith(".json"):
                    continue
                agent = name[:-5]
                if not AGENT_RE.fullmatch(agent):
                    findings.append({
                        "severity": "warning", "check": "usage.watch_registry",
                        "message": (".m8shift/runtime/usage-watchers/%s has an "
                                    "invalid agent name" % name),
                    })
                    continue
                watch, err = read_usage_watch(agent)
                if err:
                    findings.append({
                        "severity": "warning", "check": "usage.watch_registry",
                        "message": "%s: %s" % (agent, err), "agent": agent,
                    })
                    continue
                health = usage_watch_health(watch)
                status = health["status"]
                desired = watch.get("desired_state")
                if status == "healthy" or (status == "stopped"
                                             and desired == "stopped"):
                    continue
                message = "%s: %s" % (agent, health["finding"])
                if status in ("stale", "degraded"):
                    message += (
                        "; reconcile preserves the live pid unless a successful "
                        "adapter probe authorizes recycle; a failed probe is named "
                        "usage.watch_probe_failed and core/listener admission remains "
                        "fail-open")
                message += ("; run `python3 m8shift-runtime.py usage watch "
                            "reconcile --agent %s`" % agent)
                findings.append({
                    "severity": "warning",
                    "check": "usage.watch_%s" % status,
                    "message": message,
                    "agent": agent,
                    "health": health,
                })
    for path in (USAGE_LEDGER, USAGE_ERRORS):
        if not os.path.exists(path):
            continue
        rows, err = read_jsonl_diagnostic(path)
        if err:
            findings.append({"severity": "warning", "check": "usage.jsonl", "message": err})
            continue
        if any(row.get("schema") != RUNTIME_EVENT_SCHEMA for row in rows):
            findings.append({
                "severity": "warning",
                "check": "runtime.event_schema",
                "message": f"{os.path.relpath(path, HERE)} has an event without schema {RUNTIME_EVENT_SCHEMA}",
            })
    return findings


# RFC 038 §9.2 (Codex re-review BLOCKER 4): the runtime companion writes
# M8Shift-owned sidecars via SCRIPT-LOCAL path constants, so under an unresolved
# two-candidate relay ambiguity its mutating verbs FAIL CLOSED (even with a
# binding — no root rebasing exists here yet); read-only verbs emit one redacted
# warning and never print a raw candidate path for the ambiguity itself.
def _runtime_is_mutating(args):
    """Exact mutator predicate (Codex re-review round 3): a verb is gated ONLY
    when this invocation actually writes an M8Shift-owned sidecar — documented
    read-only modes (--dry-run, --show, no-write report) are never refused, and
    every conditional write intent (--write/--repair/--apply/--checkpoint/
    --pause-on/config-changing notify options) IS gated."""
    cmd = getattr(args, "cmd", "")
    verb = getattr(args, "verb", "") or ""
    if cmd in ("init", "watch", "operator", "progress", "approve", "gateway-event",
               "gateway-exec"):
        return True
    if cmd == "gateway-mandate":
        return getattr(args, "mandate_verb", "") == "create"
    if (cmd, verb) in (("providers", "init"), ("retention", "prune"),
                       ("listener", "stop"), ("usage", "init"),
                       ("usage", "snapshot"), ("usage", "watch"),
                       ("usage", "resume")):
        return True
    if cmd == "notify":
        if getattr(args, "target", "") != "config":
            return True                            # agent notification event
        return bool(getattr(args, "enable", "")
                    or getattr(args, "os_preset", "")
                    or getattr(args, "hook_argv", None) is not None
                    or getattr(args, "hook_json", "")
                    or getattr(args, "dedup_window_seconds", None) is not None)
    if cmd == "headroom":
        return bool(getattr(args, "checkpoint", False)
                    or getattr(args, "pause_on", ""))
    if cmd == "report":
        return bool(getattr(args, "write", False))
    if (cmd, verb) == ("retention", "apply"):
        return not getattr(args, "dry_run", False)
    if (cmd, verb) == ("listener", "start"):
        return not getattr(args, "dry_run", False)
    if (cmd, verb) == ("listener", "status"):
        return bool(getattr(args, "repair", False))
    if (cmd, verb) == ("usage", "guard"):
        return bool(getattr(args, "apply", False))
    return False


def _binding_a1_preflight(args):
    env = (os.environ.get("M8SHIFT_ROOT") or "").strip()
    if not env:
        return
    env_root = os.path.abspath(env)

    def _has_relay(r):
        return os.path.isfile(os.path.join(r, "M8SHIFT.md"))

    if not (_has_relay(env_root) and _has_relay(HERE)):
        return
    try:
        same = os.path.samefile(env_root, HERE)
    except OSError:
        same = os.path.realpath(env_root) == os.path.realpath(HERE)
    if same:
        return
    import hashlib as _h

    def _disp(r):
        real = os.path.realpath(r)
        return ".../%s [root:%s]" % (os.path.basename(real.rstrip("/\\")) or real,
                                     _h.sha256(real.encode()).hexdigest()[:10])

    if _runtime_is_mutating(args):
        raise SystemExit(
            "refused: two candidate relays exist and differ — %s (env M8SHIFT_ROOT) "
            "vs %s (script-local); the runtime companion writes script-local "
            "sidecars and cannot rebase, so it fails closed (RFC 038 \u00a79). "
            "Unset M8SHIFT_ROOT or run the copy installed in the intended root."
            % (_disp(env_root), _disp(HERE)))
    print("warning: two candidate relays exist and differ — %s (env) vs %s "
          "(script-local); runtime reads are script-local (RFC 038 \u00a79)."
          % (_disp(env_root), _disp(HERE)), file=sys.stderr)


def main():
    p = HelpfulArgumentParser(
        prog=os.path.basename(sys.argv[0]),
        usage="%(prog)s [--version] <command> [args]",
        description=("Manage advisory local M8Shift runtime state without owning the core "
                     "pen. Start with read-only status-runtime, doctor, providers check, "
                     "usage status, or listener status. Writes stay under .m8shift/ and "
                     "listener logs are available through `listener logs`."),
        epilog="""examples:
  m8shift-runtime.py init
  m8shift-runtime.py status-runtime --json
  m8shift-runtime.py providers check agent-a
  m8shift-runtime.py listener status --agent agent-a --json

Agent orientation: inspect status-runtime/doctor first. The passive core remains
the sole M8SHIFT.md writer; this companion owns only documented local sidecars.""",
        formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--version", action="version", version=f"m8shift-runtime.py {VERSION}",
                   help="show the runtime companion version and exit")
    p.add_argument(
        "--project-root", default=PROJECT_ROOT_INPUT, metavar="DIR",
        help="authoritative initialized relay root; must agree with a defined "
             "M8SHIFT_ROOT")
    sub = p.add_subparsers(dest="cmd", required=True)

    ri = sub.add_parser("init", help="scaffold optional local runtime companion files")
    ri.add_argument("--agents", default="", help="comma-separated roster for provider defaults")
    ri.add_argument("--force", action="store_true", help="overwrite existing companion config files")
    ri.add_argument("--json", action="store_true", help="emit machine-readable JSON instead of human output")
    ri.add_argument("--confirm-script-dir", action="store_true",
                    help="explicitly allow scaffold writes beside this script when cwd differs")
    ri.set_defaults(fn=cmd_runtime_init)

    w = sub.add_parser("watch", help="update local presence while watching relay state")
    w.add_argument("agent", help="agent name whose presence lane to update")
    w.add_argument("--session", default="", help="stable UI/session id for this agent lane")
    w.add_argument("--run", default="", help="optional run id")
    w.add_argument("--interval", type=int, default=5,
                   help="seconds to sleep between watch iterations (default: 5)")
    w.add_argument("--stale-after", type=int, default=300,
                   help="seconds after which another session's presence lane counts as stale (default: 300)")
    w.add_argument("--no-progress-warn-after", type=int, default=0,
                   help="warn when no progress/run event advances within N seconds (0 disables)")
    w.add_argument("--no-progress-block-after", type=int, default=0,
                   help="block this companion loop when no progress/run event advances within N seconds (0 disables)")
    w.add_argument("--once", action="store_true", help="run a single watch iteration and exit")
    w.add_argument("--takeover-stale", action="store_true",
                   help="explicitly take over a different session only when its lane is stale")
    w.add_argument("--force", action="store_true", help=argparse.SUPPRESS)
    w.add_argument("--no-notify", action="store_true",
                   help="do not emit local notifications from this watch loop")
    w.add_argument("--json", action="store_true", help="emit machine-readable JSON instead of human output")
    w.set_defaults(fn=cmd_watch)

    nt = sub.add_parser("notify", help="one-shot local notification or notification config")
    nt.add_argument("target", help="agent name, or 'config' for notification settings")
    nt.add_argument("--event", choices=tuple(sorted(NOTIFY_EVENTS)), default="",
                    help="notification event to emit; required when target is an agent")
    nt.add_argument("--message", default="",
                    help="override notification text; defaults to the resume prompt or event name")
    nt.add_argument("--prompt-file", default="", help="read exact resume prompt from file")
    nt.add_argument("--enable", default="", help="config: comma-separated tiers stdout,file,bell,os,hook")
    nt.add_argument("--os-preset", default="", help="config: auto, off, osascript, notify-send, powershell, or executable")
    nt.add_argument("--hook-argv", nargs="+", default=None,
                    help="config: argv list for hook tier; placeholders must be literal argv items")
    nt.add_argument("--hook-json", default="",
                    help="config: JSON argv array for hook tier, useful for argv items beginning with '-'")
    nt.add_argument("--dedup-window-seconds", type=int, default=None,
                    help="config: duplicate suppression window in seconds")
    nt.add_argument("--show", action="store_true", help="config: show effective config")
    nt.add_argument("--json", action="store_true", help="emit machine-readable JSON instead of human output")
    nt.set_defaults(fn=cmd_notify)

    ge = sub.add_parser(
        "gateway-event",
        help="append one validated forge-gateway delivery event to the local side-ledger")
    ge.add_argument("--actor", required=True,
                    help="local agent or role performing the gateway action")
    ge.add_argument("--action", required=True, choices=tuple(sorted(GATEWAY_ACTIONS)),
                    help="delivery lifecycle action")
    ge.add_argument("--outcome", required=True, choices=tuple(sorted(GATEWAY_OUTCOMES)),
                    help="validated action outcome")
    ge.add_argument("--cause", default="",
                    help="stable machine token required for non-ok outcomes")
    ge.add_argument("--ref", action="append", default=[], metavar="KEY=VALUE",
                    help="repo-relative ref (repeatable; URLs and paths are refused)")
    ge.add_argument("--id", action="append", default=[], metavar="KEY=VALUE",
                    help="forge-local identifier (repeatable; URLs and paths are refused)")
    ge.add_argument("--digest", action="append", default=[], metavar="KEY=SHA256",
                    help="content evidence as key=sha256:<64 lowercase hex> (repeatable)")
    ge.add_argument("--json", action="store_true",
                    help="emit the stored event as machine-readable JSON")
    ge.set_defaults(fn=cmd_gateway_event)

    gm = sub.add_parser(
        "gateway-mandate",
        help="create or inspect an immutable expiring one-shot forge-gateway mandate")
    gm_sub = gm.add_subparsers(dest="mandate_verb", required=True)
    gmc = gm_sub.add_parser(
        "create", help="bind one named gateway to one exact action, target and argv digest")
    gmc.add_argument("--by", required=True,
                     help="current live pen holder issuing the bounded mandate")
    gmc.add_argument("--actor", required=True,
                     help="named gateway identity that alone may consume the mandate")
    gmc.add_argument("--action", required=True,
                     choices=tuple(sorted(GATEWAY_MANDATE_ACTIONS)),
                     help="non-integration transport action")
    gmc.add_argument("--target", action="append", default=[], metavar="KEY=VALUE",
                     help="exact repo-relative target identifier (repeatable)")
    gmc.add_argument("--ttl-seconds", type=int, default=GATEWAY_MANDATE_TTL_DEFAULT_S,
                     help="short expiry in seconds (default: 300; min: 30; max: 900)")
    gmc.add_argument("--json", action="store_true",
                     help="emit the mandate metadata as machine-readable JSON")
    gmc.add_argument("command", nargs=argparse.REMAINDER,
                     help="exact shell-free argv after --; only its SHA-256 is persisted")
    gmc.set_defaults(fn=cmd_gateway_mandate_create)
    gms = gm_sub.add_parser("show", help="inspect mandate metadata and one-shot state")
    gms.add_argument("id", help="gateway mandate id")
    gms.add_argument("--json", action="store_true",
                     help="emit machine-readable metadata")
    gms.set_defaults(fn=cmd_gateway_mandate_show)

    gx = sub.add_parser(
        "gateway-exec",
        help="atomically consume one exact gateway mandate, then exec its shell-free argv")
    gx.add_argument("--actor", required=True,
                    help="named gateway identity bound into the mandate")
    gx.add_argument("--mandate", required=True, help="one-shot gateway mandate id")
    gx.add_argument("--action", required=True, choices=tuple(sorted(GATEWAY_MANDATE_ACTIONS)),
                    help="exact action bound into the mandate")
    gx.add_argument("--target", action="append", default=[], metavar="KEY=VALUE",
                    help="exact target set bound into the mandate (repeatable)")
    gx.add_argument("command", nargs=argparse.REMAINDER,
                    help="exact shell-free argv after --; must match the stored digest")
    gx.set_defaults(fn=cmd_gateway_exec)

    op = sub.add_parser("operator", help="queue an operator message for one agent lane")
    op.add_argument("agent", help="agent lane the message is queued for")
    op.add_argument("--mode", choices=("followup", "collect", "interrupt", "status"), required=True,
                    help="delivery contract recorded with the message (how the agent should handle it)")
    op.add_argument("--idempotency-key", default="",
                    help="skip the message as a duplicate if this key was already recorded")
    op.add_argument("message", help="operator message text appended to the agent's inbox")
    op.set_defaults(fn=cmd_operator)

    pr = sub.add_parser("progress", help="append a long-turn progress note")
    pr.add_argument("agent", help="agent name recording the progress note")
    pr.add_argument("--run", required=True, help="run id the progress note belongs to")
    pr.add_argument("message", help="progress note text appended to the progress ledger")
    pr.set_defaults(fn=cmd_progress)

    sr = sub.add_parser("status-runtime", help="show relay status plus runtime sidecars")
    sr.add_argument("agent", nargs="?", help="optional agent name to scope the runtime summary and headroom to")
    sr.add_argument("--brief", action="store_true", help="compact human output; ignored with --json")
    sr.add_argument("--json", action="store_true", help="emit machine-readable JSON instead of human output")
    sr.set_defaults(fn=cmd_status_runtime)

    hr = sub.add_parser("headroom", help="estimate context-window headroom from local proxy signals")
    hr.add_argument("agent", nargs="?", help="agent to authorize optional pause/checkpoint actions")
    hr.add_argument("--json", action="store_true", help="emit machine-readable JSON instead of human output")
    hr.add_argument("--checkpoint", action="store_true",
                    help="write a derived session-report checkpoint and record it in runtime runs")
    hr.add_argument("--pause-on", choices=("warning", "high"), default="",
                    help="if the computed risk reaches this level, checkpoint and pause the current holder")
    hr.add_argument("--reason", default="", help="required with --pause-on; recorded in checkpoint/pause audit")
    hr.add_argument("--window-status", choices=("ok", "warning", "high"), default="",
                    help="optional harness-provided exact context-window signal")
    hr.add_argument("--window-reason", default="", help="reason attached to --window-status warning/high")
    hr.add_argument("--warn-after-turns-since-checkpoint", type=int,
                    default=HEADROOM_DEFAULTS["warn_after_turns_since_checkpoint"],
                    help="turns since the last checkpoint before headroom reports warning; 0 disables (default: 8)")
    hr.add_argument("--warn-after-handoff-body-bytes", type=int,
                    default=HEADROOM_DEFAULTS["warn_after_handoff_body_bytes"],
                    help="largest handoff body size in bytes before headroom reports warning; 0 disables (default: 12000)")
    hr.add_argument("--warn-after-relay-bytes", type=int,
                    default=HEADROOM_DEFAULTS["warn_after_relay_bytes"],
                    help="relay file size in bytes before headroom reports warning; 0 disables (default: 250000)")
    hr.add_argument("--pause-recommendation-after-turns-since-checkpoint", type=int,
                    default=HEADROOM_DEFAULTS["pause_recommendation_after_turns_since_checkpoint"],
                    help="turns since the last checkpoint before headroom reports high risk; 0 disables (default: 15)")
    hr.add_argument("--pause-recommendation-after-relay-bytes", type=int,
                    default=HEADROOM_DEFAULTS["pause_recommendation_after_relay_bytes"],
                    help="relay file size in bytes before headroom reports high risk; 0 disables (default: 500000)")
    hr.set_defaults(fn=cmd_headroom)

    dr = sub.add_parser("doctor", help="read-only runtime sidecar diagnostics")
    dr.add_argument("--json", action="store_true", help="emit machine-readable JSON instead of human output")
    dr.add_argument("--stale-after", type=int, default=300,
                    help="seconds after which a runtime presence lane counts as stale (default: 300)")
    dr.set_defaults(fn=cmd_doctor)

    review = sub.add_parser(
        "review-delivery",
        help="inspect or consume an explicit bounded read-only reviewer artifact")
    review_sub = review.add_subparsers(dest="review_verb", required=True)
    review_status = review_sub.add_parser(
        "status", help="validate artifact integrity and freshness against the current relay input turn")
    review_status.add_argument("run", help="reviewer run id")
    review_status.add_argument("--json", action="store_true",
                               help="emit redacted artifact metadata as JSON")
    review_status.set_defaults(fn=cmd_review_delivery_status)
    review_consume = review_sub.add_parser(
        "consume", help="print a fresh review only for the live coordinator pen holder")
    review_consume.add_argument("run", help="reviewer run id")
    review_consume.add_argument("--by", required=True,
                                help="live WORKING coordinator identity consuming the review")
    review_consume.set_defaults(fn=cmd_review_delivery_consume)

    consult = sub.add_parser(
        "consult", help="run one bounded advisory read-only provider consultation")
    consult.add_argument("--from", dest="requester", required=True,
                         help="requesting agent identity recorded in the advisory ledger")
    consult.add_argument("--to", dest="responder", required=True,
                         help="responder whose active provider row compiles the invocation")
    consult.add_argument("--brief-file", required=True,
                         help="bounded UTF-8 brief file (provider text is never put in argv logs)")
    consult.add_argument("--timeout", type=int, default=CONSULT_DEFAULT_TIMEOUT_S,
                         help="hard process-group timeout in seconds (default: 120; max: 900)")
    consult.add_argument(
        "--max-output-bytes", type=int, default=CONSULT_DEFAULT_OUTPUT_BYTES,
        help="maximum response bytes retained or emitted (default: 65536; max: 1048576)")
    consult.add_argument(
        "--save-response", default="",
        help="relative path under .m8shift/runtime/ for the private response artifact")
    consult.set_defaults(fn=cmd_consult)

    pv = sub.add_parser("providers", help="local provider/agent registry")
    pv_sub = pv.add_subparsers(dest="verb", required=True)
    pvi = pv_sub.add_parser("init", help="write .m8shift/providers.json")
    pvi.add_argument("--agents", default="", help="comma-separated roster for provider defaults")
    pvi.add_argument("--force", action="store_true", help="overwrite an existing .m8shift/providers.json")
    pvi.add_argument("--confirm-script-dir", action="store_true",
                     help="explicitly allow scaffold writes beside this script when cwd differs")
    pvi.set_defaults(fn=cmd_providers_init)
    pvl = pv_sub.add_parser("list", help="list provider entries")
    pvl.add_argument("--json", action="store_true", help="emit machine-readable JSON instead of human output")
    pvl.set_defaults(fn=cmd_providers_list)
    pvs = pv_sub.add_parser("show", help="show one provider entry as JSON")
    pvs.add_argument("agent", help="agent name whose provider entry to print")
    pvs.set_defaults(fn=cmd_providers_show)
    pvc = pv_sub.add_parser("check", help="validate provider registry")
    pvc.add_argument("agent", nargs="?", help="optional agent name to filter validation findings")
    pvc.add_argument("--json", action="store_true", help="emit machine-readable JSON instead of human output")
    pvc.set_defaults(fn=cmd_providers_check)
    pvr = pv_sub.add_parser("render", help="render one provider argv array without shell interpolation")
    pvr.add_argument("agent", help="agent name whose provider argv to render")
    pvr.add_argument("--prompt", required=True,
                     help="prompt text substituted for the $M8SHIFT_PROMPT placeholder")
    pvr.add_argument("--run", default="",
                     help="optional run id substituted for the $M8SHIFT_RUN_ID placeholder")
    pvr.add_argument("--json", action="store_true", help="emit machine-readable JSON instead of human output")
    pvr.set_defaults(fn=cmd_providers_render)

    db = sub.add_parser(
        "doctor-baseline",
        help="capture and compare bounded RFC 081 doctor-drift evidence")
    db_sub = db.add_subparsers(dest="doctor_baseline_verb", required=True)
    dbc = db_sub.add_parser(
        "capture", help="write one root/session/version-bound doctor baseline")
    dbc.add_argument(
        "--output", required=True,
        help="new JSON path under .m8shift/runtime/ (existing files are refused)")
    dbc.add_argument(
        "--ttl-seconds", type=int, default=DOCTOR_BASELINE_TTL_DEFAULT_S,
        help="baseline lifetime in seconds (default/max: 86400; min: 60)")
    dbc.add_argument(
        "--doctor-json", default="",
        help="optional bounded raw doctor JSON fixture/artifact; default runs local doctor --json")
    dbc.add_argument("--json", action="store_true",
                     help="emit a portable capture summary as JSON")
    dbc.set_defaults(fn=cmd_doctor_baseline_capture)
    dbcmp = db_sub.add_parser(
        "compare", help="classify current doctor drift against one fresh baseline")
    dbcmp.add_argument("--baseline", required=True,
                       help="m8shift.doctor-baseline.v1 JSON artifact")
    dbcmp.add_argument(
        "--current-json", default="",
        help="optional bounded raw post-doctor JSON artifact; default runs local doctor --json")
    dbcmp.add_argument(
        "--exceptions", default="",
        help="optional exact m8shift.doctor-baseline.exceptions.v1 record")
    dbcmp.add_argument("--json", action="store_true",
                       help="emit m8shift.doctor-baseline.comparison.v1 JSON")
    dbcmp.set_defaults(fn=cmd_doctor_baseline_compare)

    fup = sub.add_parser(
        "fleet-upgrade",
        help="apply or resume one RFC 081 ordered kit-upgrade transaction")
    fup.add_argument("--spec", required=True,
                     help="path to a m8shift.fleet-upgrade.spec.v1 JSON document")
    fup.add_argument("--source", required=True,
                     help="verified release root whose checksums.sha256 identity is in the spec")
    fup.add_argument("--resume", action="store_true",
                     help="resume the matching durable operation from checkpoint evidence")
    fup.add_argument("--json", action="store_true",
                     help="emit the portable m8shift.fleet-upgrade.report.v1 JSON")
    fup.add_argument("--interrupt-after", default="", help=argparse.SUPPRESS)
    fup.add_argument("--fail-update-instance", default="", help=argparse.SUPPRESS)
    fup.set_defaults(fn=cmd_fleet_upgrade)

    fleet = sub.add_parser(
        "fleet", help="plan and reconcile a declarative batch of exact agent identities")
    fleet_sub = fleet.add_subparsers(dest="fleet_verb", required=True)
    fp = fleet_sub.add_parser(
        "plan", help="validate a fleet spec and print its pure desired/observed diff")
    fp.add_argument("--spec", required=True,
                    help="path to a m8shift.fleet.spec.v1 JSON document")
    fp.add_argument("--json", action="store_true",
                    help="emit machine-readable JSON instead of human output")
    fp.set_defaults(fn=cmd_fleet_plan)
    fh = fleet_sub.add_parser(
        "health", help="report exact identity, provider, roster, and listener health")
    fh.add_argument("--spec", required=True,
                    help="path to a m8shift.fleet.spec.v1 JSON document")
    fh.add_argument("--json", action="store_true",
                    help="emit machine-readable JSON instead of human output")
    fh.set_defaults(fn=cmd_fleet_health)
    fa = fleet_sub.add_parser(
        "apply", help="bootstrap identities/providers and delegate roster additions to core")
    fa.add_argument("--spec", required=True,
                    help="path to a m8shift.fleet.spec.v1 JSON document")
    fa.add_argument("--by", required=True,
                    help="current live pen holder attributed by core roster add")
    fa.add_argument("--json", action="store_true",
                    help="emit machine-readable JSON instead of human output")
    fa.set_defaults(fn=cmd_fleet_apply)

    def fleet_lifecycle_flags(sp, *, dry_run=True):
        sp.add_argument("--spec", required=True,
                        help="path to a m8shift.fleet.spec.v1 JSON document")
        sp.add_argument("--backend", choices=LISTENER_BACKENDS, default="local",
                        help="backend used for newly started listener lanes (default: local)")
        sp.add_argument("--runner", default="",
                        help="optional headless runner path passed to listener start")
        sp.add_argument("--grace", type=float, default=10.0,
                        help="seconds of graceful stop before process-group kill (default: 10)")
        if dry_run:
            sp.add_argument("--dry-run", action="store_true",
                            help="print lifecycle actions without process work")
        sp.add_argument("--json", action="store_true",
                        help="emit machine-readable JSON instead of human output")

    frec = fleet_sub.add_parser(
        "reconcile", help="converge all bootstrapped lanes to their desired lifecycle")
    fleet_lifecycle_flags(frec)
    frec.set_defaults(fn=cmd_fleet_reconcile)
    fstop = fleet_sub.add_parser(
        "stop", help="stop all fleet listeners without changing relay membership")
    fleet_lifecycle_flags(fstop)
    fstop.set_defaults(fn=cmd_fleet_stop)
    fresume = fleet_sub.add_parser(
        "resume", help="resume all bootstrapped fleet listeners as one batch")
    fleet_lifecycle_flags(fresume)
    fresume.set_defaults(fn=cmd_fleet_resume)
    fresolve = fleet_sub.add_parser(
        "resolve", help="explicitly resolve an ambiguous durable lane or control record")
    fresolve.add_argument("--spec", required=True,
                          help="path to a m8shift.fleet.spec.v1 JSON document")
    ftarget = fresolve.add_mutually_exclusive_group(required=True)
    ftarget.add_argument("--lane", help="exact fleet lane identity to resolve")
    ftarget.add_argument("--control", action="store_true",
                         help="resolve the fleet supervisor control record as stopped")
    fresolve.add_argument("--resolution", choices=("stopped", "restart"),
                          default="stopped",
                          help="lane outcome; restart clears a desired-running lane for one fresh start")
    fresolve.add_argument("--by", required=True,
                          help="operator identity recorded in the fleet event journal")
    fresolve.add_argument("--reason", required=True,
                          help="single-line operator justification recorded in the audit event")
    fresolve.add_argument("--json", action="store_true",
                          help="emit machine-readable JSON instead of human output")
    fresolve.set_defaults(fn=cmd_fleet_resolve)
    fsup = fleet_sub.add_parser(
        "supervise", help="run one control-plane process that reconciles every lane")
    fleet_lifecycle_flags(fsup)
    fsup.add_argument("--poll-interval", type=float, default=20.0,
                      help="seconds between reconciliation passes (default: 20)")
    fsup.add_argument("--max-ticks", type=int, default=0,
                      help="stop after N passes (test seam; 0 = unbounded)")
    fsup.add_argument("--detach", action="store_true",
                      help="launch the single control plane through the selected native "
                           "service backend, or a weaker local detached fallback")
    fsup.add_argument("--service-payload", action="store_true",
                      help=argparse.SUPPRESS)
    fsup.add_argument("--reconcile-control", action="store_true",
                      help="accept a changed fleet spec only after durable evidence "
                           "shows the previous supervisor is not alive")
    fsup.set_defaults(fn=cmd_fleet_supervise)

    fjobs = fleet_sub.add_parser(
        "jobs", help="submit immutable producer jobs and verify sequential attempts")
    fjobs_sub = fjobs.add_subparsers(dest="fleet_jobs_verb", required=True)
    fjp = fjobs_sub.add_parser(
        "plan", help="validate a jobs spec and report immutable attempt state")
    fjp.add_argument("--spec", required=True,
                     help="path to a m8shift.fleet.jobs.v1 JSON document")
    fjp.add_argument("--json", action="store_true",
                     help="emit machine-readable JSON instead of human output")
    fjp.set_defaults(fn=cmd_fleet_jobs_plan)
    fjs = fjobs_sub.add_parser(
        "submit", help="persist job specifications under the designated integrator")
    fjs.add_argument("--spec", required=True,
                     help="path to a m8shift.fleet.jobs.v1 JSON document")
    fjs.add_argument("--by", required=True,
                     help="live holder who must match the designated integrator")
    fjs.add_argument("--json", action="store_true",
                     help="emit machine-readable JSON instead of human output")
    fjs.set_defaults(fn=cmd_fleet_jobs_submit)
    fjassign = fjobs_sub.add_parser(
        "assign", help="assign eligible jobs to isolated degree-2 producer worktrees")
    fjassign.add_argument("--spec", required=True,
                          help="path to the submitted m8shift.fleet.jobs.v1 document")
    fjassign.add_argument("--by", required=True,
                          help="live holder who must match the designated integrator")
    fjassign.add_argument("--json", action="store_true",
                          help="emit machine-readable JSON instead of human output")
    fjassign.set_defaults(fn=cmd_fleet_jobs_assign)
    fja = fjobs_sub.add_parser(
        "attempt", help="record provider exit then run the explicit verification recipe")
    fja.add_argument("--id", required=True, help="immutable fleet job id")
    fja.add_argument("--by", required=True, help="assigned producer identity")
    fja.add_argument("--provider-exit", required=True, type=int,
                     help="observed provider process exit code (never completion by itself)")
    fja.add_argument("--json", action="store_true",
                     help="emit machine-readable JSON instead of human output")
    fja.set_defaults(fn=cmd_fleet_jobs_attempt)
    fji = fjobs_sub.add_parser(
        "integrate", help="integrator-only verified merge, relay handoff, and worktree drop")
    fji.add_argument("--id", required=True, help="verified immutable fleet job id")
    fji.add_argument("--by", required=True,
                     help="relay-designated integrator from the immutable job")
    fji.add_argument("--to", required=True,
                     help="different roster identity receiving the core handoff")
    fji.add_argument("--json", action="store_true",
                     help="emit machine-readable JSON instead of human output")
    fji.set_defaults(fn=cmd_fleet_jobs_integrate)

    route = sub.add_parser("route", help="advisory model/task routing")
    route_sub = route.add_subparsers(dest="route_verb", required=True)
    rr = route_sub.add_parser("recommend", help="recommend a capable-enough model without launching")
    rr.add_argument("--task-type", required=True,
                    help="task type key from the routing skills manifest that selects floor/optimum models")
    rr.add_argument("--skill", default="", help="optional skill label recorded in the recommendation output")
    rr.add_argument("--input-tokens", type=int, default=0,
                    help="estimated input size in tokens used to raise the required context class (default: 0)")
    rr.add_argument("--self", dest="self_model", default="", help="explicit pen-holder model id for fail-safe")
    rr.add_argument("--json", action="store_true", help="emit machine-readable JSON instead of human output")
    rr.set_defaults(fn=cmd_route_recommend)

    roles = sub.add_parser("roles", help="runtime role contracts")
    roles_sub = roles.add_subparsers(dest="verb", required=True)
    rl = roles_sub.add_parser("list", help="list role contracts found under .m8shift/roles/")
    rl.add_argument("--json", action="store_true", help="emit machine-readable JSON instead of human output")
    rl.set_defaults(fn=cmd_roles_list)
    rs = roles_sub.add_parser("show", help="print one role contract")
    rs.add_argument("name", help="role contract name (file stem under .m8shift/roles/)")
    rs.set_defaults(fn=cmd_roles_show)

    workflows = sub.add_parser("workflows", help="runtime workflow definitions")
    workflows_sub = workflows.add_subparsers(dest="verb", required=True)
    wl = workflows_sub.add_parser("list", help="list workflow definitions found under .m8shift/workflows/")
    wl.add_argument("--json", action="store_true", help="emit machine-readable JSON instead of human output")
    wl.set_defaults(fn=cmd_workflows_list)
    ws = workflows_sub.add_parser("show", help="print one workflow definition as JSON")
    ws.add_argument("name", help="workflow definition name (file stem under .m8shift/workflows/)")
    ws.set_defaults(fn=cmd_workflows_show)

    ap = sub.add_parser("approve", help="append one local approval decision")
    ap.add_argument("run", help="run id the approval applies to")
    ap.add_argument("gate", help="gate id being decided")
    ap.add_argument("--by", required=True, help="agent or operator name recording the decision")
    ap.add_argument("--decision", choices=("approved", "rejected", "waived"), required=True,
                    help="decision recorded for the gate")
    ap.add_argument("--reason", default="", help="optional free-text reason stored with the decision")
    ap.set_defaults(fn=cmd_approve)

    rp = sub.add_parser("report", help="summarize one local runtime run")
    rp.add_argument("run", help="run id to summarize from the runtime ledgers")
    rp.add_argument("--json", action="store_true", help="emit machine-readable JSON instead of human output")
    rp.add_argument("--write", action="store_true", help="write .m8shift/runs/<run>/report.md")
    rp.set_defaults(fn=cmd_report)

    retention = sub.add_parser("retention", help="bounded runtime sidecar retention")
    ret_sub = retention.add_subparsers(dest="verb", required=True)
    rprune = ret_sub.add_parser("prune", help="prune runtime JSONL ledgers to a fixed row cap")
    rprune.add_argument("--keep", type=int, default=1000, help="rows to retain per ledger (default: 1000)")
    rprune.add_argument("--no-archive", action="store_true",
                        help="discard pruned rows instead of appending them under .m8shift/runtime/archive/")
    rprune.add_argument("--json", action="store_true", help="emit machine-readable JSON instead of human output")
    rprune.set_defaults(fn=cmd_retention_prune)
    rapp = ret_sub.add_parser("apply", help="apply .m8shift/runtime/retention.json policy")
    rapp.add_argument("--dry-run", action="store_true", help="show planned pruning without changing files")
    rapp.add_argument("--no-archive", action="store_true",
                      help="discard pruned rows instead of archiving them")
    rapp.add_argument("--json", action="store_true", help="emit machine-readable JSON instead of human output")
    rapp.set_defaults(fn=cmd_retention_apply)
    rpolicy = ret_sub.add_parser("policy", help="inspect runtime retention policy")
    rpolicy_sub = rpolicy.add_subparsers(dest="policy_verb", required=True)
    rpshow = rpolicy_sub.add_parser("show", help="show effective retention policy")
    rpshow.add_argument("--json", action="store_true", help="emit machine-readable JSON instead of human output")
    rpshow.set_defaults(fn=cmd_retention_policy_show)

    listener = sub.add_parser(
        "listener",
        help="supervise headless runner lifecycles across local and service backends")
    listener_sub = listener.add_subparsers(dest="verb", required=True)
    lst = listener_sub.add_parser(
        "start", help="start (or dry-run plan) one agent's listener loop")
    lst.add_argument("--agent", required=True, help="agent name whose listener lane to start")
    lst.add_argument("--cmd-file", default="",
                     help="path to a m8shift.listener.profile.v1 JSON provider profile (argv array only)")
    lst.add_argument("--provider", action="store_true",
                     help="build the profile from this agent's .m8shift/providers.json entry instead of --cmd-file")
    lst.add_argument("--from-plan", action="store_true",
                     help="restore this lane from its last persisted validated plan; "
                          "configuration overrides are refused")
    lst.add_argument("--backend", choices=LISTENER_BACKENDS, default=None,
                     help="lifecycle backend: local detach, launchd LaunchAgent (macOS), "
                          "systemd user unit (Linux), or schtasks (Windows); auto probes the "
                          "host and falls back to local with a printed reason (probe facts "
                          "injectable via M8SHIFT_LISTENER_BACKEND_PROBE as a JSON object — "
                          "test seam, never touches a real service manager)")
    lst.add_argument("--restart", action="store_true",
                     help="replace a live listener and clear a persisted halted phase")
    lst.add_argument("--notify-only", action="store_true",
                     help="use the listener lifecycle only for local human wake-up notifications; never invoke an agent")
    lst.add_argument("--service-payload", action="store_true",
                     help="internal (written into generated service definitions): mark this "
                          "foreground loop as an OS-service payload that owns its own pid file "
                          "and log file (writer-side rotation); not for interactive use")
    lst.add_argument("--workspace-root-snapshot", default="", help=argparse.SUPPRESS)
    lst.add_argument("--dry-run", action="store_true",
                     help="validate the profile and print the launch plan; writes no pid/state/log file")
    lst.add_argument("--poll-interval", type=float, default=None,
                     help="seconds between relay polls; fractional values allowed (default: 20)")
    lst.add_argument("--max-ticks", type=int, default=None,
                     help="bound the loop to N iterations (test seam; 0 = unbounded)")
    lst.add_argument("--max-retries", type=int, default=None,
                     help="consecutive failed turns before the listener persists a halted phase (default: 3)")
    lst.add_argument("--max-backoff", type=int, default=None,
                     help="cap in seconds on the 20/40/80/160/... failure backoff ladder (default: 300)")
    lst.add_argument("--foreground", action="store_true",
                     help="run the listener loop in this process instead of detaching")
    lst.add_argument("--allow-ephemeral-runner", action="store_true",
                     help="arm a lane whose runner lives inside a git worktree; "
                          "refused by default because routine worktree cleanup "
                          "kills such a lane silently, hours or days later")
    lst.add_argument("--force", action="store_true",
                     help="start a second listener for an agent that already has a "
                          "live process on this relay; refused by default because a "
                          "duplicate is invisible to status and survives stop --agent")
    lst.add_argument("--runner", default="",
                     help="path to the headless runner script the listener supervises "
                          "(default: examples/headless_runner.py beside this companion)")
    lst.set_defaults(fn=cmd_listener_start)
    lsp = listener_sub.add_parser(
        "stop", help="terminate one agent's listener process group and remove its pid file")
    # #370: still required for the ordinary single-lane stop -- the handler
    # refuses when none of --agent/--all/--pid is given, so the existing contract
    # is unchanged and the new modes do not have to pretend to name an agent.
    lsp.add_argument("--agent", default="", help="agent name whose listener lane to stop")
    lsp.add_argument("--grace", type=float, default=10.0,
                     help="seconds to wait after TERM before the group KILL (default: 10)")
    lsp.add_argument("--all", action="store_true",
                     help="stop EVERY listener process polling this relay, including "
                          "ones this instance did not start and duplicates the pid "
                          "file cannot reach; never touches another relay's lanes")
    lsp.add_argument("--pid", type=int,
                     help="stop one listener process by pid, refusing it when that "
                          "pid serves another relay")
    lsp.set_defaults(fn=cmd_listener_stop)
    lss = listener_sub.add_parser(
        "status", help="show alive/stale/dead/HALTED listener state for one agent")
    lss.add_argument("--agent", required=True, help="agent name whose listener lane to inspect")
    lss.add_argument("--json", action="store_true",
                     help="emit machine-readable JSON instead of human output")
    lss.add_argument("--repair", action="store_true",
                     help="remove the pid file when it is stale (process dead); never touches a live listener")
    lss.set_defaults(fn=cmd_listener_status)
    lsls = listener_sub.add_parser(
        "list",
        help="enumerate every listener process, classified by the relay it polls")
    lsls.add_argument("--json", action="store_true",
                      help="emit m8shift.listener.list.v1 instead of the human table")
    lsls.set_defaults(fn=cmd_listener_list)
    lsl = listener_sub.add_parser("logs", help="print the tail of one agent's listener log")
    lsl.add_argument("--agent", required=True, help="agent name whose listener log to print")
    lsl.add_argument("--tail", type=int, default=50,
                     help="number of trailing log lines to print (default: 50)")
    lsl.set_defaults(fn=cmd_listener_logs)

    usage = sub.add_parser(
        "usage",
        help="monitor AI session usage with read-only snapshots and advisory guards")
    usage_sub = usage.add_subparsers(dest="verb", required=True)

    def usage_threshold_flags(sp):
        sp.add_argument("--warn-threshold", type=float, default=USAGE_WARN_THRESHOLD_DEFAULT,
                        help="decision_ratio at or above which the verdict is near_limit (default: 0.80)")
        sp.add_argument("--limit-threshold", type=float, default=USAGE_LIMIT_THRESHOLD_DEFAULT,
                        help="decision_ratio at or above which the verdict is limit_hit (default: 1.0)")
        sp.add_argument("--stale-after-minutes", type=int, default=USAGE_STALE_AFTER_MINUTES_DEFAULT,
                        help="ledger snapshots older than this degrade to unknown/fail-open (default: 30)")

    uin = usage_sub.add_parser(
        "init", help="scaffold .m8shift/usage/adapters.json with disabled example adapters (no clobber)")
    uin.add_argument("--json", action="store_true",
                     help="emit machine-readable JSON instead of human output")
    uin.add_argument("--confirm-script-dir", action="store_true",
                     help="explicitly allow scaffold writes beside this script when cwd differs")
    uin.set_defaults(fn=cmd_usage_init)
    uad = usage_sub.add_parser("adapters", help="inspect and validate the usage adapter registry")
    uad_sub = uad.add_subparsers(dest="adapters_verb", required=True)
    ual = uad_sub.add_parser("list", help="list usage adapter entries with enabled/identity state")
    ual.add_argument("--agent", default="", help="only list adapters for this agent")
    ual.add_argument("--json", action="store_true",
                     help="emit machine-readable JSON instead of human output")
    ual.set_defaults(fn=cmd_usage_adapters_list)
    uac = uad_sub.add_parser(
        "check", help="validate the adapter config and probe ONLY enabled adapters (bounded argv run)")
    uac.add_argument("--agent", default="", help="only check adapters for this agent")
    uac.add_argument("--json", action="store_true",
                     help="emit machine-readable JSON instead of human output")
    uac.set_defaults(fn=cmd_usage_adapters_check)
    usn = usage_sub.add_parser(
        "snapshot",
        help="read enabled adapters, normalize to m8shift.usage.snapshot.v1, append to usage.jsonl")
    usn.add_argument("--agent", default="", help="only snapshot adapters for this agent")
    usn.add_argument("--warn-threshold", type=float, default=USAGE_WARN_THRESHOLD_DEFAULT,
                     help="decision_ratio at or above which the advisory near_limit exit 30 fires (default: 0.80)")
    usn.add_argument("--limit-threshold", type=float, default=USAGE_LIMIT_THRESHOLD_DEFAULT,
                     help="decision_ratio at or above which the advisory limit_hit exit 40 fires (default: 1.0)")
    usn.add_argument("--raw-excerpt", action="store_true",
                     help="include a size-capped REDACTED raw excerpt in the stored snapshot")
    usn.add_argument("--json", action="store_true",
                     help="emit machine-readable JSON instead of human output")
    usn.set_defaults(fn=cmd_usage_snapshot)
    ust = usage_sub.add_parser(
        "status", help="latest snapshot per agent from the ledger with freshness and advisory classification")
    ust.add_argument("--agent", default="", help="only report this agent")
    ust.add_argument("--stale-after-minutes", type=int, default=USAGE_STALE_AFTER_MINUTES_DEFAULT,
                     help="snapshots older than this degrade to unknown/fail-open (default: 30)")
    ust.add_argument("--warn-threshold", type=float, default=USAGE_WARN_THRESHOLD_DEFAULT,
                     help="decision_ratio at or above which the advisory near_limit exit 30 fires (default: 0.80)")
    ust.add_argument("--limit-threshold", type=float, default=USAGE_LIMIT_THRESHOLD_DEFAULT,
                     help="decision_ratio at or above which the advisory limit_hit exit 40 fires (default: 1.0)")
    ust.add_argument("--json", action="store_true",
                     help="emit machine-readable JSON instead of human output")
    ust.set_defaults(fn=cmd_usage_status)
    ugd = usage_sub.add_parser(
        "guard",
        help="advisory verdict from the freshest ledger snapshots; "
             "--apply places a target-only admission hold without pausing the relay")
    ugd.add_argument("--agent", default="",
                     help="agent whose usage verdict to evaluate (required with --apply)")
    ugd.add_argument("--apply", action="store_true",
                     help="on limit_hit only: write usage-holds/<agent>.json from the "
                          "exact decision_window reset; never changes LOCK, while "
                          "near_limit/unknown never apply")
    usage_threshold_flags(ugd)
    ugd.add_argument("--json", action="store_true",
                     help="emit machine-readable JSON instead of human output")
    ugd.set_defaults(fn=cmd_usage_guard)
    uwt = usage_sub.add_parser(
        "watch",
        help="managed singleton poll loop plus stop/reconcile lifecycle verbs (never "
             "resumes anything)")
    uwt.add_argument("watch_action", nargs="?", choices=("run", "stop", "reconcile"),
                     default="run", help="managed action (default: run)")
    uwt.add_argument("--agent", default="",
                     help="agent to snapshot and guard (required with --apply/stop)")
    uwt.add_argument("--interval", type=float, default=USAGE_WATCH_INTERVAL_DEFAULT_S,
                     help="seconds between ticks; fractional values allowed (default: 60)")
    uwt.add_argument("--tick-timeout", type=float, default=0,
                     help=("whole fresh-probe deadline per tick (default: %g s, independent "
                           "of --interval)" % USAGE_WATCH_PROBE_TIMEOUT_S))
    uwt.add_argument("--max-ticks", type=int, default=0,
                     help="bound the loop to N ticks (test seam; 0 = unbounded); exit code "
                          "is the final tick's guard code")
    uwt.add_argument("--apply", action="store_true",
                     help="apply the guard --apply rules on each tick (limit_hit only)")
    uwt.add_argument("--replace", action="store_true",
                     help="terminate an already-live registered watcher and adopt its lease")
    uwt.add_argument("--managed-lease", default="", help=argparse.SUPPRESS)
    usage_threshold_flags(uwt)
    uwt.add_argument("--json", action="store_true",
                     help="emit one machine-readable JSON line per tick")
    uwt.set_defaults(fn=cmd_usage_watch)
    uwa = usage_sub.add_parser(
        "wait",
        help="token-free local blocker: re-read the ledger verdict each tick until it "
             "releases (writes nothing, calls nothing)")
    uwa.add_argument("--agent", default="", help="only wait on this agent's verdict")
    uwa.add_argument("--until-ok", action="store_true",
                     help="release only on a genuine ok verdict (default also releases on "
                          "unknown, fail-open)")
    uwa.add_argument("--interval", type=float, default=USAGE_WAIT_INTERVAL_DEFAULT_S,
                     help="seconds between ticks; fractional values allowed (default: 30)")
    uwa.add_argument("--max-ticks", type=int, default=0,
                     help="exit 75 after N ticks while still held (test seam; 0 = unbounded)")
    usage_threshold_flags(uwa)
    uwa.add_argument("--json", action="store_true",
                     help="emit one machine-readable JSON line per tick")
    uwa.set_defaults(fn=cmd_usage_wait)
    urs = usage_sub.add_parser(
        "resume",
        help="explicitly clear the usage hold and resume a usage cooldown through core "
             "resume (the ONLY road back; never automatic)")
    urs.add_argument("--agent", default="",
                     help="agent to resume for (default: the cooldown note's resume_for, "
                          "then the hold's agent)")
    usage_threshold_flags(urs)
    urs.add_argument("--json", action="store_true",
                     help="emit machine-readable JSON instead of human output")
    urs.set_defaults(fn=cmd_usage_resume)

    if len(sys.argv) == 1:
        p.print_help()
        return 0
    args = p.parse_args()
    _binding_a1_preflight(args)
    sys.exit(args.fn(args))







def listener_usage_watch_tick(agent):
    """#404: restore only this lane's explicitly desired, dead collector.

    No adapter probe, signal, quarantine, default registration, or hold mutation.
    Re-read intent and health under the existing per-agent startup transaction.
    """
    def observe():
        watch, error = read_usage_watch(agent)
        if error:
            return watch, "invalid"
        if not watch:
            return watch, "absent"
        if (watch.get("schema") != USAGE_WATCH_SCHEMA
                or watch.get("agent") != agent
                or watch.get("kind") != "usage_watch"):
            return watch, "invalid"
        if watch.get("desired_state") != "running":
            return watch, "not_requested"
        pid = watch.get("pid")
        interval = watch.get("interval")
        if (not isinstance(pid, int) or isinstance(pid, bool) or pid <= 0
                or watch.get("phase") not in ("running", "starting", "stopped")
                or watch.get("mode") not in ("advisory", "apply")
                or not isinstance(interval, (int, float)) or isinstance(interval, bool)
                or not math.isfinite(interval) or interval <= 0):
            return watch, "invalid"
        return watch, usage_watch_health(watch)["status"]

    try:
        watch, health = observe()
        if health != "dead":
            return health
        token = acquire_usage_watch_lock(agent)
        try:
            watch, health = observe()
            if health != "dead":
                return health
            if usage_watch_reconcile_decision(watch)["action"] != "start":
                return "changed"
            spawn_usage_watch(agent, watch)
            return "started"
        finally:
            release_usage_watch_lock(agent, token)
    except (OSError, ValueError, OverflowError):
        return "unavailable"

def usage_checkpoint_advice(row, snapshot):
    """Pure first #412 slice: an unnamed checkpoint warning, never a route."""
    agent = row.get("agent", "")
    if (row.get("classification") != "near_limit" or not isinstance(agent, str)
            or not AGENT_RE.fullmatch(agent)):
        return None
    binding = snapshot.get("decision_window")
    binding = binding if isinstance(binding, dict) else {}
    kind = binding.get("kind")
    kind = kind if isinstance(kind, str) and USAGE_NAME_RE.fullmatch(kind) else "unknown"
    reset_value = binding.get("resets_at")
    reset = parse_utc(reset_value) if isinstance(reset_value, str) else None
    reset = iso(reset) if reset and reset > now() else None
    captured_value = snapshot.get("captured_at")
    captured = parse_utc(captured_value) if isinstance(captured_value, str) else None
    source = snapshot.get("source")
    provenance = source.get("provenance") if isinstance(source, dict) else None
    provenance = provenance if provenance in USAGE_PROVENANCE else "unknown"
    identity = [agent, kind, reset, None, None]
    key = hashlib.sha256(canonical_json_bytes(identity)).hexdigest()
    return {
        "schema": USAGE_ADVISORY_SCHEMA, "authority": "advisory",
        "action": "checkpoint_or_cooldown", "source_agent": agent,
        "target_agent": None, "task_type": None,
        "reason": "task_type_not_declared", "capability_floor": "not_evaluated",
        "decision_ratio": row.get("decision_ratio"), "window_kind": kind,
        "resets_at": reset, "captured_at": iso(captured) if captured else None,
        "provenance": provenance, "recommendation_key": key,
    }

def usage_advisory_message(advice):
    return ("%s: near limit (%g%% used, %s); checkpoint the current work unit "
            "or plan a cooldown before the ceiling. No peer recommended: "
            "task capability is not declared." % (
                advice["source_agent"], advice["decision_ratio"] * 100,
                advice["window_kind"]))

def usage_advisory_latch_path(agent):
    return os.path.join(USAGE_ADVISORIES_DIR, agent + ".json")

def read_usage_advisory_latch(agent):
    """Bounded derived state; corrupt data never becomes a suppression key."""
    path = usage_advisory_latch_path(agent)
    try:
        reject_symlinked_runtime_path(path, ValueError)
        flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
        fd = os.open(path, flags)
        try:
            info = os.fstat(fd)
            if not stat.S_ISREG(info.st_mode) or info.st_size > 16384:
                raise ValueError("not a bounded regular file")
            raw = os.read(fd, 16385).decode("utf-8")
        finally:
            os.close(fd)
        if len(raw) > 16384:
            raise ValueError("oversized latch")
        doc = json.loads(raw)
        if (not isinstance(doc, dict) or doc.get("schema") != USAGE_ADVISORY_LATCH_SCHEMA
                or doc.get("agent") != agent or not isinstance(doc.get("active"), bool)):
            raise ValueError("invalid latch identity")
        event = doc.get("event")
        advice = event.get("payload") if isinstance(event, dict) else None
        if (not isinstance(advice, dict) or advice.get("schema") != USAGE_ADVISORY_SCHEMA
                or event.get("schema") != RUNTIME_EVENT_SCHEMA
                or event.get("type") != "usage.advisory" or event.get("agent") != agent
                or advice.get("source_agent") != agent
                or advice.get("action") != "checkpoint_or_cooldown"
                or advice.get("authority") != "advisory"
                or advice.get("target_agent") is not None
                or advice.get("task_type") is not None
                or advice.get("capability_floor") != "not_evaluated"
                or advice.get("reason") != "task_type_not_declared"
                or not isinstance(advice.get("recommendation_key"), str)
                or not USAGE_SHA256_RE.fullmatch(advice["recommendation_key"])
                or not isinstance(advice.get("decision_ratio"), (int, float))
                or isinstance(advice["decision_ratio"], bool)
                or not math.isfinite(advice["decision_ratio"])
                or not isinstance(advice.get("window_kind"), str)
                or not USAGE_NAME_RE.fullmatch(advice["window_kind"])
                or not parse_utc(event.get("ts", ""))):
            raise ValueError("invalid advisory event")
        reset = advice.get("resets_at")
        if reset is not None and (not isinstance(reset, str) or not parse_utc(reset)):
            raise ValueError("invalid reset")
        expected = hashlib.sha256(canonical_json_bytes(
            [agent, advice["window_kind"], reset, None, None])).hexdigest()
        if advice["recommendation_key"] != expected:
            raise ValueError("advisory identity does not match its payload")
        return doc, None
    except FileNotFoundError:
        return {}, None
    except (OSError, ValueError, RecursionError, OverflowError, TypeError):
        return {}, "unreadable or malformed advisory latch"

def persist_usage_checkpoint_advice(payload, agent, lease_id):
    """Managed owner only; atomic latch is the durable notification record.

    The usage ledger receives an audit copy after the durable write. This ordering
    never suppresses an unpersisted warning and prevents duplicate audit attempts
    after restart. Doctor can recover the warning from the latch if audit fails.
    """
    def warn(check, message):
        payload["findings"].append({"severity": "warning", "check": check,
                                    "message": "%s: %s" % (agent, message)})

    advice = next((a for a in payload.get("advisories", [])
                   if a["source_agent"] == agent), None)
    verdict = next((r["classification"] for r in payload.get("agents", [])
                    if r["agent"] == agent), "unknown")
    if not advice and verdict not in ("ok", "limit_hit"):
        return
    try:
        token = acquire_usage_watch_lock(agent)
        try:
            watch, error = read_usage_watch(agent)
            if (error or watch.get("schema") != USAGE_WATCH_SCHEMA
                    or watch.get("agent") != agent or watch.get("kind") != "usage_watch"
                    or watch.get("phase") != "running" or watch.get("pid") != os.getpid()
                    or watch.get("lease_id") != lease_id
                    or watch.get("desired_state") != "running"):
                warn("usage.advisory_owner", "watcher no longer owns advisory publication")
                return
            previous, error = read_usage_advisory_latch(agent)
            if error:
                warn("usage.advisory_latch", error + "; pure warning remains visible")
                return
            path = usage_advisory_latch_path(agent)
            if not advice:
                if previous.get("active"):
                    previous.update(active=False, cleared_at=iso(), clear_reason=verdict)
                    write_fleet_json_atomic(path, previous)
                return
            if (previous.get("active") and previous["event"]["payload"]["recommendation_key"]
                    == advice["recommendation_key"]):
                payload["advisory_suppressed"] = True
                return
            event = runtime_event("usage.advisory", agent=agent,
                                  idempotency_key=advice["recommendation_key"], payload=advice)
            write_fleet_json_atomic(path, {"schema": USAGE_ADVISORY_LATCH_SCHEMA,
                                          "agent": agent, "active": True, "event": event})
            payload["advisory_persisted"] = True
            append_jsonl(USAGE_LEDGER, event)
        finally:
            release_usage_watch_lock(agent, token)
    except SystemExit as exc:
        # Runtime path guards use sys.exit(message); the watch stop handler uses
        # SystemExit(0). Never turn an operator's stop into a nonfatal I/O warning.
        if not isinstance(exc.code, str):
            raise
        warn("usage.advisory_io", "advisory persistence refused; pure warning remains visible")
    except (OSError, ValueError):
        warn("usage.advisory_io", "advisory persistence or audit failed; pure warning remains visible")

def usage_advisory_doctor_findings():
    if not os.path.lexists(USAGE_ADVISORIES_DIR):
        return []
    findings = []
    try:
        reject_symlinked_runtime_path(USAGE_ADVISORIES_DIR, ValueError)
        names = sorted(name for name in os.listdir(USAGE_ADVISORIES_DIR)
                       if name.endswith(".json") and AGENT_RE.fullmatch(name[:-5]))
        if len(names) > 64:
            findings.append({"severity": "warning", "check": "usage.advisory_omitted",
                             "message": "%d additional advisory records omitted" % (len(names) - 64)})
        for name in names[:64]:
            agent = name[:-5]
            latch, error = read_usage_advisory_latch(agent)
            if error:
                findings.append({"severity": "warning", "check": "usage.advisory_latch",
                                 "message": "%s: %s" % (agent, error)})
            elif latch.get("active"):
                event = latch["event"]
                findings.append({"severity": "warning", "check": "usage.advisory",
                                 "agent": agent, "authority": "advisory",
                                 "message": "Recorded at %s: %s" % (
                                     event["ts"], usage_advisory_message(event["payload"]))})
    except (OSError, ValueError):
        findings.append({"severity": "warning", "check": "usage.advisory_latch",
                         "message": "usage advisory registry is unreadable"})
    return findings

def usage_measurement_arrived(snapshot):
    """True only for a usable normalized reading (including legacy success)."""
    if not isinstance(snapshot, dict):
        return False
    measurement = snapshot.get("measurement")
    return measurement is None or (isinstance(measurement, dict)
                                   and measurement.get("state") == "measured")


if __name__ == "__main__":
    main()
