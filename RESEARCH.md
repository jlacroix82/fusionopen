# Research observations in 0.21

Use the **Research** tab in the coordinator's Companion panel or `fo research status`
to answer three questions. Which experiments look promising? Is a separate group of
four workers available? Would the proposal finish before the restore deadline?

This release observes and simulates. It cannot dispatch research jobs, split a
serving group, claim a physical lease, pause other queues, change the lab controller,
start downloads, promote models or allocate an RTX card. A reservation records a
hypothetical cost in FusionOpen's ledger. It provides no right to use any hardware.
The independent lab watchdog remains responsible for live cancellation and recovery.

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
