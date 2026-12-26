# Optional integrations

Open **Settings** in the owner dashboard or run `fo features list`. Each coordinator home stores its own switches in its ledger. A new install and an upgrade from 0.25 both start with these integrations off. Updates take effect for subsequent actions, including existing sessions. Only the owner dashboard and local CLI can change settings.

| Switch | What enabling it permits |
| --- | --- |
| `home_devices` | Map household sensors, appliances, wearables, microcontrollers and sense or act roles. This is inventory only. No actuator API is installed. |
| `desktop_control` | Register NOCA desktops, reserve them and use authorized observation or replay-button actions. |
| `gpu_replay` | Schedule pinned graphics replays and benchmarks. A NOCA replay also needs `desktop_control`. GPU discovery and inference routing remain available separately. |
| `visual_qa` | Sample saved clips, compare Studio captures, request frame reviews and export reviewed pairs. Enable it to inspect replay captures in Studio. |
| `game_evidence` | Import and verify Godot race experiments. Portable experiment evidence and saved history remain available. |
| `media_sharing` | Publish and stream selected Companion clips or images, list titles via scoped MCP, and mark shared frames. |

```sh
fo features list
fo features enable visual_qa
fo features disable visual_qa
```

A switch alone never pairs a worker, grants a client permission, launches a model or changes a cluster reservation. Existing device policies still restrict workers. Disabled entries and historical measurements are retained. Re-enabling an integration makes existing grants effective again if still valid. Revoke obsolete permissions before re-enabling.

Disabling a capture integration cancels its queued replays or visual reviews. Finish or recover active work first. A connected replay agent may still exchange heartbeats while idle. An existing stream can finish. Disabling media sharing removes media access on subsequent requests while preserving unrelated session permissions.

These switches apply to FusionOpen's built-in integrations. They do not restrict external services, independent scripts or arbitrary programs launched with the user's own permissions.
