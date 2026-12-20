# Learning from completed runs

Use **Evidence → Quality history** to analyze a registered [experiment](EVIDENCE.md).
Choose **Analyze builds** for a diagnostic report. To test a hypothesis, add
numeric limits first. This reads the newest 64 indexed builds, including entries
with missing race reports. Use an earlier end build to page back. Scanning
requires no inference, Internet access, game launch or desktop access.

## Compare and repeat

```sh
fo quality scan demo --limits '{"score":{"min":15},"cost":{"max":1}}'
fo quality history demo
fo quality show demo REPORT_ID
fo quality check demo REPORT_ID 2
fo quality scan demo --reuse REPORT_ID
fo quality scan demo --through 64
```

Use the full report ID from the scan. Identical analyses reuse an ID.
The ledger keeps the numeric records, artifact digests, verified record
fingerprints, failed limits and findings. The history picker shows the 30 most
recent distinct reports. Inspect the saved measurements in **Build record**.
Opening a build reads its current source records. Recheck to detect a change.
Back up the ledger with the rest of the coordinator. See [operations](OPERATIONS.md).

- Each of up to eight limits specifies an inclusive minimum or maximum. The
  first verified build supplies the unit, protocol, sample count and aggregation.
  Reusing a report keeps all four fixed. Missing or incompatible measurements
  hold that build. The trend omits incompatible samples and never connects
  points across gaps. Use separate protocol names for different hardware,
  resolutions, seeds, replay conditions or evaluation methods.
- Verification failures and absent race reports count as evidence gaps. A scan
  continues past a bad build. An unreadable experiment index stops the scan.
  Unindexed rounds are outside the sample. Adjacent comparisons need consecutive
  verified build numbers. A repeated artifact is a prompt to inspect lineage.
- Race diagnostics separate final race timing from short previews. They flag
  increases in p95, loss of viable strategies, declining banking rewards and
  cases where a higher visual proxy accompanies a lower banking reward. Even a
  small change can raise a flag. Reproduce it before inferring a cause. Use
  [matched video and frames](VISUAL-QA.md) for visual decisions.
- Director claim counts cover scored numeric evaluations of the exact same
  pair of records. A gap can mean an omitted number or an unsupported claim.
  A correct number establishes nothing about the quality of the explanation.
- A scan saves observations even if limits failed. Use **check** for automation.
  It reads a single build again, rejects changes to a previously indexed
  record, and exits nonzero for unavailable evidence, an empty contract or a
  failed limit. A new build can be checked without replacing the original
  report. Diagnostic flags and creative decisions stay separate from numeric
  checks.

Hermes can list and read reports with `quality_report` and check one build with
`quality_check`. A report page contains at most eight builds. Use
`verify_evidence` for the current full record. These tools never create reports,
change rules, publish a note or start work. Only share reviewed results with
an agent allowed to see the experiment.

## Turn a finding into guidance

1. Open a finding and inspect the cited builds.
2. Choose **Propose a lesson** and select its destination project. In the CLI
   use `fo quality propose demo REPORT_ID PROJECT "cost · above maximum"`.
3. Review it in **Inbox**. Published lessons become available under **Studio →
   New board → Lessons and quality checks**. Choose up to eight notes from that
   project. Only explicitly selected notes enter the new board's context.

Studio also groups repeated replies, missing responses, replacement attempts,
failed tests, unresolved assignments and workstation problems. Repeated replies
count additional occurrences after normalizing case and whitespace. These
observations are derived from the ledger on each read, including for existing
boards. Inspect the cited jobs or slots before changing the next round. An
uncertain operation still requires reconciliation. This analysis never retries it.

## Require fresh measurements before integration

Select a saved report with limits on a **new** board or pass
`--quality-report REPORT_ID` to `fo studio create`. This copies that contract
into the draft. Review all limits and the project test before starting.
Workers receive the measurement requirements. Future scans cannot loosen
them. Existing boards keep their original settings.

On a gated board the configured project test must write one UTF-8 JSON file
to `FUSIONOPEN_QUALITY_FILE` during each integration test. The output location
is new for every attempt. Use the exact commit being tested and current job
ID, and supply all and only the pinned metrics. A harness with independently
measured values could finish like this.

```python
import json
import os
import subprocess
from pathlib import Path

revision = subprocess.check_output(["git", "rev-parse", "HEAD"], text=True).strip()
if revision != os.environ["FUSIONOPEN_REVISION"]:
    raise RuntimeError("Candidate changed")
receipt = {
    "job": os.environ["FUSIONOPEN_JOB"],
    "revision": revision,
    "metrics": {
        "score": dict(value=measured_score, unit="points", protocol="course",
                      samples=2, aggregation="mean"),
        "cost": dict(value=measured_cost, unit="ms", protocol="course",
                     samples=1, aggregation="max"),
    },
}
Path(os.environ["FUSIONOPEN_QUALITY_FILE"]).write_text(json.dumps(receipt), encoding="utf-8")
```

The file must be a regular file up to 64 KiB. Missing, malformed, stale,
incompatible or out-of-range results hold the candidate before reviewer
dispatch. The project test, scope checks, revision checks and separate
reviewer still apply. Inspect the receipt on the Studio board or in the
job's checks. The coordinator never executes generated detector code.

The project test is a trust boundary. Keep the measurement harness and fixtures
outside editable paths, run untrusted projects in isolation and independently
repeat high-impact results. Binding the result to an attempt catches accidental
reuse. A compromised test environment can fabricate measurements.
