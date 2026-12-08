# Task Branch Selection — Decision Record

**Phase:** 5 — Project Intelligence and INIT
**Authority:** `ai-specs/CODE_FACTORY_MASTER_ARCHITECTURE.md` §9

## Decision

Code Factory discovers the repository default branch and existing branch
conventions from the remote, then derives or reuses the task branch before the
Workspace clone. The caller may supply an optional explicit task branch as an
operator override; normal clients omit it.

## Default branch discovery

The repository's actual default branch is read from
`git ls-remote --symref <clone-url>`: the `ref: refs/heads/<name>` line that
targets `HEAD`. `main` and `develop` are never assumed. If the remote does not
advertise a symbolic HEAD, branch selection fails with
`default_branch_not_found`.

Git credentials are injected through the existing Git CLI environment; they
never appear in command arguments, records, diagnostics, or logs.

## Convention detection

Existing remote head names are inspected for Jira-key tokens
(`ABC-123`) and conventional prefixes:

`feature/`, `bugfix/`, `hotfix/`, `fix/`, `task/`, `issue/`, `chore/`.

The most common key-bearing shape wins:

- prefix (or none);
- key-first (`<prefix>ABC-123-...`) or key-last (`<prefix>...-ABC-123`);
- whether a slug follows/precedes the key.

Ties are broken deterministically by prefix and shape. If no branch contains a
key, the most common known prefix is used. If no convention is detectable, the
documented Code Factory default applies.

## Documented default naming rule

```text
feature/<JIRA-KEY>-<slug>
```

The slug comes from the optional `jira_issue_summary`: lowercased, ASCII,
non-alphanumeric runs replaced by `-`, trimmed, and capped at 48 characters.
Without a title, the key-only form is used:

```text
feature/<JIRA-KEY>
```

The final name is validated as a Git branch and must differ from the default
branch.

## Existing task branch

Selection order:

1. the exact derived name, if it exists;
2. the single remote head containing the Jira key, if exactly one exists;
3. otherwise the derived name is created.

If multiple heads contain the key and none matches the derived name, selection
fails with `ambiguous_task_branch` instead of guessing.

An explicit operator override is used verbatim (after validation) and follows
the same existence/creation rules.

## Creation and race handling

- If the task branch exists, it is cloned directly with
  `git clone --branch <task> --single-branch`. It is never merged or rebased onto
  the default branch.
- If it is absent, the discovered default branch is cloned and the task branch is
  created with a create-only push:
  `git push --force-with-lease=refs/heads/<task>: origin HEAD:refs/heads/<task>`.
  An empty expected value means an absent ref is created, an existing ref at the
  same commit is a no-op, and an existing ref at a different commit is rejected
  as stale. It can never move an existing branch.
- If the create-only push fails, Code Factory re-queries `ls-remote`. If the
  branch now exists, another execution won the race: it is fetched and checked
  out, and the execution records `branch_created = false`. Otherwise the
  provisioning failure is reported.

## Recorded evidence

The Execution record stores `default_branch`, `task_branch`, `base_branch`,
`branch_created`, and the checked-out `base_commit_sha`. The branch decision
(including convention source) is appended to History as `branch_selected`.

## Consequences and limitations

- Repositories with no push permission for new branches cannot launch a ticket
  whose task branch is absent; the failure is explicit
  (`branch_creation_failed`).
- Repositories with multiple key-bearing branches require either the exact
  derived name or an explicit override.
- Title-derived slugs depend on the caller supplying `jira_issue_summary`;
  Phase 5 does not perform a live Jira issue read during launch.
- Default-branch discovery uses the Git remote, not the GitHub metadata adapter,
  so it also works for non-GitHub remotes and isolated local fixtures.
