# GPU workstations

> From 0.26, use [Settings](SETTINGS.md) on the coordinator. Turn on **GPU replay** for graphics workstations and **NOCA desktop control** for NOCA sources.

Use **Network → GPU workstations** to inspect registered machines. **Studio →
GPU workstations → Plan replay** previews the reasons for each match or exclusion.
Choose the viewport and replay, set the target fps and select a capture method.
**Queue capture** assigns one run. The resulting PNGs appear under **Visual QA**.
A draft can collect evidence without starting the board or any model.

## How selection works

An owner can [link a paired device](HARDWARE.md) to a workstation. Its system
and tool inventory appears with the benchmark in the Network map. A connected
peer and its replay agent have independent permissions and heartbeats.

Each name represents one physical workstation and one approved board revision.
Register a machine once, including aliases. A preset consists of the replay ID,
camera, dimensions and cue list. Only matching presets compete. If the board has
several presets, pass the name of a station with the desired preset as `--preset`.
It need not be the winning machine.

The scheduler uses the latest successful benchmark on that station. It requires
an active agent, an enabled grant, the pinned board head and a benchmark less
than seven days old. A paused coordinator or paused or expired board blocks
work. Intervals are measured in microseconds. The 95th percentile must fit
1,000,000 divided by the requested fps. Lowest p95 wins, then p99, then name.
The target is an admission budget. A simulation step or recorded video frame
rate cannot prove actual monitor delivery.

A NOCA-only request never falls back to an engine snapshot. If nothing fits,
inspect the reasons, benchmark again or explicitly choose a different budget.
A machine can have one active assignment. A selection preview is advisory.
The dashboard rechecks it when queuing and refuses a changed winner.

The Hermes tool `gpu_plan` reads these decisions and recent results. It has
no execution, capture or registration authority. The separate workstation
queue consumes no model slots. Existing manual [desktop grants](VISUAL-QA.md)
remain independent. No workstation, listener, driver or schedule is installed
by upgrading FusionOpen.

## Grant one replay

Install FusionOpen with the visual extra on the owner coordinator and each
workstation. The [example driver](examples/godot_gpu.py) also requires Python
and Godot 4. Use a trusted game and an isolated fixture. Review the driver
before running it. The Windows example executes native game code as the
current user. A separate desktop isolates the display. The game retains that
user's filesystem access.

On the coordinator, register a workstation against an existing Studio board.
The returned JSON is its profile. Transfer that profile to its owner for review.

```sh
fo gpu register render1 BOARD --source noca --width 1920 --height 1080 \
  --replay course-1 --camera chase --cues 0 1500 2000
fo gpu list
```

On the workstation, put the profile and the locally approved commands into an
owner-only JSON file outside any worker checkout. This Linux example assumes
a Godot project whose user arguments select an automated replay. Replace the
paths and arguments for your environment. Set `profile` to the complete
object returned above.

```json
{
  "profile": {},
  "link": ["/opt/fo/bin/fo", "gpu", "link"],
  "driver": ["/opt/fo/bin/python", "-I", "/private/godot_gpu.py", "/private/agent.json"],
  "game": {
    "path": "/private/game",
    "manifest": "/private/manifest.json",
    "engine": "/opt/godot",
    "controller": "/opt/noca/computer_controller",
    "start_ms": 0,
    "benchmark": {"hz": 60, "frames": 600, "arguments": ["auto", "course=1"]},
    "capture": {"hz": 30, "frames": 300, "arguments": ["auto", "course=1"]}
  }
}
```

Use a private manifest like `{"revision":"FULL_GIT_ID","files":{"project.godot":"SHA256", "main.tscn":"SHA256"}}`
covering all required files including imported resources. The driver copies and
checks only those files. Use a clean project with no override.cfg or competing
FusionOpenReplay autoload. The temporary autoload records actual viewport size
and wall-clock intervals after 30 warmup frames. Use a fixed simulation rate
and deterministic replay. The capture tick starts at one and rounds the
combined clip start and cue time up to the next frame. Keep the game running
through the last requested tick. An optional `game.success_marker` requires
an exact substring in the Godot output. Use the same inputs on all stations
and remeasure after changes to the driver, hardware, graphics settings or load.

