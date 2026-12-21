# Activity and persistent specialists

Select **Companion → Activity** on the owner dashboard. Switch projects to
see their open decisions, Studio events, recent assignments and specialist
threads. The CLI equivalents are:

```sh
fo activity show demo
fo activity ask demo BOARD ITEM "Harbor lighting?" "Warm sunset" "Cool dusk"
fo activity answer demo DECISION "Cool dusk"
fo activity talk demo SPECIALIST "Which changes need regression tests?" request-01
fo activity session demo SPECIALIST sleep
fo activity session demo SPECIALIST wake
fo activity session demo SPECIALIST reset
```

The trusted lead can open a choice with `studio_question` and list questions
with `pending_decisions`. Each waiting non-contest Studio item can have one
choice of two to six options. The gate controls editing, not independent
read-only proposal rounds. Dependents wait for integration. Other eligible
edits proceed. The first answer wins. Repeating the same answer is safe.
A running board can reserve work after an answer. A draft or paused board
stays that way. Deadlines, dispatch pause, checks and budgets remain in force.

Add profiles under Specialists. Each Activity conversation is stored in the
project ledger. One assignment may be outstanding per thread. After it ends
no worker process or model slot is retained. The next invocation uses the
pinned route and receives the four most recent completed turns, bounded to
800 characters of request and 1,200 of answer each. Code turns carry outcome
and verification status, not diffs. Historical replies are untrusted. A
request ID makes retries safe. Sleep blocks new turns in this thread, wake
resumes it and reset starts a fresh context. All earlier jobs stay in the
ledger. The existing one-off specialist queue remains independent.
