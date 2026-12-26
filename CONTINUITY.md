# Studio 0.12 · Local proposals and project handoffs

See [adaptive rounds and independent test editors](COLLABORATION.md) in 0.26.
Review [optional integrations](SETTINGS.md) before using graphics and media tools.

## Plan without starting work

Create a draft with [Studio](STUDIO.md) and add its items. Pick an enabled,
project-approved API worker on a named pool with a loopback provider. Make
sure the local endpoint itself routes only where you intend. The default
plan prepares four briefs per item covering a small change, an ambitious
alternative, a performance risk and a regression test.

```sh
fo studio prepare BOARD reader --minutes 90
fo studio show BOARD
```

Preparation reads the accepted Git commit and records input hashes on the
coordinator. It creates zero jobs and does not contact the model. For custom
assignments use `--file briefs.csv`. Each row needs `board`, `revision` (full
Git ID), `studio_item`, `subject`, `role` and `assignment`. Optional fields
are `slot` (consecutive from 1), `design_question`, `acceptance_check`,
`source_frame_zero_based`, `cue_in_clip_seconds`, `district` and `distance_m`.
The Studio item determines the exact files. Include only reviewed text files
with no secrets. Each item may have up to 240 KB of committed source. The
model's context window still applies. Re-preparing replaces an unlaunched draft.

## Dispatch and review

```sh
fo studio launch BOARD
fo studio hold BOARD
fo studio launch BOARD
```

Only **Launch proposals** dispatches this round. The second launch above
resumes the paused queue against its original deadline. Claimed jobs may
finish. The coordinator enforces global pause, pool ceilings, interactive
reserves, cooldowns, stale capacity and outstanding claims. Up to 128 briefs
can be queued. Simultaneous execution depends on available capacity.
An uncertain assignment holds its reservation until the worker returns or
an operator confirms it has stopped. Use `fo studio close BOARD` on a draft
or paused round to cancel outstanding queued briefs after claims resolve.

Each model request carries the same instructions and project facts first,
then the item's approved source, then the individual task and slot. Models
get no tools. The dashboard shows reported input, cached input (part of
input), output, elapsed request times and returned proposals. Partial counts
are labeled. Prefix equality alone never counts as a cache hit. Timing covers
the request through completion, excluding queue time. The loopback route
does not require a Codex shell or a Hermes prompt change.

Once the round reaches review, inspect the suggestions and pick up to four
per item. A proposal has no authority to change files, grant permissions
or claim verification. Hermes can read the summary with `studio_board` and
page through `studio_proposals` using `after_slot` and an optional item ID.

```sh
fo studio keep BOARD 2
fo studio drop BOARD 2
fo studio keep BOARD 3
fo studio start BOARD
```

The last command authorizes the normal edit and integration stage with its
own worker routes and limits. Selected suggestions accompany only their
own item. The independent reviewer and project test still gate integration.
Each board supports one proposal round. Create another draft for another round.

## Compare evidence and preserve a lesson

```sh
fo artifact add game before.mp4 --kind evidence
fo artifact add game after.mp4 --kind evidence
fo studio link BOARD FILE_A "Baseline" BASE_GIT_ID
fo studio link BOARD FILE_B "Candidate" ACCEPTED_GIT_ID
fo studio compare BOARD FILE_A FILE_B "Course 1, replay 92b1, frames 360–1259, chase camera, 720p30"
fo studio judge PAIR after "The exit gate stays legible in spray"
fo studio lesson BOARD JOB "Recheck wake detail at the low camera angle"
```

Studio can display paired PNGs or play two MP4s together (up to 96 MiB
each). Captures come from the owner or a build process. Hashes are rechecked
on access. Confirm the recorded protocol and alignment yourself. File identity
does not establish visual quality or prove which build produced a recording.
A judgment records one owner preference per pair. Both judgments and lessons
create cited memory proposals for separate review in the team inbox. Only
published notes explicitly selected for a future board enter its context.

## Move a checkpoint

```sh
fo studio checkpoint BOARD "Profile wake cost before changing the shader"
fo studio export SAVE ./transfer --include-files
fo studio restore ./transfer MANIFEST_SHA256 ./recovered
fo studio restore ./transfer MANIFEST_SHA256 ./private.git --bare
```

Use a new destination each time. A checkpoint contains the accepted Git
commit and its full tracked tree, a board snapshot with the 100 most recent
events, memory, proposal results, linked artifact digests and next action.
Review what is tracked before exporting. The Git pack omits history, untracked
files, remotes and working edits. The normal 256 MiB source and file-type
limits apply. Keep movies, builds and weights in the artifact store. Without
`--include-files`, missing files are reported by ID at restore time.

Transfer the completed directory privately and verify the manifest digest
against a trusted copy from the coordinator. Restore checks the pack, supplied
files and exact Git revision. It creates a detached checkout or a bare local
repository with a shallow main branch and no remotes. For an existing trusted
SSH host, a bare snapshot can be cloned from its private path. No SSH service,
network share, recurring sync or GitHub mirror is configured. Each restore
is independent, so divergent work survives. Reconcile task branches through
review and keep independent backups on another device.

The handoff is advisory. On reconnect, check active ownership and the current
tip with the original coordinator. Recovery does not copy SQLite state, start
services, restore leases, approve work or grant publication rights.
