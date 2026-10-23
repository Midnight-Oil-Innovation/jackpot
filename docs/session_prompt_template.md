# JACKPOT session prompt template

> **Status:** Canonical — source-of-truth template for every session prompt that produces a code commit.
<!-- last_verified: 2026-10-22 -->
<!-- verified_by: backfill -->
<!-- verified_against: f6c85a6 -->

**Canonical structure for every JACKPOT session prompt that produces a code commit.** Referenced by Critical Rule N+5. All future session prompts must follow this template; chat-Claude drafting prompts and Claude Code executing them both treat this as the source of truth.

## Required sections (in order)

1. **Title** (H1) — `# Session prompt: <BACKLOG-ID> — <short description>`
2. **Operating Rules** — Critical Rule references (N pre-action verification, N+1 manual-edits threshold, N+3 stale upload detection, N+5 closing steps), language constraints, commit discipline, gac usage
3. **Role** — one-paragraph framing of what Claude Code is doing this session
4. **Session Task** — concrete deliverables, file structure, code skeletons where appropriate
5. **Acceptance Criteria** — numbered list, must include criteria 13–17 for the push/PR/merge/cleanup sequence (see below)
6. **Out of Scope** — bullet list, must include the main-checkout exclusion
7. **Closing Steps** — the paste-ready bash block (see canonical block below)
8. **Source-of-truth docs to verify before coding** — bash `view` commands

## Lead-in for the maintainer (outside the prompt body)

Before launching Claude Code, the maintainer runs:

```bash
jackpot-worktree <branch-name>      # creates worktree + cd's into it
claude                              # launches Claude Code in the new cwd
```

The session prompt body assumes Claude Code is already in the worktree. The session-start checklist (Critical Rule N) runs as the first action inside Claude Code.

## Required acceptance criteria (every code-commit session)

In addition to session-specific criteria, every prompt must include these as the final numbered items:

```
13. `git push -u origin <branch>` succeeded
14. `gh pr create` succeeded; PR URL captured in session summary
15. `gh pr merge --squash` succeeded once checks were green (no `--delete-branch`: remote branches delete themselves on merge); merge SHA captured in session summary
16. The session's own worktree and local branch removed per the Rule 77 exception, after the merge: `git -C ~/Projects/operation_jackpot/jackpot worktree remove <own worktree path>` and `git -C ~/Projects/operation_jackpot/jackpot branch -D <own branch>` (no `--force`)
17. Session summary reports: PR URL, merge SHA, and the worktree and branch removal
```

## Required Out of Scope (every code-commit session)

In addition to session-specific exclusions, every prompt must include:

```
- **Any git command that modifies the main checkout** — no `fetch`, `pull`, `checkout` or `merge` in `~/Projects/operation_jackpot/jackpot` (Rules 68 and 77); syncing it is the loop's job. The one exception is removing the session's own worktree and branch after the merge
```

## Canonical Closing Steps block (paste-ready)

```bash
# Push the branch to origin
git push -u origin <branch>

# Open the PR (customize title and body per session)
gh pr create --base development \
  --title "<commit-message-style-title>" \
  --body "$(cat <<'EOF'
## Summary

Closes <BACKLOG-ID> in `todo.md` <SECTION-NAME>.

<One-paragraph description of what the PR does and why.>

## What's in the PR

- <file 1> — <description>
- <file 2> — <description>
- <test files> — <description>
- `todo.md` — <checkbox flip description>

## Tests

\`\`\`
pytest <test-target> -v
================ N passed ================
\`\`\`

## Out-of-scope deviation (if applicable)

<Explain any departure from the spec, with justification. Omit this section if no deviation.>

## Related work / next steps

<Cross-references to in-flight or follow-up sessions. Omit if not relevant.>
EOF
)"

# Merge the PR once checks are green (remote branch deletes itself on merge)
gh pr merge --squash

# Remove this session's own worktree and local branch (Rule 77 exception).
# Run from the main checkout; -D because a squash-merge leaves the branch looking unmerged.
git -C ~/Projects/operation_jackpot/jackpot worktree remove <own worktree path>
git -C ~/Projects/operation_jackpot/jackpot branch -D <own branch>
```

> **Never fetch or pull the main checkout, and never pass `--delete-branch` or `--force`.** The removal touches `.git/worktrees/` and `refs/heads/`, not the main checkout's working files. If it is refused (uncommitted files, shell still inside the worktree), report the exact command and stop per Rule 76.

After running the closing steps, the session summary must include:

- **PR URL:** (captured from `gh pr create` output)
- **Merge SHA:** (from `gh pr view <n> --json mergeCommit`)
- **Cleanup:** the worktree and local branch removed per the Rule 77 exception (or the exact refused command, if it was refused)

`jackpot-finish <branch>` remains for sessions that could not remove their own worktree.

## Maintainer-side helpers (in `~/.zshrc`)

These shell functions are prerequisites for the workflow:

- **`jackpot-worktree <branch>`** — creates worktree at `~/Projects/operation_jackpot/jackpot_<branch>` branched from `origin/development`, cd's into it. Maintainer runs this before launching Claude Code.
- **`cc-jackpot [branch]`** — provisions the same worktree and launches Claude Code in it, nothing else. `--autopilot` restores the old unattended path (backlog autopick, push, PR, consult); `jackpot-loop` is the default autonomous path.
- **`jackpot-finish <branch>`** — fallback cleanup for sessions that could not remove their own worktree: syncs `development`, removes worktree at `~/Projects/operation_jackpot/jackpot_<branch>`, deletes local branch. Maintainer runs this only when the session's own removal was refused.

## Sessions exempt from this template

Pure-research, pure-design, or pure-documentation sessions that produce no code commit are exempt from Closing Steps. Such sessions must declare the exemption explicitly in Operating Rules. All other sessions follow this template without exception.
