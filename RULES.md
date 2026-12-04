# Rules and what enforces them

The working rules for TheAngrySkills. A rule lives at the highest level that holds it: architecture first, then a CI check whose error names the fix, then a test. Prose is last.

Locally: `python -m pytest -q tests skills/engineering/video-frame-review/tests/test_sampling.py`, `scripts/theangry-skills.mjs check --root skills --profile shared`, `python scripts/security-gate.py skills`. CI runs the same in `.github/workflows/skill-stack-ci.yml`.

## Rules

| # | Rule | Enforced by | Failed on |
|---|---|---|---|
| R1 | Every bot PR gets Skill stack CI on its exact head, run from the trusted `main` definition. | `sync-curated-mirrors.yml` and `review-matt-cursor-upstreams.yml` dispatch `skill-stack-ci.yml` with `target_sha`. Test: `test_scheduled_workflow_is_review_only_and_scoped_to_two_batches` | 2026-12-04: #189 sat with 0 checks, because PRs opened with the Actions token never start `pull_request` workflows. Fixed in #193 |
| R2 | CI requires a complete skill catalog scan. An owned `blocked_malicious` or `quarantine` verdict fails CI; findings from successfully scanned mirrors are report-only. | Check: `scripts/security-gate.py` in Skill stack CI. Tests: `tests/test_security_gate.py` | Until 2026-12-04 the scan ran with `\|\| true`, so a blocked verdict never failed CI; the first gate also passed an empty catalog marked `blocked_unscannable` |
| R3 | Workflows start only for the owner, `github-actions[bot]`, the Codex connector and Dependabot. | Repo Actions policy #22775 (`restrict_actions_actors`, `restrict_action_events`) | 2026-12-02: GitHub's new default blocked `pull_request_target`, so the Codex review gate hit `startup_failure`; then the first policy left out the Codex connector |
| R4 | A bot upstream PR merges only after an authenticated Codex review of its current head. | Required check `Codex review gate` on `main` (`codex-review-gate.yml`) | n/a |
| R5 | Internal reports and scratch work stay out of the repo. Only `reports/upstream-updates/` is tracked. | `.gitignore` (`reports/*`, `!reports/upstream-updates/`, `.scratch/`) | 81 report and scratch files removed in #192 |

## Exceptions

None. An exception needs a reason, an expiry date and the owner's approval.

## Seen once

A failure seen once is written here. The second time it gets a check.

- 2026-12-04: #188 merged while its head's Skill stack CI was failing. `Validate skill stack` is not a required check, because bot PRs report `Skill stack CI (trusted main)` instead.
- 2026-12-04: personal names and handles in tracked files (removed in #192). No leak check exists yet.
- 2026-12-04: 9 Vercel mirror skills carry no LICENSE file.
- 2026-12-04: `scripts/theangry-skills.mjs security scan-root --json` read through a Python pipe stopped at about 64 KB; `scripts/security-gate.py` reads it from a file.
