# Sharing a local inference cluster

Use [inference planning](INFERENCE.md) to preview a workload against these
limits without reserving slots. Existing metrics samples can supply live
engine statistics to the preview.

Use one coordinator and its local SQLite ledger for all cooperating projects.
A slot is the amount of work one model request can occupy. Choose a budget
you have measured on your server. A cluster can manage 1–128 slots. This
does not start a model, change GPU settings or spawn a particular number of
agents. Leave room for clients that bypass FusionOpen.

## Register a worker

Add the following entries under the existing keys in `~/.fusionopen/config.yaml`.
Use the model ID from your own server. Keep any private credential file outside
the checkout. This API worker receives prompts as text and has no filesystem tools.

```yaml
providers:
  private:
    kind: loopback
    base_url: http://127.0.0.1:8000/v1
    # api_key_file: ~/.config/model/key
workers:
  local-review:
    type: api
    provider: private
    model: my-model
    pool: inference
    units: 1
```

The loopback adapter requires a numeric loopback address. It ignores HTTP proxies
and rejects redirects. Its doctor check reads the model list without generation.
Ask and review plans cannot mix a loopback API with other provider types. For
privacy, explicitly select the worker and supply only the material it needs.
A pooled worker stays out of implicit fallback lists and automatic planner
selection. You can name it in rules, schedules, explicit routes and objectives.
An API worker cannot edit code. To account for an existing **local CLI editor**,
give its own worker entry the same `pool` and a conservative `units` value.
CLI tools control their own inference routes, child processes and permissions.
Cap any internal parallelism on the CLI itself. An external planner cannot
reserve slots before a plan exists, so use rules or an unpooled orchestrator.

## Choose limits

```sh
fo cluster set inference --capacity 32 --day 8 --night 16 --interactive 2 --night-start 22 --night-end 7 --reserved 4
fo cluster status
fo run "What risks do you see in this proposed scoring rule?" -w local-review --enqueue --lane batch
fo serve --no-scheduler
```

Use **Network → Set day and overnight limits** to edit a policy. The coordinator
uses its own local clock, including across midnight. End hours are exclusive.
For the example, eight requests may run in the day and sixteen from 22:00 to
07:00. Four of the physical 32 slots are unavailable to FusionOpen. Two slots
within the active limit are protected from background use. With no interactive
jobs, up to six batch requests can run in the day and fourteen overnight.
A zero day or night limit stops admissions in that period.

**Queue** shows occupancy, signal state, available batch slots and wait reasons.
Use `fo queue` to see individual assignments. Through MCP, ask the coordinator
for `cluster_status`, then use `submit_task` with a unique `request_key`, explicit
`workers` and `lane="interactive"` or `lane="batch"`. Reusing a key with a different
lane is an error. Timer submissions and batch objectives choose batch automatically.
Paired workers consume the batch budget of their existing pool.

## Follow live capacity

The default uses manual limits. To require a fresh report, include
`--ttl 75` when setting the policy. Updating it invalidates the previous
report. Publish periodically from one trusted source on the coordinator,
for example every 20 seconds using your existing service timer.

```sh
fo cluster set inference --capacity 32 --day 8 --night 16 --interactive 2 --ttl 75
fo cluster sample inference --worker local-review
```

The sample verifies that the configured model is listed on the local server.
On a server with vLLM-compatible gauges, append `--metrics` to also read
`/metrics`. Any waiting requests stop new assignments. Running requests
reduce the reported ceiling, conservatively counting our own requests too.
If the model or required gauges are unavailable, the sample reports zero.
A readiness-only sample cannot measure other clients' usage.

Alternatively, have a trusted monitor publish `fo cluster report inference
--available 6` to allow **six total** FusionOpen slots including active jobs.
Use `--available 0` to drain. Set the report to the amount your cluster can
spare after external workloads. The effective limit is the smallest of this
report, the scheduled limit and physical capacity less external reservations.
Stale, missing and future-dated reports stop new assignments. Active tasks
keep their slots when limits shrink. No task is killed or automatically retried.

## Dispatch and evidence

- Interactive work ranks ahead of batch work. Within each lane the dispatcher
  considers priority, then projects with fewer active jobs and the least
  recent dispatch, then submission order. It skips blocked jobs. A continuous
  interactive backlog can delay batch work.
- All workers in a route reserve their configured units together in one
  transaction, including fallback candidates. This can overestimate sequential
  routes. Independent single-worker API answers can share a pool and project.
  CLI workers, multi-worker plans and project edits keep exclusive locks.
  Unpooled assignments retain the ordinary two-job service limit.
- An uncertain assignment holds capacity. Confirm that the original process
  stopped before using `fo queue --confirm-stopped JOB`. The release affects
  future dispatch. There is no automatic replay.
- The rolling-hour figures count completed local queue jobs across projects.
  Verified work requires a passing project check and a successful outcome.
  Answers, untested drafts and failed reviews do not earn verification credit.
  A verified draft may still await human approval. Token totals cover only
  recorded worker calls that report usage. Missing usage is unknown.
- Existing capacity-only pools keep their previous paired-worker behavior.
  A local pooled job waits for a cluster policy. To upgrade, drain the queue,
  back up the home and update the coordinator, relay and MCP server together.
  New tables are additive. Keep remote workers on the same release when possible.
