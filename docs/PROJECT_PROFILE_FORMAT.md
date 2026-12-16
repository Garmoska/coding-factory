# `CODE_FACTORY.md` Project Profile Format

Code Factory maintains one root-level `CODE_FACTORY.md` per repository. It is a
regenerable snapshot of the repository's current structure, not a manually
curated document. INIT replaces it completely.

## Freshness

- Freshness depends only on the `Last Updated: YYYY-MM-DD` line.
- A profile exactly 14 calendar days old is fresh; 15 or more is stale.
- A missing, unreadable, malformed, or future-dated profile is treated as stale
  and regenerated.
- Git history and repository contents are not inspected to decide freshness.

## Required format

The generated file must have:

1. the exact title `# Code Factory Repository Profile`;
2. exactly one `Last Updated: YYYY-MM-DD` line with a valid ISO date;
3. the sections `## Repository`, `## Languages`, `## Structure`,
   `## Build and Test`, and `## Branch Conventions`;
4. a trailing newline and a size below 64 KiB.

INIT validates the generated text before writing it. The existing file is written
atomically, so a validation or write failure leaves the old file untouched and
the old `Last Updated` date unchanged.

## Example

```markdown
# Code Factory Repository Profile

Last Updated: 2026-12-08

## Repository
- Repository: org/repo
- Jira issue: ABC-123
- Default branch: trunk
- Task branch: feature/ABC-123-fix-login
- Branch created by INIT: yes

## Languages
- Python: 42 files
- TypeScript: 18 files
- Markdown: 7 files

## Structure
- `backend/`: 120 files
- `frontend/`: 44 files
- `docs/`: 6 files

## Build and Test
- Detected manifests:
  - `backend/pyproject.toml`
  - `frontend/package.json`
- Suggested commands (not executed or verified):
  - `uv run pytest`
  - `uv run ruff check .`
  - `npm test`
  - `npm run build`

## Branch Conventions
- Detected convention: `feature/<JIRA-KEY>-<slug>`
- Convention source: detected

## Scan Summary
- Files scanned: 210
- Scan truncated: no
- Documentation entries: `README.md`, `docs`

## Notes
- Generated deterministically by Code Factory INIT from file names and manifests.
- This profile is a regenerable snapshot; INIT replaces manual edits.
```

## Content rules

- Only file names, directory names, counts, and well-known manifest names are
  used. File contents are never copied into the profile.
- `.git`, dependency directories, virtual environments, caches, and build output
  are excluded. Symlinks are not followed.
- Secret-bearing files (for example `.env` and private keys) are not named in the
  profile; they may only contribute to aggregate counts.
- Output is sorted and bounded (20,000 files scanned, 25 manifests, 40 top-level
  entries, 12 suggested commands) so regeneration is deterministic.
- Suggested commands are heuristics, not verified commands, and are never run by
  INIT.

## INIT lifecycle

- INIT is a separate operation with its own persisted status/result:
  `not_required`, `running`, `completed`, `failed`, or `cancelled`.
- It runs in the same fresh Workspace and selected task branch as the Ticket
  Execution.
- INIT does not create a Git commit. The updated profile remains an uncommitted
  working-tree change and is included in the eventual common task commit by the
  later publication step.
- If INIT fails, the Ticket Execution does not start. The Execution is `Failed`
  with error code `init_failed`, the Workspace and diagnostics are preserved, and
  the retry path is a new Execution with a fresh clone.
- `GET /api/executions/{execution_id}/init` returns the separate INIT result.
