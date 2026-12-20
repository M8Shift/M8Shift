# Observe public mirror freshness

Refs #278, option 4. Protocol impact: no. This optional release check does not
change relay commands, states, obligations or the offline core doctor.

Green CI on a mirror describes the commit it ran against. It provides no evidence
for a newer forge head. Before citing mirror CI in a release review, refresh the
source remote-tracking ref through the normal read-only fetch workflow and run:

```sh
python3 scripts/check-mirror-freshness.py --source-ref origin/main \
  --mirror M8Shift/M8Shift --max-gap-hours 24
```

The threshold is an explicit caller choice, not a newly imposed release policy.
The tool reads a local Git commit and makes a public GitHub API request without
credentials. It does not fetch, update refs, push, deploy, query CI or repair a
blocked mirror. A stale local source ref can hide lag; the output includes both
full SHAs so the caller can check its evidence against the forge's current head.

JSON output includes the observation time, both heads and committer dates, the
signed commit-date gap, threshold and status. `source.requested_ref` records the
input and `source.source_ref` names the resolved full Git ref (or the full SHA for
a commit expression). `source_commit_age_hours` measures the source commit date
against `observed_at`, including when both heads are equal. It is a signed age;
future-dated commits can make it negative.

Commit age is not the time since the last fetch or proof of ref freshness:
`source_ref_freshness` remains `not_checked`. An old but current project and a stale
tracking ref can have the same commit age. An `equal` result can still compare two
old observations; its attribution helps the operator check that condition, and
does not certify current forge equality. Commit dates are neither publication
times nor proof of ancestry; rebased/divergent history can have misleading dates.

| Status | Exit | Meaning |
|---|---|---|
| `equal` | 0 | The observed SHAs match; CI coverage is still not checked. |
| `lag_exceeds_threshold` | 1 | Different heads and source commit date exceeds the mirror date by more than the threshold. |
| `different_heads` | 1 | Different heads, even if their dates are equal or the mirror date is newer. |
| `unknown` | 2 | Missing local ref, unavailable/rate-limited API, malformed evidence or another incomplete observation. |

An intentional publication block remains a valid reason for lag. Record the
blocking decision with the finding; a finding never authorizes a mirror push,
history rewrite, tag move, or use of old CI as coverage for the source head.
