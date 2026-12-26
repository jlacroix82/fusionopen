# Universal device registry

> From 0.26, use [Settings](SETTINGS.md) on the coordinator. Turn on **Home device inventory** for appliances, sensors, wearables and sensing or actuation roles.

Open **Network → Device registry** on the coordinator. Existing approved workers appear
automatically, even when offline. Choose **Map device** for a phone, tablet, small
computer, gateway, appliance, sensor, NAS or other physical device. Use **Add resource**
for planning groups, service accounts and logical pools. No network scan runs.

Choose **Pair lightweight worker** to enroll a [portable Python worker](EDGE.md).
The registry distinguishes a requested sleep from a lost connection and shows
the last shared benchmark separately from live availability.

## Map a device in a minute

1. Give it a name, device type and optional location, such as `Home / Office`.
2. Select every role it can play. A tablet might offer both **Sense** and **Interface**.
3. Add short capability tags like `touchscreen` or `voice`. Keep locations, private details
   and anything sensitive out of the name and tags. Agents can see those fields.
4. Record any data sharing or approval expectations privately. These notes are reminders.
   Use the explicit dispatch controls below to restrict work.
5. Save and search by name, ID, room, tag or project, or filter by type and role.

| Role | Example |
| --- | --- |
| Compute | Build, test or review on a paired computer |
| Sense | Read a motion detector or battery sensor |
| Act | Describe a switch or a relay |
| Store | Catalog a NAS or a local archive |
| Interface | Identify a touch panel or voice terminal |

**Map only** gives no access to projects, files, inference or home controls. Names
can repeat. A map entry never becomes a worker by matching a name, role or tag.
Native mobile clients, home automation commands and automatic mounts remain outside this release.

## Allow a computer to help

Use **Network → Pair a device** and follow the existing [worker pairing flow](COORDINATOR.md).
Start with an approved `probe`. Each pairing has its own ID, project and capability list.
Always check the ID before editing. If you already mapped this computer, copy any notes
to the paired entry and remove the old map entry when ready. Approval never copies
anything from the map. Pending and revoked workers are excluded.

Use **Edit device** on the paired entry. Keep **Compute** to allow dispatch.
**Existing grants only** preserves the current worker and linked GPU permissions.
**Approved connection probes only** restricts handoffs to an already approved `probe`
and prevents new linked GPU runs. **Pause new work** or clearing Compute blocks both.
A probe still receives the released handoff text. Keep test requests free of private material.

- Existing pairs start with Compute, existing grants, and no extra limits. Hardware
  shared at pairing or via [hardware bind](HARDWARE.md) stays saved until replaced,
  forgotten or revoked. Sharing hardware and sending live readings are separate choices.
- **When is it available?** adds optional conditions. Every selected field must be
  present in one snapshot received less than 90 seconds ago on the coordinator.
  Old snapshots remain visible as stale. Future timestamps cannot satisfy a rule.
  The last sample replaces the previous one in full, regardless of reporter.
- The coordinator rechecks rules at worker selection, reservation and launch.
  [GPU workstations](GPU.md) linked by the owner also check them at preview, queue
  and claim. A blocked launch returns the handoff to the queue. A blocked GPU claim
  cancels that run. Work already running can finish.
- A link is scoped to a hardware binding. Removing a binding or revoking a worker
  removes the link. Disable the GPU station separately to keep it off. Worker rules
  do not govern unrelated local CLI workers, desktop sessions or other software.
- The connection badge uses the worker heartbeat. A status sample alone cannot
  mark an unpaired device online or refresh a worker lease. An online worker can
  still be busy, restricted, or incompatible with a particular request.

## Report status

On an upgraded worker, install the optional `vitals` extra and opt in for this run.

```sh
python -m pip install "fusionopen-0.20.0-py3-none-any.whl[vitals]"
fo runner --profile example --share-vitals
```

The optional sampler sends CPU utilization and, when available, battery level and
power source on polls and launches. It sends no identifiers for networks or users.
The relay takes device identity from the authenticated connection. A runner can
report only for itself. A report is self-reported scheduling guidance, never proof
of identity or authorization. Use a trusted runner. The flag must be supplied again
on restart. Existing runners can continue without it.

The coordinator owner can also submit a complete sample through the CLI. A gateway
can use this interface locally. For network or temperature rules, use a reporter
that supplies those fields. A subsequent built-in runner sample would replace them.
Choose one reporter for each device. Do not enable limits that it cannot measure.

| JSON field | Reading | Rule |
| --- | --- | --- |
| `battery` | 0–100 percent | Minimum inclusive |
| `cpu` | 0–100 percent | Maximum inclusive |
| `temperature` | −50 to 150 °C | Maximum inclusive |
| `power` | `plugged` or `battery` | Require `plugged` |
| `network` | `wifi`, `wired`, `cellular`, `offline` | Require one connected type |

Use whole numbers. A fresh `offline` report blocks new work even with no explicit
conditions. An empty sample clears the readings. Required missing fields block work.

## CLI and agent tools

```sh
fo registry save "Hall tablet" --kind tablet --role sense --role interface --feature touch --location Hall
fo registry list --role sense --query Hall
fo registry list --kind computer --offset 0 --limit 12
fo registry observe NODE_ID '{"battery":82,"power":"plugged","network":"wifi"}'
fo registry remove NODE_ID --revision 1
```

Substitute the exact ID and latest revision from `fo registry list`. An edit replaces
the complete profile. Include all roles, limits and annotations to keep. This example
updates a previously unedited pair named `Lab`. Start the reporter before setting limits.

```sh
fo registry save Lab --id DEVICE_ID --revision 0 --kind server --role compute --access approved --limits '{"cpu":65}'
```

Edits with stale revisions are rejected. Only map entries can be removed here.
Revoke a pairing through the existing owner flow to remove its profile and sample.

The read-only MCP tool `device_registry` pages up to 50 devices at a time.
It omits location, notes, readings, hardware details and credentials. `onboard_device`
guides mapping or pairing. A registry entry is advisory. Use `hardware_plan` or
`gpu_plan` to check a specific proposed assignment. No agent tool can edit registry
policy or operate a physical device through this feature.
