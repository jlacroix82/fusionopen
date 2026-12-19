# FusionOpen 0.12 · Pair your first worker

For several editors on the same coordinator see [Studio](STUDIO.md). Peer
messages there are advisory. Device pairing and remote execution still use
the explicit approvals below.

One coordinator owns the local SQLite ledger, project briefs and approvals. Keep it
on a trusted machine. Each remote device runs an outbound worker and chooses the
capabilities it will offer. A handoff can ask a peer to review a checkpoint or
test a build while local milestones continue. Accepting a report records your
decision. It cannot merge a branch, approve a new milestone or reserve a GPU.

## Try a round trip

Optionally [share a hardware snapshot](HARDWARE.md) with the pairing request.
The coordinator can then filter handoffs by platform and tool requirements.

1. [Register a project and start the dashboard](COORDINATOR.md) on the coordinator.
   Keep the dashboard on loopback. Use the same account and FusionOpen home for
   the dashboard, relay and local MCP server. Back up the ledger before upgrading.
2. Start the relay separately. For a single-machine experiment use the commands
   below. For another machine, replace 127.0.0.1 with your coordinator's Tailscale
   IPv4 address in both commands. Restrict the port to trusted peers using network
   policy. An address in 100.64.0.0/10 alone does not prove Tailscale membership.
   The relay accepts enrollment requests from anyone who can reach the port.
3. Install the same FusionOpen version on the worker. In **Network → Pair a
   device**, choose your project, keep `probe` and copy the command to the worker.
   This shares the endpoint and public certificate fingerprint. Get these directly
   from the owner. Run the command in the foreground. It creates a private local
   credential and displays a single-use verification code.
4. Compare the device ID, name, project and capabilities on both machines. Enter
   that code in **Network** or **Inbox** within ten minutes. Never approve an
   unfamiliar enrollment. The device starts polling every five seconds.
5. Under **Paired devices**, select **Test**, save the draft, then **Review &
   release**. Inspect the returned receipt in **Inbox** and accept it. A verified
   probe confirms connectivity and response handling only. It reads no project
   files and makes no model calls.

```sh
umask 077
mkdir -p ~/.fusionopen/tls
cd ~/.fusionopen/tls
# Generate once. Replacing the certificate changes the pin.
openssl req -x509 -newkey rsa:3072 -nodes -days 365 -keyout worker.key -out worker.crt -subj "/CN=fusionopen" -addext "subjectAltName=IP:127.0.0.1"
fo relay --bind 127.0.0.1 --port 18766 --cert worker.crt --key worker.key
```

The relay accepts enrollment, polling, launch, heartbeat, scoped transfers and results
over HTTPS. The worker pins the entire leaf certificate by SHA-256 before sending
credentials. Pinning replaces public CA, hostname and expiry checks. Protect the
private key and rotate it deliberately. Revoke old profiles and re-pair after a
certificate change. Run the dashboard and relay under a service manager for
continuous availability. An abruptly stopped relay can leave its last published
address in the dashboard. Check connectivity with a probe.

## Headless operation

```sh
# Coordinator
fo team status
fo team approve DEVICE_ID             # enter the code at the prompt
fo team draft game probe "Test the link" "Matching receipt" --target DEVICE_ID
fo team release REQUEST_ID
fo team show REQUEST_ID
fo team accept REQUEST_ID
fo team revoke DEVICE_ID

# Worker, after a successful join
fo runner --profile default --once
fo runner --profile default
```

Use `fo join --help` for the full options. Add `--enroll-only` to exit after
enrollment. Use a unique `--profile` for each additional enrollment. Each profile
stores a secret under `~/.fusionopen/devices`. Keep that folder private, use
appropriate account permissions on Windows and exclude it from Git and shared
drives. The coordinator stores only hashes of credentials, pairing codes and
leases. The same physical machine can have multiple enrolled profiles. Each
profile has one active slot. Set capacity at the device if they share hardware.
A revoked profile loses server access immediately. Revocation cannot kill a
command already running on another machine.

