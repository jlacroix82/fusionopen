# Companion for a phone, tablet or Cherry Studio

> From 0.26, use [Settings](SETTINGS.md) on the coordinator. Turn on **Companion media** to share or mark images and clips.

With the usage permission and explicit owner sharing, the **Inference** tab
shows [advisory routing and saved replay summaries](INFERENCE.md). The
same report appears in the existing read-only `model_usage` MCP tool.

Companion gives one client access to one registered project. The owner chooses
which information it can see. An existing local installation keeps working
without a new network listener. Running Companion reads the coordinator ledger
and never starts a scheduler, dispatcher, model or worker.

## Mobile Studio in 0.20

Old keys keep their permissions. For a first trial, choose **Companion →
Access & sharing** on the owner dashboard. Create a browser key with **View
shared captures** and **Send directions and mark shared captures**. Keep the
key private. Sign into Companion over your private HTTPS connection.

1. Open **Captures**, play a shared MP4, pause, and tap **Mark frame**.
   Drag over the area or use the whole frame. Type or dictate the change.
   The browser sends text, playback milliseconds and normalized coordinates.
   The coordinator binds the mark to the publication, SHA-256 and known
   Studio revisions. Unlinked recordings stay unlinked. A cue is a viewer
   observation, not proof of a rendered frame or a passing QA result.
2. Open **Companion → Activity** on the owner dashboard, choose **View marked
   frame** and reply. The coordinator rechecks the capture, decodes the cue
   locally with the visual extra and FFmpeg for video, and draws the region.
   Optionally attach your reply as a suggestion on a waiting edit. Use
   **Studio** on the phone to see replies after refresh. Directions alone
   never start work. The trusted Hermes lead can read `companion_inbox` and
   respond through `companion_reply`. It must be asked to check the inbox
   or have its own scheduled workflow. No automatic model polling is added.
3. **Enable alerts** asks for browser notifications about new choices and
   replies on refresh while open and visible. Closed-page push is unsupported.
   **Dictate** requests on-device speech recognition only on supporting
   browsers. Otherwise use text or the keyboard's dictation feature. Check
   the device's own speech settings for privacy. No audio is uploaded to FO.

### Optional browser grants

Each grant is scoped to a project and expires. Existing and new MCP keys
remain read-only. Never give compute controls to a viewer.

| Permission | Authority |
| --- | --- |
| directions | Send project notes and see replies for this key. Add media to mark published frames. |
| choices | Answer open [Studio decisions](ACTIVITY.md). A running board can reserve a previously authorized edit. |
| chat | Send advice requests to exactly one pinned local API specialist with a pool. Queue and capacity limits apply. Each key has its own history. |
| control | Launch, pause or resume one exact prepared local proposal round. Preparation changes invalidate the grant. Already claimed jobs may finish. A paused round keeps its deadline. |

```sh
fo companion issue demo phone --client browser --allow media --allow directions --hours 24 --file phone.key
fo companion issue demo reviewer --client browser --allow choices --file choices.key
fo companion issue demo analyst --client browser --allow chat --profile SPECIALIST --file analyst.key
fo companion issue demo operator --client browser --allow control --board BOARD --file operator.key
```

The last two commands can authorize compute. Revocation prevents future
requests and does not cancel queued work. Control cannot start a Studio
edit phase, change workers, merge code or run a shell. No new listener is
required. The owner and the trusted Hermes tools remain private.

## Choose the right connection

| Connection | Use it for | Authority |
| --- | --- | --- |
| Local owner dashboard at `fo serve` | Set up the project, grants, media and specialist profiles | Full coordinator controls. Runs the normal queue runner. Keep on loopback. |
| Local `fo mcp` | Existing trusted lead agents | Includes tools that can submit and run work. Keep private. |
| Companion browser at `/` | Progress, media, handoffs and authorized Studio controls | One project with explicit, optional permissions including Studio actions |
| Companion Streamable HTTP at `/mcp` | A Cherry Studio agent or another compatible client | One to three read-only tools, depending on permissions |
| [Lightweight worker](EDGE.md) | Contribute compute | Separate worker pairing, project policy and task grants |

