# Contributing to M8Shift

M8Shift is a single self-contained file (`m8shift.py`), stdlib-only, with no build step
for normal use — clone, copy `m8shift.py` into a repo, run it. Keep it that way.

## Ground rules

- **Stdlib only.** No third-party runtime dependencies. Python **3.15.x** is the
  sole maintained and CI-tested interpreter series, selected by `.python-version`.
  Use its latest stable bugfix release and the normal GIL build. The existing
  3.12 technical floor remains a compatibility fallback, not another support lane.
- **One file.** `m8shift.py` stays self-contained and runnable as-is.
- **English is the source of truth.** The committed `m8shift.py` is **English-only**: it is the
  canonical source for every message key and every template. Other languages live as *packs*
  under `i18n/<lang>/` and are spliced in on demand (see below) — they never live in the core.
- **Documentation is English-only.** All prose docs — including RFCs (design proposals
  and decision records under `docs/en/rfc/NNN-rfc-*.md`) — live under `docs/en/` only.
  Do not create localized documentation trees (e.g. `docs/fr/`); the `i18n/<lang>/` packs
  drive the localized single-file build, not localized docs.
- **Tests must stay green.** `python3 -m unittest discover -s tests`.

All Python CI jobs read `.python-version`; the full suite runs once, with no
multi-version matrix. Activate a Python 3.15 environment before running the local
commands below. Older compatible interpreters are not proactively broken, but
they receive no separate CI, backports, or compatibility promise. See
[Python support and migration](docs/en/python-support.md).

## Language policy

English is the canonical development language for M8Shift. Commit messages,
branch and merge-request descriptions, release notes, code identifiers, inline
comments, tests, architecture notes, and design/RFC documents should be written
in English by default.

User-facing translations are welcome, but they live in the explicit
internationalisation surfaces:

- language packs under `i18n/<lang>/`;
- localized tutorials and how-to pages under the matching `docs/<lang>/` tree;
- links from localized docs back to canonical English references when duplicating
  content would create drift.

Durable project decisions that affect code, protocol behavior, or documentation
structure must be recorded in English, or include an English summary when the
working discussion used another language. Operational relay turns may be
bilingual when useful; the permanent project record stays readable by every
contributor.

## Internationalisation (i18n)

The runtime selects a language via `--lang <code>` or `$M8SHIFT_LANG` (fallback: English).
A build only carries the languages bundled into it; `KNOWN_LANGS` lists every recognised code
so a file written by a richer build stays loadable (an unbundled language downgrades to English).

### A language pack — `i18n/<lang>/`

| file | what it is |
|------|------------|
| `messages.json` | runtime strings — **same keys as English**, values translated |
| `protocol.md`   | the protocol reference doc (also published as `docs/<lang>/`) |
| `stanza.txt`    | the per-agent stanza template (uses `{begin} {end} {me} {ME} {other} {OTHER}`) |
| `seed.txt`      | the initial `M8SHIFT.md` template (uses `__PROJECT__ __NOW__ __LANG__ __AGENTS__ __A__ __B__` and literal `M8SHIFT:` markers) |
| `bridge.txt`    | the short `AGENTS.md → CLAUDE.md` bridge note |
| `meta.json`     | `{ "code", "name", "provenance" }` |

**Preserve verbatim** in every template/value: `{placeholders}`, `__SEED_TOKENS__`, structural
`M8SHIFT:` markers, protocol state constants (`IDLE`, `WORKING_<AGENT>`, `AWAITING_<AGENT>`,
`DONE`), and all CLI commands/flags/filenames. Never introduce a triple-quote sequence.

> The non-English packs shipped here are **machine-translated, pending human review**
> (`provenance` says so). Improvements to any pack are very welcome.

### Validate and build

```bash
python3 m8shift-i18n.py --check fr                       # validate one pack
python3 m8shift-i18n.py --langs fr,es,de --into ./dist   # build EN + those languages
python3 m8shift-i18n.py --langs fr,es,it,de,pt,ja,ru,zh-cn --into ./dist   # EN + all packs
```

The builder is AST-targeted, idempotent and byte-reproducible: it compiles the result under
*warnings-as-error* and round-trips every injected constant against its pack before writing.

After editing the English protocol template **or** a pack, regenerate the docs so
`test_protocol_docs_in_sync` stays green:

```bash
python3 scripts/gen_docs.py
```

## Documentation Definition of Done

Every documentation change records a **protocol impact: yes/no** disposition in its
tracking item or merge request. This makes an unchanged protocol an explicit decision,
not an accidental omission.

When the disposition is **yes**:

1. update the canonical embedded source in `m8shift.PROTOCOL["en"]` and/or
   `m8shift.PROTOCOL_REFERENCE["en"]` rather than editing generated protocol docs by hand;
2. run `python3 scripts/gen_docs.py` and inspect the generated diff;
3. run
   `python3 -m unittest tests.test_m8shift.TestPureFunctions.test_protocol_docs_in_sync`;
4. deliver only when `test_protocol_docs_in_sync` passes and no manual or unintended
   generated drift remains.

The remaining affected specs, RFC status, guides, examples, and release notes must be
updated in the same change. A **no** disposition still requires the author and reviewer
to verify that the documentation does not alter relay states, commands, invariants, or
operator obligations described by the embedded protocol.

## Versioning (GoRoCo)

M8Shift uses **GoRoCo** (`Génération.Révision.Correction`), published as
`vG.R.C`. The practical rule is: the more consequential the change, the farther
left the changed number.

- **Génération** changes only for an operator-visible compatibility break, such
  as an incompatible relay format or a removed/renamed command or flag. It
  resets R and C and requires a migration note (for example, `v4.0.0`).
