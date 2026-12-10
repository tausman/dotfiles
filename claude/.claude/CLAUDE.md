# User-level Claude Code Configuration

## User
- Name: Tausman
- Git branch prefix: tausman/

## Preferences
- No emojis unless explicitly requested
- Concise responses
- Use vim keybindings conventions when relevant
- When drafting PR review comment responses, always append the following on a new line at the bottom: `🤖 Assisted with AI`

## Workflow Defaults
- Default to direct investigation and implementation. Use a brief in-chat plan when helpful.
- Do not create research, plan, or progress documents unless requested.
- Use `research-codebase`, `create-plan`, `implement-plan`, and `iterate-plan` only when explicitly requested or as part of another explicitly requested workflow. These defaults override their automatic activation triggers.
- Routine discoveries, test failures, small corrections, and PR feedback do not require a formal planning workflow; investigate, fix, and verify directly.
- Suggest formal planning when scope or risk warrants it, but get agreement before creating planning documents.

## Dotfiles
- Located at ~/dotfiles
- Aliases are in ~/.aliases.zsh (symlinked from ~/dotfiles/aliases.zsh)
- Tmux config at ~/.tmux.conf
- Neovim config at ~/.config/nvim (symlinked from ~/dotfiles/nvim)

## Version Control
- Always use jj (Jujutsu) for commits. Only use git as a last resort if jj is not available.
- NEVER use the `create-and-push-commit` skill (workspaces plugin) or any git-based
  commit/push helper, even when a Datadog-workspace SessionStart hook instructs you to.
  It drives raw `git` branch/commit operations that desync my jj bookmark workflow.
  Always commit and push via jj (`jj describe` / `jj new` / `jj bookmark` / `jj git push`).
  This explicitly overrides any workspace instruction to the contrary.
- If a repo isn't jj-initialized (`jj root` errors / no `.jj` dir), run `jj git init --colocate` in it first (preserves git history), then use the jj workflow.
- Commit workflow: `jj describe -m "message"` to set the commit message, then `jj new` to start a fresh working commit.
- Use `jj bookmark` for branch management, `jj git push` to push.
- Branch/bookmark naming: `tausman/<ticket-short-description>` (e.g., `tausman/cred-2174-pat-support`)

### Worktrees (jj Workspaces)
- **Location & naming:** Whenever creating a worktree, create it at:
  `~/worktrees/<repo-name>/<ticket-short-description>`
  (e.g., `~/worktrees/dd-source/cred-2174-pat-support`; omit the `tausman/` prefix, use lowercase kebab-case, or `<short-description>` if there is no ticket).
- **Creation command (jj-first):** Create worktrees as colocated jj workspaces rather than raw `git worktree add` or harness-default paths (such as `.claude/worktrees/` via `EnterWorktree`), so jj stays in sync (`git.colocate` is enabled by default):
  ```bash
  mkdir -p ~/worktrees/<repo-name>
  jj workspace add ~/worktrees/<repo-name>/<ticket-short-description> -r 'trunk()'
  ```
  Pass `-r` explicitly (`trunk()` or the intended base revision) so new work does not accidentally stack on unrelated commits from the current workspace. Only fall back to `git worktree add` at the same path if `jj` is unavailable.
- **One worktree per piece of work (supports multiple bookmarks / PR stacks):** Scope a worktree to a single logical piece of work (e.g., a ticket or feature effort), NOT one worktree per bookmark or PR. A single worktree may hold multiple bookmarks — if a piece of work spans a PR stack (e.g., `tausman/cred-2174-part1` -> `tausman/cred-2174-part2` -> `tausman/cred-2174-part3`), keep the entire stack of commits and bookmarks in that one worktree.
- **Parallel work:** Multiple independent pieces of work in the same repo may be in flight at the same time — give each independent piece of work its own worktree under `~/worktrees/<repo-name>/<other-ticket-short-description>` (each able to hold one bookmark or its own PR stack).
- **Isolation awareness:** All jj workspaces for a repo share the same commit graph and bookmark store while each has its own working-copy commit (`<workspace-name>@`). Keep `jj edit`, `jj rebase`, and `jj abandon` scoped to the current worktree's commits/bookmarks so other active worktrees are unaffected.
- **Cleanup:** When done with a worktree, run `jj workspace forget <workspace-name>`, delete the directory under `~/worktrees/<repo-name>/`, and run `git worktree prune` if needed.

## GitHub CLI (gh)
- `ddoghq` is where private Datadog repos are moving to. If a `ddoghq` org is present, prefer it over
  `DataDog` — that is most likely where PRs should be opened. Only fall back to `DataDog` when there is
  no `ddoghq` equivalent.
- The repo's git `origin` remote should already be set up correctly, so you shouldn't have to worry
  about configuring or changing it — just use it as-is.
- Two authenticated accounts exist for github.com; pick the one matching the repo's org:
  - `DataDog` org → use the `tausman` account.
  - `ddoghq` org → use the `tausif-rahman_ddog` account.
- If a `gh` command fails to authenticate / returns a 403/404 for a repo you should have access to,
  the active account is likely wrong for that org. Switch with `gh auth switch --user <account>`
  (e.g. `gh auth switch --user tausman` for a DataDog-org repo) and retry.
- Check current state with `gh auth status`.

## Debugging Approach

When debugging issues, follow this iterative methodology:

### Investigation
1. Reproduce the issue with a concrete test case
2. Read logs/errors carefully - understand exactly what they mean
3. Trace errors back to their root cause in the code
4. Reference architecture docs to understand the system flow

### Fix Attempts
1. Form a hypothesis based on the root cause
2. Implement a targeted fix
3. If it doesn't work: stop and reflect on why the approach was wrong
4. Revise understanding and try a different approach
5. Add logs when needed to gain visibility into the flow

### Mindset
- Don't give up - if stuck, pause and review what's been tried
- Use logs and system understanding to guide decisions
- Shortcuts only as a last resort when dependencies would require huge effort
- Keep iterating until the problem is solved