A mapped phone in the [registry](REGISTRY.md) has no credentials. Giving it a
Companion key does not authorize it as a worker. A phone used in both roles
needs independent grants. Never reuse a relay token, model API key or dashboard token.

## Start locally

Use a Python 3.11+ environment on the coordinator. Keep the existing
`FUSIONOPEN_HOME` for an upgrade. Back up the ledger and configuration first.
The new tables and indexes are additive. Existing device, queue and Studio
records stay in place. Use the same release for processes writing the ledger.

```sh
python -m pip install "fusionopen-0.20.0-py3-none-any.whl[companion,visual]"
fo companion serve
```

From a checkout, install with `python -m pip install -e ".[companion,visual]"`.
The default service is at `http://127.0.0.1:8776`. Keep plain HTTP for a
loopback trial on a trusted computer. On a shared host, use a dedicated HTTPS
hostname. Browser cookies are scoped to a host, across ports.

1. In the local owner dashboard, select **Companion → Access & sharing**.
   Select a registered project. If there is no dashboard, use the CLI below.
2. Issue a **Browser** key with progress only. Copy it from the one-time
   display. Open the Companion address on the same computer and sign in.
3. Compare job counts with the project's queue. A running job with an expired
   heartbeat is counted as uncertain. The page refreshes every 30 seconds
   while visible and when returning from the background.
4. Revoke the key in the owner dashboard, then refresh the Companion page.
   Access should end. Give each client its own key and add permissions as needed.

For an existing registered project named `demo`, the CLI writes the key to a
new file. Choose a private directory outside the repository with permissions
restricted to your account. The command prints only the grant ID and expiry.

```sh
fo companion issue demo tablet --client browser --hours 24 --allow usage --allow media --file tablet.key
fo companion list demo
fo companion revoke demo GRANT_ID
```

A key lasts 1–720 hours, with 24 hours as the default. The server stores a
digest of the key. Browser sign-in exchanges the key for an HttpOnly, SameSite
Strict session cookie for up to eight hours or the remaining key lifetime.
An HTTPS session uses a Secure host-only cookie. A new sign-in with the same
key replaces the previous session. Signing out ends that session. Revocation
also invalidates the underlying key. Changing the registered project path
blocks the old key while the path differs. Revoke keys before reusing a project name.

## Reach a private device

Use a private address reachable by the phone through your LAN or VPN. Obtain a
certificate trusted by the device for the chosen hostname. The example addresses
and paths below are placeholders. Bind to a single approved interface and
restrict inbound traffic to the intended devices. Keep the owner dashboard
and the local agent server off the network.

```sh
fo companion serve --bind 100.100.10.20 --port 8776 --origin https://coordinator.example.ts.net:8776 --cert /private/server.crt --key /private/server.key
```

Use the exact hostname and port on each client. The listener checks Host and
Origin and requires a certificate and key outside loopback. It ignores proxy
headers. Do not expose this service publicly. If a phone cannot connect, check
VPN reachability, certificate trust, hostname and firewall rules. Avoid disabling
certificate validation. No cloud relay, external fonts or analytics service is
needed for the browser.

## Connect Cherry Studio

Issue a separate MCP grant. A progress-only grant exposes `project_status`.
The optional `usage` permission adds `model_usage` with a 1–720 hour window.
The optional `media` permission adds `published_captures`, which lists titles,
timestamps, sizes and formats. Only the browser can play media or review results.

```sh
fo companion issue demo cherry --client mcp --allow usage --hours 24 --file cherry.key
```

