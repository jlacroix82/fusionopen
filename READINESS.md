# Project readiness and agent onboarding

Open **Projects** in the local owner dashboard. Choose a registered project, review the detected stack and decide what agents should preserve. Specify the target platforms, architecture, preferred compute, build and verification steps, quality criteria, approval boundaries and file rules. Use **Preview files**, inspect each proposed file, check the confirmation box and select **Approve and write**. No model, build, test, hook or Git command runs during onboarding. Registration and approval are separate steps.

## Try the CLI

```sh
fo project add ./my-game --name game
fo readiness audit game
fo readiness preview game --answers answers.json
fo readiness apply game --answers answers.json --approve <digest-from-preview>
fo readiness context game --agent hermes --file shaders/water.gdshader
fo readiness audit game
```

Use a JSON object with only the answers you want to override. Leave off the answers option to use reviewed defaults or the last approved answers. Everything in the answers may be read by project workers and committed to Git. Exclude credentials, private URLs and machine-specific paths.

```json
{
  "purpose": "Improve the harbor race",
  "platform": "Linux and Windows",
  "preserve": "Deterministic input replay and scoring",
  "quality": "Compare p95 and p99 frame times on the same device and route",
  "inference": "Owner-approved local workers only",
  "render": "GPU workstation",
  "protected": ["assets/originals/**"],
  "rules": {
    "shaders/**": "Compare matched captures under identical lighting.",
    "physics/**": "Run the fixed-input replay and compare finish times."
  }
}
```

## How the audit works

Discovery samples up to 4,000 entries through three directory levels, with up to 32 recognized manifests. It skips hidden, generated and dependency directories and links. It looks for Godot, Python, Node.js, Rust, Go, .NET and other build systems. Manifests above 256 KiB use file metadata. Suggestions use fixed command templates. A package script can inform a hint, but its body never becomes a command. Check configuration counts against your worker allow-list. No login, tool availability or runtime performance is tested here.

The audit identifies several common agent settings files by metadata and warns about long or differing top-level guides. Review their meaning yourself. Existing AGENTS.md and CLAUDE.md stay intact. Review any missing test command, isolation or editor capability separately. **Guide current** means the approved inputs and managed files match. It says nothing about passing tests.

## What approval changes

- `.fusionopen/project.yaml` carries the portable answers. The architecture, verification, quality, permissions and path rules are derived from those answers.
- Missing AGENTS.md and CLAUDE.md get short entry points. Matching guidance is listed under `.fusionopen/rules/paths.md` and `.claude/rules/fusionopen.md`.
- A private receipt under `FUSIONOPEN_HOME/readiness` binds the approval to this project name and resolved directory. Use the same preview and apply sequence with `--answers .fusionopen/project.yaml` on a second checkout, after reviewing the file. A clone alone grants no trust.
- The digest covers the answers, generated outputs, previous receipt, detected manifests and relevant registration and file state. Changed inputs require a fresh preview. Edited managed files and unsafe targets block publication. Back up edits, reconcile them in the questionnaire and restore or move conflicting files before trying again. Keep the project idle while publishing. Replacement is atomic per file, with rollback on ordinary failures. After a crash, inspect partial changes and remove a leftover receipt lock only after confirming no approval process is active.
- Re-run the audit after changing tools, frameworks or instructions. Drift never silently updates the local brief. Commit reviewed project files yourself if other checkouts or native CLI agents need them. Existing owner-written guides remain yours to maintain.

## Where rules apply

Ordinary FusionOpen tasks receive the shared brief. Studio and objective assignments with exact files also receive matching scoped instructions. Patterns use case-sensitive, project-relative shell wildcards where `*` can cross directory separators. Use `fo readiness context` with codex, claude, hermes or local to inspect the handoff. Owner MCP tools `project_readiness` and `project_context` are read-only. Companion access and remote permissions are unchanged.

Protected paths extend FusionOpen's existing scope and Git review checks. They include guide files, .claude and .fusionopen. Approved projects require worktree isolation for ordinary edit tasks. An owner can still explicitly force a blocked branch under the existing review policy. These checks govern assignment and integration. They do not sandbox external processes. Configure actual test commands, allowed workers and network restrictions separately. Answers never authorize shell execution, change a route, schedule work or grant access.

**Check verified lessons** or `fo readiness suggestions game` reads a current [learning link](LEARNING.md) on request. Review measured regression counts and copy useful checks into the questionnaire before previewing. Nothing is learned from free-form agent claims or published automatically.
