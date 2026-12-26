# FusionOpen

One local harness for every AI agent and model you pay for. Give it a task in any
of your projects; it decides which agent should do it (Copilot Fusion-style
routing), runs that agent in an isolated git worktree, checks the result, escalates
if needed, and leaves a branch for you to review.

- **Subscriptions as agents.** Claude Code, Codex, Antigravity, Gemini CLI and Copilot CLI
  run as their official CLIs, signed in with their own login, each in its own profile folder.
- **API keys and local models as models.** OpenRouter, OpenAI, Anthropic, OpenCode Zen,
  and any OpenAI- or Anthropic-compatible server, including local ones (Ollama, LM Studio, llama.cpp, vLLM and more).
  Use them for answers, planning and judging, or as file-editing agents through OpenCode.
- **Pick your orchestrator.** Rules, a planner model, or let Claude Code / Codex / Hermes
  lead by calling FusionOpen over MCP.
- **Persistent objectives.** Queue approved milestones, test each checkpoint and
  inspect the evidence before merging. See the [coordinator guide](COORDINATOR.md).
- **Adaptive collaboration in 0.26.** [Prepare a local Studio round](COLLABORATION.md)
  with a blind test designer, peer challenges, bounded feedback and metered waves.
  Assign independent test editors and measure checked integrations per million tokens.
- **Optional integrations in 0.26.** [Owner settings](SETTINGS.md) start home inventory,
  NOCA, graphics replay, visual QA, race telemetry and Companion media sharing off.
  Use **Settings** or `fo features list` on each coordinator.
- **Execution traces in 0.25.** [Replay a run and evaluate the team](TRACING.md).
  Inspect what happened at any step, compare matched checks, and review time, reported
  tokens and repeated prompts. Replay works offline and never launches workers.
- **Project readiness in 0.24.** [Onboard a repository and its agents](READINESS.md).
  Inspect the stack and missing checks, review scoped guidance, then approve exact files
  from the owner dashboard or CLI. Discovery never runs project commands.
- **Continuous evaluation in 0.23.** [Track verified improvements per node-hour](LEARNING.md).
  Compare recorded and simultaneous starts, review regressions, screen candidates on matched
  courses and build a local evaluation dataset without changing live schedules or model weights.
