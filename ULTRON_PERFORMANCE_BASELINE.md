# ULTRON Performance Baseline

Measurements were collected on the development PC before Phase 10 code changes. They are observations from this machine, not guarantees for other Windows systems. Results vary with cache state, background load, and model residency.

## Test environment

- Windows development machine; 8 GB installed RAM (7.41 GiB reported by Windows)
- AMD Ryzen 5 7430U, 6 cores / 12 logical processors
- AMD Radeon integrated graphics (512 MB reported); Ollama reported `size_vram: 0`, so inference used the CPU
- Python 3.12.10; project virtual environment
- Ollama local endpoint: `http://localhost:11434`
- Configured model: `qwen2.5:7b-instruct-q4_K_M`, Q4_K_M, 7.6B parameters; model file 4.68 GB
- Also installed: `qwen2.5:3b`, Q4_K_M, 3.1B parameters; model file 1.93 GB
- Faster-Whisper default: `small`, CPU, `int8`; `base` was also cached. `tiny` was not cached and was not downloaded.

## Baseline measurements

| Operation | Measured result |
|---|---:|
| Source process to offscreen window ready | 0.996 s |
| Window constructor | 0.138 s |
| Source process working set at window ready | 94.9 MB |
| Peak source-process RSS while the background `small` Whisper model loaded | 651.2 MB |
| Warm local fast-intent parse for “open Notepad” | 0.0065 s |
| 7B simple chat, first request after unload | 91.124 s total; 50.226 s model load, 16.484 s prompt evaluation, 20.845 s generation |
| 7B simple chat, warm follow-up | 11.633 s total; 0.439 s reported load, 3.859 s prompt evaluation, 4.195 s generation |
| 3B simple chat, first request after unload | 12.247 s total; 7.471 s model load, 1.123 s prompt evaluation, 1.539 s generation |
| 3B simple chat, warm follow-up | 3.731 s total; 0.013 s load, 0.159 s prompt evaluation, 1.512 s generation |
| 7B task planning for a named-file task | 70.433 s; 226 prompt tokens, 53 generated tokens |
| 7B capability/tool selection for the same task | 17.439 s; 126 prompt tokens, 31 generated tokens; selected 16 tools |
| 7B tool-agent decision, same task | 81.654 s; 1,490 prompt tokens, 52 generated tokens; selected `create_file` |
| Total measured planning + selection + tool-agent inference | 169.526 s, serial; the tool was not executed in this benchmark |
| Whisper `base` initialization / 1.409 s audio transcription | 1.478 s / 1.978 s |
| Whisper `small` initialization / same audio transcription | 1.514 s / 4.692 s |
| Transcript for both cached Whisper sizes | `Open Notepad.` |
| TXT write / read-back | 0.0169 s / 0.0002 s |
| DOCX write / read-back | 0.3449 s / 0.0359 s |
| PDF write / read-back | 0.3077 s / 0.2572 s |
| Headless Chromium launch / `https://example.com` navigation | 2.766 s / 3.325 s (HTTP 200) |
| Existing automated regression suite | 39 tests passed in 9.310 s |

The UI startup measurement used the source application with an offscreen Qt platform and temporary settings/workflow databases. The app constructor returned in 0.138 seconds while Whisper and first-run checks continued asynchronously. It is not a measurement of a cold Windows boot or a packaged-executable launch.

The short English fixture is generated test speech, not a representative multilingual accuracy set. The identical output from base and small is not sufficient evidence to change the default `small` model, which is retained for its intended language coverage.

## Resource observations and caveats

- Ollama API metadata reported the 7B model's loaded size as approximately 5.07 GB and `size_vram: 0`.
- In the first model comparison, the sampled Ollama-process RSS reached 2,717 MB after a warm 7B request, and system-available memory was 579 MB. In another short 7B cold-load sample, minimum available memory was reported as 0.2 MB.
- The latter resource sampler enumerated Ollama processes before the inference runner was spawned; its 42.1 MB RSS and 12.5% CPU figures therefore omit the later runner. The 85.9% system CPU peak includes unrelated system activity. These are not reliable peak runner CPU/RSS figures.
- Whisper measurements were isolated from Ollama inference. A simultaneous 7B + Whisper contention benchmark was not run because the 7B-only sample already approached available-memory exhaustion.
- `base` was faster than `small` on this short English fixture (1.98 s vs. 4.69 s), at the cost of a different accuracy/language profile that this fixture cannot evaluate.
- The 3B model answered the tested arithmetic question correctly and was substantially faster. No broad task-quality evaluation was performed; the configured 7B model was not changed.

## Not measured before changes

- A real microphone-to-transcription-to-model-to-speech conversation, interruption, or recovery
- End-to-end Notepad launch and task timings (only the local route parser was timed; prior release acceptance recorded successful Notepad workflows)
- Tiny Whisper (not cached; no download was initiated)
- Reliable Ollama runner CPU/RSS peak or simultaneous Ollama/Whisper memory pressure
- Cold-start timings after reboot, an 8 GB stress suite, or statistically repeated benchmark runs
- Portable executable startup in this Phase 10 baseline

No performance improvement is claimed in this baseline.