- **Révision** is the normal feature release: a backwards-compatible RFC,
  command, flag, module, or companion. It resets C (for example, `v3.60.0`).
- **Correction** fixes a bug, documentation, or hardening issue without adding
  a capability beyond the fix (for example, `v3.50.1`). Corrections are
  intentionally rarer than Révisions in the existing tag history.

A release commit updates `VERSION` in lockstep across the core, companions,
security and architecture/module references; `doctor`'s module-reference check
detects stale documentation versions. Regenerate `checksums.sha256`, verify the
release commit, merge it to `main`, then create and verify the `vG.R.C` tag
before pushing it.

M8Shift does not normally publish alpha, beta, or release-candidate tags; `wip/*`
branches are its pre-release channel. If external testing ever requires a named
candidate, `vG.R.C-rc.N` is the explicit escape hatch and must not be presented
as the final release.

## Public mirror evidence

Before citing mirror CI for a source change, compare the observed heads with the
optional [mirror freshness check](docs/en/mirror-freshness.md). Matching heads
alone do not establish CI success; different heads cannot provide coverage for
one another. A blocked publication remains an operator decision.

## Commits

Branch per change; keep `main` green. Don't commit relay artefacts (`M8SHIFT.md`,
`.m8shift.lock`, `CLAUDE.md`, `AGENTS.md`, …) — they are gitignored.

When dogfooding M8Shift itself, keep the relay in a dedicated directory outside the
source repo (for example `../m8shift-relais`). Do not run the live relay from inside
the repo being changed; relay state and source work must not share the same tree.
When a repo is coordinated through M8Shift, run `./m8shift.py may-i-write <agent>` (or
the alias `guard <agent>`) before scripted writes or commits. It exits 0 only while
that agent holds a non-expired `WORKING_<AGENT>` lock; any other rc means stop and
follow the printed next action.

### Pre-commit hook (remind delivery, refresh checksums, and enforce the pen)

`hooks/pre-commit` is a POSIX-sh, stdlib-only, **local and advisory** Git hook that runs
`may-i-write` immediately before each commit, so the rule is *enforced* — not merely
documented. Install it per clone (Git does not version-control `.git/hooks/`):

```bash
cp hooks/pre-commit .git/hooks/pre-commit
chmod +x .git/hooks/pre-commit
```

Behaviour:

- Every non-empty staged change prints one stable RFC 065 reminder to confirm its
  linked forge ticket and, after commit, push the exact checkpoint or record a named
  gateway-pending handoff. This reminder is offline, fail-open, and never blocks.
- A staged path already listed in `checksums.sha256` is hashed from the Git index;
  the hook rewrites and stages the manifest automatically. This is fail-closed on
  refresh errors, never hashes an unstaged worktree edit, and runs only after a
  configured agent passes the pen guard.
- `$M8SHIFT_AGENT` **unset** → the hook prints the stable
  `pen guard skipped: M8SHIFT_AGENT unset; relay authority was not checked` warning
  and exits 0. Humans and unconfigured checkouts remain non-blocking, but the commit
  is explicitly unverified by the relay; checksum refresh still runs.
- `$M8SHIFT_AGENT` **set** → the hook runs `m8shift.py may-i-write "$M8SHIFT_AGENT"` and,
  on any non-zero rc, prints why and **blocks the commit** (fail *closed*). The relay
  root is resolved by `m8shift.py` via `$M8SHIFT_ROOT`; the program is found via
  `$M8SHIFT_BIN`, else `m8shift.py` on `$PATH`, else `./m8shift.py` at the repo root.

**Zero-memory note.** Once configured, a fresh agent needs no memorised rule: the
`init`-generated anchors (`CLAUDE.md` / `AGENTS.md`) tell it to set `$M8SHIFT_AGENT`
and run `may-i-write`; the installed hook then enforces it at commit time. If identity
setup is missed, the hook cannot distinguish an agent from a human, so it warns without
blocking and the commit remains visibly unverified by the relay.

## Merge authorization

Independent review and authorization to publish are separate gates. A reviewer may
approve the change, but only the human operator/maintainer authorizes a merge to
`main`, explicitly and per merge. This does not vary between a routine Correction, a
Revision, or a Generation. Record the authorization against the exact merge request
and head SHA in the forge timeline. If it is absent, wait; peer approval alone never
permits the merge. During a forge outage, a relay turn may temporarily record
`x_merge_authorized_by`, `x_merge_authorized_pr`, and `x_merge_authorized_head`, but
that evidence must be reconciled to the merge request before delivery is called done.

This hook is **advisory and local** — it is not a security boundary and does not contact
the network. It narrows, but does not fully close, the check-then-commit race; see the
SEC-7 / TOCTOU note in [`docs/en/protocol-reference.md`](docs/en/protocol-reference.md).
Commits made under a M8Shift relay should also carry:

```text
Coordinated-With: M8Shift vX.Y.Z
```

`m8shift.py init` writes `.m8shift/hooks/commit-msg`, a hook template that injects this
trailer from the active relay version. For an external relay, run commits with
`M8SHIFT_ROOT=/path/to/relay`; without a configured relay the hook exits cleanly and
does not block the commit. It is a `commit-msg` hook (not `prepare-commit-msg`) on
purpose: it stamps the *final* saved message, so it never tags a commit the author
aborted by emptying the editor. Because that final buffer may be a `git commit -v`
message (body followed by a `>8` scissors line and the diff), the hook inserts the
trailer into the message body — inside the trailer block, above the scissors — so it
survives verbose commits instead of being dropped with the diff.
