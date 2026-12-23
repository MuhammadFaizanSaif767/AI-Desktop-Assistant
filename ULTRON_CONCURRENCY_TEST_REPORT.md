# ULTRON Concurrency Test Report

## Test method

Every request used the same local Ollama model and the same simple `Return exactly OK.` prompt where applicable. Whisper used the cached `base` CPU/int8 model and `acceptance_tests\voice_test.wav`. Browser tests used Playwright Chromium and `https://example.com`. Sampling ran continuously at approximately 200-250 ms.

## Workload matrix

| Scenario | Latency | Memory/CPU observations | Result |
|---|---:|---|---|
| A: Ollama only | 45.153 s cold | 0.6 MB available min; 100% physical max; 15.810 GB committed; Ollama RSS 2490.7 MB | Answered `OK` |
| B: Whisper only | 2.846 s load; 2.818 s transcribe | 3658.1 MB available min; 51.7% physical max | Transcribed `Open Notepad.` |
| C: Ollama then Whisper | 19.731 s Ollama; 1.223 s load / 2.350 s transcribe | Ollama reduced to 6.1 MB available; Whisper run recovered to 3704.5 MB available | Both succeeded |
| D: Whisper then Ollama | 2.546 s transcribe; 18.229 s Ollama | 3482.6 MB available during Whisper; 1.4 MB after Ollama | Both succeeded |
| E: Ollama + Whisper simultaneously | 18.732 s total | 28.9 MB available min; 99.6% physical max; Ollama RSS 4429.9 MB | Both succeeded, but instability risk is high |
| F: Browser + Ollama simultaneously | 23.290 s total | 224.8 MB available min; 97.1% physical max; Ollama RSS 4203.8 MB | Navigation and inference succeeded |

## Keep-alive behavior

- Chat and agent requests use `keep_alive=10m`.
- Chat, planner, tool selection and agent calls use `num_ctx=4096` in measured source paths.
- A warm 7B request took 17.668 s and `/api/ps` showed the 7B runner loaded with a 4096 context.
- Explicit unload with `keep_alive=0` returned `/api/ps` to zero loaded models after two seconds.
- No automatic model quality or quantization changes occurred.

## Scheduling behavior

The resource scheduler now:

- Prevents inference and Whisper transcription from starting at the same time.
- Prevents inference from starting while Whisper transcription is active.
- Defers Whisper load/transcription when available memory is low.
- Defers browser launch while inference is active and memory pressure is high.
- Keeps browser launch available outside high-pressure states.
- Uses Windows physical-memory and commit counters in one snapshot.

The browser/Ollama direct stress test bypassed ULTRON's application-level scheduler because the external Ollama process was not registered by the scheduler. It therefore documents raw workload compatibility rather than the app-gated path.

## Stability interpretation

Sequential Ollama and Whisper workloads completed with acceptable recognition. However, simultaneous Ollama+Whisper reduced available memory to 28.9 MB and must be treated as unstable on this 8 GB PC. Browser+Ollama also reached 224.8 MB available and is pressure-sensitive.

Whisper and Ollama were not permanently disabled. The application now avoids starting conflicting work when it can detect it and reports a retry/recovery message instead of silently overlapping models.
