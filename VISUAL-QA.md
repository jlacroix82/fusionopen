# Studio visual QA

> From 0.26, use [Settings](SETTINGS.md) on the coordinator. Turn on **Studio visual QA** to inspect captures and **NOCA desktop control** for desktop capture.

For automatic GPU selection and dedicated, on-demand NOCA sessions see
[GPU workstations](GPU.md). The manual grants below are independent.

Review the same moments across builds from **Studio → Visual QA**. You can use
recordings alone. Desktop access, model calls and training exports are separate
owner actions. No new schedule or service starts on upgrade.

The CLI bundles include Pillow. From source, use
`python -m pip install ".[visual]"`. For MP4 sampling, put FFmpeg on the
coordinator's PATH. The decoder runs on that machine, so use trusted local
footage. The native dashboard remains on loopback.

## Compare two recordings

1. Register an MP4 or opaque PNG as project evidence. Attach it to a known
   revision of the board. Use builds with the same inputs, camera and resolution.
2. Choose **Sample file**. Give the replay and camera stable names. Set the
   clip start in milliseconds and list up to 12 increasing offsets from that
   start, between 0 and 120000 ms. A still image takes a single cue and no
   start offset. Sample the other build using the same cue list.
3. Choose **Compare takes**. Enter a question such as “Can I still see the
   ramp through the spray?” Set a change threshold and optionally a rectangle
   in pixels measured from the top left.
4. Open **View A/B** and move the divider, or inspect both frames side by
   side. Inspect the full motion in the original recordings before judging
   timing or gameplay. A preference creates a proposal in project memory.

For example, these commands sample a three-second window beginning 12 seconds
into each saved replay. Replace the capitalized identifiers with local IDs.

```sh
fo artifact add PROJECT before.mp4 --kind evidence
fo studio link BOARD FILE_A Baseline BASE_GIT_ID
fo artifact add PROJECT after.mp4 --kind evidence
fo studio link BOARD FILE_B Candidate ACCEPTED_GIT_ID
fo qa sample BOARD FILE_A --replay course-1 --camera chase --start-ms 12000 --cues 0 1500 3000
fo qa sample BOARD FILE_B --replay course-1 --camera chase --start-ms 12000 --cues 0 1500 3000
fo qa compare BOARD TAKE_A TAKE_B "Is the exit visible?" --limit 15 --region 200 100 320 160
fo qa show BOARD
```

Studio checks project, board revision, file integrity, capture size, cue list,
replay and camera labels. Linked evidence may be up to 96 MiB. Individual
frames must be opaque PNGs up to 16 MiB, 9 megapixels and 8192 pixels per side.
The capture origin, revision, request timing and frame digests stay with the
take. Labels and cues are provided by the operator. They cannot prove which
build produced a video, establish precise playback synchronization or measure
frame time. A desktop run records request offsets and round-trip times. Late
requests are visible. Prefer timestamped video for fast motion.

A changed pixel differs by at least 16 out of 255 in any RGB channel. The
report gives the changed fraction, mean absolute error across RGB channels
and mean brightness for each side. A flag means the changed fraction exceeded
your threshold. Inspect the actual image before deciding whether that change
is desirable. Each ordered pair of takes supports one set of measurements.
Resample for another region or threshold.

## Optional NOCA workstation

Use a dedicated machine or isolated graphical session with no personal
windows or secrets. The entire screen is captured, including other visible
applications. Install NVIDIA's standalone computer controller separately.
The [controller setup](https://docs.nvidia.com/noca/docs/how-it-works/controllers/deployment)
describes TLS, bearer credentials and scopes. Check
[platform requirements](https://docs.nvidia.com/noca/docs/quickstart/requirements)
before provisioning. The Linux target needs X11 and a compatible window
manager. FusionOpen talks directly to the computer controller. It does not
deploy a VM, use the native planner, install OpenShell, or request access
to the browser or shell controllers.

Give the client a dedicated `computer.observe.visual` token and the trusted
CA certificate. Store the client token alone in an owner-only file outside
the project. Restrict the file to the account running the coordinator
(mode 0600 on Unix, private ACL on Windows). Use HTTPS with a literal
loopback, private LAN, tailnet or IPv6 ULA address and a matching certificate
IP subject alternative name. Default port is 8000. Only expose the controller
to the coordinator. Proxy settings and redirects are ignored.

```sh
fo desktop register render-01 PROJECT --url https://127.0.0.1:8000 --ca /private/ca.pem --token-file /private/token
fo desktop list
fo desktop reserve render-01 BOARD --minutes 10
fo qa capture BOARD render-01 LEASE REVISION --replay course-1 --camera chase --cues 0 1000 2000
fo desktop release render-01 LEASE
```

Alternatively, provision an observation profile on the coordinator under
`$FUSIONOPEN_HOME/controllers/render-01/` (default home `~/.fusionopen`).
Place `ca.pem`, `token` and a `controller.json` containing
`{"project":"PROJECT","endpoint":"https://127.0.0.1:8000"}` there.
Enter `render-01` under **Network → Register a NOCA desktop**. The browser
never receives the token or credential paths. A registration is a grant,
not a connection test. Network shows availability and the last completed
capture. Register each physical display only once, including network aliases.

Reservations last 1–60 minutes. One board owns each desktop at a time. A
capture requires the current lease and respects the global dispatch pause.
Release or disable an idle workstation from Network. To remove its grant use
`fo desktop manage render-01 forget`. If a process disappears during capture,
an expired reservation stays uncertain. After confirming the old process
has stopped, use `fo desktop release render-01 LEASE --recovered`.

### Optional replay button

Only the local CLI can provision a click. On a dedicated target use a
separate token scoped to `computer.observe.visual,computer.act.visual`.
Register with `--reference approved.png --button X Y`, selecting a
distinctive point on the replay control in an approved full-size screenshot.
Only the dimensions, coordinates and digest of a 64 × 32 RGB patch around
that point are retained for matching. Keep the cursor clear of that patch.

Select **Click the pinned replay button once** or pass `--trigger` for that
capture. FusionOpen takes a fresh observation and checks the dimensions and
patch before sending one state-bound click. Sampling starts after controller
confirmation. A matching patch cannot authenticate an application. A click
receipt does not prove playback started. Check the target on any failure.
The coordinator never retries the click automatically.

## Local advice and visual learning

`fo qa review BOARD PAIR WORKER` queues one batch request for a project-approved,
pooled loopback API worker. Select a model that actually accepts images. The
local endpoint receives the question and a side-by-side sheet, each side
bounded to 960 × 720. Verify where that endpoint routes requests. There is no
cloud fallback. The worker has no tools or voting authority. The read-only
Hermes MCP tool `visual_qa` returns checks, decisions, reservation summaries
and advice. Model text and desktop contents are untrusted.

Use **View A/B** or `fo studio judge PAIR after "The ramp stays visible"`.
Publish the proposed note separately in the team inbox. Only then can a
future board select it as project memory. To create a private dataset use
`fo qa export BOARD NEW_DIRECTORY`. It writes verified PNGs and a
`preferences.jsonl` completion record with cue, provenance, question,
measurements and owner choice. Only published before/after decisions with
a difference in the measured area qualify. Ties, inconclusive judgments
and model answers are excluded. Keep this material outside Git. Export
never starts training or uploads data.
