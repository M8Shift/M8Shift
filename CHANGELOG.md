# Changelog

## v4.5.1 — 2026-12-20

- **Lint: annotate the mirror-freshness `urlopen` for Bandit B310 (#566).** The
  check ported into 4.5.0 calls `urlopen` on an https-literal URL with a validated
  owner/repository; it now carries the tree's `# nosec B310` convention so the
  maintained Lint lane passes. No behavior change. Companion versions move in
  lockstep to 4.5.1.

## v4.5.0 — 2026-12-20

- **Takeover evidence is part of the takeover (#564).** An instance takeover whose
  state/instance-change evidence cannot be written now restores the previous LOCK
  and fails, instead of reporting success with an unaudited holder instance.
- **Watcher snapshot deadline independent of poll cadence (#565).** Without an
  explicit `--tick-timeout`, a usage-watch tick waits the bounded probe default
  instead of `max(1 s, interval)`, so a short interval no longer times out a fresh
  interpreter under ordinary load.
- **Observe public mirror freshness (#566, ported from the earlier 4.5 staging,
  #278 option 4).** An optional read-only release script reports source/mirror
  SHAs, commit-date gap and an explicit threshold. Different heads and incomplete
  observations never report equality or imply CI coverage. No fetch, publication
  or core network behavior is added.
- **Advisory decision engine and native routing bridge (#560).** Add an optional
  deterministic risk/effort policy and a read-only bridge to the shipped runtime's
  model catalog. Capability, context, tier and effort checks distinguish resolved,
  blocked and review-required plans. Every result remains advisory with
  `launch=false`; no provider, pen, approval or merge authority is granted.
- **Session-aware turn lookup (#552).** Select a turn within its relay session and
  refuse ambiguous legacy matches rather than returning another session's turn.
- **Clearer command interfaces (#548, #555, #556).** TOP now answers `--version`;
  `append` documents file-path semantics and accepts `--body-file`; the headless
  runner diagnoses quoted shell strings while retaining its explicit argv contract.
- **Deterministic lifecycle test witnesses (#529, #540, #561).** Register and reap
  only fixture-owned fleet children, synchronize the lease-keeper exit witness,
  and force the intended stale-lock race instead of relying on scheduling.
  These changes retain the production locking semantics and test assertions.
- **No duplicate upgrade-test collection.** Remove the second module binding of
  the installer-upgrade TestCase: its four original scenarios now run once each,
  with unchanged assertions. A cheap class-binding guard prevents this duplication
  from returning under pytest or unittest.
- **One maintained Python line.** CI and documented development target CPython
  3.15.x. All Python workflows read `.python-version` and select its latest stable
  bugfix; one full-suite job replaces the 3.12/3.14 matrix. Installers prefer
  3.15 and warn on compatible fallback interpreters; `doctor --install` separates
  minimum compatibility from support. The Python 3.12 technical execution floor
  is retained, without a separate CI or maintenance promise. No new interpreter-
  version refusal is introduced.
- **Release identity and static-analysis clarity.** Synchronize the core,
  companions, runners and current documentation at 4.5.0. Make the decision CLI's
  terminating error branch explicit and explain the bridge's child-exit cleanup
  race; refresh the shipped manifest from the resulting bytes.

This candidate consolidates source PRs #6–#13 on the existing public v4.2.0
lineage. It does not include the entire separate local backlog or private Forge
history. Final CI, review and main-merge authorization apply to the final candidate
SHA. See [release notes](docs/en/release-v4.5.0.md) for scope and upgrade boundaries.
Protocol impact: **no** for this version synchronization and interpreter policy;
existing LOCK states, one-pen authority and relay format are retained.

## v4.2.0 — 2026-08-23

- **Loaded-versus-on-disk TOP identity (#334 / RFC 069 + RFC 081).** An
  interactive POSIX dashboard stamps its actually loaded version and relay-root
  digest into one pre-raw-mode re-exec, compares that version with the canonical
  non-symlink `m8shift-top.py` through a bounded background inspector, and renders
  distinct `CORE`/`TOP` identities plus truncation-resistant `RESTART REQUIRED`
  or non-green freshness diagnostics. Fleet-upgrade terminal checkpoints now
  persist read-only `top_on_disk` and `top_process_loaded` evidence, retaining
  every observed loaded version and reporting legacy processes as unobservable
  instead of inventing a version. A stale loaded dashboard remains an
  observational warning and never makes an otherwise verified upgrade red. No
  active TUI is stopped, signalled, detached, or reparented. Protocol impact: no
  — relay states, commands, routing, authority and operator obligations are
  unchanged.

- **Doctor accepts core-generated reviewer-return events (#356).** Session-ledger
  validation now recognizes the exact `review_return` shape emitted by the core,
  including normalized distinct identities, bounded run/turn fields, timestamp,
  version, evidence digest, and the closed outcome/evidence-kind pairing. Unknown,
  extra-field, malformed, or inconsistent variants remain non-green. Protocol impact:
  no — relay states, commands, event format, routing invariants, and operator
  obligations are unchanged; the diagnostic now enforces the existing #352/#354
  contract instead of rejecting its valid output.

- **Current reviewer-return pickup provenance (#354 / RFC 047).** `peek` and
  `next` now recognize a penless reviewer return from the authoritative LOCK plus
  its exact current-session event and render only redacted coordinator, reviewer,
  run, input-turn, outcome, evidence-kind, and next-action fields. The generated
  return note survives coordinator claim; missing, malformed, stale, cross-session,
  or wrong-turn evidence fails closed instead of exposing an unrelated historical
  handoff. A constrained event-tail fallback supports returns claimed by the prior
  core, while ordinary turn-backed handoffs remain byte-compatible. Protocol impact: yes
  — pickup semantics are documented in the embedded reference, RFC 047, command
  reference, runtime guide, and specification.

- **Fail-closed reviewer return (#352 / RFC 047).** A validated artifact-only
  review can now return `AWAITING_<reviewer>` to the original coordinator through
  core `review-return`, without reviewer impersonation, force recovery, a synthetic
  turn, or provider text in the relay. Exact coordinator, run/reviewer identity,
  input/output digests, bounds, and an explicit `APPROVE`, `REVISE`, or `REJECT`
  are mandatory; malformed, mutated, stale, or decisionless evidence leaves the
  LOCK unchanged. AGY/Jetski headless auto-denials with a bounded safe permission
  name are now failures even when the provider exits zero, so they never become
  pending reviews. They produce no review artifact, only an immutable redacted
  return receipt that lets the original coordinator recover routing through the
  same command; an unwritable receipt is a distinct failure. Protocol impact: yes
  — one new core command and one constrained `AWAITING` transition, documented in
  the embedded protocol/reference.

- **Installed kit subset verification (#333 / RFC 081).** The portable core now
  provides offline `verify-kit --source DIR` human and
  `m8shift.verify-kit.report.v1` JSON output. It verifies the complete source
  checksum manifest before comparing only the core, companions, and runners
  declared by the adopter kit. Stable component ids distinguish missing files,
  symlinks, byte drift, version skew, manifest-hash skew, and source mismatch;
  malformed, incomplete, unsupported, unstable, traversing, oversized, or
  checksum-bad evidence fails closed with no green verdict. Reports expose root
  digests instead of raw paths and the command never accesses the network or
  mutates relay/project state. Protocol impact: yes for the canonical
  command/reference surface and language packs; relay semantics are unchanged.

- **Doctor drift baselines (#332 / RFC 081).** The runtime can capture one
  bounded, immutable, root/session/turn/version-bound doctor baseline and
  compare current findings as pre-existing, resolved, or introduced using a
  wording-independent multiset identity. New warning/error counts are non-green
  unless an exact fresh baseline/root/actor/decision/key/count exception record
  covers them; new info remains visible and green. Malformed, stale, cross-root,
  traversing, symlinked/unstable, or incompatible evidence fails closed. Both
  human and portable JSON reports are available, and the raw #331 doctor
  artifacts can feed the explicit pre-mutation capture/post-mutation comparison
  flow. Protocol impact: no.

- **Re-entrant fleet kit upgrades (#331 / RFC 081).** The runtime now executes
  one explicit `m8shift.fleet-upgrade.spec.v1` as an all-member-preflighted,
  ordered fail-stop transaction with exact source verification, immutable raw
  doctor baselines, kit-only per-instance rollback, crash-consistent re-entry,
  portable JSON/Markdown reports, and only `updated`/`already_current` green.
  It stops and restores exactly listeners proven ALIVE (including notify-only),
  never starts a previously dead lane, and treats a failed restore as the
  non-green `updated_but_listener_down`. When an approved kit changes the runner,
  the transaction explicitly migrates the #329 plan's runner identity with
  old/new plan lineage; strict `--from-plan` replay remains unchanged.

- **Re-entrant fleet kit-upgrade transaction design (#330 / RFC 081).** The
  implementation gate for #331 now fixes one policy: all members preflight
  first, then update in declared order and fail-stop on the first ambiguity,
  retaining earlier verified members and leaving later roots untouched. Only
  the current member's kit bytes may roll back; relay journals and ledgers are
  never restored. The design binds a named rostered coordinator, #301 PAUSED or
  DONE windows, exact ALIVE listener stop/restore sets (including notify-only),
  crash-consistent checkpoints, bounded reports, and explicit non-green partial
  outcomes.

- **Validated listener-plan restore (#329).** Every normal listener start now
  persists one restart contract with versioned SHA-256 identities for the
  profile source and runner, bounded backend probe facts, cadence, retry policy,
  launch mode, and root provenance. `listener stop` preserves that plan, and
  `listener start --from-plan` restores it without configuration reconstruction.
  Replay refuses legacy unattested plans, changed/missing/symlinked inputs,
  backend or root drift, and an incompatible runner handshake before any
  PID/state/log/service/provider mutation. Detached and service payloads no
  longer overwrite the parent operator plan with their internal foreground
  command.

- **Verifiable read-only reviewer delivery (#336 / RFC 047).** A listener
  profile may now declare `review_delivery: "artifact"` for a deliberately
  read-only reviewer whose provider can never claim, append, or close the
  relay. The runner previously defined success only as a relay transition, so
  a legitimate plan-mode review ended `non_completion` and halted the lane
  after retries — while blessing a bare exit 0 would have converted empty
  output, permission denials, and provider failures into success. A
  review-only run succeeds only when the runner captures a non-empty, bounded
  (64 KiB) immutable artifact under `.m8shift/runtime/reviews/<run-id>.json`
  carrying the response digest, run id, agent/model/provider, and the entry
  LOCK state/holder plus a digest of the exact closed input turn; it then
  classifies `review_delivered_pending`, resets the retry counter, keeps the
  lane resident, and idempotently suppresses reruns for the same reviewer and
  input turn. Empty output, permission refusal, provider failure, invalid
  artifact, stale input, and attempted relay mutation stay distinct failures
  even at exit 0; undeclared profiles keep legacy semantics, where a clean
  read-only exit is `unverified_read_only`, not success. The coordinator
  consumes the artifact through `review-delivery status`/`consume` only under
  its live `WORKING_<holder>` pen and only while the closed input turn is
  byte-identical. Protocol impact: no — the reviewer gains no relay-write
  authority; delivery never mutates M8SHIFT.md, claims the pen, or creates an
  attributed turn.

- **Restored listener lock-snapshot test contract (#339).** Three full-suite
  listener tests errored on the main baseline because their fixtures still
  mocked `read_relay_lock_fields(include_text=True)` as a mapping while the
  live contract returns a `(lock, relay_text)` tuple — one path bound a string
  as the lock, the other mis-unpacked three mapping keys as two values. The
  fixtures now model the documented tuple return, and one focused regression
  pins the snapshot contract at the listener boundary so a mapping supplied
  there fails again. This was CI-blocking test-contract drift, not a runtime
  defect: listener production behaviour and the read-only lock API are
  byte-identical, and the complete discovery suite is green on the repaired
  baseline. Protocol impact: no — tests only; no relay state, provider
  launch, or policy semantics change.

- **Distinct relay and provider workspace roots (#327 / RFC 047 + RFC 073).**
  v4.1.0 refused at dry-run any listener profile whose provider cwd was a
  separately managed project checkout, blocking the externalized topology
  where the kit and immutable relay state intentionally live outside the
  workspace a provider edits. A validated profile now carries canonical
  `workspace_root` (legacy `cwd` remains a compatible spelling) solely as the
  provider child working directory, while `relay_root` stays the exclusive
  authority for M8SHIFT.md, core, runtime, runner, profiles, plans, every
  PID/state/log sidecar, and all M8Shift writes. The runtime never discovers
  a relay from the workspace — it injects the already selected root as
  `M8SHIFT_ROOT` — and profile, protocol, runtime, core, and runner paths
  must still resolve inside the relay root after symlink resolution. Dry-run
  plans, persisted listener plans, and `listener status --json` expose both
  roots with their provenance; conflicting root selection, symlink escape,
  unavailable paths, and a plan-to-launch workspace change in detached or
  service payloads fail before any sidecar or provider mutation, and existing
  one-root profiles are unchanged. The externalized reviewer lane reaches
  ALIVE with `coverage=invoker` on its fresh captured artifact rather than on
  an empty provider exit. Protocol impact: no — no new routing authority;
  relay states, commands, and the #259 split-brain protection are unchanged.

- **Bounded legacy runner adoption (#328 / RFC 046 + RFC 048).** A
  pre-manifest headless runner could exist on disk yet be absent from
  `kit.json`; update rightly refused a blind overwrite, but the only recovery
  was `init` with force-companions, whose installation semantics are far wider
  than the intended repair. `update --adopt-runner headless-runner|watch-status`
  now adopts exactly one known runner from a verified source release: it
  requires a regular, non-symlinked, root-confined source and target, verifies
  the source `checksums.sha256` entry and version (downgrade refusal
  retained), and accepts the target as pristine only when its bytes match the
  target release's own manifest entry — anything else is
  `manual_review_required` until the explicit `--force-adopt-runner` override,
  which first saves unique copies of the prior runner and manifest under
  `.m8shift/backups/runner-adoption/`. Adoption atomically merges the single
  `runners[]` entry with name/path/version/digest/source provenance, records
  the backup evidence in the bounded update audit row, rejects combination
  with `--components`, `--companions`, or `--force-generated`, and never
  touches core, protocol, pack, anchors, relay journal, or another runner;
  dry-run reports the same verification without writing. Hermetic tests cover
  untracked, modified, symlinked, missing-source, and successful adoption.
  Protocol impact: yes — the embedded command/protocol reference documents
  the adoption syntax; relay semantics are unchanged.

- **Protocol synchronization as a documentation DoD gate (#344).** The
  delivery workflow asked for regenerated derived docs on protocol change,
  but the documentation Definition of Done never made the protocol-impact
  decision and its synchronization proof explicit, so a documentation-only
  change could pass review without recording whether the embedded English
  protocol sources were assessed, regenerated, and checked. CONTRIBUTING.md
  now carries one explicit documentation DoD naming the protocol-impact
  assessment, `PROTOCOL["en"]`/`PROTOCOL_REFERENCE["en"]`,
  `scripts/gen_docs.py`, and `test_protocol_docs_in_sync`, and requires
  stating when the protocol is not affected, so omission becomes an explicit
  disposition rather than an assumption. `docs/en/agents-guide.md` mirrors
  the same mandatory gate without creating a second conflicting rule, and a
  focused textual regression protects the wording from silent removal.
  Protocol impact: no — a delivery-process gate; the embedded protocol
  itself is unchanged.

- **Consult child disposition on empty output (#343).** A read-only AGY
  consultation compiled with a valid sandbox/cwd/prompt attestation, then
  ended `invalid_output` with `response_bytes=0` — and the ledger could not
  distinguish a silent successful CLI from a non-zero provider failure, a
  sandbox refusal written to stderr, or a timeout without weakening
  redaction. Every terminal `consults.jsonl` row now retains a bounded,
  non-secret child disposition from a closed set (`not_started`, `timed_out`,
  or zero/non-zero exit with empty/non-empty stdout) plus the child return
  code and timeout/truncation flags; doctor validates the new evidence and
  never replays or infers a verdict from empty output. Raw stderr, prompts,
  and provider response bodies stay out of the ledger; empty or
  whitespace-only reviewer output remains `invalid_output` — explicitly not a
  verdict — and hermetic fake providers witness that the four empty/valid
  outcomes are distinguishable. Listener HALTED/coverage semantics, consult
  sandbox attestation, and the read-only consultation authority model are
  unchanged. Protocol impact: no — observability only; relay states,
  commands, and routing are untouched.

- **Antigravity quota windows in TOP (#335 / RFC 040).** An opt-in usage adapter
  reads the Antigravity language server's quota summary over its local
  Connect-RPC endpoint and surfaces both rate windows in the dashboard. A window
  the endpoint drops is recorded as a bounded `dropped` note with its reason
  (`invalid_type`, `out_of_bounds`, `invalid_timestamp`, `expired`) instead of
  silently vanishing when a sibling survives (#363); an unknown window is never
  given an invented label. Protocol impact: no — display and admission evidence
  only.

- **Usage adapters run in a constructed environment (#340 / RFC 067).** An
  adapter child no longer inherits the caller's environment: the runtime builds
  it from a base set plus the profile's explicit `env_allowlist`, and a malformed
  allowlist refuses the run instead of degrading. Credentials or identity present
  in the invoking shell can no longer leak into a provider adapter that never
  declared them. Protocol impact: no.

- **A denied headless permission is named, and terminal statuses stop the lane
  (#359, #365).** A provider refusal that headless mode cannot prompt for used to
  be reported as `non_completion` and retried forever; it is now the bounded
  `headless_permission_refused` status, and every member of
  `TERMINAL_FAILURE_STATUSES` is exempt from the retry counter and stops the
  lane, with one observing witness per member so a future member cannot join the
  tuple untested. Protocol impact: no — run classification only.

- **An oversized reviewer artifact is truncated and delivered, never destroyed
  (#360).** The bounded reviewer delivery cuts on an exact UTF-8 character
  boundary and seals digest, byte count and a `truncated` marker over exactly the
  stored bytes — the previous behavior discarded the whole document and retried a
  deterministic condition. Protocol impact: no.

- **A local-only branch is visible before it is lost (#361).** `doctor` reports
  branches that exist only in the local clone, classified by whether they hold
  unique commits, so unpublished work stops hiding behind a green status.
  Protocol impact: no.

- **The reviewer-artifact contract is named once (#368) and a lane names the
  relay it serves (#372).** The closed artifact key set lives in one constant
  read by both validators — a mismatch between two copies used to present as a
  retry loop, not a schema error — and a listener that discovers its relay root
  gone exits with a stated reason instead of polling a directory that no longer
  exists. Protocol impact: no.

- **Listener lanes are enumerated by the relay they poll (#370).** `listener
  list` classifies every lane process on the host by relay root rather than by
  advertised agent name, reaches duplicates a pid file cannot name, distinguishes
  tombstones from live lanes, and `stop --all`'s authority is bounded to the
  current relay: an unplaceable third-party process warns on stderr and never
  poisons a deploy loop waiting for rc 0. Failed-start reaping consults the
  process table with `ps -axww` so width truncation cannot hide a lane's
  identity. Protocol impact: no — lifecycle tooling only.

- **A runner inside a git worktree is refused at arming time (#283).** A lane
  pinned to an ephemeral worktree destroys itself later; the refusal now happens
  when the lane is armed, survives the detached re-exec, and leaves the main
  working tree unaffected. Protocol impact: no.

- **The project rationale is sourced (#275).** "Why more than one agent" cites
  verified primary evidence, and records explicitly what those sources do not
  license the project to claim. Protocol impact: no — documentation.

- **A turn is reserved before the expensive work, and `unclaim` gives it back
  (#320 / RFC 047).** A listener claims the pen before launching its provider
  child (which runs under the existing `--resume-working` contract), so a
  listener and an interactive session of the same identity can no longer both
  take charge of one incoming turn; notify-only and review-artifact lanes, which
  never author a turn, never reserve. The new core verb `unclaim` undoes one's
  own unused claim and restores the exact awaiting state without advancing the
  turn — a child that already appended makes the reservation non-releasable, and
  the refusal is observable. Protocol impact: **yes** — new core verb `unclaim`,
  documented in the protocol reference with translated glosses.

- **`advanced` certifies an identified premise, not mere authorship (#377).**
  Authorship alone let a run publish an answer to a superseded premise and be
  recorded as a success. The launch snapshot digests the exact pre-turn block
  into the immutable run plan (`premise_sha256`); certification requires the
  authored turn to be the sole direct successor of that premise and the premise
  block to still hash identically — an intervening turn, a multi-turn run, or a
  rewritten/unreadable premise is the new retryable `premise_superseded`, present
  in the runner and listener catalogs at birth. A launch whose snapshot cannot
  read a nonzero premise block is refused before the plan exists; turn 0 remains
  the explicit fresh-start exception. The RFC 047 t7 ping-pong contract is
  deliberately preserved: a peer that consumes the answer and replies within the
  run window is success, never supersession. Protocol impact: no — certification
  evidence only.

- **The four #362-cycle defects found by adversarial review are fixed (#379,
  #380, #381, #382).** Failed-start reaping binds the pid to a process identity
  (start reference + detached-group invariant) revalidated immediately before the
  first signal, so a reused pid is never signalled (#379). A width-truncated `ps`
  fallback marks the census degraded end to end, TOP observation stops calling a
  degraded negative `absent`, and `stop --all` refuses to certify a relay clean
  under a census it could not read while keeping rc 0 for reliable-census
  third-party rows (#380). Truncation at an exact character boundary keeps the
  character that fit, and a truncation that leaves zero bytes is refused with its
  own reason instead of sealing an empty artifact (#381). A terminal status that
  times out keeps its finality: the timeout branch reads the named policy
  constants, never a literal (#382). Protocol impact: no.

- **Executable witnesses replace source-fragment assertions (#383).** The
  reservation matrix `{author, notify-only, review-artifact}` is exercised
  through the real listener loop, the post-append unclaim refusal is observed
  rather than survived, and both reviewer-artifact validators are pinned to the
  shared constant by source inspection so an identical inlined literal cannot
  silently recreate the two-copy defect. Protocol impact: no — test strength.

- **Every runner status survives the listener boundary (#385).** The runner's
  five status families and the listener's classification vocabulary are held in
  lockstep by an exact-set witness with an explicit listener-only remainder; the
  retired `review_artifact_invalid` label is gone and pinned absent; and
  `headless_permission_refused` gains sibling parity with
  `environment_blocked`/`approval_required` — halt after one attempt with a
  bounded operator notification that never recommends the unsafe permission
  bypass. Protocol impact: no.

- **Rate-limit and neutral classifications survive a timeout (#387).** A
  provider that prints its rate-limit reset and then hangs past the turn deadline
  used to be ledgered as `timeout`, burning a retry and skipping the scoped usage
  hold; the timeout branch now preserves every classification whose own doctrine
  says no-retry (terminal, rate-limit, neutral), with one witness per member per
  family and an end-to-end proof that the listener places the hold from a
  timed-out rate-limited run. Protocol impact: no.

- **The installer test gate may fail, but can no longer hang (#390).** On one
  host the global suite stalled inside an unbounded installer `communicate()` and
  yielded no verdict at all. Every installer-family child now runs through one
  bounded, hermetic helper: a stall is a named `TimeoutExpired` within 120 s, the
  whole process group dies with it so a grandchild cannot survive into the next
  witness, and inherited `M8SHIFT_*` relay identity — measured as the stall's
  carrier — is stripped while the installer's own
  `M8SHIFT_INSTALL_*`/`M8SHIFT_HEADROOM_*` inputs are kept. The guarded boundary
  is inventoried, not hand-listed. Measured on the affected host: the unfiltered
  global suite reaches its verdict, entirely green. Protocol impact: no.

## v4.1.0 — 2026-08-12

- **Managed interactive and gateway authority (#280/#281).** `lease-keeper` now wraps one
  shell-free interactive argv, exports the resolved relay identity, refreshes the
  holder's pen and emits a protective wrapper heartbeat at a real bounded cadence,
  and stops the child if either guarantee is lost. `guard-exec` performs the
  point-in-time pen check immediately before one shell-free external command, and
  the shipped pre-push hook now applies the same configured-agent fail-closed /
  unconfigured warning contract as pre-commit. The runtime companion now completes
  P2 with an immutable, expiring, actor/action/target/working-directory/argv-digest
  mandate created by the live pen holder. `gateway-exec` atomically consumes it
  before one shell-free transport action, accepts only closed canonical `git`/`tea`
  argv grammars, refuses replay, mismatch, and option smuggling, and launches a
  private re-hashed snapshot copied from the verified executable descriptor so an
  original-path swap cannot change the bytes run. It persists no command,
  credential, or output and links the result to the existing gateway ledger.
  Merge, close, tag, deletion, mirror, and other integration/destructive actions
  remain outside mandate authority and retain explicit human authorization.

- Fix the disabled tokscale adapter to consume the quota data returned by its
  actual `tokscale usage --json` command (#316): a redacted live v4.13.0 shape is
  pinned in tests, Claude/Codex percentages become ratio-native
  `proxy_reported` windows, model-specific weekly quota is retained, identity and
  plan fields are discarded, and unavailable/degraded reads are explicit. The
  legacy spend-total path and the never-submit guard remain compatible.

- **Visible worktree publication-gate drift (#312).** `doctor` now compares the
  active relative `core.hooksPath` pre-push bytes with the same path in the locally
  cached published-main ref. A visible warning-level but non-gating finding includes
  the worktree HEAD and distinguishes a definitely behind ancestor from ordinary
  branch divergence. The probe remains local, fail-open, non-blocking, and never
  fetches or cleans worktrees.

- **Explicit merge authority (#302).** The delivery workflow now separates
  independent review from publication consent: only the human operator/maintainer
  authorizes each merge to `main`, for Corrections, Revisions, and Generations alike.
  Authorization is tied to the exact MR/head in the forge timeline, with a bounded
  relay fallback during outages; absent authorization means wait.
- **Visible skipped pen guard (#279).** An unset `M8SHIFT_AGENT` remains
  non-blocking for humans and unconfigured checkouts, but the pre-commit hook now
  prints one stable warning that relay authority was not checked. Documentation and
  regression tests classify the result as unverified rather than clean and preserve
  the configured-agent fail-closed path unchanged.

- **Honest usage-observation state (#313).** The official Claude and Codex
  quota examples now distinguish a measured reading, a provider response with
  no usable quota window, and an unavailable provider or credential. The
  additive bounded `measurement` object survives normalization and `usage
  status`, while legacy fixtures remain byte-identical and every degraded or
  unavailable reading stays fail-open for quota gating. A non-measured official
  result is nevertheless operationally consequential: adapter checks fail it,
  managed watchers count it as an unsuccessful read, and three consecutive
  failures degrade the watcher for reconciliation instead of reporting a
  healthy quota feed. An undeclared legacy measurement is disclosed through its
  own `usage.measurement_undeclared` finding, so older schema-less fixtures cannot
  hide the contract warning behind an ordinary normalization diagnostic.

- **Run-bound relay and commit attribution (#317).** A headless run now earns
  `advanced` only from a newer closed turn by its agent whose `x_run_id` exactly
  matches the runner-exported `M8SHIFT_RUN_ID`; a parallel/manual turn by the
  same agent is classified as an external transition instead of another run's
  success. `m8shift.py append` stamps that field automatically when the runner's
  matching `M8SHIFT_AGENT` / `M8SHIFT_RUN_ID` environment is present, so the
  guarantee does not depend on provider cooperation. The generated `commit-msg`
  hook also stamps the validated
  `M8Shift-Agent: <agent>` trailer from `M8SHIFT_AGENT`, idempotently and
  fail-open, alongside the existing model and engine provenance.

- **Merge-resolution content at the publish boundary (#263).** History scans now
  compare every merge against each parent, so a denied identifier introduced by
  one merge resolution and removed by another cannot cross the gate merely
  because ordinary `git log -S` suppresses merge diffs. The exact pickaxe keeps
  hash-only output with `--no-patch`; the normalized-content supplement uses the
  same merge universe and folds multi-parent frames into one bounded carrier
  commit. Findings retain pushed-ref attribution and the destination-proven
  pre-existing downgrade. On a real 12-commit, 3-merge range, the exact walk's
  median rose from 366 ms to 483 ms and the normalized walk from 24.4 ms to
  25.7 ms (nine warm runs).

- **Destination-bound public-push enforcement (#306).** The pre-push gate no
  longer treats a remote name or the ambient advisory default as publication
  policy. Operators bind a public declaration to the SHA-256 fingerprint of
  one canonical resolved push endpoint; every declaration is matched by value,
  so a second remote name or `pushInsteadOf` rewrite to that destination cannot
  restore advisory mode. A matching declaration or endpoint proof that a
  non-zero destination base is not an ancestor of the source line makes findings
  and incomplete stages mandatory. New refs have no such ancestry evidence and
  require a declaration. Endpoint changes, direct URLs, multiple push URLs and
  unavailable ancestry evidence fail closed for publication. Deletion-only
  containment stays open; mixed batches do not.

- **Published-base attestation for clean new refs (#300).** A short-lived,
  single-use receipt may now prove that a new branch or tag lies on the same
  history line as an exact ref observed live at the destination. The hook
  re-observes that endpoint immediately before consuming the receipt, then scans
  only the unpublished range plus the pushed tag object; it never turns a dirty
  tag, divergent history, moved endpoint, replay, ambiguous push URL, symlinked
  state, or malformed receipt into permission. The network-capable helper remains
  isolated from the local-only scanner and stores endpoint fingerprints rather
  than URLs or credentials.

- **Fail-closed and faithful publish matching (#264/#265/#266).** The pre-push
  gate now treats every configured stage that did not run as visibly incomplete,
  accepts only the documented closed enforcement spellings, blocks a missing
  scanner on object-publishing pushes, and builds scanner argv without ambient
  `IFS` splitting. Denylist comparison now normalizes NFC plus the bounded
  separator set without widening to NFKC, rejects unusable word-rule edges,
  preserves overlapping labels, and keeps production batch/object bounds inside
  the test seam. `allow:` entries now obey the same three-character minimum as
  denied terms, closing the one-character exception that could suppress every
  textual finding; path and tree-name policy remains unsuppressible.

- **Operational governance made executable (#301/#307).** The contributor guide
  now defines the safe `pause -> update -> verify -> resume` ownership window for
  upgrading an adopted live relay, records that `M8SHIFT.md` and its immutable
  turns survive update, and identifies companions that installers do not carry
  automatically. RFC 067's governed headless continuation is frozen as bounded,
  explicit, locally attested policy: it documents filesystem/network capability
  envelopes without granting ambient automation or changing the passive core.
  The v4.0 publish-boundary specification and security prose were reconciled with
  the behavior already shipped.

- **Agent-first protocol surface back in lockstep.** The generated
  `protocol.m8shift.ai` Markdown, HTML and dependency-free Worker now match the
  canonical Agent Exchange Protocol again. The embedded copy includes the
  bounded carrier-vs-release-audit distinction and the new direct-holder
  `guard-exec` / `lease-keeper` mappings; generator check and Worker contract
  test both pass before release.

## v4.0.0 — 2026-08-08

- **Path names as publish-gate scan input (#291).** No scan input had ever
  contained a path, so a denied term carried only by a filename or directory
  published with rc 0 under enforcement; one fixture moves from rc 0 and no
  hits to rc 1 and four. Each pushed scope is enumerated once, the names it
  publishes and the paths its commits touch, never per denylist term. Records
  are NUL-delimited, not lines: a newline inside a name cannot miscount the
  walk, and a non-ASCII one is not octal-quoted past the matcher. Commit
  frames are a NUL run, which no path may contain, so none is forgeable, and
  an incomplete walk fails closed at rc 2 rather than reporting clean, its
  diagnostic naming the subcommand and rc but never Git's stderr, which quotes
  the path. An `allow:` exception cannot suppress a path hit — a lookalike
  in one component would silence a denied term in another — and the hit is
  redacted unless `--verbose`, the path here being the finding. A path whose
  every record is a deletion is reported as removed by this push, not blocked;
  add-then-remove in one push still blocks on its own `A`.

- **Denied tree entry names are no longer suppressible (#292).** An `allow:`
  exception is line-scoped and a tree has no lines: its body repeats mode,
  name, NUL and a 20-byte object id, so whether two entries decode onto one
  line hangs on those random id bytes carrying one of the seven values
  `splitlines()` breaks on. An allowed substring in one entry could silence a
  denied name in its neighbour, and which entries got audited could shift
  whenever an unrelated sibling changed. The standalone `--objects` audit
  therefore called clean a repository that the manual `cat-file` grep it
  automates still flagged. Trees now take no suppression at all; textual
  objects keep line-scoped allows, so existing rules still work.

- **Path-name scanning in every invocation mode (#295).** The path scan ran
  only under `--range`, so direct mode and `--all` — the CI and release
  audit invocation named in `hooks/pre-push` and `SECURITY.md` — returned
  rc 0 and "clean" on a fixture whose sole offence was a denied directory
  name, which `--range` blocked with rc 1; the run an operator performs to
  be certain was the one that said nothing. The content, commit-message and
  path walks now take their revision universe from one shared selector and
  use the same argv shape — revisions first, `--` terminator — so a name
  walk cannot drift from the content walk while one verdict is printed. The
  deletion-only downgrade stays bound to a real `A..B` publish scope: an
  audit answers whether the repository carries a name anywhere, so a
  historical occurrence is itself the finding, and a bare-SHA new-ref push
  has no base endpoint against which a deletion could mean nothing was
  published. A single predicate now defines that scope for both the
  endpoint-diff choice and the downgrade, so the two cannot disagree. The
  walk costs 0.2 s over this repository's 2662 commits of refs and reflogs,
  and end to end on `--all` the difference is not measurable.

- **Completeness window on the range-less path audit (#297).** Range-less
  direct and `--all` path walks now request one commit beyond `--max-commits`;
  the extra commit is how truncation is detected, and seeing it raises rc 2
  rather than answering for the prefix that was read. That refusal is now the
  path scan's own: the commit-message walk applies the same N+1 rule over the
  same revision universe and refused first, so the subsystem no longer depends
  on a neighbour to fail closed on its behalf. Distinct SHAs are counted, not
  emitted frames, since `-m` repeats a merge once per parent. The window is an
  audit concept only — explicitly scoped pushes stay complete, `A..B` and
  bare-SHA new refs alike, as do the tree and endpoint walks, and
  `--no-history` probes no window — so a denied name is still caught on the
  oldest transmitted commit of an oversized push, and an add-then-delete
  cannot present as deletion-only. The diagnostic names neither a path, a
  term, nor Git stderr. The bound is a completeness contract, not a resource
  control: 0.14 s complete against 0.12 s bounded over 2000 commits.

- **Endpoint-proof publish classification (#262).** The gate no longer
  excludes history from local remote-tracking refs, a cache that outlives a
  recreated remote and hid two commits published nowhere behind rc 0 and a
  clean verdict. Nothing is excluded now; findings are classified against the
  non-zero `remote_sha` git obtains from the destination during push
  negotiation, never against reachability from a local carrier ref — a stale
  one can hold a commit a recreated destination has never seen — and never by
  re-observing the remote, which the scanner's local-only git allowlist now
  refuses at the spawn point rather than by scanning its own source text. Such
  a finding is reported as not transmitted by this push, stopping short of
  claiming the destination holds it, while introduced and unbaselined findings
  block. The downgrade requires every finding proven, not one: the earlier
  form let 10 proven history hits silence 30 unproven tag and message findings
  on a routine `git push --follow-tags`, where the branch earns a base and the
  tag rides on it — the same tag pushed alone was blocked, batched it reached
  a real destination. `--remote` is now reporting metadata that excludes
  nothing and no longer vetoes: its pattern refused names git accepts, so a
  configured remote called `_fork` blocked a real push for a value nothing
  reads. Running `hooks/pre-push` by hand as a pre-flight no longer aborts
  with `unbound variable` before scanning.

- **Commit-message coverage at the publish boundary (#251).** The pickaxe walk
  sees file-content deltas only, so a denied term living solely in a commit
  message crossed the gate. Messages are now scanned once over the same
  bounded pushed range, each hit named by its carrier ref. A standalone
  `--objects` audit reads the local object database whole, identity headers
  and unreachable objects included, and never runs from the hook, so the gate
  stays scoped to published history. Bounds fail closed at rc 2: an explicit
  denylist path missing or unreadable, any denylist over 64 KiB or 256 terms,
  a range-less message walk past `--max-commits` (the pushed range bounds
  itself), an object over 256 MiB, any uncaught scanner failure. The hook
  invokes the scanner through a wrapper that maps a scanner which cannot even
  start to rc 2, so a broken scan blocks the push instead of being read as an
  advisory finding.

- **One authoritative relay root for the runtime companion (#259).** Every
  runtime path derives from a single root resolved at startup —
  `--project-root`, or an equally authoritative `M8SHIFT_ROOT` — rather than
  from the script's own directory, so a companion invoked outside a relay
  binds to that relay instead of splitting state across two. Disagreeing
  roots, or any relay-owned path (profile, provider cwd, protocol, core,
  runtime, runner) resolving outside the selected root, exit before a runner
  starts or a sidecar is written, and the detached listener child carries the
  resolved root in its own argv instead of rediscovering one. The plan
  sidecar and `listener status --json` carry `project_root`,
  `root_provenance` (`cli`, `env`, `discovery`, `script_location`) and
  `roots_consistent`; a dry-run driven from a checkout outside the selected
  root exits 0 and writes in neither tree. For this companion a differing
  `M8SHIFT_ROOT` no longer refuses mutating commands as it did under
  RFC 052 — it now names the relay they write to; the core's
  two-candidate-relay refusal is unchanged.

- **Expired leases and aged usage stop reading as current (#270, #271).**
  Trailing WORKING spans now clamp at a work horizon on both fold paths,
  telemetry and legacy, the remainder booked unclassified and diagnosed
  `lease_expired_before_as_of`, so a machine asleep under a dead pen cannot
  bill the night: 15h once, and 7200s where 3600s was due on the legacy path.
  The horizon is `max(expires, last protective beat + its window)`, the
  window `heartbeat_protective` uses for force-claim, so a holder still
  beating is not under-counted. An aged snapshot shows `left n/a` but keeps
  attribution, age and reset, since a percentage claims the current window,
  and a past reset reads ROLLED; `aged` is split from `stale`, which also
  covers a seconds-old fallback.

- **Scoped findings for inactive provider entries (#284).** Example templates
  in the shipped registry reuse the names of live agents, and findings were
  labelled by name or prefix, so a template's message read as one about the
  live agent of that name. Inactive entries now carry their `examples[i]`
  scope in the label itself, which corrects every check in that path —
  anchor, argv and mode alike, not the model message alone. A template pin
  left unfilled, whether absent or the `UNSET` sentinel, no longer reports at
  all, since the shipped examples leave it unfilled by design; a pin filled
  in wrongly still reports, scoped, as the authoring error it is. Active rows
  are untouched and stay unscoped. A healthy install raised two model
  warnings with both active pins valid; it now raises none.

- **Agent-first protocol surface (protocol.m8shift.ai).** A dependency-free
  Cloudflare Worker now serves `docs/en/AGENT-EXCHANGE-PROTOCOL.md` from a
  generated `worker.mjs` that embeds the canonical Markdown, its rendered
  HTML, and an `llms.txt` discovery stub, and performs no runtime fetch. It
  replies in `text/markdown` by default and switches to HTML only when
  `Accept` carries `text/html`, does *not* carry `text/markdown`, and the
  User-Agent matches a browser signature; any `.md` path skips negotiation
  entirely. So a client sending no `Accept` is never handed a page to scrape,
  and an agent that asks for Markdown keeps it even behind a browser UA. Each
  of the three representations carries its own sha256 ETag under
  `Vary: Accept, User-Agent`, with `If-None-Match` answered by a 304 and
  `HEAD` by headers alone; the HTML response adds a hash-based CSP over its
  inline style and JSON-LD. Regeneration is checked, not enforced:
  `generate.py --check` exits 1 naming the stale outputs, but it runs only as
  a documented pre-deploy step in `DEPLOY.md`, so a source edit that skips
  regeneration still ships a stale copy — as one already has, leaving
  `protocol.md` behind its canonical source at this release.

- **BREAKING — the supported Python floor moves from 3.8 to 3.12 (#252).**
  `GHSA-6w46-j5rx-g56g` / CVE-2025-71176 (CWE-379, predictable `/tmp/pytest-of-{user}`
  paths) affects every pytest below 9.0.3 and **has no 8.x backport**, while pytest 9
  requires Python 3.10+. Remediation and the old floor were therefore mutually
  exclusive; the floor moved rather than the vulnerability being carried
  indefinitely. The CI matrix is now `["3.12", "3.13"]`, the runner is pinned to
  `pytest==9.1.1` with `pygments==2.20.0` added to the hash-pinned closure, and
  both matrix legs still run the *same* pytest — no environment marker selects a
  version. Two consequences worth noting: at floor 3.12 the
  `python_version < "3.11"` conditionals are dead, so `exceptiongroup` and `tomli`
  were **removed** from the requirements rather than left as decoration; and the
  `backports.zoneinfo` fallback in the headless runner — a non-stdlib import that
  existed only for 3.8, contrary to the stdlib-only charter — is gone along with
  the `if ZoneInfo is None` branch it fed, which is now provably unreachable.
  Both installers enforce the new floor (`install.sh`, `install.ps1`), and
  `doctor` reports it. Dated records — RFCs, past release notes, the Stage-2
  rationale — deliberately keep their 3.8 statements: they were true when written.

- **Scoped provider rate-limit holds (#258).** The headless runner now
  corroborates a provider-owned final usage-limit line with a non-zero exit and
  no relay progress, normalizes only provider/scope/reset/timezone/evidence
  metadata, and never persists the transcript. A valid future reset creates a
  per-agent usage hold without consuming retries, provided its deadline is no
  more than eight days ahead. The resident listener keeps peer lanes running;
  an elapsed hold is visible but no longer gates admission, and its sidecar is
  cleared after a small clock margin. An unknown or over-horizon reset halts
  after one invocation for operator review. Core status, runtime status, and
  TOP surface only sanitized, bounded hold fields.

- **Recursive annotated-tag leak closure (#246).** Publish-boundary scrub now
  peels tag-of-tag chains and scans every intermediate annotated-tag message
  carried by the pushed ref. Any object read, malformed target header, or peel
  failure is a scanner error, so a partially inspected tag chain cannot pass as
  clean.

- **Visible reviewer handoffs and wait health (#239).** Activity rows now use a
  sanitized `ask` summary when a reviewer handoff has no `done` text, so an
  assignment or verdict no longer looks like an empty turn. During peer work,
  TOP also derives a read-only `GATEWAY` wait signal from the active lease and
  existing listener evidence, distinguishing a resident healthy reviewer from
  a dead listener or stale pen without mutating the relay.

- **Fail-closed publish-boundary leak coverage (#240).** Pre-push now inspects
  annotated tag messages, which tree grep and commit pickaxe never read, and a
  new-branch bare-SHA walk excludes only commits already reachable from the
  target remote's tracking refs. This prevents an unrelated/private remote from
  hiding add-then-remove history headed to a public mirror. Scrub execution
  errors block the push instead of being mistaken for a clean scan.

- **RFC 077 Slice D — fixture-only listener safe boundary (#212).** The managed
  listener now consults the Slice C policy after the per-agent usage-hold gate,
  after an immutable attempt checkpoint, and before RFC 070 provider argv
  compilation. Default observe-only decisions and opt-in route/halt decisions
  receive immutable fixture evidence and decision records without changing a
  relay byte. Clean halts reuse the existing blocked notification; stale
  listener generations fail before writes. Vendor adapters remain disabled and
  fixture-only, so the separately authorized live pilot is still Slice E.

- **Reachability-scoped scrub history (#222).** The pre-push hook now labels
  every range with its pushed branch/tag and HISTORY findings name their carrier
  ref. Local side branches, worktree reflogs, and unreachable objects are never
  part of a clean pushed range. Full repository inspection is explicit through
  `scrub-check.py --all`; its findings distinguish live branches, worktree
  reflogs, and unreachable objects, with local reap guidance for
  unreachable-only residue instead of generic history-rewrite advice.
- **Reset-honest usage and self-anchored TIME (#218).** A stale usage snapshot
  whose recorded reset is already past now renders `WINDOW ROLLED — data
  predates reset` and removes the obsolete percentage instead of merely dimming
  it. Remaining percentages keep the directional `left` label ahead of the
  value under truncation. TIME retains the partial-history `unknown` bucket and
  captions its accounting window from session start. During mixed-version
  fleet upgrades, older consumed-percent surfaces and current left-percent
  surfaces may remain side by side until every installed kit is upgraded.

### Migration from v3.x

`update` refuses a generation change by default: the core treats a major bump as
a protocol Generation, not a routine in-place refresh. Upgrading an adopted kit
is therefore explicit.

1. **Check the interpreter first.** The floor is now Python 3.12. On 3.8-3.11
   the kit will not run at all; upgrade the interpreter before the kit.
2. **Update with the override**, from a copy of the NEW source:
   `python3 m8shift.py update --target <adopted-root> --allow-generation-change`
   Every generated write is rebased onto the target, as in any update; the flag
   only lifts the generation refusal after your review.
3. **Re-verify**: `python3 m8shift.py doctor` reports the interpreter floor,
   companion lockstep, and manifest state.

**Expect previously-accepted pushes to be refused.** The publish gate now reads
tree entry NAMES as well as blob content, in every invocation mode. A repository
carrying a denied identifier in a file or directory name passed the gate before
this release and is blocked by it now. That is the intended behaviour change, and
it is the reason this is a Generation rather than a Revision. Remove or rename
the offending path; a push whose only change REMOVES such a name is reported and
does not block.

## v3.65.0 — 2026-07-20

- **RFC 077 Slice C — pure safe-boundary route policy (#212).** A fixture-side
  eight-rule state machine now consumes normalized model-line facts and explicit
  ordered RFC 070 pins without invoking an adapter or provider. Usage holds win
  before evidence inspection; unknown/stale/aggregate targets never authorize a
  route; partial output, tool effects, unsafe refusals, missing checkpoints, and
  the default one-switch cap halt with stable causes. Dry-run plans apply only
  to the next invocation and never replay. Canonical route-decision records are
  create-exclusive, and the blank-agent helper verifies the attempt-plan and
  closed-turn hashes before reconstructing the switch boundary. Listener
  integration, live switching, credentials, and relay mutation remain absent.

- **Managed usage-watcher lifecycle (#214).** `usage watch` now owns a
  per-agent singleton lease with durable running/stopped intent, bounded
  out-of-process ticks, independent tick/read health, and explicit `stop` and
  `reconcile` verbs. Dead, stale-tick (formerly HUNG), degraded-read, and
  legacy pre-lease watchers converge without duplicate launch; malformed
  registries are quarantined, and unverifiable process identity fails closed
  before any signal can reach an unrelated process.

- **Forge-gateway delivery ledger (#229).** The runtime companion adds the
  explicit, advisory `gateway-event` emitter and bounded
  `m8shift.gateway.event.v1` rows in `gateway.jsonl`. Delivery refs, forge ids,
  causes, and evidence digests are shape-validated and redacted; the passive
  core never performs the remote action. Recent events appear on a compact
  `GATEWAY` line in `m8shift-top`, including while the relay is `PAUSED`, and
  RFC 065 now records the recovery ordering and stacked-lineage rules learned
  from real gateway incidents.

- **RFC 077 Slice B — disabled vendor evidence adapters (#212).** The external
  model-line example package now supplies fixture-backed Anthropic, OpenAI,
  Google, and Mistral subclasses behind an injected bounded retriever. All four
  registrations remain disabled and fixture-only, with no SDK, credential
  lookup, socket, subprocess, routing decision, or relay mutation. Vendor
  mappings preserve Anthropic's null bucket, OpenAI's documented shared groups,
  Google's console-only diagnostic boundary, and Mistral's forecast-only Admin
  history. Per-vendor success/throttle/malformed/auth-absent fixtures prove that
  missing or unverified applicability degrades to unknown without invented
  headroom.

- **RFC implementation-gap audit (#231).** A checked-in 77-row inventory maps
  every RFC to implemented, partial, design-only, or superseded evidence and
  separates accepted issue follow-ups from normative RFC gaps. Its prioritized
  register keeps the missing RFC 068 artifact, scrub reachability (#222), TIME
  presentation (#218), RFC 077 Slice D, and the separately gated Slice E pilot
  visible instead of implying completion from prose or fixtures.

- **Bounded advisory provider consultations (#225).** `m8shift-runtime.py
  consult` compiles a separate shell-free provider argv and refuses launch
  without adapter-produced `sandbox=read_only`, physical-root cwd,
  literal-prompt, and exact argv-evidence attestations. Timeout and output caps
  bound the whole process group. One terminal `m8shift.consult.exchange.v1`
  record goes to the dedicated `consults.jsonl` side-ledger with a redacted
  brief, argv/response digests, closed classification, and response-sink
  reference; provider response bodies never enter durable logs. Optional saved
  responses are non-overwriting, kit-relative private artifacts under
  `.m8shift/runtime/`; symlink races still produce exactly one terminal audit
  record. The compiler rejects known competing write-capable selectors while
  documenting consult argv as operator-trusted policy. Doctor leaves a
  byte-identical fresh provider scaffold quiet, then distinguishes an edited
  empty registry from the compound registry-plus-runner condition without
  granting the companion any relay authority.

- **Release lockstep.** Core, runtime, top, context, i18n, worktree, headroom,
  e2e, reference runner/handshake, documentation generator, wrapper, module
  examples, and version fixtures move together to 3.65.0. Version-sensitive
  test fixtures now derive the release value from the authoritative source
  instead of requiring a new hard-coded pin on every cut.

## v3.64.0 — 2026-07-18

- **Executable bootstrap incident and compatibility gate (#208, #216).** The
  reference runner exposes a bounded `m8shift.runner.handshake.v1` capability
  document before any provider launch. Listener startup classifies absent,
  broken, legacy, and current runners deterministically, gives a provisioning
  remedy, and persists no child output from a failed probe. Runner output is
  captured through a bounded TTY tee with signature IDs; an environment block
  is terminal only after the write probe confirms it.
- **Runner exit vocabulary hardening (#208).** `runner-exit-v2` reserves exit 2
  for argparse refusal and moves retryable infrastructure failures and timeouts
  to exit 5. Listener-side launch errors remain retryable, ledger classifications
  are never overwritten by an exit-code fallback, and listener dry-runs no longer
  execute runner handshakes.
- **One listener truth table (#209, #219).** Core status, runtime status, doctor,
  and the bootstrap runbook now consume one `listener_snapshot` decision table
  for lifecycle, coverage, attention, and bounded cause vocabulary. `ALIVE`,
  `HALTED (resident)`, `UNKNOWN`, invoker/notifier/absent coverage, and
  human/operator/stranded attention can no longer contradict one another across
  surfaces; each status fold reads every sidecar once.
- **Reentrant bootstrap and verified provisioning (#207, #215, #220).** Init
  provisions and version-locks the headless runner, emits a marker-owned
  `.m8shift/BOOTSTRAP.md` with self-documenting commands, and applies one scaffold
  write gate before mutation. Re-init preserves operator prose, cleanly refuses
  malformed or reversed markers, and replaces the exact pre-marker legacy
  renderer once. Update now preflights a conflicting `M8SHIFT_ROOT` before any
  component write, preventing a half-applied companion refresh.
- **Pre-release regression cleanup.** In-process capability tests scrub an
  inherited relay-root binding, and all distributed core, companion, runner,
  documentation-generator, and test version surfaces move in lockstep to
  3.64.0.

## v3.63.0 — 2026-07-17

- **Usage semantics: quota left, vendor-cumulative, reset-aware.** Every human
  usage surface now labels the actionable remaining quota explicitly, orders the
  full weekly window before the secondary 5h window, and renders unknown quota as
  `n/a`. Ratio-native snapshots and status JSON carry both authoritative
  `used_ratio` and derived `remaining_ratio`; guard thresholds remain on consumed
  ratio. Provider values resync across scheduled and manual full resets, with
  backward cumulative jumps recorded as local `usage.reset_detected` events.
- **Cached dashboard navigation and neutral lease display.** Interactive
  `m8shift-top` now reloads the status fold only on interval expiry, explicit
  refresh, or activity-provision growth; navigation/help keys render the cached
  snapshot with zero engine subprocesses. Pending key bursts coalesce into one
  frame, expanded turn records are cached by immutable turn number, and
  `AWAITING`/other no-lease states render neutral `no TTL` cells instead of a
  false `00:00 left (stale)` claim.
- **Mistral Vibe validated stub.** The provider registry now includes a
  declarative `mistral-vibe` adapter using source-confirmed `vibe -p PROMPT`,
  `MISTRAL_API_KEY`, and `AGENTS.md`. Resume and health stay fail-closed/unknown
  until a supported local CLI version is probed. Upstream Vibe 2.20.0 docs and
  harness source confirm project `AGENTS.md` discovery up to the trust root, so
  the core's old convention-unconfirmed annotation is resolved.
- **Standardized inter-agent exchange (RFC 074, arbitrated).** A design-only
  RFC defines an explicit bounded stage taxonomy (15 primary stages), versioned
  vendor-neutral turn fields succeeding the emergent Stage 4 set, and a
  portable read-only whole-shift exchange for stages, decisions, artifacts,
  and time accounting. All ten operator-arbitration questions are decided and
  recorded in the RFC; historical turns stay immutable/unstamped and
  implementation remains separately authorized.
- **Live Gemini CLI adapter (RFC 073 slice 3).** The provider-keyed runtime
  registry now compiles real Gemini CLI 0.51.0 one-shot launches with an
  explicit `gemini-2.5-pro` model pin and `-p` headless prompt. Generated
  provider rows are API-key-only (`GEMINI_API_KEY` via `requires_env` and the
  child allowlist); absent credentials fail before launch. Health exposes the
  installed/probed CLI version without treating provider success as relay
  completion. Native resume stays fail-closed because 0.51.0 exposes only a
  project-local index/`latest`, not an opaque project/identity/job-bound ref.
- **Advisory routing baseline (#59).** Generated `routing/skills.json` now
  carries a deliberately small five-class task matrix mapping each class to a
  model-tier floor/optimum and validated effort. Recommendations remain
  declarative (`authority=advisory`, `launch=false`) and never reroute or launch
  an agent automatically.
- **Visible model/effort truncation (#201).** Dashboard model and effort cells
  now end every truncated identifier with `…`; generative long-identifier
  coverage keeps activity rows frame-exact.
- **Supervisor hardening (RFC 073 slice 2C).** Fleet supervisor startup is
  serialized by an atomic `O_EXCL` lock; detached parents confirm that the child
  published exact running control before reporting success. `fleet resolve`
  provides an explicit, reasoned, operator-attributed audit path for ambiguous
  lane/control records, including a safe restart path after a persistently
  unreadable desired-running lane is confirmed gone. No ambiguous PID is
  signalled or duplicated automatically.
- **Self-declared effort provenance (#198).** `M8SHIFT_AGENT_EFFORT` accepts a
  bounded effort vocabulary and is persisted independently from model identity
  in the LOCK and immutable turns. Status snapshot agents/activity and
  `m8shift-top` render both declarations under the same unverified, possibly
  stale asterisk boundary; model-equality consumers remain unchanged.

## v3.62.0 — 2026-07-17

- **Liveness evidence: usage freshness, producer coverage, stranded attention
  (#192, #193, PR #195).** The status snapshot now carries additive per-agent
  usage-freshness fields (`captured_at`, `age_seconds`, `freshness`, `stale`)
  and `m8shift-top` renders a mandatory, truncation-immune `STALE` marker
  before any stale ratio — a stale percentage can never look current again.
  `usage watch` records a per-agent lifecycle sidecar (pid, mode, heartbeat)
  so a dead producer is detectable separately from stale data. For every
  `AWAITING_<X>` the core derives an advisory attention verdict
  (`covered` / `human_resume_needed` / `stranded`) from listener, presence,
  and usage-watch evidence — damaged or undecodable evidence classifies as
  `unknown`, never as covered — and the runtime emits a deduplicated,
  local-tier-only RFC 027 `stranded` notification past the strict 300 s
  boundary. `listener start --notify-only` provides durable human wake-up
  for interactive agents without provider invocation (never counted as
  covered). The core sidecar reader is hardened against invalid UTF-8 and
  adversarially deep JSON (diagnostics, never a status/watch crash), and
  notification I/O failures degrade without ending a listener. RFC 062, the
  protocol mirror, the agent pack, and the floor stanza are sharpened: an
  expiring bounded wait counts as listening only while the agent stays
  blocked on it.

## v3.61.0 — 2026-07-16

- **Detached fleet liveness hardening (#65, RFC 073 slice 2 review).** A
  transient start-identity probe failure on an alive lane no longer wedges it
  into a terminal `needs_reconciliation`: reconciliation now defers (adopts
  unverified — no launch, no signal — and re-verifies on a later tick), while a
  determinate reused-pid mismatch restarts the lane once. The supervisor
  installs a SIGTERM/SIGINT handler so a clean shutdown persists `state=stopped`,
  and after a reboot that left stale `running` control it takes over a
  provably-reused pid instead of crash-looping under a native KeepAlive unit;
  `fleet stop` clears a provably-dead supervisor's control. An empty persisted
  start ref is treated as unverifiable (never a reused-pid mismatch), so a live
  supervisor is neither orphaned by `stop` nor double-launched by `supervise`.
- **Detached durable fleet control plane (#65, RFC 073 slice 2).** The RFC 072
  supervisor now persists schema-versioned, project/identity/provider/model-
  bound control, lane, and opaque-session records with fsync + atomic replace.
  Startup distinguishes live survivors by PID start identity: exact matches are
  adopted, missing or determinately-reused desired-running lanes are restarted
  once (a provably reused supervisor pid is taken over without signalling the
  unrelated process), and corrupt, unverifiable, or ambiguous evidence fails
  closed. Adapter `health`, `resume`, and
  `stop` lifecycle hooks now mediate generic reconciliation without gaining
  relay authority. `fleet supervise --detach` installs the same single control
  plane through launchd/systemd/Windows service definitions when available, or
  reports the weaker local process-group-detached tier explicitly.
- **Vendor-neutral agent CLI adapter spine (#65/#66, RFC 073 slice 1).** The
  runtime companion now dispatches a formal `launch_argv`/`stop`/`resume`/`health`
  contract through a provider-keyed registry. Existing Codex and Claude managed
  launch compilation moved behind adapters with byte-identical conformance
  fixtures; a registered Gemini validated stub proves that a third provider can
  join without a core or generic-launcher change while live flags and resume
  remain fail-closed pending probe evidence. RFC 073 phases detached durability
  by extending the RFC 072 supervisor rather than creating a second daemon.
- **Exact-identity fleet orchestration (#85, RFC 072 slices 1–6).** The runtime
  companion now validates declarative provider-template + explicit-model fleet
  specs, reports a pure desired/observed plan and health view, bootstraps one
  git-ignored exact identity artifact per lane, and delegates idempotent live
  enrollment to holder-attributed core `roster add`. One fleet supervisor can
  reconcile batch listener lifecycle; stop keeps relay membership intact.
  Immutable jobs now carry explicit done criteria and shell-free verification
  recipes: provider exit alone cannot complete them. The designated integrator
  assigns at most two isolated producer worktrees, then exclusively delegates
  verified merge/handoff/drop through the existing worktree/core contracts.
- **Per-agent usage throttles (#88, RFC 040 amendment).** A `limit_hit` now
  gates only the affected agent's claim/next/wait and managed-listener launch;
  peers keep their normal relay rights and new applies never set global
  `PAUSED`. Independent v2 hold records preserve concurrent limits, explicit
  `usage resume --agent` clears only a freshly recovered target, and legacy v1
  singleton/global-cooldown recovery remains supported. Hold deadlines now
  come from the exact normalized `decision_window` that triggered the verdict,
  including ratio-native weekly windows; invalid or unrelated reset fallbacks
  are refused. Advancing past an awaited throttled agent remains a separate
  RFC 066 solo-open dependency—there is no implicit reroute.
- **Provider-pinned agent models (#86, RFC 070).** Managed Codex and Claude
  provider rows now require an explicit valid model before headless launch,
  compile model/profile/effort from one source into shell-free argv, and reject
  competing embedded selectors. Listener plans pass the pin through the
  immutable reference-runner plan into `M8SHIFT_AGENT_MODEL`, overriding ambient
  inheritance while preserving RFC 056's self-declared/unverified trust level.
- **Positional CLI help and command reference (#83).** Top-level help now
  spells out `m8shift.py <command> [args]`, includes safe real-form examples,
  and describes commands in plain language without design-document citations.
  Every command's parameters remain discoverable through `<command> -h`; a
  site-ready reference covers every core command with parameters and examples.
- **Top-owned incremental status fold (#79, RFC 069).** The long-lived
  interactive dashboard now parses the living relay once, then verifies a
  relative watermark and bounded head/tail anchors before folding only parser
  carry plus appended bytes. One-shot `status` remains the full oracle;
  shrink, rotation, mismatch, invalid UTF-8/carry, engine skew, and concurrent
  replacement all fall back to full. Canonical byte-equivalence and
  instrumented O(delta) tests preserve snapshot v1, RFC 061 bounds, and the
  RFC 064 accounting sibling.
- **Checksums cannot be forgotten at commit time (#51).** The shipped pre-commit
  hook now detects staged files listed in `checksums.sha256`, hashes their exact
  Git-index blobs, regenerates and stages the manifest automatically, and fails
  closed on refresh errors. Unstaged file bytes are never included; pre-push
  verification remains the backstop.
- **Claim-on-pickup liveness (#47).** Generated anchors, the agent pack, and the
  protocol now require an agent to claim before substantive handed-off work,
  including long read-only review. Runtime doctor emits the advisory
  `runtime.awaiting_unclaimed` finding while an `AWAITING_*` turn lacks the
  visible `WORKING_*` expiry/liveness signal.

## v3.60.0 — 2026-07-13

- **Operational advisory skills.** Four open-format skills ship under `skills/`:
  `release-manager` (verified-release checks), `adversarial-verifier` (mutation
  discipline + false-evidence catalog), `ci-triage`, and `leak-warden`
  (scan/activation half; the compartmentalization invariants land as
  agents-guide rules a skill cannot relax).
- **Init capability profiles + machine bootstrap.** `init --profile
  bare|headless|ops|full` (and `--capabilities`) render additive, idempotent,
  no-clobber capability artifacts and a machine-readable `.m8shift/bootstrap.json`
  (+ `BOOTSTRAP.md`); actions are argv arrays with an operator/agent approval
  class and are never executed by init. `doctor` gains `bootstrap.stale` keyed on
  the bootstrap-schema/registry version.
- **Status snapshot schema v1 + `m8shift-top`.** `status --json` gains one
  additive, namespaced `snapshot` object (`m8shift.status/1`; legacy flat keys
  byte-frozen): `agents[]` with `role_state` and honest two-window usage,
  `activity[]` bounded event feed, `pen`, `last_turn` (sanitized `ask_excerpt`),
  `ledger`, `listeners`. New read-only `m8shift-top` companion renders it as a
  top-like alt-screen dashboard with guaranteed terminal restore and byte-
  compatible non-TTY fallback to `watch`.
- **Usage honesty — `5h N/A`.** When an agent's provider stops returning a
  standard window it previously reported (e.g. Codex `account/rateLimits`
  returns only weekly when idle), the human usage line shows `5h N/A (Reset
  <last-known>)` instead of silently omitting it — absence is unambiguous. A
  never-seen window stays silent; no percentage is invented; the private
  last-known history never leaks into the frozen `--json`.
- **Adopter engine upgrade (generation-safe).** `install.sh --upgrade`
  (`install.ps1 -Upgrade`) stages and checksum-verifies the full engine +
  companion set from `--source-dir` or a pinned HTTPS release, then delegates to
  `m8shift.py update`. `update` refuses a cross-**Generation** (major) change
  unless `--allow-generation-change`, preserving `M8SHIFT.md`/relay state
  byte-identical (RFC 048). The retro-compat guarantee is the Generation gate;
  predictable failures abort before any write (a mixed-version partial companion
  update is reported as `partial`, not rolled back).
- **Scrub performance.** The per-term `git log -S` history walks run in a
  bounded stdlib thread pool with denylist-ordered output — byte-identical to
  the sequential scan (detection semantics untouched), ~2–3× faster on the
  full-history audit path. The interactive pre-push already scans only the
  pushed range.
- **CI / supply-chain hardening.** Hash-pinned CI tool installs
  (`--require-hashes` closures) + Dependabot `pip`; the pre-push gate also
  verifies `checksums.sha256`; behavioral, mutation-gated pre-release contracts
  (scrub fail-closed, CI hash-closure, snapshot role-state matrix, skill
  packaging, semantic Generation boundary).
- **Fixes.** Parallel scrub no longer uses `ThreadPoolExecutor.shutdown(cancel_futures=…)`
  (Python 3.9+; crashed the 3.8 floor); an unhashable usage-window `kind`
  degrades at field level instead of crashing the agent's line.

## v3.59.0 — 2026-07-12

- **Security baseline and local anti-leak enforcement (RFC 052).** Advanced
  CodeQL configuration, Bandit, ShellCheck, actionlint, OpenSSF Scorecard, and
  Dependabot now cover the repository; `SECURITY.md` and the repository threat
  model document reporting and trust boundaries. The opt-in local anti-leak
  gate has an explicit activation path, `scrub-check --range` supports bounded
  history review, and the pre-push hook scans exactly the ranges being pushed.
  `doctor` reports `security.anti_leak_gate_dormant` when enforcement is
  configured but inactive. CI includes a behavioral, mutation-gated threat
  conformance suite, and Scorecard publication remains disabled by default.
- **Release governance.** CONTRIBUTING defines GoRoCo
  (`Génération.Révision.Correction`) version selection and the verified release
  sequence. The proposed next release is **v3.59.0** (Révision): it adds
  backwards-compatible security and diagnostics capabilities without a relay
  format or CLI compatibility break.
- **#108 slice 2 + #107 — usage/listener liveness surface.** Listener status
  reports explicit host-wake capabilities (`can_invoke_agent`,
  `survives_parent_exit` — backend-only, no residency conflation —
  `backend_configured`, `last_successful_run`); interactive `wait`/`next`
  disclose their host-lifecycle limit (TTY-only); runtime doctor gains one
  fail-open `runtime.stale_state` advisory for a stale AWAITING turn without a
  live listener and for stale usage snapshots. **#107:** when the newest usage
  snapshot has no usable windows (a transient empty official fixture at a watch
  tick), the core display falls back to the newest snapshot WITH usable
  windows, explicitly marked stale (a clean public `last_known` boolean in
  `status --json`; no underscore-prefixed internal keys leak); the em-dash is
  byte-identical when no usable snapshot exists at all.
- **#92 — compression pending-file hardening.** Exclusive
  `O_CREAT|O_EXCL|O_NOFOLLOW` temporary writers (symlink/clobber resistant),
  pending cleanup on backend abort and via `finally`, the record published
  through pending-replace-last, and a `doctor` `compression.stale_pending`
  sweep of leftover `*.pending.*`/`*.tmp.*` under `context/compression/`.
- **#96 — RTK routing-adoption advisory.** Runtime `doctor` derives a per-agent
  RTK adoption ratio from the pinned local `rtk discover --format json`
  (bounded subprocess), warns below a configurable threshold
  (`M8SHIFT_RTK_ADOPTION_THRESHOLD`, clamped), and reports an explicit
  `unavailable` state for non-Claude lanes or missing/disabled RTK. Advisory,
  fail-open, never gates.
- **Security (v3.58.0 adversarial hunt).** Two confirmed findings fixed:
  `doctor` no longer renders attacker-authorable `skills/*/SKILL.md` values
  (directory names, `name`, `m8shift-lane`, oversized-body path) into human
  output without stripping terminal-escape / control bytes (RFC 050 skills
  path now reuses the RFC 051 display whitelist); and the opt-in
  `examples/usage-adapters/tokscale-spend.py` reader is now memory-bounded
  (daemon reader capped at the size limit + kill-on-overflow) instead of
  materializing the child's entire stdout before the post-hoc cap check.
- **RFC 053 (draft) — shared rules and governed habits.** A design-only RFC for
  a governed project-local normative-rules layer distinct from memory (RFC 004),
  skills (RFC 041), and preferences; quarantine→candidate→proposed→active
  lifecycle, ≥2 human-scrutinized evidence + explicit human validation,
  pen-gated mutations when a relay governs, gitignored-by-default artifact, and
  a hard reserved-authority boundary (learned content never touches the
  mutex/pen/permissions/security floors). No code.

## v3.58.0 — 2026-07-12

Open-format Agent Skills (RFC 050 Phase 1+1b), the host wake-up guard
(#108 slice 1), deterministic shift demos (#102), and the opt-in tokscale
spend adapter (#103).

**Opt-in tokscale spend adapter example (#103).** `usage init` scaffolds a
fifth DISABLED adapter entry, `tokscale-spend` (`cli_json`, placeholder
command the operator points at their local tokscale install), and
`examples/usage-adapters/tokscale-spend.py` ships as reference material
(not in checksums): it runs tokscale's local non-interactive JSON output
via argv, sums token counts with a bounded version-tolerant reader
(explicit totals preferred — never double-counted), and emits a SPEND
fixture (`used_tokens` only, `limit_tokens` null, NO invented windows,
provenance `local_estimate` — official windows stay with the
Keychain/app-server adapters; gating only through the explicit budget.json
bridge). Costs and identity fields are never copied. A hard never-submit
guard refuses any argv mentioning submit/autosubmit/login BEFORE launching
anything (RFC 052: usage data never leaves the machine through M8Shift).
Fail-open everywhere; injectable main; mutation-gated tests.

**Shift demos (#102).** `examples/shift-demos/` ships four tiny,
self-contained two-agent exercises (reference pair claude ↔ codex, any pair
works) with deterministic oracles: compute-and-verify (pinned SHA-256),
fix-and-review (pinned failing test turns green), spec-implement-verify
(pinned test file, solution gitignored), and adversarial-verify (a
plausible-but-wrong claim refuted against a fixed file). Each demo has a
one-paragraph README and initializes its own relay in place; runtime
artifacts stay gitignored. A repo test class pins every oracle without
spoiling the exercises (true digest, exactly-one-red start, unimplemented
start, both claim parts wrong).

**Host wake-up guard (#108).** A live incident stalled a handoff in
`AWAITING_<agent>`: a shell waiter (`wait --interval 300`) had been described
as an autonomous loop, but waiters DETECT a turn and exit — they cannot wake a
completed chat/model turn, and no resident listener existed. The generated
guidance now carries the guard on both surfaces: the stanza floor states
"waiters detect, never launch — without host wake-up, say a human must
reactivate you" (a new `wake-up` floor marker pins it), and the agent pack
gains a full "Host wake-up guard" section (poll / waiter / listener /
chat-wait terminology, the `listener status --agent <you>` decision rule with
ALIVE = resident process + valid invocation backend, disclosure duty, and the
detection-is-not-invocation rule). agents-guide documents the same
terminology for contributors. Runtime improvements (listener status
`can_invoke_agent`/`survives_parent_exit`, `wait` interactive notice,
stale-AWAITING notifier) remain #108 slice 2, designed jointly with #107.

**RFC 050 — manual multi-agent specialists as open-format Agent Skills
(Phase 1 + 1b).** Specialist definitions adopt the open Agent Skills format
(agentskills.io): one directory per skill under `skills/` with a `SKILL.md`
(`name`/`description` frontmatter; M8Shift lane properties under namespaced
`metadata:` keys — `m8shift-lane`, `m8shift-report`). Ships two seed
specialists (advisory `security-review-advisory` with a bundled report
template; mutating `worktree-implementer` carrying the foreign-loader safety
contract: explicit `compatibility`, authority preconditions, stop-and-report,
inert outside an M8Shift project), no executable `scripts/` in seeds, a
product-wiring walkthrough (`examples/skills-wiring.md` — discovery is
product- and version-specific and explicitly operator-wired), the
agents-guide source-of-truth link, and the RFC 041 amendment (bespoke format
+ `index.json` superseded). `doctor` gains bounded, fail-open, advisory
`skills.*` findings (`frontmatter_invalid`, `lane_unknown`,
`metadata_unknown_key`, `oversized`, `unvalidated`): a conservative stdlib
frontmatter subset is validated (single-line plain scalars + one indented
`metadata:` block); anything outside the subset deterministically degrades
the whole file to a single `skills.unvalidated` info finding (valid-but-
unsupported YAML is never labeled invalid), and skills.* findings never gate
`--lint`, even under `M8SHIFT_SCRUB_ENFORCE`.

## v3.57.0 — 2026-07-11

RFC 049 holder-liveness completion, a unified multi-window usage display, and
live-verified usage adapters.

**Live-verified usage adapters (#105).** The two reference adapters fold back
the fixes discovered by running them against the REAL providers (2026-07-10):

- `examples/usage-adapters/claude-oauth-usage.py` now understands the LIVE
  endpoint shape — top-level `five_hour`/`seven_day` objects carrying a
  USED-percent `utilization` (no inversion) and an OFFSET-BEARING `resets_at`,
  normalized to the strict-`Z` form the usage schema requires. A timezone-NAIVE
  reset (no offset) is ambiguous and never invented — `astimezone()` would
  assume the host timezone and make the same payload host-dependent — so a naive
  reset normalizes to `null`; likewise a calendar-bound aware reset whose UTC
  conversion overflows degrades ONLY `resets_at` to `null` while still recording
  the valid utilization ratio (never dropping the whole window). Fallback
  precedence is EXACT: any successfully
  normalized `windows[]` entry suppresses the fallback; only an empty normalized
  list (windows[] absent / non-list / empty / all-invalid) attempts the
  top-level live shape, degrading per entry (non-dict window, implausible
  utilization, unparseable/naive reset).
- `examples/usage-adapters/codex-ratelimits.py` no longer uses a
  `communicate()`-style write-then-close call: codex-cli 0.144.1's app-server
  DROPS pending requests when stdin reaches EOF, losing the `id=2` response and
  hanging to the timeout. stdin now stays OPEN while stdout is read on a DAEMON
  reader thread feeding a queue; the main thread waits on the queue with the
  remaining monotonic deadline, so even a SILENT-but-live server is bounded (a
  blocking `readline` can never outrun the deadline). Cleanup is non-racing:
  ONLY the reader thread ever touches stdout, and on exit the child is killed,
  the reader is JOINED (bounded), then the child is reaped with `wait()` — which
  never reads stdout — instead of `communicate()` (which would read stdout
  concurrently with the reader). Portable — no `select` on Windows pipes.
  Fail-open semantics unchanged.

Both foldbacks originate from the copies that served the live relay all day
(2026-07-10, including the saturation events), further hardened in review
(bounded silent-child deadline, aware-only resets). The process-contract tests
are re-pinned to the held-stdin protocol (including a regression that goes RED
if stdin is closed before the reply is read, plus a silent-live-child deadline
bound) and the live claude shape is pinned with mutation-verified tests
(inversion, missing-normalization, and naive-reset all bite).

**RFC 049 PR C — worktree ownership sidecar and advisory guard (#104).**
`m8shift-worktree.py claim` now records the claiming agent in
`.m8shift/worktree-owners/<id>.json` (`m8shift.worktree_owner.v1`) — a SIBLING
of the checkout (not a file inside it), so normal edits confined to the
worktree do not touch it. `done`/`integrate`/`drop` refuse when a DIFFERENT
agent owns the worktree unless `--takeover --reason TEXT` is explicit; a
takeover re-stamps the sidecar with an audit trail (previous owner, reason,
timestamp) and preserves the original `created_at`. New read-only
`doctor [--json]` emits `worktree.owner_missing` (managed worktree without a
USABLE sidecar) and `worktree.owner_mismatch` (well-shaped metadata conflicting
with roster/path/branch, or an orphan sidecar) — never repairs, never gates.
This is an ADVISORY companion guardrail, NOT a security boundary (direct
git/editor/filesystem writes never pass through the companion, RFC 049
"Security and prompt boundaries"), but the mechanism is hardened:

- **Actor-first.** Every actor is roster-validated BEFORE any owner read/write
  or destruction — an unknown agent can no longer drop or take over a worktree.
- **Per-id ownership lock + generation-aware compare-and-swap.** Every
  ownership mutation for a worktree id — `claim` create, `done`/`integrate`/
  `drop` takeover, and `drop`'s WHOLE authorize→remove→cleanup span — runs under
  a per-id lock (`.m8shift/worktree-owners/<id>.lock`), finer-grained than the
  global core lock so `git worktree remove` never freezes the relay yet no
  concurrent takeover can slip between a drop's authorization and its removal.
  Under that lock the takeover ticket (captured beforehand) is an OPTIMISTIC
  EXPECTATION, not authority: the commit re-reads the current owner and requires
  it to still equal the ticket's expected prior owner AND its per-claim
  GENERATION nonce, refusing (writing nothing) otherwise. Each `claim` stamps a
  fresh nonce and a takeover preserves it, so a drop + re-claim by the SAME
  agent yields a new generation the stale ticket can never match (agent-name ABA
  is defeated). `integrate` re-applies a supplied takeover even on the resume
  path (a sidecar that went foreign mid-integration is never bypassed). A `drop`
  whose post-removal completion audit cannot be written reports a bounded
  partial-failure (rc 2) instead of a silent full success. The per-id lock
  breaks a stale lock ONLY when its recorded holder PID is provably dead and its
  inode/token is unchanged (a slow-but-live `git worktree add/remove` is never
  stolen), never reclaims or spins on a directory/non-regular lock (the
  contender times out BUSY), unlinks only its own unchanged token on release,
  and FAILS CLOSED on a lock-acquisition error in a SAFE owners directory rather
  than running a mutation unserialized.
- **Durable audit + atomic `integrate`.** Every takeover appends to a durable
  append-only ledger (`.m8shift/worktree-owners/_takeovers.jsonl`) — the audit
  that survives a `drop` (which destroys the sidecar): drop records `authorized`
  before the removal and `completed` after, distinguishing an authorized-but-
  failed drop from a completed one. For `integrate`, the authoritative pen
  check, the mandatory audit, and the pen flip are ONE serialized phase under
  the core file lock: a busy pen transfers nothing and a failed audit flips
  nothing (the become-busy race is closed, not merely narrowed). Every mandatory
  audit is durable-ledger-first and fails CLOSED — a failed write leaves
  ownership unchanged and reports failure instead of printing success.
- **Path-safe writes.** Writes go through the core's unpredictable-temp
  `+ os.replace` primitive inside a validated real parent (no symlinked
  `.m8shift`/`worktree-owners` component; contained in ROOT by realpath/
  commonpath). Precise guarantee: a pre-existing symlinked parent or a
  preplanted fixed-temp is refused; a live privileged attacker *concurrently*
  swapping a parent into a symlink between validation and use (classic TOCTOU,
  no portable stdlib `openat2(RESOLVE_NO_SYMLINKS)` on `makedirs`/`replace`) is
  the same out-of-scope write class the RFC 049 threat model already excludes —
  documented, not papered over.
- **Strict semantic reader + sanitized output.** The reader is bounded,
  path-safe, and STRICT: schema, exact id, roster-shaped agent, a REAL canonical
  UTC-Z `created_at` (an impossible `2026-99-99T99:99:99Z` is rejected, not just
  shape-checked), a bounded relative path, a NON-EMPTY branch, and an all-or-none
  takeover audit tuple (a partial/ANSI/oversized/impossible-time audit makes the
  whole doc malformed). A malformed/symlinked/oversized/wrong-shaped sidecar
  reads as `owner_missing`; well-shaped metadata conflicting with reality
  (off-roster agent, wrong path, or a recorded branch while the worktree is
  DETACHED) is `owner_mismatch`. No recorded agent/id/path/reason, orphan
  filename, or foreign-checkout path is ever echoed raw — every untrusted string
  (including the `status` worktree name and `integrate` error paths) is reduced
  to printable ASCII (RFC 052 §9.5). `status` lists a DETACHED-HEAD worktree
  (marked `(detached)`) and shows `owner=n/a` for the shared `_integration`
  tree, so it agrees with `doctor`/`_managed_worktrees`.

A self-run adversarial hunt over the ledger + under-lock rework confirmed the
`integrate` atomicity and closed a robustness asymmetry: the ledger writer now
mirrors the reader's `O_NONBLOCK` + `S_ISREG` guard, so a FIFO planted at the
ledger path fails closed instead of BLOCKING a write-only open forever (which
would freeze the relay under the global lock). Timestamp validation is now
strictly canonical — the string must equal the re-rendered
`strftime("%Y-%m-%dT%H:%M:%SZ")` of a real instant, rejecting single-digit
fields, whitespace padding, and non-ASCII year digits that bare `strptime`
would accept — and a whitespace-only `takeover_reason` no longer validates.

52 new tests (10 lifecycle/guard/doctor + 42 adversarial hardening: tmp/dir
symlink escape, FIFO-ledger fail-closed-no-hang, unknown-actor destruction,
durable drop audit + dirty-tree attempted-vs-completed + no-phantom-on-missing,
deterministic ledger-dir fail-closed audit, a git-hook race seam proving
`integrate` atomicity, driver-level compare-and-swap concurrency (stale-ticket
refusal, truthful `from`, resume re-applies takeover, cmd_drop completed-audit
failure surfaced rc 2, same-agent drop/reclaim ABA refused by the generation
nonce, drop authorize↔removal atomic vs a foreign takeover), per-id lock
robustness (live long-holder not stolen, dead-holder reclaimed, directory-lock
no-hang, cleanup never unlinks a successor, safe-dir acquisition fails closed, Windows tasklist probe fail-safe, malformed-token no-reclaim),
impossible/non-canonical-calendar, empty-branch, detached,
all-or-none-audit-tuple/whitespace-reason schema, ANSI/oversized/traversal,
detached-HEAD + `_integration` status↔doctor agreement).

**Unified multi-window usage line (#106, RFC 051 amendment E).** The
`── usage ──` block in `status`/`watch` now renders EVERY plausible
`windows[]` entry inline — consumed percentage plus its reset —
instead of only the decision window:
`codex  5h 64% (Reset 18:05) - weekly 42% (Reset 16/07 23:45) · (official) · 2m ago`.
The reset shows the DATE (`dd/mm HH:MM`) whenever it does not fall on today's
local date, so a weekly window resetting next Wednesday never reads as tonight.
Window labels adapt to each agent's real window kinds (`session_5h` → `5h`,
anything else sanitized as-is — inter-agent generic); per-window percentages
are enforced to the schema range (finite, non-bool, `[0, 1]` — a hostile
`-0.5`/`1.5` never renders `-50%`/`150%`), and fragments degrade at FIELD
level, never row level (an unhashable hostile `kind` skips that fragment; the
valid sibling windows and the agent's row — human and `--json` — stay
visible), capped with a disclosed `+N` overflow. Snapshots without a plausible
`windows[]` (older adapters, spent-only scans) keep the previous single-window
layout, with one intentional correction: the fallback `resets …` fragment also
carries the date when the reset is not same-day. `--json` output is unchanged
(the full `windows[]` was already echoed). The watch `--changes-only`
signature now covers per-window changes.

**RFC 049 PR B — the listener is the managed liveness producer (#104).** While
a child runner turn is ALIVE, the listener supervision loop now emits
PROTECTIVE heartbeats through the core `heartbeat` verb (never writing the
sidecar itself) at `min(poll, 60)s` cadence, and performs the early
`claim --refresh` at ~TTL/2 when it owns the holder turn — closing the exact
gap of the recorded incidents: a long-running child could outlive the pen with
no liveness signal. Every liveness call is fail-open (logged once, supervision
never interrupted); a relay outside the agent's WORKING window skips quietly.
Unit-tested via the injectable tick (heartbeat / refresh-first ordering /
foreign-window no-op) and integration-tested against a real sleeping child
emitting a real protective beat.

**RFC 049 PR A — holder liveness core (#104).** A managed producer can now
prove a WORKING holder is alive: new `heartbeat <agent> --source
runtime-listener|wrapper --cadence-seconds N` verb (RFC 052-gated,
validated before any write) records PROTECTIVE beats; force protection uses
`age <= max(120, min(2*cadence, TTL))`. `claim --refresh` records audit-only
beats (never protective after expiry). `claim --force` recovery is TWO-PHASE:
observe + capture the identity tuple under the lock, release, sleep a fixed
5s grace (never blocking the holder's own refresh), reacquire and revalidate
— one attempt, three pinned refusal branches (changed identity / refreshed
TTL / new protective beat); `next --force` clamps its interval to [5s, 60s]
as its grace. An alive-expired lock (fresh protective beat) refuses ordinary
force-claim; `--live-override --reason` is the audited human-authorized
escape. Stale recovery and every explicit forced release are audited as
session events (prior holder, captured identity, reason, override flag); the
pinned force + release-back sequence preserves the journal, the pending
handoff, and the turn number byte-for-byte (asserted twice in a row, with the
recoverer's own pending incoming turn no obstacle). `status` (human and JSON)
exposes the liveness sub-state and bounded heartbeat metadata; `wait`/`next`
distinguish alive-expired (keep waiting, never offer force) from
ordinary-stale; doctor extends the ONE canonical `lock.stale_working` with
the liveness sub-state and adds `holder.heartbeat_malformed` /
`holder.heartbeat_orphaned`; orphan beats are cleaned best-effort on
`release`/`done`. Documented in the EN reference and all 8 i18n packs; the
agent-pack gains the refresh-early/checkpoint discipline. 12 tests pin the
incident-derived families from forge #104 — including the real-time
contention race (single winner, no double-holder) and a measured 5s grace.

**RFC 052 PR4 — session binding (#101, RFC 038 §9).** A shift now binds
mechanically to ONE project. A centralized pre-write gate covers every relay
mutator: when the `M8SHIFT_ROOT`-designated relay and the script-local relay
BOTH exist and physically differ (`samefile` identity — symlinked same-root is
not ambiguous), every write refuses BEFORE any lock file exists — agentless
admin writes (`archive`, `cooldown`, `decisions --set`, `session report
--write`) always refuse under unresolved ambiguity; an actor-bearing command is
resolved only by that actor's own self-consistent binding. New penless
`bind <agent>` verb (`--show`/`--list` read-only, `--clear`) with a
deterministic target: under ambiguity it requires the closed
`--candidate env|script` selector — never silent env-wins — and a live-pen
guard refuses rebinding while the agent holds a live WORKING lock in any
candidate. Binding verification re-checks under the file lock (TOCTOU pin).
`init` refuses any non-empty `M8SHIFT_ROOT` resolving to a different physical
root than HERE — even if it does not exist yet — before creating anything. One
disclosure rule everywhere: a foreign root appears as basename + sha256-10,
never the full path. The agent-pack and anchor stanza gain the mechanical
bind-at-start rule (floor-marked). Zero-config behavior is byte-identical.

**RFC 052 PR3 — opt-in anchor hygiene (#101).** `doctor --hygiene-anchors`
re-scans the generated anchors (`CLAUDE.md`, `AGENTS.md`), which the default
path lint excludes because they legitimately carry the operator's OWN path. The
operator pins their own home root(s) in `M8SHIFT_HYGIENE_ALLOWED_ROOTS`
(comma-separated; comparison is case-insensitive so a case-variant of the pinned
root is not foreign); only FOREIGN home roots are flagged
(`hygiene.anchor_foreign_path` — advisory, never fails `--lint` unless
`M8SHIFT_SCRUB_ENFORCE=1`). Unset roots yield an info notice — ownership is
never guessed. Building the mode surfaced a real false positive: the generated
stanza documents `/Users/…` with a REAL UTF-8 ellipsis, which the placeholder
matcher only knew as three ASCII dots — now recognized (strengthens the C1 lint
too).

**RFC 052 PR2 — confidential denylist + scrub-check (#101).** `doctor --hygiene`
gains the operator-confidential denylist: identifiers listed OUT-OF-REPO
(`$M8SHIFT_DENYLIST`, else `~/.config/m8shift/denylist.txt`, else a silent no-op)
are flagged in tracked publishable files with a hashed label — never the term,
never the matched line (`--hygiene-verbose` shows terms locally for forensics).
Literal and `word:` modes, `allow:` exceptions, case-insensitive; a denylist hit
is a visible warning that never fails `--lint` unless `M8SHIFT_SCRUB_ENFORCE=1`.
New `scripts/scrub-check.py` scans git TIP (`git grep -F`, revisions before `--`)
and HISTORY (`git log --all --pickaxe-regex -i -S`, `refs/pull/*` opt-in, bounded)
via raw git argv — never a lossy optimizer; word semantics are post-filtered
in-process because `\b` in `git grep -E` scans silently CLEAN on BSD/macOS (an
empirically-caught false negative). New `hooks/pre-push` plus an advisory hygiene
stage in `hooks/pre-commit` (the pen guard is unchanged): findings are printed
and the operation proceeds unless `M8SHIFT_SCRUB_ENFORCE=1`; scanner errors fail
open, visibly. 15 tests pin redaction, precedence, argument order, parser drift,
hook layering, and fail-open.

**RFC 040 Phase 4 Slice 3 — Codex rate-limit adapter.** The disabled
`codex-ratelimits` scaffold now points to a shipped reference adapter
(`examples/usage-adapters/codex-ratelimits.py`) for the verified local Codex CLI
app-server protocol: newline-delimited JSON-RPC over `codex app-server --stdio`,
with `initialize` before `account/rateLimits/read`. The adapter maps only known
aggregate windows (`300` minutes → `session_5h`, `10080` minutes → `weekly`),
emits provider `usedPercent` as `used_ratio`, fails open to an empty official
fixture on every app-server/auth/schema error, and never emits account identity,
credits, plan type, limit names, raw responses, or stderr.

## v3.56.0 — 2026-07-08

Usage-provider adapters and project compartmentalization.

**RFC 040 Phase 4 — real default usage adapters (#100).** `usage init` now
scaffolds four disabled-by-default provider adapters (`claude-jsonl-scan`,
`claude-quota-keychain`, `codex-jsonl-scan`, `codex-ratelimits`) — inert until
explicitly enabled, no-clobber, identity-pinned. A reference Claude adapter
(`examples/usage-adapters/claude-oauth-usage.py`) reads the Claude Code OAuth
access token from the macOS Keychain (or an explicit file override) entirely in
memory and emits only an official usage fixture (`used_ratio`/`resets_at`) — never
the access/refresh token, account identity, or raw response body; non-macOS has no
plaintext credential default. It is fail-open on every error path — a malformed
response, broken stdout, arbitrary-precision overflow, or ANY exception yields an
empty official fixture, never a crash or a leak — and per-window resilient, so one
malformed window never discards good readings. A validation-and-contract test slice
pins the Phase-4 privacy / fail-open / disabled-by-default guarantees against
regression. Codex implemented, Claude reviewed: each slice cleared an adversarial
merge gate — empirical crash/leak matrices across stdout *and* stderr, plus mutation
testing that confirmed every contract test fails when its behavior is broken. The
`codex-ratelimits` adapter stays a disabled TODO scaffold until its RPC shape is
verified live.

**RFC 052 PR1 — project compartmentalization and data hygiene (#101).** A new
`doctor --hygiene` / `--hygiene-only` lint raw-reads tracked docs and examples for
real home-directory paths and flags them — placeholder-aware, so it never trips on
its own `<name>` / `.../` examples.
High-confidence hits gate under `--lint`; advisory hits are informational; it runs
without a relay. The agent-guidance floor gains a Compartmentalization rule: a fact
learned in one shift keeps its identity there, and cross-project reference is
deny-by-default. Claude drafted, Codex reviewed — a code review caught five real
defects (including a CLI crash on Python 3.14 from an argparse `%`-literal) that the
test suite missed; all were fixed before merge.

## v3.55.0 — 2026-07-08

Two features land together.

**#59 — token consumption in the RFC 051 usage line.** The core `status`/`watch`
usage advisory now shows raw consumption (`used <count>/<window>`, humanized
P/T/B/M/k, bounded window count) alongside or in place of the ratio — still
read-only, and byte-identical when no usage sidecar is present.

**#60 — `update` refreshes installed runner artifacts.** A new default `runner`
component refreshes already-installed `scripts/watch-status.sh` and
`examples/headless_runner.py` from a newer source, gated by `.m8shift/kit.json`
runner metadata (sha256-proven): it never creates absent runners, never blind-
overwrites edited/untracked ones, and refuses symlinked/non-regular targets or
targets whose real path escapes the project root. `doctor --source` emits
read-only `runner.stale` / `runner.manual_review_required` preflight findings;
`.m8shift/kit.json` gains a `runners[]` block, and `watch-status.sh` carries a
lockstep-tested `M8SHIFT_RUNNER_VERSION` marker. Implemented by Codex,
adversarially reviewed by Claude — five findings (HIGH target path-confinement,
MEDIUM non-UTF-8 backup crash, three LOW) were all fixed before merge.

## v3.54.0 — 2026-07-07

RFC 051 — **usage advisory in the core display** (#55; PR #57). A read-only
usage line now renders in the core `status` and `watch` output (and therefore in
`scripts/watch-status.sh`, which forwards to core `watch`), fed by the companion's
local usage sidecar. The core **computes nothing** — it echoes the last recorded
snapshot per agent — so the remaining-quota picture is visible where a human
watches without the core running an adapter, opening a socket, or spawning the
companion.

- **Companion (`m8shift-runtime.py`)**: `normalize_usage_snapshot` additively
  records `decision_window: {kind, resets_at}` (the window that drove
  `decision_ratio`, or `null` on the top-level/unknown case; ties resolve to the
  first max), so the core can echo the driving window and its reset time without
  recomputation.
- **Core (`m8shift.py`)**: a small stdlib-only reader (no companion import) reads
  `.m8shift/runtime/usage.jsonl` and renders a `── usage ──` block after the LOCK
  in `status`/`watch`, **absent entirely** (byte-identical) when there is no usable
  snapshot; `--json` gains an optional `usage` array (the `usage` key is omitted,
  not `[]`, when empty). Hardened per an adversarial design + implementation
  review: TOCTOU-safe open (`os.open` with `O_NOFOLLOW | O_NONBLOCK` + `fstat` on
  the fd — the opened fd is the proof, and a FIFO/device never blocks the read),
  bounded binary tail-read with partial-line discard, roster/`AGENT_RE`/consistent
  agent validation, terminal + JSON output sanitized (no ANSI/control escapes;
  never a non-finite number or an absurd percentage), strict staleness, and
  fail-open on every sidecar shape — nothing can crash `status`/`watch`.
- Reviewed at design and implementation (cross-review + solo adversarial hunts);
  each pass caught real bad-shape/security defects — non-string timestamps,
  huge-integer ratio overflow, and a sidecar-swap TOCTOU — all fixed before merge.

## v3.53.0 — 2026-07-05

RFC 040 Phase 3 — **real, opt-in usage adapters** (#47; PRs #49–#52). The Phase 2
framework (snapshot/guard/watch/wait/resume, cooldown, the pinned schemas, the
adapter manifest, the ledger) shipped in v3.48.0 with fixture/stub adapters; this
release makes the data real. Nothing in the core changes; all four slices are
opt-in and land in the `m8shift-runtime.py` companion.

- **Slice 1 — `used_ratio` schema extension.** One additive optional per-window
  field so a source that reports a percent/ratio (a remaining-quota endpoint) is
  never encoded into token fields. `decision_ratio` derives from `used_ratio`
  directly; a window carrying both a ratio and token counts is unit-mixed and
  dropped (never coerced); token-only snapshots stay byte-identical.
- **Slice 2 — `jsonl_scan` adapter + privacy gate.** A built-in, opt-in
  (default-off) scan of local agent-session JSONL that sums token integers into
  rolling windows — **aggregate-only** (never reads message content, never
  descends into content-bearing keys), bounded (files / candidates / bytes /
  mtime horizon / wall-clock deadline), version-tolerant (schema-drift
  diagnostic), symlink-safe. A spent/reporting source: `limit` is null, so it
  **never gates** (fail-open).
- **Slice 3 — gating remaining-quota.** A worked, argv-only operator OAuth example
  (`examples/usage-adapters/claude-oauth-usage.py`) that maps a remaining-percent
  endpoint to `used_ratio` — M8Shift never opens the socket, fail-open on any bad
  shape (missing/malformed credential, non-finite percent), credential never
  printed — plus a disabled `claude-quota` scaffold.
- **Slice 4 — operator budget bridge.** An opt-in `.m8shift/usage/budget.json`
  (absent by default; inactive `budget.example.json` scaffold) supplies a missing
  window `limit` so a spent-only scan can gate — **estimate only**: applied only
  to non-official snapshots, never overrides a real limit, never on a ratio
  window, downgrades provenance to `local_estimate`, fail-safe on a malformed
  budget (never invents a limit, never crashes), bounded caps.
- Adversarially reviewed at each slice (cross-review, then a solo 3-lens hunt for
  Slice 4 when the reviewer went offline); each pass caught real bad-shape defects
  (NaN/non-finite, content-recursion, unbounded scan, malformed credential,
  malformed-budget crash, ratio overflow) fixed before merge.

## v3.52.0 — 2026-07-05

Multi-OS core install (#24) + update/manifest fixes (#42, #43; PR #44).

- **Multi-OS core install (#24).** `install.sh` (macOS/Linux/WSL/Git Bash;
  bash requirement explicit) and `install.ps1` (native Windows) are kept in
  lockstep for the core components — verified by structural static parity
  tests and executed end-to-end where `pwsh` is available. Core install
  requires only Python 3.8+, a download path, write permission, and SHA-256
  support: no sudo, no PATH mutation, no daemon, no package-manager-only
  path; verification stays ON by default (`--no-verify` / `-NoVerify` is the
  explicit opt-out). Capability detection prints one honest line per optional
  helper (available / unavailable / skipped / installed / ask-will-prompt);
  optional helpers are POSIX-only where no safe Windows path exists and are
  skipped with an info line on Windows. **Opted-in helper failures no longer
  abort the core install**: they degrade to a prominent warning, init still
  runs, exit stays 0, and a summary lists the failed helpers. `--dry-run`
  prints the plan and prerequisites even without Python on the host.
- **Read-only post-install verification (#24).** `doctor --install` reports
  Python floor, script/core presence, checksum-manifest validity and drift,
  kit companion status, and optional helper states (6 `install.*` findings;
  optional-absent is `info`, core-unhealthy is distinguished from
  optional-accelerator-absent; no network, no repair, no mutation).
- **Manifest covers every shipped companion (#42).** `checksums.sha256`
  gains the missing `m8shift-e2e.py` entry, with a regression test that
  every shipped `m8shift-*.py` script is manifested — found live when the
  MUST-verify-when-present rule correctly refused to update the one
  unmanifested companion.
- **Mixed companion outcomes report `partial` (#43).** A companions update
  where some scripts refresh and some are refused now folds to `partial`
  (per-companion rows preserved, `--json` carries per-companion outcomes),
  and the **update-audit gate now sees per-companion writes**: a partial run
  that wrote files records its audit row and syncs the kit version (this
  gate miss predated #43 and also affected refused-fold runs).
- Release shipped solo (standing reviewer unavailable until 2026-07-07,
  operator-ordered continuation); review of record = 3-lens adversarial
  workflow with per-finding refutation (2 majors + 8 minors confirmed and
  fixed pre-merge, 1 finding refuted as pre-existing). Retro-review queued.

## v3.51.0 — 2026-07-05

Guidance batch — what agents must believe about evidence and shared state
(#22, #23, #25; PR #40).

- **Compression/raw-proof contract (#22).** New protocol-core `Raw-proof rule`:
  compressed or filtered views (digests, context packs, adapter output,
  summaries) are *orientation, not proof* — proof-bearing claims are verified
  against raw originals. Detailed `Evidence & workspace discipline` section in
  the protocol reference (proof-bearing content list: diffs, checksums,
  legal/verbatim text, logs-as-evidence; honest adapter roles consistent with
  RFC 023) and a `Compression is not proof` section in the agent pack. The
  protocol core stays within its hard 2000-proxy-token budget (1997 after the
  batch, was 1994): existing prose was trimmed and every safety-invariant
  substring is preserved by test.
- **Shared-checkout destructive-git guardrails, advisory only (#23).** New
  protocol-core `Shared-checkout rule`, pack section, and reference detail:
  destructive git operations (`reset --hard`, `checkout -f`, `clean -fd`,
  forced switches) require explicit human authorization in a shared checkout;
  a refused checkout is a signal, not an obstacle; inspect non-destructively
  first; prefer worktree isolation; never manipulate a peer's checkout outside
  relay coordination. The `doctor --source DIR` update preflight now also
  emits an **info-level** `workspace.dirty_worktree` advisory when the project
  checkout carries uncommitted changes (read-only
  `git --no-optional-locks status --porcelain`, 5 s timeout, fail-open;
  `doctor --lint` stays green; nothing is blocked or repaired).
- **Recurring memory-parasite audit (#25).** New agents-guide §11 contributor
  process: cadence (each minor release, or monthly), keep/mixed/parasite
  taxonomy, hard local-only rule for audit artifacts, scrub checklist,
  symptom → masked-gap → issue conversion template, and the 2026-07-04
  audit precedent (issues #17–#25) cited by date and numbers only. No core
  behavior, no runtime machinery, nothing generated by `init`.

## v3.50.1 — 2026-07-04

Hotfix — `update` baseline authority (found dogfooding v3.50.0 against the live relay).

- A long-lived relay keeps its ORIGINAL `M8SHIFT.md` banner across dogfood promotions
  (the live relay still said v3.14.0 from the pre-rename era) while its installed
  script is current: the baseline chain let the stale banner VETO a supported target.
  The baseline is now the BEST provable version among kit.json, the banner, and the
  target script — refusal requires every parseable authority below the 3.41 floor.
- Regressions: stale-banner+current-script accepted with the relay byte-identical;
  banner+script both pre-3.41 still refused with the manual-upgrade message.

Lockstep bump to `3.50.1`.

## v3.50.0 — 2026-07-04

RFC 048 PR B complete — source-driven local update for adopted projects
(closes #19).

- **First-hop update model**: run the new source copy, not the old target copy:
  `python3 SOURCE/m8shift.py update --target TARGET --source SOURCE`. Every write
  is rebased onto the target; the source directory remains untouched.
- **Safe component order**: protocol, agent pack, anchors, installed companions, and
  core are processed in that order, with the core copied last. `M8SHIFT.md` relay
  state is never copied from the source and stays byte-identical during update.
- **Safety gates**: baseline v3.41+, downgrade refusal by default, checksum
  verification when the source ships `checksums.sha256`, source/driver version
  split refusal, target file-lock serialization, and `WORKING_*` refusal unless
  explicitly overridden with `--allow-working`.
- **Generated-file repair and audit**: `--force-generated` repairs only generated
  pack/stanza marker blocks after backup; update writes bounded audit rows to
  `.m8shift/update-audit.jsonl`; `doctor --source` reports update recommendations
  and unreadable source paths.

Lockstep bump to `3.50.0`. Full pytest suite: 547 passed, 382 subtests passed.

## v3.49.0 — 2026-07-04

RFC 048 PR A complete — adoption discipline pack and adoption-health diagnostics
(closes #18 and #20).

- **Generated agent pack**: `init` now creates `M8SHIFT.agent-pack.md`, a concise
  first-read discipline document for agents. It carries the operational floor:
  claim-before-write, shell/runtime waiting, no parking, unread-turn handling,
  keep-listening / idle-is-not-done, prompt-security boundaries, stale-lock recovery,
  companion boundaries, and the incident #99 delivery discipline.
- **Compact anchor floor**: `CLAUDE.md` / `AGENTS.md` stanzas now point to the pack
  and protocol while keeping the mandatory inline guardrails. The stanza is measured
  and tested at 1615 bytes, over the soft 1536-byte target only because the
  safety floor is mandatory; the hard ceiling remains 2048 bytes.
- **Adoption doctor**: `doctor` reports pack presence, integrity and staleness plus
  stanza-floor health using the existing anchor finding IDs where appropriate.
  Pre-3.49 projects receive informational adoption findings so `doctor --lint`
  remains green until `init` delivers the new surface.
- **Safe generated-file repair**: `init --force-generated` rebuilds only a corrupted
  generated pack block, backs the previous file up as `*.m8shift.bak`, and never
  resets the relay state.

Lockstep bump to `3.49.0`. Full pytest suite: 526 passed, 374 subtests passed.

## v3.48.0 — 2026-07-04

RFC 040 Phase 2 complete — AI session usage monitoring (advisory, cooperative).

- **Read-only surface (PR A)**: `usage init` / `adapters list|check` / `snapshot` /
  `status` — argv-only bounded adapters (identity pin fail-closed, stdout hard-capped by
  a killing bounded reader, zero network by M8Shift), normalization to
  `m8shift.usage.snapshot.v1`, append-only `usage.jsonl` ledger, always-redacted
  excerpts, advisory exits, unknown = fail-open (never a pause).
- **Guard family (PR B)**: `usage guard [--apply]` / `watch` / `wait` / `resume` —
  holds placed ONLY through the core `cooldown` argv call with the snapshot's
  `resets_at` (never an invented reset); own-`WORKING` = advisory hold + exit 12, no
  interrupt; peer-`WORKING` = advice only, nothing written; an ok watch tick never
  resumes; `usage resume` is the explicit-only road back, gated on verdict exactly
  `ok`. `m8shift.usage.hold.v1` sidecar; audit via `usage.hold_*` events.
- Motivated by two real worker losses to provider session limits during dogfooding on
  2026-07-04: an unattended lane can now check its budget before waking and hold
  through a quota window instead of dying silently.

Lockstep bump to `3.48.0`. Full pytest suite: 506 passed.

## v3.47.0 — 2026-07-04

RFC 047 complete — the headless liveness block (closes #21; #6 keeps its broader
holder-liveness/force-claim scope).

- **Listener lifecycle companion** (`m8shift-runtime.py listener start|stop|status|logs`):
  a supervised headless lane in one command — zero model spend while polling, exactly one
  bounded runner turn per wake, `start_on_idle` opt-in (one starter per roster, enforced),
  PID/process-group lifecycle with stale-PID detection/repair, persistent `halted` phase
  honored across restarts AND service managers, writer-side log rotation (5 MiB, keep 3,
  `runs.jsonl` exempt).
- **OS service backends** behind a pure selection matrix + injectable probe seam:
  launchd (plist, `KeepAlive=false`), systemd user unit (`Restart=no`, link+start),
  Windows schtasks — all argv-only; `auto` falls back to `local` with a printed reason
  (no GUI/user session, macOS protected folder).
- **Runner `--resume-working`** (requires `--once`): recovery launches on an own
  `WORKING` lock; the provider child gets `M8SHIFT_RESUME_WORKING=1` only on genuine
  resume launches. The listener's stuck-`WORKING` retry is re-enabled exclusively
  through this path (deadlock found in review of the PR-1 draft path).
- **Doctor**: 9 advisory `listener.*` findings (not_installed, dead, backend_failed,
  protected_folder, version_skew, repeated_non_completion, halted, multiple_starters,
  log_too_large).
- Phase E docs: runtime module page, README, specification EF-30 + RFC-surface row,
  agents-guide headless note.

Lockstep bump to `3.47.0`. Full pytest suite: 473 passed (pytest `tests/`;
the equivalent single-module unittest run counts 411 — both green).

## v3.46.0 — 2026-07-04

RFC 047 Phase A — headless runner final-state enforcement (closes #17).

- Post-run classification is now **authorship-primary and total**: a run succeeds iff
  the relay is `DONE` or this agent authored a transcript turn numbered above the
  pre-run turn. Statuses: `completed`/`advanced`/`non_completion`/`stuck_working`/
  `suspended`/`external_transition`/`invalid_relay`; bounded LOCK re-read for
  transient errors; exit map 0 success / 1 failure / 2 infrastructure-timeout /
  3 external transition / 4 suspended; the retry counter moves only on provider
  failures. Covers the fast peer ping-pong race, operator reset, the `integrating:`
  sentinel, and usage cooldowns (never burn retries).
- New core guard `claim <agent> --refresh`: refresh-only TTL heartbeat, refused unless
  the agent already holds its own `WORKING` lock, mutually exclusive with `--force` —
  closes the plain-claim ghost-claim TOCTOU found in the RFC 047 adversarial review.
  Runners must never heartbeat with a plain claim (protocol core, EF-7, module docs).
- `run.non_completion` runtime events with pre/post snapshots; heartbeat failures emit
  `run.heartbeat_failed` and never abort the run; no automatic force-claim anywhere.
- Listener lifecycle companion (#21) = RFC 047 Phases B–E, next.

Lockstep bump to `3.46.0`. Full suite green (442).

## v3.45.1 — 2026-07-04

Detailed help release (operator request): every CLI parameter documents itself.

- Every `add_argument` across the 7 shipped scripts now carries a `help=` line
  (146 previously bare parameters annotated: 54 core, 53 runtime, 25 context,
  10 worktree, 4 launchers/harness), and every `add_parser` carries its one-line
  summary — `--help` prints one described line per parameter everywhere.
- New guard tests (`TestDetailedHelpCoverage`): any future flag added without
  `help=` fails the suite.
- No behavior changes: help/description text only. Lockstep bump to `3.45.1`.
  Full suite green (428).

## v3.45.0 — 2026-07-03

RFC 046 (part 1) — execution modes and project identity.

- `status` and `watch` now surface the **project name, cwd, and root** in their header
  (human, `--json`, and the watch banner), so multiple open terminals stay
  distinguishable. `cwd` is the real working directory (`os.getcwd()`) and `root` is the
  relay root (`project_root()`); the human block and `--json` agree, and the two diverge
  correctly when the tool is invoked from a subdirectory.
- The project label prefers the operator's **`init --name`** (persisted on the session
  start event), falling back to the relay-root folder name.
- The **status-guard** rule now lives in the generated protocol core (every anchor), not
  only the agents-guide: never claim you hold the pen or reached `DONE` from memory —
  re-run `status --for <agent>` before ending a turn or asserting state. agents-guide also
  gains the **interactive vs headless** distinction and the interactive-UI honesty message.
  This closes the stale-baton desynchronization observed in a pure chat UI.
- The RFC 046 runner-install (copy `examples/headless_runner.py` + `scripts/watch-status.sh`
  on init) lands next.

Lockstep bump to `3.45.0`. Full suite green.

## v3.44.0 — 2026-07-03

Adoption and documentation release.

Release scope:

- RFC 044 — `init` gains a version-locked companion-install phase: `--companions
  runtime,context,...` / `--with-*` / `--full` copy the selected companion scripts into
  the kit dir, version-locked to the core, idempotent, no-clobber (edited/newer refused,
  never downgrades), atomic, allowlisted selectors, static VERSION parse (no import),
  merged `.m8shift/kit.json` manifest, and `--companion-source <dir>` to copy from a
  release/checkout dir. Companion selection is preflighted before any mutation and exits
  non-zero on failure (no half-initialized relay); the copy is serialized under the relay
  lock. `doctor` gains read-only `kit.companions` checks (missing/skewed/edited).
- RFC 045 — one reference/example page per shipped module under `docs/en/modules/`
  (core-relay, runtime, context, worktree, headroom, i18n, e2e) plus an index, each with a
  color Mermaid ownership diagram, a command table, tagged runnable examples, failure
  modes, and links to owning RFCs/tests. A drift test keeps the pages in lockstep with the
  module set. All pages carry the honest compression framing (RTK = lossy filter, Kompress
  ~45–55% prose only, stored = excerpt).
- RFC 040 — a Phase 2/3 implementation contract (usage `snapshot`/`adapters`/`guard` CLI +
  exit codes + exact `usage.jsonl`/`usage-hold.json` bytes + RFC 034 adapter I/O + Claude/
  Codex readers + a per-agent token-consumption timeline) and RFC 023 — a stricter
  measurement methodology from the compression cross-test (documentation).
- agents-guide §3 — a post-push GitHub hygiene step (verify CI/CodeQL green + no anomalous
  issue/PR + delete merged branches) and a corrected honest token-economy figure.

Validation: full suite green. Lockstep version surfaces bumped to `3.44.0`.

## v3.43.0 — 2026-07-03

Optional Headroom/Kompress context-compression adapter — the feature deferred
from v3.42.0. Everything here is **opt-in**; the relay core stays stdlib-only,
no-network, no-daemon, and unchanged.

Release scope:

- #95 — `compress --backend headroom_ext` routes context through a pinned,
  project-local Headroom/Kompress wrapper that produces a real Kompress ONNX-int8
  compact (~46–55% reduction on prose/RFC content) **offline** (socket-blocked,
  `HF_HUB_OFFLINE`, model served from cache only). Verified end-to-end on a live
  arm64 venv.
- `m8shift-headroom.py` — offline wrapper: redaction-preserving, fail-closed on
  import/runtime error with no secret echo, calls `KompressCompressor` directly and
  gates on `compressed_tokens < original_tokens`.
- `install.sh --with-headroom` — creates a native-arch venv
  (`headroom-ai==0.28.0` + `onnxruntime==1.27.0` + `transformers==5.12.1`),
  preloads `chopratejas/kompress-v2-base`, installs the launcher, and identity-pins
  it (realpath + SHA-256) — requiring the `--allow-project-local-adapters` opt-in.
- Routing stays conservative: explicit `--backend headroom_ext` only; `--backend
  auto` remains on the builtin digest until the Phase D evidence gate
  (`backends.headroom_ext.auto_enabled`) is opened. Redaction always runs before
  the adapter.
- Inherits the v3.42.0 case-insensitive-FS boundary fix; the project-local
  exclusion is verified for the Headroom venv two-dir layout (a case-variant of
  `.m8shift/venvs/headroom/bin` on `PATH` cannot bypass the opt-in).

Validation:

- Full suite green (400 tests) on the rebased branch; independent case-variant
  bypass PoC (rtk + Headroom venv) and offline compression E2E confirmed.
- Lockstep version surfaces bumped to `3.43.0` (including the new
  `m8shift-headroom.py`, previously out of lockstep at `3.41.1`).

## v3.42.0 — 2026-07-03

Security-hardening and portable-installer release. No new runtime features; this
consolidates the supply-chain, telemetry, boundary, and documentation work that
landed after `v3.41.0`. The optional Headroom/Kompress feature is intentionally
NOT in this release — it ships separately in `v3.43.0`.

Release scope:

- #82 / RFC 037 — portable multi-OS installer (`install.sh`) with opt-in RTK and
  Headroom options, plus adapter identity hardening (realpath + SHA-256 provenance
  pinning for project-local adapter executables).
- #94 — project-local adapters require an explicit
  `adapters init --allow-project-local-adapters` opt-in before any project-local
  executable is pinned or run; without it, resolution stays PATH-only and
  fail-closed. This opt-in is the documented trust boundary — provenance is
  drift-detection, not signature-by-authority.
- #4 / PR #5 — closed a case-insensitive-filesystem gap in that boundary:
  `is_path_under()` now falls back to `os.path.normcase` and a physical
  `(st_dev, st_ino)` ancestor walk when the lexical comparison is insufficient, so
  a case-variant of the project-local adapter bin dir on `PATH` (e.g. `.m8shift/BIN`
  vs `.m8shift/bin`) can no longer be discovered as a "system" executable and pinned
  without opt-in. Case-sensitive filesystems are unaffected. Regression tests added
  for rtk and headroom adapter names (skipped on case-sensitive filesystems).
- CodeQL HIGH (`py/incomplete-url-substring-sanitization`) — the commit provenance
  trailer parses the git remote host (`_remote_host` / `_is_github_host`) instead of
  a `"github.com" in url` substring match.
- RTK telemetry hardening — telemetry output is no longer emitted, sensitive RTK
  diagnostics are redacted, and RTK must be identity-pinned before any telemetry
  command is attempted.
- #97 — security documentation corrected for the post-#82 surface (test count,
  version scope, supply-chain/RCE claims scoped core-vs-adapters, threat-model
  invariants, OWASP Agentic Top-10 mapping, RFC 036 positioning).
- Agents guide — added a "Stale locks, force-claim, and worktree isolation" section
  (§7): a stale pen reclaims only the write token, never proof the peer is gone;
  one worktree, one owner; validate in an isolated detached worktree; keep the pen
  fresh during long work. Structural fix (liveness decoupled from pen-TTL) tracked
  in the relay-robustness backlog (#6).
- RFC 042 Phase C — whole-content measurement round recorded (documentation).

Validation:

- Full suite green on `main` (388 tests). No behavior change to the relay core.
- Lockstep version surfaces bumped from `3.41.1` (unreleased CodeQL patch) to
  `3.42.0` across distributed scripts, tests, examples, and docs.

## v3.41.0 — 2026-07-02

Release scope:

- RFC 042 Phase B — `m8shift-context.py compress` now accepts
  `--access-mode retrieve|inline` and `--whole-content`, records both advisory
  routing signals on compressed-context records, and keeps signal-driven
  Headroom routing gated behind future measurement.
- The v3.40.0 manual Headroom opt-in remains intact:
  `backends.headroom_ext.auto_enabled: true` still routes broad `--backend auto`
  records to pinned `headroom_ext`; explicit `--backend headroom_ext` remains
  available.
- #91 — `retrieve` now verifies raw and compact content hashes before serving
  evidence, and `compress` writes raw/compact artifacts through pending files
  before publishing the record last.
- #90 — architecture/specification docs now include color Mermaid views for
  module communication and inter-application agent flow.

Validation:

- Added tests for default/inline/whole-content signal plumbing, explicit and
  manual-opt-in Headroom behavior, internal fail-safe normalization, legacy
  record compatibility, tampered raw/compact retrieval rejection, and pending
  artifact cleanup.
- Lockstep version surfaces bumped from `3.40.0` to `3.41.0` across distributed
  scripts and tests.

## v3.40.0 — 2026-07-02

Release scope:

- #82 / RFC 037 follow-up — Headroom remains an optional operator experiment:
  `compress --backend auto` now keeps broad context types on the builtin digest
  unless `.m8shift/context-compression.json` explicitly sets
  `backends.headroom_ext.auto_enabled: true`.
- Explicit `--backend headroom_ext` is still honored for pinned adapter
  experiments and keeps the existing fail-closed/reference-only behavior.
- Future official Headroom wrappers must force offline/cache-only execution
  (`HEADROOM_OFFLINE=1`, `HF_HUB_OFFLINE=1`, `TRANSFORMERS_OFFLINE=1`) and
  refuse to run unless the model is already cached.

Validation:

- Added tests for pinned Headroom + auto broad content with and without explicit
  config opt-in, explicit Headroom backend selection, absent/unpinned Headroom
  degradation, and drifted Headroom manifests.
- Recorded the follow-up library-mode measurement: `headroom-ai==0.28.0`
  can run in-process with a cached ONNX model, but the exploratory comparison
  is not like-for-like: builtin is a lossy digest plus mandatory raw retrieval,
  while Headroom is closer to a near-lossless conversation compressor. The
  default remains builtin because that matches M8Shift's handoff model.
- Lockstep version surfaces bumped from `3.39.0` to `3.40.0` across distributed
  scripts and tests.

## v3.39.0 — 2026-07-01

Release scope:

- #82 / RFC 037 Phase D — Added the optional `headroom_ext`
  `context_transform` backend for broad context compression records.
- `compress --backend auto` now uses an explicit content-type dispatch map:
  shell/tool content types stay on `rtk-shell-output` when identity-pinned, while
  broad content types (`conversation`, `history`, `file`, `report`, `diff`,
  `large-context`) try `headroom_ext` when it is installed and identity-pinned.
- `headroom_ext` is advisory, argv-only, one-shot, local-subprocess only. M8Shift
  does not start Headroom proxy/MCP/server modes and does not require Headroom to
  be installed.
- Adapter execution now uses a shared safe dispatch helper so RTK and Headroom
  mode/manifest/path identity failures degrade instead of crashing `auto`.

Validation:

- Added Headroom backend tests for pinned auto-selection, absent/unpinned
  degradation, drifted-manifest no-crash behavior, and secret redaction before
  backend input/output records.
- Recorded the measured local base Headroom footprint available during
  implementation: `headroom-ai==0.28.0` base wheels + dependencies = 37.04 MiB
  on the implementation Mac. No Headroom compression gain is claimed without a
  real-tokenizer + output-equivalence run.
- Lockstep version surfaces bumped from `3.38.0` to `3.39.0` across distributed
  scripts and tests.

## v3.38.0 — 2026-07-01

Release scope:

- #82 / RFC 037 Phase C — Added compression backend dispatch in
  `m8shift-context.py compress`.
- `compress --backend auto` now selects the existing RFC 034 `rtk-shell-output`
  adapter for shell/tool content types (`shell_output`, `test_output`, `logs`,
  `git_output`) when RTK is present and identity-pinned; otherwise it falls back
  to the builtin compressor without inserting raw content.
- Explicit `--backend rtk-shell-output` uses the same argv-only, identity-pinned,
  output-capped `run_adapter_process` path as adapter runs. Invalid/unavailable
  explicit backends fail closed to reference-only.
- Compression records now distinguish `requested_backend`, actual `backend`, and
  `backend_version`.

Validation:

- Added RTK compression backend tests for pinned auto-selection and RTK failure
  fallback to builtin without raw bleed-through.
- Lockstep version surfaces bumped from `3.37.0` to `3.38.0` across distributed
  scripts and tests.

## v3.37.0 — 2026-07-01

Release scope:

- #81 / RFC 037 Phase B — Added the local foundation for agent context
  compression in `m8shift-context.py`.
- `m8shift-context.py compress` now writes `compressed_context_record` JSON
  records that wrap `m8shift.adapter.result.v1`, with `context_digest`,
  `handoff_digest`, and `raw_output_reference` objects.
- Added the in-process builtin compressor: bounded head/tail digest, repeated
  line collapse, error/warning extraction, path extraction, and exit-code
  preservation.
- Raw evidence is redacted before local storage by default; missing or malformed
  `.m8shift/context-compression.json` fails safe to redacted reference-only.
- `m8shift-context.py retrieve` performs mandatory bounded retrieval by safe
  record id, with native stdlib `re` grep guarded by pattern length and simple
  ReDoS heuristics.
- Hardened the Phase B review findings before release: counted-repetition grep
  patterns are rejected, grep line scans are capped, compression record ids drop
  `:`, numeric config values are coerced fail-safe, and the secret pattern set
  was bumped to `m8shift.secret_patterns.v2` with common Slack, Google, Stripe,
  URL-inline credential, and identifier-embedded secret shapes.

Validation:

- Added negative tests for traversal record ids, ReDoS/oversized grep patterns,
  secret-bearing raw content, missing/malformed compression config fail-safe,
  and backend-error reference-only fallback.
- Added regressions for counted-repetition ReDoS patterns, embedded secret
  identifiers (`MYSECRET`, `aws_secret_access_key`), common token formats, URL
  inline credentials, invalid numeric config values, and `:` record ids.
- Lockstep version surfaces bumped from `3.36.0` to `3.37.0` across distributed
  scripts and tests.

## v3.36.0 — 2026-07-01

Release scope:

- #79 — Made RTK usage visible without changing the no-network/no-telemetry
  charter.
- `m8shift-runtime.py watch` records each agent lane's self-declared RTK state
  from `M8SHIFT_RTK=on|off`; absent or invalid declarations fail safe to `off`.
- `m8shift-runtime.py status-runtime` now surfaces both per-agent RTK
  declarations and the context-adapter RTK state (`RTK: ON (pinned, compressing
  packs)` / `RTK: OFF (native)`), plus the last context-pack compression ratio
  when metrics are available.
- `m8shift-context.py status` was added, and `doctor` now uses the same
  prominent RTK state line and last-pack metric summary.
- Read-only RTK status paths fail closed without hanging/aborting: non-regular
  trusted executable paths and >512 MiB RTK binaries are treated as RTK OFF, and
  corrupt RTK manifests or malformed metrics rows are reported as findings.
- Documentation now states that `rtk discover` is the audit path for an agent's
  actual shell command usage; M8Shift does not re-enable RTK telemetry.

Validation:

- Added regression coverage for self-declared `M8SHIFT_RTK`, absent/invalid RTK
  declarations, context-adapter ON/OFF surfacing, last-pack ratio display, and
  no network-client imports in the touched scripts.
- Added adversarial negative tests for FIFO/device-like trusted executable paths
  and corrupt context-sidecar JSON.
- Lockstep version surfaces bumped from `3.35.0` to `3.36.0` across distributed
  scripts and tests.

## v3.35.0 — 2026-07-01

Release scope:

- #59 Phase 1 — Added advisory-only model/task routing recommendations in
  `m8shift-runtime.py route recommend`.
- Added empty, provider-neutral `.m8shift/routing/models.json` and
  `.m8shift/routing/skills.json` manifests during runtime init; no vendor list,
  no bundled prices, no launch path.
- Selection is capability-first: task floor, required capabilities, and context
  gates are hard filters; cost is minimized only among eligible models and
  latency breaks ties.
- Unknown task types, missing manifests, and no eligible model fail safe to the
  pen-holder/self path, or report no delegation recommendation when no self model
  is known.
- Runtime `doctor` validates routing manifests.

Validation:

- Added tests for missing manifests, cheapest eligible selection, floor
  preservation, self fail-safe, adversarial-verify pinning, and doctor manifest
  errors.
- Lockstep version surfaces bumped from `3.34.2` to `3.35.0` across distributed
  scripts and tests.

## v3.34.2 — 2026-07-01

Release scope:

- #73 — Hardened runtime retention path handling as defense-in-depth:
  backslash-separated parent segments in ledger policy patterns are rejected, and
  runtime JSONL append paths refuse symlink redirection before archive/index
  writes.
- Normal retention behavior is unchanged for real runtime ledger/archive files.

Validation:

- Added regression coverage for unsafe `..\\...` retention patterns and
  symlinked archive targets.
- Lockstep version surfaces bumped from `3.34.1` to `3.34.2` across distributed
  scripts and tests.

## v3.34.1 — 2026-07-01

Release scope:

- #76 / CTX-1 — `m8shift-context.py pack` now degrades to the native stdlib
  pack path when the RTK manifest is corrupt, unreadable, or not a JSON object in
  automatic adapter mode.
- Explicit operator selection remains fail-closed: `pack --adapter
  rtk-shell-output` still aborts on corrupt or invalid manifests.

Validation:

- Added regression coverage for broken JSON and non-object
  `rtk-shell-output.json` manifests in automatic pack mode.
- Lockstep version surfaces bumped from `3.34.0` to `3.34.1` across distributed
  scripts and tests.

## v3.34.0 — 2026-07-01

Release scope:

- #76 — Enabled the RTK shell-output adapter by default for context packs only
  when `rtk` is present and identity-pinned. If RTK is absent, unpinned, or
  invalid, `m8shift-context.py pack` degrades to the native stdlib pack path.
- Added explicit operator opt-out for context packing with
  `pack --adapter native` / `--no-rtk`.
- `m8shift-context.py init` and `adapters init` now attempt
  `rtk telemetry disable` whenever RTK is present; `doctor --json` surfaces RTK
  presence, pin status, telemetry state, and the no-network/local-subprocess
  boundary.
- `install.sh` now downloads `m8shift-context.py` by default and offers optional
  RTK installation via Homebrew only with operator consent (`--with-rtk`, prompt,
  or `--no-rtk`), then runs `rtk telemetry disable` when RTK is present.

Validation:

- Added tests for pinned-RTK default selection, absent-RTK native degradation,
  operator opt-out, telemetry-disable setup, doctor RTK status, installer RTK
  telemetry handling, and existing identity-pin fail-closed behavior.
- Lockstep version surfaces bumped from `3.33.0` to `3.34.0` across distributed
  scripts and tests.

## v3.33.0 — 2026-07-01

Release scope:

- #47 — Implemented RFC 028 as a curation/spec layer over RFC 014 provider
  argv rendering and RFC 020 hardened headless runner behavior.
- `.m8shift/providers.json` generated by `m8shift-runtime.py init/providers init`
  now includes opt-in curated examples for cooperative CLI runs (`codex exec`,
  `claude -p`) with argv-only templates, `//` guidance markers, explicit
  `env_allowlist`, and optional `argv_by_platform` arrays.
- `m8shift-runtime.py providers render/check` now supports platform-specific
  argv selection, validates `argv_by_platform`, rejects shell-string argv, and
  checks the selected `argv[0]` without shell interpolation.
- `examples/headless_runner.py` now writes and validates the mandatory RFC 028
  run-plan fields: `agent`, `argv`, `cwd`, `run_id`, `prompt_hash`,
  `env_allowlist`, `timeout`, `kill_grace`, and `expected_transition`.
- The headless runner now launches the resolved argv in an explicit `cwd` with
  an explicit env allowlist, and reports success only when the process exits
  `0`, the expected transition occurs, the lock is not stolen, and lifecycle
  ledger events are present.

Validation:

- Added tests for mandatory run-plan validation, shell-string rejection,
  platform argv selection, missing transition, stolen lock, non-zero exit after
  progress, provider examples, and provider `argv_by_platform` diagnostics.
- Lockstep version surfaces bumped from `3.32.0` to `3.33.0` across distributed
  scripts and tests.

## v3.32.0 — 2026-07-01

Release scope:

- #46 — Implemented RFC 027 local notifications in the runtime companion:
  `m8shift-runtime.py notify <agent> --event turn-ready|stale|blocked|done`
  and `notify config`.
- Added local notification tiers: stdout, prompt/event sidecar files, terminal
  bell, opt-in OS presets, and opt-in operator hook argv templates.
- Added deduplication for repeated `(agent, event)` notifications, notification
  audit rows under `.m8shift/runtime/notify/log.jsonl`, and runtime doctor checks
  for malformed config, missing OS notifier binaries, unsafe hook shape, and
  sidecar hygiene.
- `watch` now uses the same notification path for human-mode state transitions;
  JSON mode remains machine-readable.

Validation:

- Added tests for stdout-only mode, prompt/event/log sidecars, deduplication,
  CI suppression, missing OS notifier fallback, hook non-zero logging, literal
  argv placeholder substitution, removable notify sidecars, and runtime init
  scaffolding.
- Lockstep version surfaces bumped from `3.31.0` to `3.32.0` across distributed
  scripts and tests.

## v3.31.0 — 2026-07-01

Release scope:

- #55 — Implemented RFC 031 decision traceability:
  `decisions target` shows or persists the advisory target
  (`forge`, `github`, `both`, `git`, `md`), while
  `decisions scaffold` exports a durable decision record from existing turns.
- Added the markdown fallback: ADR-style `docs/decisions/NNNN-*.md` records by
  default, plus an append-only `DECISIONS.md` variant with `--single`.
- Added explicit advisory stance tagging on turns via `append --stance …`; the
  scaffold uses explicit stances and Stage-4 review decisions, never inferred
  FOR/AGAINST positions from prose.
- Shipped markdown, Gitea/Forgejo, and GitHub decision templates.

Validation:

- Added tests for markdown record creation, single-file fallback, target
  inference/config override, no-tracker `md` default, shipped templates, and
  proof that scaffolding leaves the journal/`LOCK` untouched.
- Lockstep version surfaces bumped from `3.30.0` to `3.31.0` across distributed
  scripts and tests.

## v3.30.0 — 2026-07-01

Release scope:

- #56 — `m8shift.py init` now manages a marker-delimited M8Shift block in the
  host `.gitignore` by default, keeping relay state artifacts local and
  uncommitted.
- Added non-interactive flags `--gitignore` / `--no-gitignore`; headless init
  defaults to adding/refreshing the block without prompting.
- The generated block covers relay state, sidecars, temp files, backups, and
  session reports, but deliberately does not add agent anchors such as
  `CLAUDE.md` or `AGENTS.md`.

Validation:

- Added tests for absent `.gitignore` creation, user-entry preservation,
  idempotency, stale-block refresh, `--no-gitignore`, anchor exclusion, and
  malformed marker-block refusal without clobbering user content.
- Lockstep version surfaces bumped from `3.29.0` to `3.30.0` across distributed
  scripts and tests.

## v3.29.0 — 2026-07-01

Release scope:

- #45 — Implemented RFC 026 runtime sidecar retention policy:
  `m8shift-runtime.py retention apply [--dry-run] [--json] [--no-archive]`
  reads `.m8shift/runtime/retention.json`, while
  `retention policy show [--json]` reports the effective policy.
- Added opt-in retention strategies: `fixed-count`, `age`, and `combined`
  union semantics. Age-based policies keep undatable rows fail-safe and report
  them instead of pruning unknown timestamps.
- Policy pruning archives raw rows under `.m8shift/runtime/archive/` when enabled
  and appends compact audit rows to `archive/index.jsonl`; malformed JSONL
  ledgers are reported and left untouched.

Validation:

- Added policy tests for disabled no-op, policy show, each strategy, undatable
  row fail-safe, dry-run immutability, malformed JSONL, `--no-archive`, and
  archive index writes.
- Lockstep version surfaces bumped from `3.28.1` to `3.29.0` across distributed
  scripts and tests.

## v3.28.1 — 2026-07-01

Release scope:

- #72 — Hardened the `commit-msg` hook fail-open guarantee: a non-UTF-8
  `COMMIT_EDITMSG` now exits 0 and leaves the message unchanged instead of
  aborting the commit.
- #58/#7 — `Agent-Model` provenance can now be stamped from
  `M8SHIFT_AGENT_MODEL` even when no relay version is readable; `Coordinated-With`
  remains gated on a readable relay/local version.

Validation:

- Added a regression test with a Latin-1 commit message byte.
- Lockstep version surfaces bumped from `3.28.0` to `3.28.1` across distributed
  scripts and tests.

## v3.28.0 — 2026-07-01

Release scope:

- #61 — Bound the native context companion git collector with a timeout, so
  context pack collection cannot hang indefinitely on a stuck git command.
- #62 — Implemented RFC 035 PAUSED-aware waiting: listeners stay armed while a
  session is paused, remain quiet, and wake when the session is explicitly
  resumed.
- #63 — Implemented RFC 036 runtime headroom guard: the runtime companion now
  exposes Tier-0 context headroom signals and can surface checkpoint pressure.
- #64 — Shipped the RTK shell-output adapter with identity-pinned execution:
  `rtk` is verified by resolved absolute path plus SHA-256, closing PATH hijacks,
  renamed relay copies, and wrapper-script bypasses.
- RFC 034 / RFC 035 / RFC 036 documentation updated to match the shipped
  companion adapter, listener, and headroom behavior.
- Guide rules #66 and #68 added: update the site after every stable tag and log
  user-visible decisions on the relevant ticket.

Validation:

- Lockstep version surfaces bumped from `3.27.0` to `3.28.0` across distributed
  scripts and tests.
- Full test suite passed before handoff for tag publication.
