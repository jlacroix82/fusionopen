# Research observations

Use the **Research** tab in the coordinator's Companion panel or `fo research status`
to answer three questions. Which experiments look promising? Is a separate group of
four workers available? Would the proposal finish before the restore deadline?

This release observes and simulates. It cannot dispatch research jobs, split a
serving group, claim a physical lease, pause other queues, change the lab controller,
start downloads, promote models or allocate an RTX card. A reservation records a
hypothetical cost in FusionOpen's ledger. It provides no right to use any hardware.
The independent lab watchdog remains responsible for live cancellation and recovery.

## Recorded timing in 0.23

Open **Research → Compare** and choose **Recorded claims**. This preserves the offset
of each claim from the first claim, rounded to milliseconds. No job starts before
its offset. The launch order and recorded durations stay fixed. Check the same
policy under **All jobs ready at once** to see the effect of removing those offsets.
Claims already include scheduling delays. The evidence cannot establish when the
requests were first ready, how the engine would have responded to a different
policy, or what a live user would experience.

The burst pick still comes from the first two thirds of ordered waves. A proposal
needs support on the later burst waves and on both recorded groups to reach review.
The recorded comparison adds arrivals at 45, 90 and 120 seconds to check the middle
and tail of busy batches. An early wait of zero leaves no reduction to demonstrate.
Each split shows statistics for full waves only in the launch comparison.

A followed 0.22 study upgrades on its next successful check of the original prefix.
Older single imports keep their original assumptions until explicitly reimported.
Verification of either version uses its own method.

### Adaptive admission simulation

Optional Swarm `h` samples have seven numeric fields in this order. Elapsed seconds,
worker count, engine running, engine waiting, rolling decode rate, cumulative decode
count and cache percentage. Invalid or absent samples disable this comparison for
the affected wave. The simulator uses the recorded sample clock and assumes no
admission between samples. The two simulated policies share the same running count,
claim offsets, queue, cache and service durations. Each pauses while any request
waits or cache occupancy reaches 92%. Both limit new starts by engine headroom and
free simulated slots. The reference releases all eligible work up to that limit.
The adaptive alternative starts at one, doubles its allowance after a clear sample,
and resets it after congestion, a gap over 2.5 seconds, cache at 85%, or a rate
drop greater than 25%. This tests a conservative hypothesis offline.

Only pairs that can launch all jobs by the last sample count toward modeled
throughput and p95 peak starts per sample. The view reports coverage and incomplete
pairs. Fixed historical readings can bias this estimate. A waiting request during
a long gap indicates overlap and does not prove the cause. See [engineering
outcomes](LEARNING.md) for the independent quality checks.

## Offline studies in 0.22

The research observer and the offline study can run independently. Both work
without model calls. A study uses a completed local [Swarm export](INFERENCE.md).
Inspect an archive before saving it. Importing replaces the active replay.

```sh
fo inference replay ./swarm.json --slots 128
fo inference import demo local-worker ./swarm.json --slots 128 --follow
fo research findings demo
fo research verify demo ./swarm.json
fo research status --project demo
fo research unfollow demo
```

Choose an allowed, pooled loopback API worker. Use a trusted file in a private
directory. Without `--follow`, imports are one-time. Following pins the local path,
worker configuration and project. The coordinator checks one source each minute,
starting with the least recently checked. It parses changed files in a background
thread. Every prior wave must still match in order and content, and every new wave
must be complete. Incomplete files, changed history or a different route leave
the last good evidence intact. Check **Routes and coverage** for refresh status.
An explicit fresh import is required to accept rewritten history. Unfollowing
stops checks and preserves results. Clearing inference removes saved studies too.

The ledger keeps up to eight distinct aggregate studies per project and the current
wave summary. The private source record includes its path, file metadata and a
fingerprint. Raw prompts, per-job records and scripts stay out of the ledger.
Verification recomputes the saved measurements, including millisecond durations,
without updating the ledger. It checks reproducibility, not the truth of a worker's
original claims. Imports from before 0.22 need the original export for comparisons.

### Interpret the experiment

**Companion → Research** shows current monitoring alongside archived evidence.
A shared study requires both research sharing and inference sharing on the same
project, an unchanged route and a usage grant. Only the coordinator owner sees
wave labels in inference plans, study fingerprints and earlier imports. The
trusted `research_status` tool accepts an optional project and returns selected
comparisons. The browser and `fo research findings` include the full grid.

- The chart groups adjacent waves into at most 32 intervals. Heights show the
  nearest-rank p95 of answered request durations. Gold indicates failures.
  A request can represent a retry. An answer alone does not establish quality.
- Traffic groups are derived from the recorded launch mode. Unknown sources
  are grouped together. Decode counts are the sum of available counters,
  which may include unrelated work. Peak gauges and batch sizes are separate.
- With at least 12 waves, the first two thirds are used for calibration and
  the remainder for a retrospective check. Only ordered, non-overlapping
  `window` and `last` timestamps support a selection. Multiple sources with
  enough evidence receive their own split. A retrospective check cannot
  substitute for a new live trial.

### Compare launch policies

Full waves have at least as many jobs as the chosen slot limit. Keep the recorded
service durations and start order, make all jobs ready at zero and compare with
immediate dispatch. A heap simulation and an independent sorted-event check must
agree on every start. At 128 slots the grid has 24 alternatives.

| Family | Settings |
| --- | --- |
| Permanent reservation | Keep 1, 2, 4 or 8 slots free throughout each wave |
| Pacing | Space batch starts by 5, 10, 20 or 50 ms |
| Temporary reservation | Keep two slots free for 3, 7, 12 or 20 seconds with 0, 10, 20 or 50 ms spacing |

