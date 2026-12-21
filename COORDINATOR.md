# FusionOpen 0.12 · Coordinator guide

Use [Studio](STUDIO.md) when a goal spans several independent changes. Its
boards share the coordinator, pause switch, worker locks and cluster limits.

## First run

Use one trusted computer that stays awake. Run the dashboard, agent tools and
coordinator under the same account with the same local `FUSIONOPEN_HOME`. Keep
the SQLite ledger on local disk. Before upgrading a live installation, finish
existing runs, stop old processes and back up the home directory. Existing run
history stays in place. The new tables are created on first use. The coordinator
does not adopt tasks launched by older versions.

Install the wheel with Python 3.11 or later in a dedicated environment. For a
source checkout use `python -m pip install -e ".[mcp]"`. The MCP extra is optional.

```sh
python -m pip install "fusionopen-0.16.0-py3-none-any.whl[mcp]"
fo init
fo doctor --no-probe
fo project add ./game --name game --test "python -m pytest -q"
fo serve --no-scheduler
```

Use your own Git repository, test command and signed-in CLI workers. Open
[the local dashboard](http://127.0.0.1:8765). The example assumes your project
already has a test suite. For Godot, use a project-specific headless check that
exits nonzero on a failure. A passing smoke test cannot establish how a game feels.
Keep a playtest in the acceptance criteria and inspect it before merging.

1. In **Objectives**, choose the project, describe the outcome and define success.
2. Put one task per line, in order. Supervised mode stops for review after each
   milestone. Batch mode automatically advances up to the step limit you approve.
   To let a model plan and reassess each step, choose [Technical director](DIRECTOR.md)
   and skip the milestone list.
3. Select an implementation lead, optional rescue worker, independent reviewer
   and optional API worker for follow-up suggestions. Check which providers may
   see project data. Different worker names can still share a model or account.
4. Save a draft, check its scope and press **Start**. Closing the tab or chat is
   fine while a coordinator remains running. Review the checks and cumulative
   diff in **Queue**. A separate decision merges the candidate locally.

Use **Network** before or after setup to map devices and group pool members.
Execution, inference, storage, control, review and account labels describe what
people intend to share. These entries grant no access. Use [Pair a device](TEAMS.md)
to enable reviewed remote handoffs. Local objectives still use configured workers.
For shared model slots, use [cluster scheduling](CLUSTERS.md).
Device discovery, provisioning and hardware reservations remain manual. A configured CLI still needs a
working sign-in. Local workers may call remote providers. Keep credentials out
of map notes, prompts and test output.

## Working from the CLI

```sh
fo objective create --goal "Controller support" -p game --criteria "Can move and restart using a gamepad" --step "Add controller movement" --step "Add restart coverage" --lead codex --mode batch --budget 2
fo objective list
fo objective start <objective-id>
fo queue
fo objective handoff <objective-id>
fo show <job-id>
fo diff <job-id>
fo accept <job-id>
```

Replace placeholders with the returned IDs. Optional creation flags include
`--priority -10..10` (higher first), `--partner`, `--reviewer`, `--planner` and
`--key` for retrying draft creation. The budget is a limit of 1–50 milestones per
review. It is independent of provider charges, elapsed time and GPU hours.

Each objective targets one project. The first milestone is pinned to the checkout's
HEAD at authorization. Each following step starts in an isolated worktree at the
last verified commit. Only one new job is released at a time. The final branch
contains the batch. Intermediate branches stay available for inspection.
Objectives always require a separate merge decision, including on projects that
allow ordinary tasks to auto-merge. Review and merge only with a clean tracked
checkout, unchanged base, unchanged route and the exact checked candidate.
If a batch is discarded or held, inspect the prior checkpoints and any partial
worktree before planning a replacement. Nothing is automatically replayed.

The project check, configured safety floors and optional reviewer determine
whether a milestone advances. The goal and criteria guide workers. A human still
decides whether the result satisfies the goal. A rescue worker is optional.
With one selected, two distinct failing edits by the lead permit one rescue on
the same draft. A timeout, a failed worker, a repeated tree or a protected change
stops the sequence. A successful rescue returns the next milestone to the lead.
Reviewers must return exactly LGTM after trimming whitespace and ignoring case.
The cap is three edit calls plus one review per milestone. Worker CLIs and test
commands run with the local account's permissions. Treat them as trusted code.
Git isolation preserves a separate checkout but does not sandbox processes.

The handoff command renders three views from SQLite. `PROJECT.md` describes the
goal and route, `STATE.md` records milestones and checks, and `HANDOFF.md` explains
the last assignment and what comes next. These are views, so your project files
remain untouched.

## Keeping the queue alive

| Command | Role |
| --- | --- |
| `fo serve` | Local dashboard, coordinator and cron submissions |
| `fo serve --no-scheduler` | Dashboard and coordinator, without new cron submissions |
| `fo coordinator` | Headless dispatcher, without dashboard or cron |
| `fo coordinator --once` | Process at most one eligible assignment |
| `fo scheduler` | Headless cron submissions and coordinator |
| `fo run "Fix jump" -p game --enqueue --key game-jump-1` | Persist a one-off request and return its ID |
| `fo queue --pause` / `fo queue --resume` | Stop or resume new claims, leaving running work alone |
| `fo objective pause <id>` / `fo objective resume <id>` | Pause or resume dispatch for one objective |
| `fo queue --cancel <id>` | Cancel a job still waiting for a claim |

Use one dispatcher per installation. It has two local slots, reserving the project
path and all assigned worker names for the duration of each job. Eligible work
uses priority then submission order. Reservations apply to configured worker
names, so account aliases do not share a quota. The synchronous CLI and MCP can
also claim their own saved job. If resources are busy or paused, they can return
a queued ID. Keep a dispatcher running to pick it up. Cron occurrences are
deduplicated by schedule ID and local minute, with overlap skipped. Missed
minutes while the service is down are not backfilled.

If an executor stops sending heartbeats for 90 seconds, the assignment becomes
uncertain and keeps its resources reserved. Check the process, branch, worktree
and external side effects. A live executor can resume reporting. Only after
confirming it stopped, use `fo queue --confirm-stopped <id>` to retire the
claim. This does not kill a process or delete work. An interrupted Git decision
can also be retired after 90 seconds. Inspect the actual Git history before
acting again. A coordinator restart never authorizes a second copy of a lost job.

## Connecting an external lead

Run `fo mcp` on the coordinator host. Ask your lead to call `draft_objective` for
multi-step work. It saves the milestones, project, success criteria and proposed
workers for your review. Inspect all steps and recipients before pressing Start.
The MCP interface has no objective start or merge tool.

Give the lead a stable request key for
each independent `submit_task` call, save the returned ID, and use `task_status`
and `run_status` to inspect it. Reuse the same key and arguments after a lost
reply. One-off tasks, including scheduled work, follow existing project policies.
Use objective milestones for mandatory manual merges.

After the final merge, the default is to wait. Hermes or another MCP lead can read
`objective_handoff` and call `propose_milestone` with a single justified next step.
An owner can instead opt in to one API model call with `--planner <worker>`.
It receives the goal, success criteria and merged milestone titles. Its reply
must be JSON with a single `step` string or null. It can incur provider charges.
A suggestion never executes by itself. Approve or reject in the dashboard, or use
`fo objective approve <id> --step "exact proposal"`. Start the new draft separately.
An invalid suggestion or a provider failure leaves the completed work intact.
For an opt-in alternative, [authorize a bounded continuation](OPERATIONS.md)
when starting a new batch. This lets the planner generate additional milestones
before the final review and replaces the post-merge suggestion. In 0.5 the owner
must supply an exact file list for those follow-ups. Use `objective_handoff` to
find the current review after a stopped step and `run_status` to compare paths.
Only the local owner can queue a [correction](OPERATIONS.md#verify-a-correction).

## Compare saved model results

Run `fo evaluate paired.json` on a file with one pair per held-out case.
Use the same tasks, grading rules and time limits for each side. Include errors
and timeouts explicitly. Here is a minimal example.

```json
{
  "cases": [
    {
      "id": "godot-input-01",
      "family": "godot",
      "baseline": {"status": "fail", "seconds": 41, "devices": 1},
      "candidate": {"status": "pass", "seconds": 35, "devices": 8}
    }
  ]
}
```

Valid statuses are `pass`, `fail`, `error` and `timeout`. Device count defaults
to one. Use eight for an exclusive eight-device reservation. Device-hours sum
the occupied time across cases. Avoid double-counting shared reservations.
The comparison recommends review only when the candidate passes more cases
without losing ground in any family, increasing errors or timeouts, or exceeding
the p95 latency limit. The defaults are 20 paired cases and 1.25 times baseline
latency, adjustable with `--min-cases` and `--max-slowdown`. These are screening
thresholds. The command runs offline and never
trains, promotes or switches models.
