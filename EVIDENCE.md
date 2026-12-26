# Experiment evidence

> From 0.26, use [Settings](SETTINGS.md) on the coordinator. Turn on **Godot race evidence** for the optional godot-race adapter.

Use **Evidence** in the local dashboard to compare a pair of completed builds.
The source remains in place. The coordinator reads the saved records only when
asked. Registration, comparisons and numeric challenges need no model calls.
A director evaluation uses one read-only planning job. No training or model
weight updates run here.

## Try a portable experiment

Run this Python snippet in a new scratch directory. It makes two synthetic builds
with mean scores of 15 and 20 and peak latencies of 12 and 14 ms.

```python
from pathlib import Path
import hashlib, json

def save(path, value):
    data = value if isinstance(value, bytes) else json.dumps(value).encode()
    path.write_bytes(data)
    return hashlib.sha256(data).hexdigest()

root = Path("demo")
builds = []
for n, score, latency in [(1, 15, 12), (2, 20, 14)]:
    folder = root / "builds" / str(n)
    folder.mkdir(parents=True)
    sha = save(folder / "artifact", f"build {n}".encode())
    series = {
        "score": dict(protocol="race", unit="points", aggregation="mean", values=[score-1, score+1]),
        "latency": dict(protocol="race", unit="ms", aggregation="max", values=[10, latency])
    }
    ref = save(folder / "measurements.json", dict(build=n, sha256=sha, series=series))
    builds.append(dict(build=n, sha256=sha, measurements_sha256=ref, metrics=dict(score=score, latency=latency)))
save(root / "experiment.json", dict(schema=1, phase="complete", updated="demo", builds=builds))
```

```sh
fo evidence register demo ./demo
fo evidence status demo
fo evidence verify demo 2
fo evidence compare demo 1 2
fo evidence challenge demo 1 2 --claims '{"score":20,"latency":12}'
fo evidence propose demo 2 --hypothesis "Caching reduces latency" --change "Enable caching" --metric latency --target 12 --guardrails '{"score":{"min":20}}'
```

The challenge matches one of two candidate values. The latency claim belongs to
the baseline. The proposal returns a paired test plan without scheduling it.
Deltas are candidate minus baseline. Different units, aggregation, protocol IDs
or sample counts suppress the delta. Give different protocol IDs to different
test conditions, including seeds, hardware, resolution and input sequences.

Use unique lowercase names beginning with a letter, up to 64 characters, with
digits, underscores and hyphens allowed. Keep the 1 MiB JSON manifests small.
Use 1–32 metrics with 1–10,000 finite values per series. The aggregations are
`mean`, `sum`, `min`, `max` and `median`. The artifact may be up to 64 MiB. For
larger outputs use a compact manifest as the artifact. Only the manifest itself
will be checked. Write complete files first and publish the index atomically.

## Trust and privacy

Register only trusted, owner-controlled folders through the local CLI. Names
are fixed to the resolved folder, format and frame permission. Use a new name
for a different source. An MCP client can read the registered summaries and
evaluation text. Omit secrets. Clients cannot select arbitrary file paths.
The six tools are `experiment_status`, `verify_evidence`, `compare_builds`,
`visual_review`, `challenge_assessment` and `propose_experiment`.

For optional frames include a `frames` array of SHA-256 strings in
`measurements.json`, matching `frame-0.png` through at most `frame-7.png`.
Registration with `--local-frames` allows the local dashboard to display them
and the owner to select one for a loopback model. Each frame needs a PNG header
and trailer, up to 8 MiB and 8,192 pixels per side. The visual tool returns
capture metadata. Hash checks establish byte identity. They cannot establish
that a producer is honest, that a build was executed or that an image looks good.

## Evaluate a director

Create a fresh [technical director draft](DIRECTOR.md) for your registered Git
project. Choose the model and review its provider before authorizing the job.
Run one coordinator. Use the actual draft ID and a permitted recommendation path.

```sh
fo evidence evaluate demo 1 2 --objective DRAFT_ID --file game/drive.gd --minutes 30
fo objective decisions DRAFT_ID
fo evidence evaluate demo 1 2 --objective SECOND_DRAFT --file game/drive.gd --challenge DRAFT_ID
```

Each job pins the comparison and rechecks it before dispatch. Changed records
stop the evaluation. The selected director receives structured metrics.
A remote director can send these off-device. For local use select a verified
local route. Optionally add `--frame 0` for a vision-capable loopback API model
when the source permits frames. A second opinion requires a different configured
worker and model on the same project and comparison. Model aliases can still
point to the same underlying weights. Check routing yourself.

The score counts matches against up to four requested candidate measurements
plus any extra numeric claims. Missing values count against the score. Review
the findings and reasoning separately. This score does not grade prose,
causality or artistic merit. An observation cannot launch an editor. Use a
separate objective for implementation.

## Godot race lab

`fo evidence register race /path/to/experiment --format godot-race --local-frames`
supports the specific two-digit Surge race layout in
[the synthetic fixture](tests/test_race_evidence.py). Use the portable format
for other projects. The adapter reads the overnight index, archive, race and
lineage reports, test receipts and raw logs. A missing or old sample marks
telemetry stale. An incomplete last event is ignored.

The adapter separates 95-sample preview timing from 1,440-sample race timing.
It checks the eight winning preview groups and their 16 frame digests,
recomputes paired strategy differences across eight courses, and checks the
race report against logged measurements. The five final frame digests identify
current files. The four producer diagnostics are reported separately. The
adapter neither rerenders nor remeasures pixels. Reproduce a result with a
separate controlled run before attributing a change to a particular edit.
