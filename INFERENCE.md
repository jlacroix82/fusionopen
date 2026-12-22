# Predictive inference in 0.17

Use **Companion → Inference** on the coordinator to preview a batch of text
requests. The preview reads the local ledger. It makes no inference calls,
starts no agents, never reserves slots and never alters a queued job. The
existing [cluster scheduler](CLUSTERS.md) remains responsible for dispatch.
Changing an advisory policy cannot change the providers or permissions of
an existing worker. Previously configured tasks keep their original routes.

## Try it without a server

```sh
fo inference simulate --policy local-only --requests 128
fo inference simulate --policy performance --requests 128 --budget 1
fo inference replay ./swarm.json --slots 128
```

The first two commands use two simulated local providers and an optional
simulated remote quote. Prices and timings are synthetic. Replay reads a
local, completed Swarm export. For example, save the following as
`swarm.json` and compare two slots with one.

```json
{
  "short-checks": {
    "finished": true,
    "jobs": [["a", 0, 3, "answered"], ["b", 0, 4, "failed"]],
    "peakServer": 2, "duration": 4, "decodes": 640
  }
}
```

Job fields are an opaque ID, start and finish offsets in seconds and the
terminal outcome. Use non-sensitive wave names because the summary includes
them. The optional server counters can include unrelated requests. Replay
rejects duplicate IDs within a wave, conflicting totals, invalid offsets,
unfinished waves, files over 8 MiB, more than 1,024 waves, over 4,096 jobs
per wave or over 100,000 jobs in one file. Saved plans include up to 16 waves,
ranked by failure count for larger archives. Totals include every wave.
Companion replaces wave names with numbers. Use `fo inference replay` for
the complete wave list or [Research](RESEARCH.md#offline-studies-in-022)
for holdout comparisons and optional append-only refreshes.

Replay orders jobs by recorded start, makes them all available at time zero
and assigns the next job to the earliest free slot. Durations and outcomes
stay fixed. At 10% failures or more it also shows a trial with half the slots,
rounded down to at least one. A concentration of failed durations near the
median suggests checking timeouts. Replay cannot establish the cause or
predict recovered work. It never trains the live timing estimator.

## Preview your project

Register a pooled loopback API worker and [set capacity](CLUSTERS.md) first.
Use a numeric loopback address. The model endpoint and any tunnel behind it
remain under the owner's control. Keep local-only installations pointed to
trusted local inference. CLI agents manage their own network connections
and are excluded from these text predictions.

```sh
fo inference plan demo --requests 128 --lane batch --input-tokens 1024 --output-tokens 256 --deadline 120
fo inference configure demo --policy local-only --requests 128 --share
fo inference import demo local-review ./swarm.json --slots 128
fo inference plan demo
```

The CLI and trusted Hermes MCP tool `inference_plan` accept a project and
optional lane, request count, input and output tokens per request, deadline in
seconds for the batch and exact model ID. Use the model filter when the model
must stay fixed. Omit fields to reuse the saved scenario. The CLI and owner
dashboard can also compare advisory policies. An owner preview lasts until
refresh. Only the owner CLI can save settings or import a replay.

- **Local only** considers enabled, allowed loopback workers with a pool.
- **Local preferred** prioritizes an on-time local option over a paid quote.
- **Performance** prefers the fastest eligible on-time estimate.
- **Economy** prioritizes the lowest estimated API cost among on-time choices.

All four restrict remote comparisons to explicitly priced, project-allowed
API workers, except local only, which excludes every remote quote. For example,
if `remote-review` is already an approved API worker, the following models
$1.50 per million input tokens and $3 per million output tokens, with a
$0.50 ceiling for the entire scenario.

```sh
fo inference configure demo --policy local-preferred --offer remote-review 1.50 3 --budget 0.50
```

Repeat `--offer` for more quotes. A changed route invalidates its quote.
This setting authorizes no spending. Quotes exclude subscriptions, caching
discounts and hardware costs. Potential savings compare a suggested local
route with the cheapest eligible budgeted quote. With no quote, savings
are unknown. No cloud credentials are needed to simulate or plan.

## How to read a recommendation

1. Policy, project permissions, cooldowns, paused dispatch, worker units,
   the current day or night limit, protected interactive slots and fresh
   reports bound the first wave. An unpooled remote quote models one
   sequential request at a time. A full or stale pool cannot accept a trial.
2. Each API attempt recorded since upgrading is linked to its project path
   and exact worker and provider configuration. The estimator uses at most
   256 calls from the last 30 days. Hardware profiles have no age limit.
   Successful calls within a factor of two of both requested token counts
   contribute to timing. With fewer than five, the planner suggests at
   most one local trial and leaves elapsed time blank. Remote quotes without
   evidence never win.
3. The estimated batch time multiplies the nearest-rank p90 call duration by
   the number of waves. It excludes existing queue delay and assumes similar
   service times at the proposed concurrency. A single call that cannot fit
   the timeout or deadline blocks that route. The planner flags a likely
   batch miss even when one call fits.
4. At least 20% failures among five or more recent calls reduces the wave to
   one. Near the timeout (80%) or a busy KV cache (85%), the planner halves
   concurrency. A waiting engine queue or 95% KV cache use holds the workload.
   Failure rates and verified wins help break ties. Successful responses
   alone earn no verification credit.

These are initial heuristics. Validate on representative work before changing
a pool limit. No automatic admission control or remote overflow is enabled.

## Measurements and sharing

An existing `fo cluster sample POOL --worker WORKER --metrics` can supply
running and waiting gauges, peak KV cache occupancy and GPU utilization
when exported, plus interval input and output rates and mean time to first
token from cumulative vLLM counters. The optional GPU gauge is
`DCGM_FI_DEV_GPU_UTIL`. The planner never triggers sampling. Missing,
reset or stale counters produce blanks. Manual reports replace old statistics.
Gauges describe the shared engine. They cannot identify usage by project.

`configure` replaces all inference settings for the project. Add `--share`
only when existing [Companion](COMPANION.md) usage clients may see the
selected scenario, eligible worker names, shared capacity and gauges, costs
and saved replay summary. The grant must still include usage. Newly added or
changed routes require renewed sharing. Browser clients receive an Inference
tab and MCP clients receive the same data inside `model_usage`. No extra
remote tools are exposed. Imported summaries omit job IDs, prompts, paths,
responses and credentials. Use `fo inference clear demo` to remove the saved
settings, replay, study history and source subscription, retaining ordinary call history.

## Serving profiles in 0.18

An optional provider block describes a **single logical deployment**. The
endpoint still needs a numeric loopback address and an OpenAI-compatible
/v1/models and /v1/chat/completions service. Use a dedicated local frontend
for each pool. For example, with an operator-managed Dynamo frontend:

```yaml
providers:
  lab:
    kind: loopback
    base_url: http://127.0.0.1:8100/v1
    serving:
      frontend: dynamo
      engine: vllm
      version: "0.35.0"
      replicas: 1
      tp: 8
      context: 65536
      group_prefixes: true
```

Use direct or dynamo with vllm, sglang or tensorrt-llm. Direct also accepts
openai-compatible. These are operator declarations. No containers, network
scans, model changes or background probes are started. One tensor-parallel
group of eight remains one replica. Only the pool determines the slot budget.
Changing the provider invalidates previous route history and sharing.

With explicit --metrics sampling, /metrics on the same host and port must
expose both running and waiting gauges for one family. Missing or invalid
gauges drain the pool. Legacy providers use vLLM. SGLang uses num_running_reqs
and num_queue_reqs. The [Dynamo 1.8 frontend](https://docs.nvidia.com/dynamo/v1.8.0/reference/observability/metrics-catalog)
uses active_requests and queued_requests. The latter includes time until
the first token, so admission is deliberately conservative. Use manual limits
or external cluster reports for generic or direct TensorRT-LLM endpoints.
Metrics never mix a frontend with its backing engine.

Group prefixes keeps the original proposal IDs and groups equal input hashes
at enqueue. It only affects new launches. Queue fairness and caps still apply.
Use `fo inference plan demo --prefix-tokens 512` to let measured input reuse
break ties after deadline, cost, timing and reliability. Five comparable
reports with cache counts are required. Context overflow blocks a forecast.
The replay sweep compares up to 8, 32, 64 and 128 slots with fixed durations
and fixed outcomes. Validate on identical inputs and compare verified work
per hour before changing a live deployment.
