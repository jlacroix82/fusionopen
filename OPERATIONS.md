# FusionOpen 0.12 · Operating a distributed team

Keep the coordinator database on local disk. Stop active jobs, back up the home
directory, and update the coordinator and relay together. Update workers before
using new roles. Existing projects, reviews and credentials remain in place.
Version 0.10 adds [proposal rounds and checkpoints](CONTINUITY.md) with
additive tables. Finish or close proposal rounds and resolve outstanding claims
before downgrading. Earlier runners cannot interpret proposal jobs.
Version 0.9 adds [Studio](STUDIO.md) boards, items, assignments and events.
No board or worker starts during migration. Keep older dispatchers stopped,
including while a board has paused or uncertain work. Version 0.8 added the
experiment registry and review sources on first access.
Registration is optional. See [Experiment evidence](EVIDENCE.md). Drain all assignments
before a downgrade. Earlier coordinators cannot enforce director decisions.
Never share a ledger between active dispatchers of different versions. Review
[the pairing guide](TEAMS.md) for HTTPS setup, credential handling and recovery.

## Connect a device through Jarvis

Ask your MCP lead to use `onboard_device` and ask one question at a time. It can
choose a project, explain roles, generate the pinned command and look up an
enrollment by ID. The same guidance is available from the terminal.

```sh
fo onboard
fo onboard --project game
fo onboard --project game --role sync-check
```

Run the returned command on the worker. Send only the device ID back to your
lead. Enter the short verification code directly in **Network** or through
`fo team approve DEVICE_ID`. The owner must approve enrollment and release work.
Choose a different profile for each worker on a machine. Use a supervised
service running `fo runner --profile NAME` for continuous polling.

| Offer | What the worker receives | What it does |
|---|---|---|
| probe | Request identifiers and brief | Returns a connection receipt |
| check | Request and pinned revision | Checks a matching local HEAD |
| sync-check | One approved Git snapshot and optional file | Checks a fresh checkout, optionally returns one file |
| hermes | Brief and any attached note | Asks the local Hermes CLI for a review |
| Custom | Brief and any attached note | Calls an operator-configured JSON adapter |

### Native Hermes review

Install and sign in to Hermes on the worker. Use `fo onboard --project game
--role hermes --model MODEL_ID`. The generated join command advertises that
model. Add `--provider NAME` on the worker if its profile needs an explicit
provider. Multiple `--model` selections are supported. Request a specific model
in the draft to disambiguate. The worker uses its first sorted model otherwise.

The built-in review path uses `hermes chat --query-file -`, one turn, the
`todo` toolset and a 240-second Hermes budget. Choose a compatible CLI and a
dedicated, restricted account. The account's provider and profile may retain
input, use quota or incur charges. The CLI is not a sandbox. A reply beginning
with `QUESTION:` returns to the owner for clarification. A follow-up replays
the request, question and answer in a fresh process. No direct messaging
integration or file-editing privileges are required for this role.

## Run an unmerged commit on another machine

