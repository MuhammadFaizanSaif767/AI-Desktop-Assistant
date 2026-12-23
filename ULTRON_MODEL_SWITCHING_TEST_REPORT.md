# ULTRON Model Switching Test Report

## Classification summary

- PASS: 3B and 7B availability
- PASS: 3B to 7B switching
- PASS: 7B to 3B switching
- PASS: exactly one resident approved model
- PASS: explicit unload after switching
- PASS: missing-model unit tests
- PASS: memory-pressure unit test
- PASS: cancellation unit test
- PASS: failed unload/load unit test
- PASS: settings persistence
- PASS: 74-test regression suite
- NOT TESTED: live interruption during a model switch
- NOT TESTED: clean-machine/second-PC switch behavior

## Real Ollama test

The live sequence used the verified local tags and `/api/ps` after each request:

| Step | Resident model |
|---|---|
| 3B request | `qwen2.5:3b` |
| 7B request after switching | `qwen2.5:7b-instruct-q4_K_M` |
| 3B request after switching back | `qwen2.5:3b` |
| Explicit cleanup | no models |

The implementation never reported both 3B and 7B resident in the real sequence.

## Memory-safe design

- Switching is serialized with a model-manager lock.
- Active inference counts are checked by the resource scheduler.
- The previous resident model is unloaded with `keep_alive=0`.
- `/api/ps` is polled until the previous model disappears or an eight-second timeout expires.
- Memory is sampled through physical and commit counters.
- Switching is bounded to three attempts.
- Cancellation is checked before and during bounded switching.
- Locks and active workload counts are released by success, error, timeout or cancellation.

## Remaining external tests

- Cancel a switch while a request is already active
- Simulate sustained memory pressure on a clean 8 GB PC
- Verify first-run switch behavior after a reboot
- Verify live Speak Mode and Ollama switching during microphone input
