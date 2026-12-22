# Engineering outcomes

FusionOpen 0.23 connects a registered project to one [quality report](QUALITY.md)
with pinned numerical limits. The owner chooses the experiment. All processing
is local. No learning command calls a model, launches a game, runs a test program,
changes scheduling, updates weights, or promotes a build.

## Link verified history

```sh
fo quality history race
fo learn link demo race REPORT_ID --follow
fo learn recall demo
fo learn recall demo --metric bank_advantage_points
fo research status --project demo
```

Use the report ID from the history command. A link rechecks the artifacts against
the saved fingerprints. The comparison window contains up to 64 indexed builds.
Missing, incompatible and duplicate evidence is excluded. A changed source or
project path invalidates the binding. The summary tracks failures against the
limits and measured regressions between comparable neighbors. A regression is
attributed to a build transition and metric. Finding the code responsible still
requires a controlled test.

With `--follow` the coordinator considers one linked project per minute in the
background. It checks for a newer saved quality scan. Only the same experiment,
matching protocols and limits, overlapping unchanged history, and a checked
latest build can replace the current snapshot. A failed check retains the last
good results for review. Use `fo learn refresh demo` to rescan the registered
evidence explicitly. Relinking accepts a newly chosen history. Use
`fo learn unlink demo` to stop retrieval and following. Historical decisions remain
in the ledger, scoped to their project, experiment and limits.

The owner dashboard and the trusted `research_status` tool show recent changes and
agent scorecards. A configured loopback director on that project can use a bounded
summary of numerical lessons in an already authorized review. Observations linked
to another experiment do not receive it. The learning feature never sends this
context to hosted models.

Sharing is off by default. Add `--share` at link time to include aggregate counts,
course calibration and summary reports in Companion. This additionally requires
an active observer, project research sharing, a shared inference route with a
current study, and a usage grant. No project paths, artifact hashes, worker names,
model names or individual build lessons are sent through this view. Relink without
`--share` to withdraw the aggregate view.

## Compare candidates

For Godot race evidence with a banking floor, each early candidate needs the same
four courses and a paired point difference for each. Pick the course set in advance.
Rotate the courses on later rounds. The first pass ranks the mean without capping
large gains and breaks ties by build number. This sample illustrates the format.

```sh
fo learn screen '[{"build":11,"points":[11000,10500,13000,12400]},{"build":12,"points":[11100,12100,11200,10800]}]' --courses 1 3 5 7
fo learn tournament demo 10 11 12 13 14 --courses 1 3 5 7
```

The screen can request up to three finalists. Its supplied values are unverified
and cannot grant approval. The tournament command is a retrospective replay on
fully measured candidates from the linked report. It reconstructs the screen from
checked course logs, then compares finalists on all eight courses and every pinned
limit. A recommendation must meet every limit, improve at least one pinned metric
and regress on none. The incumbent stays in place if no challenger qualifies.
An owner must still judge gameplay and appearance. The calibration chart measures
historical error against the rounded eight-course mean for every subset of each
size. It cannot establish the selection success rate on unseen candidates.

## Record an independent decision

```sh
fo learn record demo 10 11 local-worker --node-seconds 7200 --decision reject
```

This command writes a real review. Use your actual baseline, candidate, allowed
worker, measured node-seconds and decision. Use `accept` only after independent
review. The owner supplies attribution and total compute cost, including unsuccessful
attempts, without double counting shared time. For example, four nodes for 30 minutes
consume 7,200 node-seconds. The tool rechecks both artifacts. A candidate can be
recorded once under that contract. Rejection is allowed even for passing metrics.
Acceptance requires a strict improvement with no pinned regression and all limits
satisfied. Distinct worker configurations have separate scorecards.

Accepted improvements per node-hour = 3,600 × accepted candidates / total recorded
node-seconds. Missing cost or review coverage leaves this unknown. The rate covers
recorded work only. Compare like workloads with similar coverage. No credit is
inferred from token totals, replies or unverified claims.

The morning observer seals a separate summary for eligible linked projects at
the usual report time. It groups decisions by their recording time during the
Eastern observation window, shows reviewed work and cost, and includes a snapshot
of the linked evidence. A link created after the window never backfills it.

## Build a local evaluator dataset

```sh
fo learn dataset demo > evaluation.json
```

Keep this file private and outside source control. The export rechecks all
comparable artifacts first. It includes pinned metric definitions, values,
failure labels, build numbers and a chronological two-thirds / one-third split.
Labels derive from the threshold rules. They are suitable for testing a reviewer
against a deterministic reference. They cannot establish human preference,
correct authorship, visual quality or independent generalization. A one-class
export is flagged. Collect matched positive and negative examples before considering
a separate tuning experiment. No automatic training is provided.