Register a trusted Git project and its local test command on the worker, using
the coordinator's project name. For example, run `fo project add ./game --name
game --test "python -m pytest -q"`. The worker uses this command even if the
coordinator uses a different one. Run the `sync-check` enrollment from the first
section. Once approved, try a connection probe first.

On the coordinator, choose **Inbox → New handoff**, select `sync-check`, the
device and a ready run or saved checkpoint. Inspect the full commit ID and
recipient before release. The CLI equivalents are below.

```sh
fo team draft game sync-check "Test the controller change" "Return exit status and commit" --target DEVICE_ID --run-id RUN_ID
fo team show REQUEST_ID
fo team release REQUEST_ID
fo team show REQUEST_ID
fo team accept REQUEST_ID
```

Without a run ID, a Git draft pins HEAD at creation. Release packs the selected
commit with its trees and blobs. It excludes parent history, untracked files,
credentials in Git configuration and unrelated refs. Everything tracked in the
selected snapshot is shared, including any secrets committed under ordinary
filenames. Inspect the content first. Common sensitive filenames, submodules,
symlinks, source over 256 MiB and snapshots above 100,000 objects are rejected.
LFS pointer files remain pointers. A targetless release allows any matching
approved device, including future enrollments.

The worker verifies SHA-256, checks out the exact SHA in a disposable shallow
repository, and runs its local command. Test code can execute with the worker
account's privileges. Use a trusted revision and a restricted host. The primary
checkout and branches stay untouched. A failed check stops at the owner inbox.
Reviewing results does not merge the candidate.

## Store assets, builds and checkpoints

The default store is `~/.fusionopen/artifacts` on the coordinator. The ledger
holds the manifest and references. Use a single file or archive per import.
The library on **Briefing** includes verified downloads. MCP lists metadata.

```sh
fo artifact add game ./art.zip --kind asset
fo artifact add game ./weights.bin --kind checkpoint
fo artifact list --project game
fo artifact verify FILE_ID
fo artifact export FILE_ID ./new-copy.zip
fo artifact status
```

For a build job, add `--asset FILE_ID --return-mb 128` to a `sync-check` draft.
The two flags are independently optional. Positive return budgets require a
nonempty result file of at most that many MiB (maximum 4096). The worker
command reads the optional input at `FO_ASSET`, sees the exact commit in
`FO_REVISION`, and writes its single result to `FO_OUTPUT`. Missing inputs or
outputs have empty paths. Choose an output filename at join with
`--output-name game.zip`, default `result.bin`. The server verifies the upload,
records its originating request, turn and revision, and checks the artifact
before accepting success. Neither end unpacks files automatically.

To move storage, pause new work, let active transfers finish and mount a private
share at an existing empty directory. Use `fo artifact migrate /mnt/share/fo`.
The coordinator copies and verifies each distinct digest, refuses a switch if
work or inventory changed, then records the new location and volume marker.
The original files remain available for backup. If the configured volume
disappears, new transfers fail closed. After a failed copy use a clean destination
on retry. Keep the marker and back up the ledger and object store together.
Objects remain until managed by the operator. Monitor free space.

## Schedule scarce resources

For [day and overnight limits](CLUSTERS.md), configure a cluster policy.
Use **Network → Shared capacity** or `fo pool spark 8 --reserved 8` to mark
eight units occupied externally. When the external job is confirmed finished,
update it with `fo pool spark 8 --reserved 0`. Pair a trusted controller for
that pool with `--pool spark --gpus 8 --ram-gb 900 --model MODEL_ID`. The
controller can advertise a locally configured `benchmark` adapter.

```sh
fo team draft game benchmark "Run the approved benchmark" "Return test results" --pool spark --units 8 --gpus 8 --ram-gb 512 --model MODEL_ID
```

The scheduler requires a matching project, capability, optional target, model,
minimum RAM and GPUs. Capacity is reserved atomically at claim. A pooled device
requires matching pool and units for all work except connectivity probes.
A launched turn with an expired lease holds its units until the owner reconciles
it. Capacity comes from explicit declarations. FusionOpen cannot detect external
GPU use or control the hardware scheduler. Connect one controller to the real
cluster scheduler and keep external reservations current.

## Allow a bounded overnight batch

Start with a registered Git project, a passing test command, an enabled CLI
editor and a trusted API planner. Draft a batch with room for generated steps.

```sh
fo objective create -p game --goal "Improve keyboard support" --criteria "Keyboard-only use passes tests" --step "Cover the reset key in tests" --lead EDITOR --planner PLANNER --mode batch --budget 3
fo objective start OBJECTIVE_ID --extra-steps 2 --minutes 120 --followup-file tests/input.gd --followup-file tests/smoke.gd
```

The owner can also choose **Allow continuation** on a new eligible draft and
enter one file per line. These paths apply only to generated steps. Use exact,
case-sensitive project-relative paths with forward slashes. List at most 100.
Wildcards, duplicate paths, traversal and protected files are rejected.
**Upgrade note** — 0.4 start commands with `--extra-steps` now need at least
one `--followup-file`. An old queued follow-up with no approval stops at the
last verified checkpoint. Ordinary starts and post-merge proposals are unchanged.

The API planner receives the goal, criteria, verified milestone titles and
permitted paths. It must return a subset for each step, for example
`{"step":"Cover held keys","files":["tests/input.gd"]}`, or `{"step":null}`.
Missing or unapproved declarations stop the batch before another editor runs.
FusionOpen checks each commit against the verified parent before running the
project test. An edit can modify a regular file or add a regular non-executable
file. Deletions, renames, merge commits, links, permission changes and edits to
other paths are held. The same checks apply to repair and rescue attempts.
The previous passing branch returns to review if an optional edit fails.

Inspect the run for the approved and observed paths. The handoff and morning
briefing show why continuation stopped. Always review the diff and the tests.
These checks govern Git evidence. A CLI can still read files, edit its scratch
directory, change the meaning of an allowed test or use its account privileges.
Run trusted tools under a restricted account. The same applies to project tests.
A batch permits up to ten additional steps inside the existing total budget.
The 1–1440 minute window blocks new dispatch after the deadline. Active work
may finish. Step and time limits do not enforce provider spending limits.

Passing steps feed the next isolated checkout. A failed check, changed policy,
repeated suggestion, empty plan or exhausted limit stops continuation. A
verified candidate waits for human review. This mode replaces the usual
post-merge planner suggestion. Use `fo queue --pause` to block new assignments
and `fo queue --resume` to restore dispatch. Ordinary Start retains 0.3 behavior.

## Verify a correction

When a reviewer finds a problem, inspect the pending run and prepare one
local commit whose only parent is its tested revision. Leave the reviewed
branch and main checkout intact. Ensure the new commit exists in the same
repository. Inspect it before authorizing execution of the project test.
Choose **Verify correction** on the objective or use the owner CLI.

```sh
fo objective correct OBJECTIVE_ID --run-id REVIEW_RUN_ID --revision FULL_COMMIT_ID --allow-file main.gd --allow-file tests/smoke.gd
fo objective handoff OBJECTIVE_ID
```

The coordinator verifies the exact commit, file limits, project checks and
configured reviewer in isolation. It calls neither the editor nor the planner.
A passing correction replaces the review candidate, keeping the earlier
checkpoint and evidence. A failure or cancellation restores the earlier review.
Only a separate owner decision can merge the tested revision. Peer reports
are bound to the revision they inspected. Request fresh feedback on the new run.

## Read the morning briefing

Open **Briefing** or ask Jarvis for `morning_briefing`. `fo brief` summarizes
the last 24 hours, and `fo brief --hours 48` widens the window. The coordinator
saves one daily snapshot at the first check at or after 07:00 local time.
Use `fo brief --latest` or `latest_daily=true` to read it. Delivery is local
and on demand. No unsolicited Telegram messages are sent.

Costs are estimates. Set a top-level mapping such as
`cost_per_attempt_usd: {local: 0, reviewer: 0.03}` in config.yaml only when
you have suitable rates. Missing rates are reported separately. Remote provider
charges remain unknown. Reports exclude raw prompts, tokens and test logs.
