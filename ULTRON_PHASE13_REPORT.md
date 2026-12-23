# ULTRON Phase 13 Report

## Summary

Phase 13 added a local dual-model routing system while preserving both the 7B quality model and the existing ULTRON feature set. The 3B and 7B tags are both installed and verified through Ollama. The existing `release\ULTRON-1.0.0-portable` folder was not modified. A separate `release\ULTRON-1.3.0-dual-model` folder was produced.

## Implemented

- Added `runtime/model_router.py` with deterministic routing for balanced, performance and quality strategies.
- Added `runtime/model_manager.py` with Ollama availability checks, resident-model checks, unload-before-switch behavior and bounded memory retries.
- Added 3B/7B per-request routing for chat, planning, tool selection and agent execution.
- Added persistent `model_strategy` settings.
- Added Settings controls for Balanced, Performance and Quality modes, 3B/7B per-request override, availability and resident model status.
- Added model-use labels in the main interface.
- Preserved 7B as the protected quality model.
- Integrated the existing resource scheduler so inference and Whisper cannot overlap.

## Test classification

| Test | Classification | Evidence |
|---|---|---|
| 74 automated regressions | PASS | Full suite completed in 97.628 seconds |
| Balanced routing | PASS | Unit tests |
| Performance routing | PASS | Unit tests |
| Quality routing | PASS | Unit tests |
| Complex/document routing | PASS | Unit tests |
| Per-request override | PASS | Unit tests |
| Missing 3B/7B behavior | PASS | Unit tests |
| 3B/7B switching behavior | PASS | Unit and real Ollama tests |
| Simultaneous residency prevention | PASS | Real 3B -> 7B -> 3B resident-model inspection |
| Cancellation switching | PASS | Unit test |
| Memory-pressure switching | PASS | Unit test |
| Failed load/unload | PASS | Unit tests |
| Whisper scheduling compatibility | PASS | Existing resource-scheduler tests |
| Real 3B cold/warm | PASS | Measured Ollama integration |
| Real 7B cold/warm | PASS | Measured Ollama integration |
| Full voice conversational interruption | NOT TESTED | Requires live microphone and speech acceptance |
| Clean Windows 11 VM acceptance | NOT TESTED | No separate clean machine/VM |

## Portable release

- Separate package: `release\ULTRON-1.3.0-dual-model`
- Package size: 1077.3 MB
- Files: 5306
- Packaged executable window appeared in 12.102 seconds
- Packaged working set at smoke window: 166.4 MB
- Existing `release\ULTRON-1.0.0-portable` remained unchanged

## Remaining limitations

- Live microphone-to-speech interruption and recovery is not claimed.
- A clean Windows machine/VM is not claimed.
- 7B remains much slower on this 8 GB CPU-only system.
- 3B and 7B are not both kept resident by the switching design.