For each wave, two one-second priority requests arrive together in separate
scenarios at 1, 5, 10, 30 and 60 seconds. Existing jobs finish normally.
Wait is the p95 delay to the second probe start. It is not measured first-token
latency. The throughput comparison uses the ratio of summed batch-only makespans.
The probes have no effect on that separate cost estimate. Peak starts are the
p95 across waves of the maximum number of starts in a rolling second.

Calibration requires eight full waves and a later check requires four. A policy
must reduce peak starts by at least 20% and one-second wait by at least 25%.
Five-second wait cannot increase. Later waits, batch p95 and aggregate throughput
must stay within 5% of the baseline or improve. Among eligible alternatives,
prefer the smallest sum of probe waits, then the lowest throughput cost.
The later check evaluates that same choice without selecting a replacement.

The timeout analysis tries nine deadlines from 30 to 720 seconds. It chooses
the shortest that would discard at most 0.1% of answers and avoid at least
5% of failed request time. Durations overlap, so the time is a sum across
requests, not elapsed wall time or node-hours. A missing failure sample
cannot confirm the proposal. No finding changes scheduling, timeouts or leases.

## Opt in on the coordinator

The observer is off by default. Create `research.json` in the owner's
`FUSIONOPEN_HOME` (normally `~/.fusionopen`). Use the exact node identities from
the inventory and the actual systemd user services. Keep this file private.

```json
{
  "mode": "observe",
  "production_unit": "serving.service",
  "watchdog_unit": "lab-watchdog.service",
  "protected": ["a1", "a2", "a3", "a4", "b1", "b2", "b3", "b4"]
}
```

Start with **all production nodes protected**. A serving TP8 always blocks a
hypothetical TP4 reservation, even if an older inventory describes two TP4 groups.
Never reduce the protected list to work around a hold. Inference slots do not
establish idle hardware. Actively serving four workers requires an exact match
to one complete inventory group plus independent health evidence for both groups.

The running coordinator checks once per minute. `fo research observe` takes a
single sample. `fo research status` and the trusted MCP tool `research_status`
read the last sample without contacting workers. Observations expire after three
minutes. Static hardware profiles have no expiry. Remove the opt-in file to stop
sampling. Existing records stay in the local ledger.

### Local adapter contract

The Linux bridge checks only the two configured units with `systemctl --user
is-active` and reads these local files under `~/.local/share/advance-local-ai/`.

- `inventory.json` provides commissioned, disjoint groups A and B of four nodes
  each, model IDs, restore recipes, an independent head and commissioning evidence.
- `lab.sqlite` supplies the controller mode, generation, block flag and job states
  through a read-only connection. Any unfinished job, unknown state or recovery
  blocks admission.
- `policy.json` supplies the lab limits. Stricter limits win. The observer rejects
  schedule conflicts, automatic promotion and automatic 5090 allocation.
- `queue.json` supplies candidate IDs and integer scores from `score.total`.
  Free text, commands, estimated costs and URLs stay in the lab. Screening alone
  never creates a costed proposal.

A separate, trusted monitor must supply `research-health.json` in
`FUSIONOPEN_HOME` for a four-node production configuration. The observer never
polls nodes or manufactures this data. The file must contain a Unix timestamp
`observed` no more than 120 seconds old, the controller's integer `generation`,
`restorable` set to true and a `nodes` map containing all eight inventory IDs.
Each node needs `healthy` set to true, an `owner` matching its role
(`production` or `free`), at least 8 `free_gib` and at least 15 `disk_percent`
free or the stricter configured minimum. Missing evidence suspends simulation.
A running service alone cannot establish health.

## Test a hypothesis on paper

```sh
fo research propose recovery-v1 --hypothesis "Recovery stays within the reserved window" --metric "Restore time under 60 minutes" --minutes 30 --download-gib 0 --score 95
fo research show recovery-v1
fo research status
fo research withdraw recovery-v1
```

The owner can keep up to 20 waiting proposals. Reusing an ID with identical terms
is idempotent. Use a new ID for a revision or retry. Hypotheses and metrics are
available through the local `show` command. Use no secrets. The highest scoring
proposal that fits gets one simulated reservation. All limits are enforced in a
single ledger write transaction.

| Limit | Default |
| --- | --- |
| Eastern local time | 16:00 to 08:00, finish by 07:00 |
| Recovery reserve | At least 60 minutes |
| Concurrent work | One four-node group for up to 180 minutes |
| Total per night | 32 node-hours, 40 GiB of downloads |
| Download per proposal | 20 GiB |

Times follow America/New_York across daylight saving changes. Compute is charged
by elapsed minutes. A change of ownership, controller generation, watchdog status,
health or available budget can suspend a reservation. Withdrawn and interrupted
reservations retain their full planned cost. Neither consumption nor a successful
experiment is inferred from an expired simulation.

## Review the morning report

At or after 08:10 Eastern the coordinator seals one report per observed night.
A late start, an early stop or any monitoring gap over three minutes makes the
report partial. Nights with holds are visible but cannot qualify. Missing nights
are never synthesized. The dashboard shows the latest seven reports and counts
distinct complete, hold-free nights. Three qualifying nights are evidence for
an attended review. There is no automatic transition to live operation.

To show fleet-wide counts, fixed hold reasons, budget and reports to the usage
readers of **one** registered project, run `fo research share PROJECT`.
This includes Companion browser and MCP readers with the usage scope. Private
IDs, hypotheses, worker addresses and reservation history stay on the coordinator.
Changing the bound project path invalidates sharing. Run `fo research unshare`
to remove this view without revoking other Companion access.
