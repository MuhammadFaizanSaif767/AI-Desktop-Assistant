# ULTRON Resource Usage Report

## Test system

- Windows 11
- AMD Ryzen 5 7430U, 6 cores / 12 logical processors
- AMD Radeon integrated graphics
- 7582.8 MB total physical memory (7.41 GiB Windows report)
- 12.288 GB page-file/swap
- Ollama 7B model: `qwen2.5:7b-instruct-q4_K_M`, Q4_K_M
- Ollama reports `size_vram: 0`; the measured workload ran on CPU

## Memory interpretation

The Phase 10 minimum of 0.6 MB was a minimum from `psutil.virtual_memory().available`, which represents immediately available physical memory. It was not the Windows commit limit or a page-file exhaustion measurement.

The resource manager now measures all of the following:

- Total physical memory
- Available physical memory
- Used physical memory
- Physical-memory percentage
- Windows commit current usage
- Windows commit limit
- Commit percentage
- Swap usage
- Per-process RSS/working-set category for ULTRON, Ollama/llama, Whisper, and Chromium/browser

A later idle sample produced:

- Total: 7582.8 MB
- Available: 1989.2 MB
- Used: 5607.9 MB
- Physical usage: 74.0%
- Commit: 10730.7 MB
- Commit limit: 19870.8 MB
- Commit: 54.0%
- Swap used: 455.7 MB

## Controlled process results

| Scenario | Peak/minimum observed |
|---|---|
| Ollama 7B only | 0.6 MB available, 100% physical-memory percentage, 15,810 MB committed |
| Whisper base only | 3658.1 MB available minimum, 51.7% physical percentage |
| Ollama followed by Whisper | Ollama: 6.1 MB available; Whisper: 3704.5 MB available after Ollama unloaded |
| Whisper followed by Ollama | 3482.6 MB available during Whisper; 1.4 MB after Ollama |
| Ollama + Whisper simultaneously | 28.9 MB available minimum, 99.6% physical percentage |
| Browser + Ollama simultaneously | 224.8 MB available minimum, 97.1% physical percentage |

The Ollama runner reached 2490.7 MB RSS in the first Ollama-only sample and 4429.9 MB RSS in the simultaneous Ollama+Whisper sample. The browser/Ollama sample reached 4203.8 MB Ollama RSS.

The 0.6 MB reading is consistent with heavy physical-memory pressure, but committed memory remained 15.810 GB against a 19.871 GB limit. It therefore did not indicate commit exhaustion.

## Leakage and duplicate-model checks

- Ollama `/api/ps` was empty before the keep-alive test.
- A 7B chat with `keep_alive=10m` loaded the model and `/api/ps` listed exactly one 7B runner with 4096 context.
- Explicit `keep_alive=0` unload returned `/api/ps` to an empty list.
- Whisper base and small remained one global `_whisper_model` instance rather than separate application copies.
- Returning to text mode clears `_whisper_model` and calls garbage collection.
- No duplicate Ollama model runner was observed; Ollama can spawn one llama-server plus service/helper processes.
- The browser automation test launched one Chromium process set and closed it normally.

The checks do not prove a long-running leak-free lifetime. They confirm the tested sequences did not leave duplicate model instances resident after unloading or switching modes.
