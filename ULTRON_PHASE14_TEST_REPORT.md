# ULTRON Phase 14 Test Report

## Automated suite

| Test group | Result |
|---|---|
| Complete regression suite | PASS — 88 tests, 103.339 seconds |
| New Phase 14 focused acceptance tests | PASS — 14 tests |
| Python compilation (`main.py`, scheduler, Phase 14 tests) | PASS |
| Workflow dependency/failure/cancellation checks | PASS |
| Existing dual-model and resource-scheduler regressions | PASS |

The initial 74-test baseline run had two failures under this machine's live resource conditions: a residency test had an incomplete mock sequence when the actual low-memory retry path ran, and a Whisper mutual-exclusion test was unintentionally dependent on current free RAM. Their test fixtures were made deterministic with safe-memory snapshots; runtime behavior was not weakened.

## Acceptance classifications

| Request/check | Classification | Notes |
|---|---|---|
| A. Open Notepad | PASS | Real launch returned confirmation that the Notepad window was on screen |
| B. Browser search | FAIL (live retrieval); PASS (routing/error workflow) | Real providers returned no usable text; mocked failure handling and routing pass |
| C. Search extraction and summary generation | PASS (mocked); NOT TESTED (live model) | Search data and summary call flow tested; provider/model integration could not complete |
| D. Create DOCX leave application | PASS (fixture content); NOT TESTED (live model content) | Native DOCX creation/reopen passes; model generation not attempted |
| E. Save in acceptance directory | PASS | Real DOCX written in a temporary directory |
| F. Verify file and intended contents | PASS | File existence, nonzero output, reopen, subject, and leave content checked |
| G. Missing details without invention | PASS (fixture-level) | Unknown name/date/reason preserved as placeholders; live-generation quality is not claimed |
| H. Browser/provider failure handling | PASS | Live provider failures and mocked empty-result workflow reported as failures |
| I. Document-generation failure handling | PASS | Failure blocks save and later workflow steps |
| J. Partial workflow completion | PASS | Failed prerequisite blocks downstream workflow steps |
| K. No completion for failed/unverified operations | PASS | Test asserts workflow status remains failed and response says unverified |
| L. Successful single-action task | PASS | Notepad actual control plus regression unit coverage |
| Full live browser + local model acceptance | NOT TESTED | No usable browser result; no source text was summarized |
| Full live document + local model acceptance on Desktop | NOT TESTED | Low-memory guard and non-destructive test policy |
| Portable executable build | PASS | Separate 1.4.0-rc1 package built; 1,077.3 MB and 5,300 files before report copy |
| Portable executable smoke test | PASS | Main window appeared in 17.388 seconds; isolated app data used inside the release directory |

## Resource and integration observations

- A live browser attempt found no usable results: Bing and Brave returned incomplete pages, DuckDuckGo navigation aborted, and Google showed an anti-bot challenge.
- During reproduction, Windows reported approximately 829 MB available physical memory. This was below the model manager's 900 MB safe-load floor. Starting local inference was intentionally avoided.
- A later idle sample before packaging reported 7,582.8 MB physical memory total, 2,506.8 MB available, and 12,952.9 MB committed of a 19,870.8 MB commit limit (65.2%). This later sample does not retroactively establish safe model-generation conditions during acceptance.
- No accuracy, latency, or live model-quality improvement is claimed.
