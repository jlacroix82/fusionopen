# Hardware and tool selection

Start in **Network → Hardware & tools**. Search by platform, tool, GPU,
adapter or name. Each card shows an approved worker, its snapshot and any
linked replay station. An online reviewer can have an offline replay agent.

Choose the route that matches the task.

| Work | What to check first | What permits execution |
| --- | --- | --- |
| Build or test on a peer | `hardware_plan` for the project, capability and requirements | An approved worker adapter and owner release |
| Review through Hermes | Offered model, `hermes` capability and availability | Text review only |
| Godot replay or NOCA screenshots | `gpu_plan` for the exact board, preset, source and fps | A registered and connected station with a qualifying benchmark |
| Local CLI | Worker `requires` in the coordinator's configuration | Enabled CLI and project policy |
| Pooled inference | [Cluster limits and measured capacity](CLUSTERS.md) | Explicit model route and available units |

## Collect and maintain a snapshot

Run `fo hardware inspect` in the same environment as the worker. It prints a
local JSON report. Review it before sharing. During [pairing](TEAMS.md), select
**Share a hardware snapshot** or add `--share-hardware` to `fo join` on the
worker. This sends one snapshot with the enrollment for owner approval.
Use 0.12.1 or newer on both ends for this option. Pairing without the option
still works. Ordinary polls never update the report.

For an existing worker, save `fo hardware inspect > report.json` on that
device. Transfer the file privately. On the coordinator, find the approved
device ID with `fo team status`. Check the identity independently before
binding. Two workers may use the same display name.

```sh
fo hardware bind DEVICE_ID report.json --station render1
fo hardware plan game sync-check --system linux --arch arm64 --threads 8 --tool git
```

Use the optional station only for a registered replay agent on that same
physical machine. The station can serve a separate project. Only hardware
observations carry across that link. The peer stays in its paired project
and the station remains pinned to its board. Each bind replaces the snapshot
and link. Omit the station to clear the link. Use
`fo hardware forget DEVICE_ID` to remove both. Revoking a worker removes
its profile. Forgetting a station leaves the peer snapshot intact.

Hardware and tool snapshots stay valid until replaced, forgotten or revoked.
The observation date is for reference. Refresh a snapshot when hardware,
drivers or installed tools change. Worker heartbeats and the seven-day
[replay benchmark](GPU.md) window still determine readiness for those tasks.

For devices with no snapshot, existing owner-approved RAM and GPU counts
remain usable. Positive pairing limits cap detected totals. Zero leaves a
field unspecified. An unknown value cannot satisfy a minimum on its own.

The collector reports OS, architecture, logical CPU count, OS-visible RAM,
selected executable names on PATH and available NVIDIA device information
from the system copy of `nvidia-smi`. It omits paths, credentials, serial
numbers, hostnames and network addresses. Missing driver telemetry means
unknown. GPU counts exclude NPUs. Driver-reported memory can overlap system
RAM and is never added to it. Totals give no guarantee of free capacity.
Tools outside the supported list or in private driver directories can be
absent from the PATH report. See `fo hardware plan --help` for the list.

Treat reports as untrusted. A detected binary can be unusable or have the
wrong version. It confers no permission and cannot replace a benchmark.
Rebenchmark [GPU workstations](GPU.md) after changing a driver or workload.

## Preview and draft

In **Inbox → New handoff**, choose a project and capability, set requirements
and select **Preview device matches**. The preview explains exclusions.
Among eligible peers it prefers the most recent owner-accepted result for
that capability, then a verified round trip, then device ID. That history
does not prove performance with a particular tool. Pin a device to require
the recommendation. Without a pin, the first eligible peer to poll can
reserve the approved handoff. A draft can wait for a future match.

For example, a trusted test adapter that needs FFmpeg on Linux can use
the following checks. Its worker owner still defines the test command.

```sh
fo hardware plan game sync-check --system linux --tool ffmpeg --ram-gb 16
fo team draft game sync-check "Check the clip" "Report decoded dimensions" \
  --system linux --tool ffmpeg --ram-gb 16 --target DEVICE_ID
```

Hermes can call the read-only `hardware_plan` MCP tool and pass the same
requirements to `draft_handoff`. Only the owner can release the draft.
Reservation and launch recheck the stored profile. A changed match releases
the reservation before execution. No peer commands run during preview.

## Local CLI workers

Use optional requirements under a CLI worker in `config.yaml`. Checks run on
the coordinator host. Leave them off API workers and external model servers.

```yaml
workers:
  native-builder:
    type: cli
    preset: codex
    requires: {system: linux, arch: arm64, threads: 8, ram_gb: 16, tool: git}
```

The planner skips incompatible local CLI workers, including explicit choices.
The built-in model planner receives the filtered roster without the inventory.
The coordinator checks the host again before execution. Existing workers
without `requires` keep their previous behavior.
