# Technical director

A director objective starts with a goal and a testable definition of success. A
model ranks up to three possible milestones. The coordinator assigns only the
first one. After each verified change the director compares the evidence with
recent results and chooses what to do next. The other options remain in the
decision history. No project merges automatically in this mode.

## Start from the dashboard

Register a Git project with a working test command. Run `fo serve --no-scheduler`
and open [Objectives](http://127.0.0.1:8765). Choose **New objective**, describe
the outcome, and select **Technical director** as the approval policy. Choose
a CLI editor, a distinct director, and optionally a rescue worker and reviewer.
Use an API worker or a CLI with a read-only print command as director. Check
the actual command, provider and model before approving any work.

Save the draft, then choose **Set limits & start**. Enter exact repository paths,
one per line. All edits, including the first, must stay within that list.
Set a dispatch window of 1–1,440 minutes and a budget of 1–10 milestones.
The check runs in a separate worktree after every allowed edit. A selected
reviewer must also return LGTM. Review the final diff and checks before merging.

## Run from a terminal

Replace the project, worker names, test and file paths with your own.

```sh
fo project add ./game --name game --test "python tests/drive.py"
fo objective create --mode director -p game --goal "Improve first-lap handling" --criteria "Complete all eight courses with fewer missed gates, keeping the median frame time under 18 ms" --lead editor --planner local-review --budget 3 --key handling-1
fo objective start <id> --minutes 90 --followup-file game/steering.gd --followup-file game/course.gd
fo objective decisions <id>
fo objective handoff <id>
```

Keep one coordinator running. The dashboard already runs one. For a headless
installation use `fo coordinator`. The first planning job claims the director.
Each editing job reserves the full route, including the director, through the
[batch lane](CLUSTERS.md). Both honor pause, cooling workers and pool limits.
A budget of three allows at most four director calls plus editing, rescue and
review calls. It is not a token or cost limit. The model cannot raise the
budget, change workers, edit the test command or add new paths to its grant.

## Give the director evidence

The director receives the goal, criteria, allowed paths, completed tasks,
revision, changed file names, pass status and up to two recent decisions with
their evidence. To add measurements, print one line near the end of the check
within its last 3,000 characters. For example, a Python check can emit

```python
print('FO_EVIDENCE {"missed_gates":2,"frame_ms":17.2,"courses_completed":8}')
```

Use 1–32 short fields with finite numbers, booleans or short strings. Exclude
secrets. Missing measurements leave only the pass and file evidence. Malformed
records stop further assignments. The director receives no raw test transcript
or source diff from FusionOpen. The check transcript remains in the local ledger.
Workers may use remote providers. Check CLI permissions, model flags and local
server routing. Git checks constrain the resulting commits. They do not
sandbox the account running the editor, model CLI or tests.

For optional visual criticism, choose a vision-capable API worker on a provider
of kind `loopback`, then enable **Require visual review** or add `--visual` to
`objective start`. The check must write a fresh PNG to the temporary path in
`FUSIONOPEN_FRAME` (up to 2 MiB and 4,096 pixels per side). The image is sent to
that local endpoint and its SHA-256 is logged. A missing frame, unsupported
model response or malformed decision prevents another edit. Inspect the
assessment yourself. A successful response cannot prove a server used the image.

## Observe an existing build

For a saved experiment with raw measurements, use [evidence evaluation](EVIDENCE.md)
to check the inputs, record the comparison and score the director's numeric
claims. The simpler workflow below accepts a caller's summary. In either case
`checked: false` means the observation ran no project test of its own. It says
nothing about tests performed by the build producer.

Create a separate director draft as above. Instead of starting an editing
session, pipe a small JSON object to `observe`. Include a build identifier.
The registered project provides the route and planning scope. The measurements
are supplied by the caller and are not independently verified. The coordinator
uses the project HEAD as context and never checks out or executes the build.

```sh
echo '{"build":"preview-8","frame_ms":17.2,"missed_gates":2}' | fo objective observe <id> --followup-file game/steering.gd
fo objective decisions <id>
```

This creates one advisory review. No editor, project check, merge or follow-up
runs. Use a new draft for a new observation or to authorize implementation.

## Review, stop and recover

- **Continue** selects one new milestone and its expected result. Alternatives
  can change after the next check. Repeated tasks and invalid scopes stop work.
- **Finish** or **hold** ends dispatch. Any passing candidate remains available
  for a human decision. An empty opening plan requires attention.
- **Reject** holds a regression and restores the previous passing checkpoint
  when available. A failed edit, project check or independent review also stops
  the batch. Inspect the preserved worktree and transition history.
- Use `fo objective pause <id>` to block new claims. An active edit can finish.
  A pause or deadline encountered during review ends the current grant.
  Cancel pending work with `fo queue --cancel <job>`. No automatic replay.
- Use **Handoff**, **Briefing** or `fo objective decisions <id>` to compare
  assessments, alternatives, check results and actual assignments. Merge with
  `fo accept <job>` after checking the final branch. A completed director
  objective needs a fresh draft for another grant.

Hermes can use `draft_director` with a stable request key, `director_report`,
`objective_handoff` and `morning_briefing` over MCP. Drafts do not start jobs.
The local owner sets limits through the dashboard or CLI. Hermes can disconnect
after the coordinator starts. The configured director worker makes the decisions.
