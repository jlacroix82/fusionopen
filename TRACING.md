# Execution traces and agent evaluation

FusionOpen 0.25 records structured events for new runs on registered projects.
The preceding 0.24.1 patch packages the Git, executable lookup and dashboard fixes
from #33. Upgrade in place with the normal installer. The ledger adds two tables,
indexes and a trigger for run state changes. Existing decisions stay in place.

## Review an execution

Open **Traces** on the owner dashboard, choose a project and select a run under
**Recent runs**. The most recent run opens first. Use **Stop at event** to inspect
the state at that step. Try a time or token limit and require a passing check.
The replay shows which limits would hold the run at that point. Apply limits
again to compare with a different budget. Refresh to read new events.

The CLI prints JSON. Substitute a registered project and IDs from the report.

```sh
fo trace report demo --limit 30
fo trace replay demo RUN
fo trace replay demo RUN --step 2 --max-tokens 8000 --max-ms 60000 --require-check
fo trace replay demo NEWER_RUN --baseline OLDER_RUN
fo trace dataset demo --limit 100
fo trace dataset demo --limit 100 --jsonl > evaluation.jsonl
```

Hermes and other owner MCP clients can call `trace_report` and `trace_replay`.
Export is available in the dashboard and CLI. The dashboard uses the latest 30
runs for both report and export. CLI limits range from 1 to 100 runs. These
features do not add permissions to Companion.

## How to read the timeline

- Calls have a run-local number. A result, edit or candidate check can refer back
  to that number even when parallel workers finish in a different order.
  The initial event shows the planned workers. A call shows the configured route.
  A provider may choose a different serving model behind an alias.
- Timing starts at run creation. Queue time is separate. Call durations use a
  monotonic clock. Execution time stops at the first recorded exit from running.
  Later owner decisions still appear at their actual offsets. For an in-progress
  run, the last event is the latest measured point.
- Usage comes from the adapter. When a total is absent, both input and output
  counts are needed to derive it. Cached input is a subset. The dashboard reports
  partial totals with coverage. A token limit holds on missing usage.
  Tool and denied-permission counters cover events reported by the adapter.
- Prompt bytes are measured in UTF-8. Repeated bytes flag exact duplicate text
  within one run, excluding image calls. Check whether repeated context is
  intentional, especially in fanout. This metric cannot establish token savings.
- A check belongs to a candidate, milestone or integration phase. A missing check
  is unknown. A fanout winner's test takes precedence over completion order.
  A failed integration check cannot be overridden by a later quality pass.
  Policy, review and final state remain distinct. A passing test can accompany
  a blocked branch. The simulated limits never grant approval or change routing.
- Replay folds an ordered prefix of recorded facts. It never reissues a prompt,
  runs project commands, retries work or predicts a different model's answer.
  The fingerprint covers the reconstructed evidence, excluding simulated limits
  and comparison options. It supports repeatability checks on an unchanged
  ledger. It is not a signature or proof against edits to the database.
- Pre-upgrade jobs are **historical** when the original project name and
  registered directory still match. They use saved attempts and checks, have
  incomplete timing and cannot earn attributed test passes. Older direct runs
  without a checkout binding are omitted. New traces are bound to the project
  name and resolved path. Replay refuses incomplete or oversized event lists
  above 4,096 events rather than silently returning a truncated result.

## Compare agents and build evaluation data

**Agent evaluation** groups observed calls by worker, configured model, provider
and role. Check sample counts first. Call success measures the adapter result.
The pass rate uses only directly attributed project checks on isolated edits.
Reviewers and selectors receive no credit for the editor's test. Timeouts,
rate limits, failed checks, missing edits, review and policy failures have
separate categories. The same run can have several failure events.

The report compares a completed run with the nearest earlier completed match
in the selected window. Matching requires the same project binding, task text,
pattern, effort, isolation and configured check. Deltas are newer minus older.
A regression means an observed pass became an observed failure. Unknowns cannot
produce a regression. Code, hardware, load and dependencies can still differ.
Inspect those differences before drawing conclusions about the agents.

**Download JSONL** exports a small calibration dataset. Each row contains a
local group number, a train or holdout split, a pass or fail label and numeric
or boolean measurements. Missing values stay null. A label describes what the
configured project check returned for that candidate. A changed test suite or a
weak check can invalidate the conclusion. Review the checks independently
before using the examples to evaluate a model.

The export excludes historical, unfinished, interrupted, blocked and in-place
runs, calls with incomplete results and checks without a direct assignment.
Examples for a matching task stay together within one export. Groups are
numbered in first-seen order. Roughly the last fifth are held out when there
are at least two groups. A single group has no holdout. Group numbers can
change between exports, so regenerate a single window instead of concatenating
overlapping downloads. Collect both classes and multiple groups before
estimating quality. No training, deployment or routing change happens on export.

## Data boundaries

The additional trace tables contain timing, route names, roles, counts, states,
check outcomes, revision IDs and internal comparison hashes. They omit task
text, prompts, responses, images, command arguments, paths, patches and test
logs. The original private ledger and audit log have separate contents and may
contain sensitive text. Protect the coordinator directory and its backups.
Traces persist with the ledger. The report window limits reads, not retention.