For a remote coordinator, replace `link` with an approved SSH argv such as
`["ssh","-T","-o","BatchMode=yes","-o","StrictHostKeyChecking=yes","coord","/opt/fo/bin/fo gpu link"]`.
Use an already trusted host key. The link requires owner-level trust, including
the right to send observations. Use a dedicated SSH command grant where
appropriate. Never give generated code access to coordinator credentials.

```sh
fo gpu agent /private/agent.json --auto --minutes 120
```

The workstation initiates the pipe. Omit minutes for a continuously connected
worker. The optional auto flag measures a missing or stale benchmark on
connection. While idle the agent polls every five seconds. It starts a driver
only to handle one benchmark or capture at a time. All commands and paths
live in the workstation configuration. The coordinator sends only an
assignment ID and one of two operation names.

## Capture methods

- **Engine** records the viewport from Godot. The Windows example launches
  a separate desktop without switching the interactive display. Set the
  station source to `engine` and use Windows paths. No controller is needed.
- **NOCA** in the example uses a fresh Linux X11 display, xfwm4 and an
  isolated game process. Install Xvfb, xauth, dbus-run-session, xfwm4,
  bubblewrap, OpenSSL, the NVIDIA Vulkan driver and the
  [standalone computer controller](https://docs.nvidia.com/noca/docs/how-it-works/controllers/deployment).
  The example targets a Linux NVIDIA machine with GPU 0 and the device nodes
  listed in the driver. Review these bindings for the host. It grants the game
  GPU and isolated X11 access with no external network. A one-use local TLS
  identity and a token limited to `computer.observe.visual` are created for
  capture. The controller listens only on loopback for the session. No browser,
  shell, keyboard or mouse control is requested. The driver hides the cursor,
  holds each cue, compares decoded screenshot pixels to the viewport and saves
  the actual NOCA PNG. A mismatch aborts the take. Capture timing includes
  these holds, so run the benchmark separately without recording.

## Owner controls and recovery

```sh
fo gpu benchmark render1
fo gpu plan BOARD --fps 60
fo gpu plan BOARD --fps 30 --source noca
fo gpu assign BOARD --fps 30 --source noca --expected render1
fo gpu history BOARD
fo gpu manage render1 cancel --run-id GPU_RUN
fo gpu manage render1 disable
```

An idle station goes offline after 45 seconds without a poll. An unclaimed
assignment expires after 90 seconds. A claimed run interrupted without a
receipt becomes uncertain after five minutes and stays reserved. Check that
its driver, display and controller stopped. Only then run
`fo gpu manage render1 recover --run-id GPU_RUN`, reconnect and benchmark
again. There is no automatic retry. Pause blocks new claims and attachment
of late results. It cannot terminate a process already running on a peer.

To authorize a new revision, stop the idle agent, use `fo gpu manage render1
forget`, register again and review the new local profile and manifest.
For a failed run check benchmark.log or capture.log in the private agent
directory. A failed driver invalidates its measurement.

## Other local drivers

The driver receives `benchmark` or `capture` and an empty temporary output
directory. It must finish within 220 seconds. Write report.json with
`size` as [width,height] and `log` containing the Godot Vulkan Forward+
device header. A benchmark requires one `PERF_US` JSON line with integer
p50, p95, p99 and samples (at least 120). A capture writes one opaque
PNG named after each cue in milliseconds. The limit is 16 MiB per frame
and 48 MiB per take. NOCA drivers also return an ordered `observations`
array of screenshot SHA-256 digests. The coordinator checks the device,
dimensions, cue set, integrity and current assignment before attaching
a whole take. These checks depend on the installed driver and the worker's
reports. They cannot independently attest hardware or measure artistic quality.
