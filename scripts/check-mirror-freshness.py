#!/usr/bin/env python3
"""Read-only release check for public GitHub mirror freshness (Refs #278)."""
import argparse
import http.client
from datetime import datetime, timezone
import json
import math
import re
import subprocess
import urllib.error
import urllib.parse
import urllib.request


def timestamp(value):
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if parsed.tzinfo is None:
        raise ValueError("timestamp requires an offset")
    return parsed.astimezone(timezone.utc)


def compare(source, mirror, max_gap_hours, observed_at=None):
    """Dates describe commit metadata, never CI coverage or publication time."""
    if not math.isfinite(max_gap_hours) or max_gap_hours < 0:
        raise ValueError("threshold must be finite and non-negative")
    for row in (source, mirror):
        if not re.fullmatch(r"[0-9a-f]{40}", row["sha"]):
            raise ValueError("invalid commit SHA")
    gap = (timestamp(source["date"]) - timestamp(mirror["date"])).total_seconds() / 3600
    observed_at = observed_at or datetime.now(timezone.utc).isoformat()
    source_age = (timestamp(observed_at) - timestamp(source["date"])).total_seconds() / 3600
    if source["sha"] == mirror["sha"]:
        status, code = "equal", 0
    elif gap > max_gap_hours:
        status, code = "lag_exceeds_threshold", 1
    else:
        # Equal/newer dates do not establish equal trees or ancestry.
        status, code = "different_heads", 1
    return {"status": status, "source": source, "mirror": mirror,
            "commit_date_gap_hours": round(gap, 3), "max_gap_hours": max_gap_hours,
            "observed_at": observed_at, "source_commit_age_hours": round(source_age, 3),
            "source_ref_freshness": "not_checked",
            "ci_coverage": "not_checked", "ancestry": "not_checked"}, code


def source_head(repo, ref):
    symbolic = subprocess.run(
        ["git", "-C", repo, "rev-parse", "--symbolic-full-name", "--verify", "--end-of-options", ref],
        capture_output=True, text=True, timeout=15, check=True).stdout.strip()
    result = subprocess.run(
        ["git", "-C", repo, "show", "-s", "--format=%H%n%cI", "--end-of-options", symbolic or ref],
        capture_output=True, text=True, timeout=15, check=True)
    sha, date = result.stdout.strip().splitlines()
    return {"sha": sha, "date": date, "source_ref": symbolic or sha, "requested_ref": ref}


def mirror_head(repository, branch):
    if not re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", repository):
        raise ValueError("expected public GitHub owner/repository")
    url = "https://api.github.com/repos/" + repository + "/commits/" + urllib.parse.quote(branch, safe="")
    request = urllib.request.Request(url, headers={"Accept": "application/vnd.github+json",
                                                 "User-Agent": "M8Shift-mirror-freshness"})
    # No credentials, fetch, ref updates, pushes or implicit core-doctor network.
    with urllib.request.urlopen(request, timeout=15) as response:  # nosec B310 - https-guarded literal
        payload = response.read(1024 * 1024 + 1)
    if len(payload) > 1024 * 1024:
        raise ValueError("response exceeds safety bound")
    value = json.loads(payload)
    return {"sha": value["sha"], "date": value["commit"]["committer"]["date"]}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo", default=".")
    parser.add_argument("--source-ref", default="origin/main", help="local ref; refresh it separately before checking")
    parser.add_argument("--mirror", required=True, help="public GitHub owner/repository")
    parser.add_argument("--branch", default="main")
    parser.add_argument("--max-gap-hours", required=True, type=float)
    args = parser.parse_args(argv)
    try:
        if not math.isfinite(args.max_gap_hours) or args.max_gap_hours < 0:
            raise ValueError("invalid threshold")
        source = source_head(args.repo, args.source_ref)
        result, code = compare(source, mirror_head(args.mirror, args.branch), args.max_gap_hours)
    except (OSError, ValueError, KeyError, TypeError, AttributeError, subprocess.SubprocessError,
            urllib.error.URLError, http.client.HTTPException) as exc:
        # Foreign exception payloads may include local paths or network data.
        result, code = {"status": "unknown", "error_type": type(exc).__name__, "ci_coverage": "not_checked"}, 2
    result.setdefault("observed_at", datetime.now(timezone.utc).isoformat())
    print(json.dumps(result, sort_keys=True))
    return code


if __name__ == "__main__":
    raise SystemExit(main())
