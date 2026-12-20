# Pair a lightweight worker

A lightweight worker handles a small, fixed set of tasks. It can come online,
check for one released request and go back to sleep. Start with a supported
computer running Python 3.11 or newer with TLS. Keep its current operating system.
The portable script has no mandatory third-party packages and starts no local
model, Hermes process, shell command or listening service.

## First connection

1. On the coordinator, register a project and start the [private relay](COORDINATOR.md).
   Pairing requires a live endpoint. A loopback endpoint works for tests on the
   coordinator itself. For another computer use the coordinator's reachable
   Tailscale address. Never expose the owner dashboard to workers.
2. Choose **Network → Pair lightweight worker**. Download `fo-edge.py` and
   transfer it privately to the intended device. A trusted copy can be reused
   across devices. It contains no invitation, account details or credentials.
3. Select one project. Leave just **Connection test** selected for a first probe,
   or explicitly include the desired operations. Choose **Create single-use QR**.
   Keep the dialog open until enrollment. The QR and invitation file grant the
   same one-time opportunity to request approval for ten minutes.
4. Scan the QR with a trusted local reader. On the worker, run the following
   command and paste the scanned text at the prompt. Check the relay address,
   project and capabilities before confirming.

   ```sh
   python fo-edge.py pair --name spare
   ```

   Without a camera, choose **Save text file**, transfer `invite.txt` privately
   and use `python fo-edge.py pair --file invite.txt --name spare`.
   To read a saved QR directly, install Pillow and zxing-cpp on the worker and
   use `--qr image.png`. Use a fresh profile name with `--profile NAME` for an
   additional pairing. Pass the same profile to subsequent commands.
5. Confirm the displayed device ID, project and offers in **Inbox**. Enter the
   separate approval code from the worker there within ten minutes. Never paste
   the invitation, QR, token or approval code into chat. Delete temporary copies
   of the invitation after use. Cancelling an unused QR invalidates it. Dismiss a
   pending device in Inbox or revoke an approved worker separately.
6. In **Network**, choose **Test** for the approved worker. Review and release
   the probe in **Inbox**. On the worker, run `python fo-edge.py run`.
   Look for the verified probe and a result awaiting review. Accept or decline
   the result. The worker now shows **Sleeping** until its next wake.

The installed CLI also exposes `fo edge pair`, `fo edge run` and
`fo edge benchmark`. To issue an invitation without the dashboard, run these
on the coordinator. Both commands require a new output filename.

```sh
fo edge export fo-edge.py
fo edge invite demo --offer probe,edge-frames --file invite.txt
fo edge cancel INVITATION_ID
```

The last command is optional and invalidates an unused invitation by its printed
ID. A new enrollment requires a new invitation. On the server only its digest,
scope, endpoint, expiry and cancellation ID are stored. The receiving worker
creates its own credential, pins the relay certificate and keeps its private
profile and any unsent receipt in `~/.fusionopen/edge/` or under
`FUSIONOPEN_HOME`. Protect the account and keep that directory out of Git.

## Try a real calculation

Open **Inbox → New handoff**, choose the approved project and pin the new
device. Enter the capability and input, add a review criterion, then save,
review and release the draft. The worker sees only the operation, task ID,
project, revision and necessary input. Project notes, source snapshots, adapter
arguments and follow-up requests are excluded.

| Capability | Input in the request | Evidence returned |
| --- | --- | --- |
| `probe` | A short description for the owner | Round-trip receipt |
| `edge-text` | Up to 2,000 characters of plain text | UTF-8 bytes, words, lines and SHA-256 |
| `edge-frames` | A JSON list of 1–256 positive frame times in milliseconds within the same text limit | Sample count, nearest-rank p50, p95, p99 and count above 1000/60 ms |

For example, release `[12, 14, 17, 16, 21]` to `edge-frames` and ask for the
number of frames over the 60 fps budget. Wake the worker once. Expect two over
budget, a median of 16 ms and p95 and p99 of 21 ms. This tests the transport
and calculation on supplied data. It does not execute a game or verify that
the values came from a real capture. Inputs are trimmed by the handoff service.
Keep sensitive data out of test requests.

The coordinator recomputes successful results before review. These intentionally
small workloads are useful for testing a device and its connection. Recomputing
them costs coordinator time. A faster microbenchmark alone cannot establish
that offloading a larger application will save time or energy.

## Scheduling and interruption

- Run `python fo-edge.py run` from an OS scheduler for one attempt. Alternatively,
  `python fo-edge.py run --every 300` repeats with a five-minute delay between
  attempts. The supported repeat interval is 30 seconds to one day. This process
  cannot wake suspended hardware or override mobile background restrictions.
- A worker checks for one task per wake. The scheduler still checks its project,
  approved offers, pause state and [availability rules](REGISTRY.md). The
  `on_wake` field in `hardware_plan` is advisory. A sleeping worker cannot be
  recommended as available now. A missed wake remains visible until it returns.
- A completed calculation is saved locally before delivery. If an acknowledgement
  is lost, the next wake retries that receipt before requesting another job.
  The same receipt can be acknowledged twice without recording a second result.
  Expired attempts cannot overwrite a later result.
- After a 90-second lease timeout, an unlaunched reservation can return to the
  queue. The three fixed portable tasks can safely repeat after an interrupted
  launch. After three interrupted launches the coordinator holds the request for
  owner review. Ordinary interrupted worker runs remain uncertain and require
  reconciliation. Revoking a running portable worker holds its request.
- The original project worker and hardware grants remain independent. Mapping
  an existing device never pairs it automatically. Enroll again to change the
  offers and revoke any obsolete pairing.

## What gets measured

Pairing normally shares OS, architecture, CPU thread count, physical RAM when
available and the median microseconds per operation across five short batches
of fixed text and frame data. No disk scan, GPU probe, inference request or
private files are involved. Use `--private` at pairing to omit these fields.
`python fo-edge.py benchmark` runs locally. Add `--publish` only to update
timings on an approved profile. Timings are self-reported and break otherwise
equal recommendations for the corresponding workload. They never enable work.

To opt in to live CPU and battery readings, install psutil on the device and add
`--share-vitals` to the run command. Missing required readings block dispatch.
Static hardware and timings remain on file. The owner can remove the pairing
to clear its device records. The read-only agent tools `device_registry` and
`onboard_device(role="edge")` help inspect devices and explain setup. Agents
cannot issue QR invitations or approve a device through these tools.