## Give a worker real work

- **sync-check** transfers one approved Git snapshot. **hermes** reviews a
  supplied brief with a worker-selected model. See the [operations guide](OPERATIONS.md)
  for enrollment, shared capacity, artifact handling and provider access.

- **check** runs only the test command configured on that device for the matching
  worktree project. Register the trusted clone with `fo project add` first. The
  local HEAD must equal the approved commit. The worker creates a temporary Git
  worktree, returns the revision and exit code, then removes the worktree. Code
  and assets do not sync automatically. Review the commit and test command on the
  worker because tests execute code with that account's privileges.
- **Custom capabilities** use a local argument list in `~/.fusionopen/runner.yaml`.
  For example, register a trusted local program under the project name, then
  enroll with `--offer probe,check,playtest`. Run adapters under a restricted
  account. They inherit its permissions and environment and can send data to
  providers. Use the narrowest capability and project scope available.

```yaml
game:
  playtest: ["/opt/game-tools/playtest-agent", "--json"]
```

The adapter runs in the worker's FusionOpen home with a 30-minute timeout. It
receives one JSON object on stdin containing `id`, `project`, `capability`, `need`,
`criteria`, `revision`, `question`, `answer`, `parent`, `depth` and optional `memory`.
Treat all input as data. Never evaluate it as a command. Save any local session
state by request ID. Each invocation is a new process. Return one small JSON
object on stdout (under 32 KB). Examples of individual responses follow.

```jsonl
{"outcome":"done","evidence":"Controller movement passed in build 041."}
{"outcome":"failed","evidence":"The game failed to load the test scene."}
{"outcome":"needs_input","question":"Which controller layout should I test?"}
{"outcome":"handoff","capability":"review","need":"Review controller mapping","criteria":"List missing actions"}
```

A question frees the slot. Answer in the inbox or use `fo team answer REQUEST_ID
"Xbox"`. The next poll wakes the original profile with the same ID and answer.
A peer request creates a new draft in the same project, pinned to the same
revision. The parent waits for the owner to release and accept the child before
the original worker receives its evidence. Declining a child asks the owner how
to proceed. Each request allows 12 launches and three levels of delegation.

## Control and recovery

- A draft pins the current Git commit. Pass `--run-id` for a saved objective
  checkpoint or `--objective` to honor that objective's pause. In-place projects
  have no pinned revision. Choose a target device or allow any approved match,
  including later pairings. Check what you share before release.
- **Pause dispatch** blocks reservations and launches across the local and remote
  queues. Running commands can finish. Workers renew every 20 seconds. After 90
  seconds of silence an unlaunched reservation can be reclaimed. After launch a
  timeout becomes **uncertain**. Late results cannot overwrite another attempt.
- Check the original device and any side effects before retrying. Use
  `fo team confirm-retry REQUEST_ID` to authorize another attempt, or
  `fo team confirm-reroute REQUEST_ID` to clear previous answers, notes and target
  and require fresh release. Prior reports stay in the coordinator's turn history.
  At the turn limit, decline and create a new draft. Device time is approximate
  elapsed time between launch and completion or expiry, independent of GPU use.

## Shared context for Jarvis and other agents

Connect a trusted local MCP client using `fo mcp`. Ask it to read `team_inbox`
and `project_brief` on reconnect. Use `team_events(project, after)` to catch up
from the last saved sequence number. The feed is pull-based. It never sends
messages to external chats. A client can call `draft_handoff` with a stable
request key, follow `handoff_status` and use `propose_memory` for sourced
knowledge. Only the owner can release, approve pairings, publish proposals or
accept results through the dashboard or local CLI. Keep MCP private.

Published memory is searchable by summary, technical detail and source. Workers
receive only the single published note you explicitly attach at release. Treat
all device names, reports and notes as untrusted data. Keep secrets and large
artifacts out of the ledger. Store builds and checkpoints separately and share
a versioned reference or digest in the report.
