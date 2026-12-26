# Adaptive collaboration in 0.26

Start from a [Studio board](STUDIO.md) with a registered Git project, a real project test and a separate reviewer. A fixed proposal round still works as before. Existing drafts keep their original route, assignments and launch permissions.

## Prepare and inspect

In **Studio**, open a draft with work items. Under **Explore alternatives** choose a local worker, expand **Adaptive collaboration**, select a test route and set the limits. Review the draft before launching. The equivalent CLI sequence is below.

```sh
fo studio prepare BOARD proposer --adaptive --tester critic --parallel 8 --max-tokens 32000 --minutes 45
fo studio show BOARD
fo studio launch BOARD
fo studio show BOARD --events 100
```

Use your registered worker names. Both proposal routes must be project-approved pooled loopback APIs. Omitting `--tester` starts a fresh call on the proposer route. A fresh context is a blind first pass. Different names can still point to the same model. Choose separate models for stronger independence.

Each item initially offers four read-only assignments.

1. An explorer proposes a solution. A tester designs a regression check without seeing the explorer's output.
2. The tester challenges the idea using the first two answers and scoped peer notes.
3. The proposer addresses the objections or offers a different approach.

Use `--file` for custom [CSV briefs](CONTINUITY.md). Each item needs one role named `Regression test`. The other roles run in file order as exploration, challenge, then refinements. The total is limited to 128 briefs. Choose compatible assignments for these phases.

## What changes between waves

The first wave admits up to two slots. The queue still enforces global pause, pool limits, protected capacity, cooldowns, project scope, route fingerprints and the original deadline. A wave waits for all its leases, including uncertain ones. Successful waves grow by one slot. An unusable or repeated answer halves the next width. Two such results on one item stop its remaining refinements. Repetition compares same-item answers after normalizing case and whitespace. Blind tests are excluded from duplicate matching.

A `HELP:` or `RISK:` prefix can prioritize an existing follow-up. It grants no extra calls. Challenges and refinements receive up to five earlier same-item responses and three scoped peer notes, truncated and marked untrusted. Answers cannot authorize work, run commands or establish success. The owner selects advice for the editor after review. A new board starts with its own history.

The default parallel ceiling is four. The default 32,000-token threshold covers reported proposal input and output, including unsuccessful calls. Cached input is counted once. New admissions stop when usage is missing, the threshold is reached or the largest measured call no longer fits. Calls already claimed can take the total over the threshold. This is a scheduling limit, not a provider spending guarantee. `fo studio hold BOARD` pauses new work. Resume with `launch` or resolve reservations and `close` to review what returned. Editing requires a separate Studio start.

## Give a test author a real assignment

For executable regression tests, include at least two approved CLI editors on the draft. Use **Add item → Independent test author** or the following commands before starting edits.

```sh
fo studio add BOARD "Handle an empty queue" --file src/queue.py
fo studio add BOARD "Test an empty queue and a retry" --test-author tester --file tests/test_queue.py --after IMPLEMENTATION_ITEM
```

Reserve a separate reviewer. The test author only receives test items assigned to that editor. Implementation and test file lists must be disjoint. Use files covered by the project test command. Proposals require existing committed text files. The implementation can run before its dependent regression item, so confirm both have integrated before accepting the board. Failed items stay subject to normal owner review. The coordinator never gives the model extra paths or modifies the test command.

## Evaluate the result

**Studio → Team evaluation** and the existing Hermes tools `studio_board` and `studio_proposals` expose the results. Each verified team integration needs the recorded project check on the integrated revision and an accepted independent review. The total covers reported proposal, scout, editor and reviewer usage. Coordination is the non-editor portion. Missing call usage suppresses the rate. A traced project check that fails before calling the reviewer consumes zero review tokens. Time to first integration starts with the first claim and includes owner pauses. Integrations are a process measure. Product improvement needs separate matched evidence.

On adaptive boards, the coordinator tries unused editors first, then favors lower measured edit cost per checked integration among available editors. Incomplete edit usage falls back to ordinary load balancing. Scores stay local to the board and do not assign a combined test result to a model's personal scorecard.

Compare a fixed board and an adaptive board on the same revision, tasks, models, token allowance and unseen checks. Include invalid answers and coordination calls in the denominator. Keep held-out outcomes away from the proposal prompts. Use [execution traces](TRACING.md) to investigate individual failures.