- **Full-run research in 0.22.** [Compare dispatch policies and timeout costs](RESEARCH.md#offline-studies-in-022)
  on completed Swarm traces. Cross-check the result on later waves, inspect different routes
  and optionally follow a growing export. The planner keeps live limits unchanged.
- **Research observations in 0.21.** [Review the overnight backlog and morning report](RESEARCH.md).
  Check production ownership, watchdog health and budget limits. Simulate reservations without sending work.
- **Mobile Studio in 0.20.** [Mark a frame and send directions](COMPANION.md#mobile-studio-in-020).
  Grant decisions, local advice or one proposal round separately.
- **Activity in 0.19.** [Keep specialist conversations and gate individual Studio edits](ACTIVITY.md).
- **Serving profiles in 0.18.** [Describe local engines and Dynamo](INFERENCE.md#serving-profiles-in-018),
  group proposal prefixes and compare concurrency from recorded work.
- **Predictive inference in 0.17.** [Preview a batch](INFERENCE.md) against
  project permissions, observed call times, protected slots and optional API
  quotes. Compare completed workloads offline. Jarvis and Companion can explain
  the recommendation without starting work. Local-only advice is the default.
- **Companion in 0.16.** [Connect a phone or Cherry Studio](COMPANION.md) to
  one project. Inspect queue activity, see model usage and stream selected private
  captures. Give a trusted browser permission to decide completed handoffs.
  Save specialist instructions and queue work from the owner dashboard.
- **Lightweight workers in 0.15.** [Pair a spare device](EDGE.md) with a one-use QR,
  measure two small workloads, and schedule one request per wake. The portable
  Python script runs without a model, Hermes or third-party packages.
- **Universal device registry in 0.14.** [Map phones, sensors, workstations and storage](REGISTRY.md)
  by location, role and capability. Restrict paired workers and linked GPU stations by
  power, battery, CPU, temperature or connection. Mapping grants no access.
- **Continuous quality checks in 0.13.** [Analyze saved builds](QUALITY.md),
  inspect recurring failures and bring reviewed lessons into new Studio boards.
  Pin numeric limits to require fresh measurements before integration.
- **Hardware and tools in 0.12.1.** [Preview device matches](HARDWARE.md)
  using OS, CPU architecture, thread count, RAM, GPUs and installed tools.
  Saved snapshots have no age limit. Pairing permissions and current availability still apply.
- **GPU workstations in 0.12.** [Benchmark and route a replay](GPU.md) using
  its measured frame times, current availability and the requested capture method.
  Inspect the selection before queuing one run. The optional Godot driver checks
  a private NOCA screenshot against the rendered viewport at every cue.
- **Visual QA in 0.11.** [Review repeatable captures](VISUAL-QA.md) from
  saved footage or an optional NVIDIA NOCA desktop. Reserve one workstation
  per board session, compare matching frames and export published owner choices.
  A local vision worker can advise on request. No model runs during capture.
- **Studio in 0.10.** [Draft up to 128 local proposals](CONTINUITY.md), review
  them before editing, compare captures and save a verified private Git checkpoint.
  The dashboard tracks token reuse and request times when reported.
- **Studio in 0.9.** [Start a shared work board](STUDIO.md) for a single Git
  project. Let a scout discover tasks, split independent edits across worktrees
  and require a fresh integration test and separate review for each change.
  Track dependencies, peer suggestions and worker replacements in the dashboard.
- **Experiment evidence in 0.8.** [Compare saved builds](EVIDENCE.md), trace
  numbers to their test protocols, inspect local frames and score a director's
  claims. Six advisory MCP tools work without starting a new experiment.
- **Technical director in 0.7.** [Start from a goal](DIRECTOR.md), review ranked
  options and let the director reassess each tested change within your file,
  time and step limits. Observe an existing build without assigning any edits.
- **Cluster scheduling in 0.6.** [Share a local inference pool](CLUSTERS.md)
  across projects and paired workers. Protect interactive requests, expand
  overnight capacity and stop new work when a capacity report expires.
- **File limits in 0.5.** Choose the exact files a planner may change after your
  listed milestones pass. Inspect declared and actual changes, recover the last
  passing checkpoint, and verify a local correction before merging.
- **Overnight work.** Send one pinned Git revision to a trusted worker,
  collect a verified artifact, reserve capacity and review a morning briefing.
  [Run a bounded batch or pair a Hermes reviewer](OPERATIONS.md).
- **Distributed teams.** Pair devices, request work by capability, answer
  blocking questions and share selected project knowledge from one inbox.
  [Test a connection without running a model](TEAMS.md).
- **Your folders, your merge.** Objectives require Git worktrees and an explicit
  merge. One-off tasks honor your project's isolation and auto-merge settings.

## Install

```bash
pip install -e ".[mcp]"      # Python 3.11+
fo init                       # creates ~/.fusionopen/config.yaml
fo doctor                     # which CLIs are installed, signed in, which keys are set
```

### Platforms

FusionOpen's core uses Python, PyYAML and Segno. The same package runs on
every OS and chip. CI runs the full test suite on each of these on every push:

| OS | x64 | ARM64 | x86 (32-bit) |
|---|---|---|---|
| Linux | yes | yes | n/a |
| Windows 10/11 | yes | yes | yes |
| macOS | not tested | yes | n/a |

You also need `git` on PATH (for worktrees), plus whichever agent CLIs you enable. Those
CLIs come with their own per-platform installers; on Windows, npm-installed CLIs such as
`claude.cmd` are found the same way as on Linux.

**From a release (no Python needed).** Each GitHub Release has a single-file `fo`
executable per platform: `fo-linux-x64`, `fo-linux-arm64`, `fo-windows-x64.exe`,
`fo-windows-arm64.exe`, `fo-windows-x86.exe`, `fo-macos-arm64`, plus `SHA256SUMS.txt`.
Download yours, put it on PATH (on Linux and macOS, `chmod +x` it first), and run `fo init`.
The executable has the owner dashboard built in. Use the Python wheel with
`[mcp]` for local agents or `[companion]` for the optional remote service.

**From the pip package.** Releases also carry a wheel and sdist:

```bash
pip install fusionopen-0.25.0-py3-none-any.whl          # Linux / macOS
py -m pip install fusionopen-0.25.0-py3-none-any.whl    # Windows
```

On Windows, if `fo` is not found after install, add the Scripts folder pip prints to PATH,
or run `py -m fusionopen`.

### Building it yourself

```bash
pip install build pyinstaller
python -m build                                   # dist/*.whl and dist/*.tar.gz
pyinstaller --onefile --name fo --collect-data fusionopen packaging/fo_entry.py
                                                  # dist/fo (dist\fo.exe on Windows)
```

PyInstaller builds for the machine it runs on, so build on each OS and chip you need.
The release workflow (`.github/workflows/release.yml`) does that on GitHub's hosted runners:
push a tag that matches the version in `pyproject.toml` (for example `v0.1.0`) and it builds
the wheel, sdist and every executable, smoke-tests each one, and publishes the Release.
Run it by hand from the Actions tab to get the same files as build artifacts without a release.
Packaging pull requests build and verify every platform without retaining duplicate binaries.

## Sign in and add keys

```bash
fo auth claude     # runs `claude auth login` into ~/.fusionopen/profiles/claude/default
fo auth codex      # runs `codex login` (ChatGPT sign-in) into its own CODEX_HOME
fo auth antigravity
export OPENROUTER_API_KEY=...  ANTHROPIC_API_KEY=...  OPENAI_API_KEY=...  OPENCODE_API_KEY=...
```

Turn workers on or off and add your own in `~/.fusionopen/config.yaml`. Every CLI
preset's command can be overridden there if a CLI's flags change.

### Why sign-ins work this way (terms of service)

- Anthropic allows Claude Free/Pro/Max sign-ins **only inside Claude Code and claude.ai**;
  reusing the OAuth token in other software (including the Agent SDK) is prohibited.
- Google allows running the **unmodified** Antigravity CLI headless or as a subagent, and
  forbids reusing its tokens, using it as a raw model proxy, or pooling entitlements.
- So FusionOpen never reads, copies or forwards any CLI's token. It only hands the official
  CLI a whole task. API keys are the only credentials it uses directly.
- Several accounts with one vendor: bind each to a project (`--workers`) rather than hopping
  accounts whenever one hits its limit. When a worker hits a limit FusionOpen cools it down
  and moves to the *next worker in the plan*, not to another account of the same vendor.

## Two ways to drive a CLI: print mode and ACP

Every cli worker has a `transport`:

- **`print`** (default) runs the CLI's headless one-shot mode (`claude -p`, `codex exec`, ...)
  and reads what it prints.
- **`acp`** starts the CLI's own [Agent Client Protocol](https://agentclientprotocol.com)
  server and talks JSON-RPC to it over stdin/stdout, the way an editor such as Zed does.
  FusionOpen opens one session in the run's worktree, sends the task as one prompt and
  collects the answer.

What ACP adds:

- **A real outcome.** The agent reports why it stopped (`end_turn`, `refusal`, `max_tokens`,
  ...) instead of FusionOpen guessing from an exit code.
- **Tool calls in the audit log.** Each attempt's `fo audit` record lists the agent's tool
  calls (kind, title, status), any permission FusionOpen refused, and any refused write.
- **FusionOpen answers the permission prompts.** In read-only runs (ask, review, critique
  reviewers) it allows reads and searches and refuses edits, deletes and commands itself,
  instead of relying on a CLI flag. In code runs it allows each action once.
- **File access stays in the worktree.** Reads and writes the agent sends through the client
  are refused outside the run's folder, and every write is refused in read-only runs.
- **Clean timeouts.** On timeout FusionOpen sends `session/cancel` before stopping the process.

| Preset | ACP server command | Notes |
|---|---|---|
| `agy` (Antigravity) | `agy acp` | Default for the `antigravity` worker. |
| `gemini` | `gemini --acp` | |
| `copilot` | `copilot --acp` | |
| `opencode` | `opencode acp` | The model comes from OpenCode's own config, not `model:`. |
| `codex` | none | Codex has no built-in ACP server; it stays on print mode. You can point `acp_command` at a separate adapter if you choose one. |
| `claude` | not allowed | Claude Code has no ACP server of its own. The ACP adapters for it run on the Agent SDK, which Anthropic does not allow with a subscription sign-in, so config loading rejects `transport: acp` for it. |

```yaml
workers:
  gemini:
    type: cli
    preset: gemini
    transport: acp
    acp_mode: null            # optional: a session mode id to select after the session opens
    acp_readonly_mode: null   # optional: a session mode for read-only runs
  my-agent:                   # any other ACP agent
    type: cli
    transport: acp
    acp_command: [my-agent, --acp]
```

`fo doctor` checks each ACP worker by starting its server and running only the `initialize`
handshake. That sends no prompt and uses no quota. It shows the protocol version, the
agent's name and version, and the sign-in methods it offers.

ACP does not change the sign-in rules above. The CLI still signs in with its own login and
keeps its own token, and FusionOpen still only hands it whole tasks.

## Register projects

```bash
fo project add ~/code/my-app --test "pytest -q"           # name defaults to the folder name
fo project add D:/work/site --name site --workers codex,claude --effort high
fo project list
```

Put an `AGENTS.md` in each project (symlink it as `CLAUDE.md` / `GEMINI.md`) so every agent
follows the same rules.

## Run tasks

```bash
fo run "Fix the flaky login test" -p my-app             # code: lands on a branch
fo run "Why is startup slow?" -p my-app                 # ask: read-only answer
fo run "Add rate limiting to the API" -p my-app -e high # cascade: cheap first, escalate on failure
fo run "..." -w claude,codex --pattern cascade          # choose workers yourself
fo run "..." --dry-run                                  # show the plan only
fo run "..." --pattern critique -w claude,codex,local-coder   # claude builds, the others review
fo run "..." --pattern fanout -w claude,codex,opencode-local  # all try in parallel, best wins
fo inbox ; fo runs ; fo show <run> ; fo diff <run> ; fo accept <run> ; fo discard <run>
fo audit [<run>]
```

Inside a registered folder `-p` is optional.

### Patterns and effort

| Effort | Pattern | What happens |
| --- | --- | --- |
| standard | single | First worker in the plan does it; later ones only take over if it can't run (error or usage limit). |
| high | cascade | Workers try in order, cheap first. Each attempt is judged by the project's test command and, if `judge.worker` is set, a reviewer model. A rejected attempt's feedback goes to the next worker. |
| max | critique | One CLI worker implements and the others review the diff in parallel. The implementer can revise once. Explicit critique needs at least one separate reviewer. |
| (explicit) | fanout | Up to `fanout_max` (default 3) CLI workers try in parallel worktrees. Only actual changes that pass any configured tests can win. The judge chooses among those changes, or the smallest diff wins. |

The rules planner treats direct requests like "Can you implement inventory?" as **code**.
Questions like "Can you explain how to implement inventory?" remain **ask** (read-only).
Review requests are **review** (read-only). Use `--dry-run` to check the plan first.

FusionOpen compares the Git tree before and after each editing step, including commits
the worker made itself. In a Git project, an unavailable or invalid configured cascade
judge, a failed or empty critique review, or a failed or unchanged requested revision
leaves the branch **blocked** in `fo inbox`. Inspect the attempts with `fo show <run>`.
An incomplete critique stops before tests. Only a standalone `LGTM` counts as approval.

## Safety: floors, auto-merge, inbox, audit

Modelled on OpenWorker's approval tiers.

1. **Hard floors.** A finished branch that touches protected paths (`.env*`, keys, `secrets/`,
   `.github/workflows/`), changes more than 3,000 lines or deletes more than 25 files is
   **blocked**. It sits in `fo inbox` and only merges with `fo accept <run> --force`.
2. **Earned autonomy.** Opt a project into auto-merge and small diffs (default 150 lines) that
   pass its test command merge on their own. If the project changed during the run, the
   combined code is tested first. A failure or conflict leaves the run in the inbox:
   `fo project add ~/code/app --test "pytest -q" --auto-merge [--reviewer local-coder]`.
3. **Reviewer circuit breaker.** With `--reviewer`, an api model must APPROVE each auto-merge.
   After 3 rejections in a row, auto-merge switches itself off for that project until
   `fo policy reset <project>`.
   A merge that conflicts is backed out, so your checkout never keeps conflict markers.
4. **Inbox and audit.** Everything else waits in `fo inbox`. Every run, attempt, verdict,
   cooldown, merge and policy decision is appended to `~/.fusionopen/audit.jsonl` (`fo audit`).

Global defaults go in `config.yaml`; per-project overrides in `projects.yaml`:

```yaml
# config.yaml
safety:
  protected_paths: [".env", ".env.*", "*.pem", "*.key", "**/secrets/**", ".github/workflows/**"]
  max_changed_lines: 3000
  max_deleted_files: 25
auto_merge:
  enabled: false
  max_changed_lines: 150
  require_tests: true
  reviewer: null
  breaker: 3
```

Claude Code uses `acceptEdits`. Codex uses `--sandbox workspace-write` for edits and
`--sandbox read-only` for questions and reviews. Git projects use temporary worktrees
by default. Folders registered without Git are edited in place.

## Dashboard and scheduled runs

Open **Objectives** to plan a supervised task or a batch of changes. **Queue**
shows saved assignments and the review inbox. **Network** combines configured
workers, approved devices and a user-maintained inventory. See the [walkthrough](COORDINATOR.md)
for rescue workers, handoffs, interruption recovery and offline model comparisons.

```bash
fo serve                       # http://127.0.0.1:8765 : workers, inbox with diffs, runs, schedules, audit
fo schedule add "0 2 * * *" "Update dependencies and fix what breaks" -p my-app -e high
fo schedule list ; fo schedule run <id> ; fo schedule remove <id>
fo scheduler                   # scheduler without the dashboard
```

The dashboard listens on localhost only, and every action (run, merge, discard, schedule)
needs a per-launch token that is embedded in the page. Schedules fire while `fo serve` or
`fo scheduler` is running. Scheduled runs follow the same rules as any run: they land on a
branch, hard floors apply, and only a project's own auto-merge rules can merge without you.

To reach FusionOpen from Slack, Telegram or Discord, connect Hermes to `fo mcp` (below) and
use Hermes' messaging gateway; FusionOpen doesn't duplicate it.

## Orchestrators

```yaml
orchestrator:
  kind: rules            # rules only, no model call
# or
orchestrator:
  kind: model
  model: local-coder     # any api worker; falls back to rules if it fails
```

Override per run with `-o rules|model`.

### Agent as orchestrator (Claude Code, Codex, Hermes)

Run FusionOpen as an MCP server and let your favourite agent lead. It sees your projects
and workers and calls `run_task` with the workers it wants (or none, to let FusionOpen plan).

```bash
claude mcp add fusionopen -- fo mcp            # Claude Code
codex mcp add fusionopen -- fo mcp             # Codex
```

Hermes (`~/.hermes/config.yaml`):

```yaml
mcp_servers:
  fusionopen:
    command: fo
    args: [mcp]
```

For durable work, keep `fo coordinator` or `fo serve` running on the same host.
Use `submit_task` with a stable request key and poll `task_status`. For multi-step work
use `draft_objective`. A lead can read `list_objectives` and `objective_handoff`
and suggest one `propose_milestone` after
the last merge. The owner approves new scope and merges in the dashboard or CLI.
The original `list_projects`, `list_workers`, `plan_task`, `run_task`, `run_status`,
`run_diff`, `inbox` and `recent_runs` tools remain available.

## Local Models

Any local server that exposes an OpenAI-compatible API (`/v1/chat/completions`) works,
and so does one with an Anthropic-compatible `/v1/messages` (set `kind: anthropic` on the
provider). Point the `local` provider at yours:

| Server | Default base URL |
| --- | --- |
| [Ollama](https://ollama.com) | `http://localhost:11434/v1` |
| [LM Studio](https://lmstudio.ai) | `http://localhost:1234/v1` |
| [llama.cpp server](https://github.com/ggml-org/llama.cpp) (`llama-server`) | `http://localhost:8080/v1` |
| [vLLM](https://github.com/vllm-project/vllm) | `http://localhost:8000/v1` |
| [LocalAI](https://localai.io) | `http://localhost:8080/v1` |
| [Jan](https://jan.ai) | `http://localhost:1337/v1` |
| [text-generation-webui](https://github.com/oobabooga/text-generation-webui) | `http://localhost:5000/v1` |
| [KoboldCpp](https://github.com/LostRuins/koboldcpp) | `http://localhost:5001/v1` |
| [SGLang](https://github.com/sgl-project/sglang) | `http://localhost:30000/v1` |

These are each project's usual defaults; check your server's settings if you changed the port.
A server on another machine on your network works too: use its address instead of `localhost`.

```yaml
providers:
  local:
    base_url: http://localhost:11434/v1   # Ollama
workers:
  local-coder:
    type: api
    provider: local
    model: qwen3-coder                     # the model name your server uses
    tier: cheap
    enabled: true
```

Then enable `local-coder` (answers, planning, judging) and, if you have OpenCode installed,
`opencode-local` (a file-editing agent driven by that model). Run several local servers by
adding more providers (`local-ollama`, `local-vllm`, ...).

Example: a coding model on a single large GPU with vLLM.

```bash
vllm serve Qwen/Qwen3-Coder-30B-A3B-Instruct --port 8000 --max-model-len 65536
```

### Compatibility

FusionOpen doesn't keep a list of supported servers: if it speaks the OpenAI or Anthropic API,
it should work. What does vary is **tool calling**, which depends on both the server and the
model (and sometimes a server flag, such as vLLM's `--enable-auto-tool-choice`). FusionOpen's
api workers only need plain chat, so tool calling matters for the OpenCode-driven agent.

`fo doctor` probes every local endpoint and shows what yours actually supports:

```
endpoints (reachable, models, chat, tool calling):
  local          http://localhost:11434/v1  models=4  model=qwen3-coder  chat=yes  tools=yes
```

`fo probe <provider> [-m <model>]` tests one endpoint, and `fo doctor --remote` also probes
the remote providers your enabled workers use (that spends a few tokens).

## Files

```
~/.fusionopen/
  config.yaml        workers, providers, orchestrator, rules, judge
  projects.yaml      the folders you registered
  ledger.sqlite      jobs, checks, objectives, inventory, pairings, handoffs, memory, events
  devices/           private outbound credentials on each paired device
  runner.yaml        optional local commands keyed by project and capability
  audit.jsonl        append-only audit trail
  schedules.yaml     recurring tasks
  profiles/<cli>/    each CLI's own sign-in, kept by that CLI
  worktrees/         per-attempt git worktrees
```

## Status

Done: CLI and API adapters, rules and model orchestrators, Single / Cascade / Critique /
Fan-out, worktrees, ledger, hard floors, auto-merge with reviewer circuit breaker, inbox,
audit log, MCP server, web dashboard, scheduled runs, ACP transport, local coordinator,
tested objective batches, rescue and review, offline model comparison, paired workers,
project memory and reviewed handoffs.

CLI flags verified: Claude Code (`-p`, `--output-format`, `--permission-mode`, `auth login`).
Codex, Antigravity, Gemini, Copilot and OpenCode presets follow their documented headless
and ACP modes (tested against a protocol-level fake agent, not the live CLIs); check `fo doctor` and override `command:` in config if a flag has changed.

MIT licensed.