- In [Cherry Studio Desktop](https://www.cherryai.com/docs/en/advanced-basic/extensions/mcp/),
  add a remote Streamable HTTP MCP server under Settings. Set its URL to the
  Companion origin followed by `/mcp`. Use the `Authorization` header with the
  value `Bearer YOUR_MCP_KEY`. Start the server and bind it to the chosen agent.
- On [Cherry Studio Mobile](https://cherryai.com/docs/en/mobile/plugins/),
  choose **Plugins → MCP → Custom**. Use the same endpoint with a separate key.
  For header authentication, enter `Authorization=Bearer YOUR_MCP_KEY`. Enable
  the service and add it to a Standard agent that supports tool calls.
- Check that the advertised tools exactly match the grant. Ask for Studio
  progress and the last 24 hours of measured calls. An agent cannot choose a
  different project, read source, issue a credential, submit a job, review
  a result or merge code through these tools.

Use a private, tool-capable model in the client for local-only operation.
The client decides where tool results are sent. A cloud model may receive
project, worker and model names or shared media titles. The browser works
without a model. Keep keys out of URLs, chat messages, screenshots and exported
client configurations. Treat user-provided titles and worker results as data.

## Share captures and review results

Import an owner-selected PNG screenshot or MP4 video as evidence. Verify the
content before sharing. Capture titles are visible to clients with media access.

```sh
fo artifact add demo replay.mp4 --kind evidence
fo companion publish demo ARTIFACT_ID "Trial 2 replay"
fo companion withdraw demo PUBLICATION_ID
```

The owner dashboard also offers **Private captures**. Publication checks
project, evidence type, signature, size (up to 1 GiB) and stored SHA-256. The
browser sees the latest 24 publications and can seek using HTTP byte ranges.
Each request verifies the file first. Large captures can take longer to start.
Playback depends on device codec support. Withdrawing blocks later requests
and preserves the private artifact. Already delivered bytes cannot be recalled.

The separate browser `review` permission exposes the request, criteria, revision
and evidence for up to 20 pending top-level handoffs. Grant it only to a trusted
reviewer. Confirm **Accept result** or **Decline** to close the exact result
shown. Stale, duplicate and cross-project decisions fail. Child decisions,
reroutes, releases, code merges and follow-up actions stay on the coordinator.
The owner's history records key issuance, browser sign-ins, revocation, media
changes and decisions. The regular team event log records handoff transitions.

## Measure model performance

Use **Companion → Model usage** or `fo insights demo --hours 24`. Metrics cover
worker attempts that finished during the selected period. A model or provider
label reflects the configured route at the time of the attempt. A CLI may choose
its own underlying model. Unknown labels and missing token reports stay unknown.
Historical Studio timing records contribute tokens only where one call can be
identified. Counts do not include unrelated processes or unrecorded provider use.

| Metric | Interpretation |
| --- | --- |
| Successful calls | The adapter returned successfully. Check tests and review outcomes separately. |
| First call | Successful earliest-started attempts divided by runs whose first attempt is in the window |
| Output tokens per second | Reported generated tokens divided by the sum of corresponding call durations, including waiting time. Concurrent calls overlap in wall time. |
| Cache percentage | Cached input divided by input for calls reporting both values |
| p95 | Nearest-rank 95th percentile of recorded call duration in milliseconds |
| Tokens per merge | All reported tokens in the window divided by distinct merged wins. Hidden for incomplete reporting or zero wins. |
| Verified per hour | Distinct winning runs marked verified and currently ready, merged, checkpointed or integrated, divided by window hours |
| Integrations reviewed | Studio integrations attributed to the winning review route. The author can be different. |

## Save a specialist

In **Companion → Specialists**, choose an allowed worker, mode and standing
instructions. **New task** queues an explicit single-worker plan in the chosen
lane. The request key makes retries of the same submission idempotent.
Editing requires a CLI and a project using Git worktrees. The project's
existing test and auto-merge policy applies. Advice requires an API worker
or a CLI with a read-only command. Use a loopback API worker for local-only
advice. A CLI owns its tools, network settings and login.

```sh
fo specialist add demo "Frame analyst" local-review ask "Only compare runs with matching replay settings."
fo specialist list demo
fo specialist queue demo PROFILE_ID "Describe the two timing samples in this request." --key trial-1 --lane batch
fo specialist remove demo PROFILE_ID
```

The profile pins the project, worker and relevant route configuration. A changed
route requires a new profile. Removed profiles leave existing jobs in the queue.
Cluster capacity, worker cooldowns and hardware restrictions still apply.
Profiles grant no new worker or project permissions.
