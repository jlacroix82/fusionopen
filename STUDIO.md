# Studio · FusionOpen 0.12

See [adaptive rounds and independent test editors](COLLABORATION.md) in 0.26.
Review [optional integrations](SETTINGS.md) before using graphics and media tools.

[GPU workstations](GPU.md) can run approved replays on a draft board. Use
**Plan replay** to check the target frame rate and preview availability.

A board is a goal, a fixed Git starting point and a set of tasks. Several
editors can work at once. Only the integration step can advance the board's
private Git tip. Every advance needs a passing project test and an independent
review. The owner decides whether to merge the result into the project.

See [proposal rounds and private checkpoints](CONTINUITY.md) for the optional
read-only phase, token counts, portable handoffs and visual comparisons.

For repeatable sampling and optional desktop control, see [Visual QA](VISUAL-QA.md).

## Start with one small change

Register a trusted Git repository with a meaningful test command and worktree
isolation. Configure at least one CLI editor and a different API or read-only
CLI reviewer. For a CLI reviewer or scout, configure a print-mode
`readonly_command` or use a preset with one. Check the actual routes, model
providers and commands before starting. Two different names can still point
at the same model. For a local-only run, choose local routes for **all** roles
and ensure the project test itself stays local.

Run `fo serve --no-scheduler`, then open **Studio → New board**. Select the
project, goal, acceptance criteria, exact paths, editors, reviewer and limits.
Keep **Manual backlog** for the first trial. Save a draft and add tasks. Check
the routes and scope, then press **Start**. A running coordinator or dashboard
must be available to claim work. Installation and draft creation start no jobs.

The CLI uses the same ledger. Substitute your own registered names and files.
These examples use a POSIX shell.

```sh
board=$(fo studio create game "Make the harbor turn easier to read" \
  --criteria "Preserve steering and pass the replay suite" \
  --file ocean.gd --file wake.gd --file camera.gd \
  --editor water --editor effects --reviewer qa \
  --parallel 2 --budget 5 --minutes 45)
sea=$(fo studio add "$board" "Increase crest contrast" --file ocean.gd)
wake=$(fo studio add "$board" "Limit distant spray" --file wake.gd)
fo studio add "$board" "Adjust the chase camera" --file camera.gd --after "$sea" --after "$wake"
fo studio show "$board"
fo studio start "$board"
```

Run `fo studio list` to find an ID. Inspect the dashboard or use
`fo studio show "$board" --events 100` for the timeline, per-job tokens,
checks, worker history, file reservations and current commit. Follow a job
with `fo show JOB_ID`. The morning briefing includes recent boards and holds.
Unreported usage stays unknown. The token total is the sum of reported usage
and can be incomplete.

## How work moves

1. **Discovery.** An optional `--scout NAME` receives the goal, file list,
   backlog, recent outcomes and selected notes. It may propose one task per
   call using `{"step":"…","files":["…"],"after":[]}`. The last field is
   optional. A null step ends discovery. Unknown fields, out-of-scope paths,
   unknown prerequisites and duplicate proposals end discovery without
   granting extra permissions. Existing work can finish. The scout has no
   repository access through Studio.
2. **Reservation.** A transaction reserves an eligible item, files and worker
   in the shared queue. A second transaction claims the queued job exactly
   once. Eligible editors are ranked by cooldown, pool availability, existing
   work and load. Batch capacity, interactive reserves, global pause and
   exclusive worker locks still apply. Only worktrees on the same board can
   overlap on one checkout. Other boards and ordinary editors must wait.
3. **Editing.** Every assignment starts a fresh invocation. Editors get their
   own worktree rooted at the accepted tip at reservation time. A worker's
   own commits are inspected too. Only ordinary additions and edits inside
   the item's file list are eligible. Protected paths, deletions, symlinks,
   merged histories and changes exceeding project safety limits are held.
4. **Integration.** A single reviewer lane stages the captured commit on top
   of the latest accepted tip in a new worktree. Conflicts stop that item.
   The coordinator checks scope again, runs the project test, verifies the
   checkout and sends the diff to the separate reviewer in an empty working
   directory. Only an exact `LGTM` after passing tests advances the private
   tip. Binary patches and diffs over 60,000 characters require manual review.
   Project auto-merge settings never apply. Passing this gate proves the
   configured checks ran. Experiential or visual claims need separate
   [evidence](EVIDENCE.md).
5. **Retirement.** Results, test references and peer messages stay on the
   board. Each invocation ends. A known unavailable editor may be replaced
   once by another approved editor within budget. An uncertain process keeps
   its reservation until it returns or the owner verifies it has stopped and
   retires it. Failed edits or reviews halve the limit for new parallel
   assignments, rounded down to at least one. A successful integration
   restores one slot up to the owner's limit.

Tasks with the same text after case and whitespace normalization are
duplicates. Different tasks touching the same files serialize through review.
For deliberate alternatives use the same `--contest NAME`, exact file set and
prerequisites on each task. The first passing version wins. Siblings are
superseded and their dependents can proceed. Active losers may finish but
cannot advance the tip. A contest measures first acceptable completion. It
does not rank artistic quality.

## Shared context and recovery

Use `--memory NOTE_ID` on create to include up to eight published summaries
and sources from this project. The board snapshots these at creation. Private
technical details and unpublished proposals stay out. A worker receives the
recent outcome history and up to eight relevant messages from the last 50
events. Send a suggestion before the next assignment starts.

```sh
fo studio note "$board" suggestion "Watch for whiteout on the first crest" --item "$sea" --target water
fo studio pause "$board"
fo studio show "$board"
```

Hermes and other MCP clients can read `list_studios` and `studio_board` and
write `studio_note` with an observation, suggestion, failure or question.
Messages are unverified context. They cannot register a passing test, grant
files, start a board or integrate a commit. Use project memory approval for
lessons that should outlive the board.

Pause stops new claims. Already claimed jobs can finish. Paused time counts
toward the original deadline. The editor budget counts reservations including
replacements and cancelled assignments. Scout calls and reviews are each
bounded by that same number, so at most three times the edit budget can be
scheduled. CLI tools may make multiple internal requests. Provider token use and costs can vary
within these assignment limits. Runner slots and
pool reservations can constrain throughput further.

Resolve a held item on a paused or idle board with
`fo studio retry "$board" ITEM_ID`, then `fo studio start "$board"`. Use
`fo queue` to inspect an uncertain job. Confirm the process stopped before
retiring it. A changed grant or checkout base requires owner attention.
Create a new board for a new baseline or a new budget. At expiry queued
assignments are cancelled. Running processes can return but late results
cannot advance the tip.

## Inspect and land the result

Pause the board and wait for claimed jobs to finish, or use an idle board.
Review the full SHA values for `base` and `head` from the board report. Inspect
the cumulative diff in the registered repository. If the working tree is
clean, HEAD still matches the starting commit and you approve the result,
fast-forward to the exact reviewed commit.

```sh
git status --short
git diff BASE_SHA HEAD_SHA
git merge --ff-only HEAD_SHA
```

No automatic push, PR or checkout update occurs. Per-attempt branches are
retained locally for investigation. Remove unneeded branches manually after
review. A Git worktree isolates file changes but cannot sandbox an arbitrary
CLI or test command. Run trusted tools under a restricted account, protect
the coordinator home and keep the dashboard on loopback. Board notes, files,
diffs and test output may contain sensitive information.

The shared-board and replaceable-worker design was inspired by
[Microsoft Agensh](https://github.com/microsoft/Agensh). Studio uses the
existing FusionOpen coordinator and needs no additional runtime.
