# ULTRON Model Routing Report

## Installed models

Both tags were verified through `http://localhost:11434/api/tags`:

- `qwen2.5:7b-instruct-q4_K_M` — protected quality model
- `qwen2.5:3b` — lightweight model

No model was downloaded or replaced during Phase 13.

## Strategies

### Balanced

- 3B: normal conversation, simple questions, app launch, basic file operations and short instructions
- 7B: professional documents, complex multi-action workflows, advanced reasoning, difficult coding/debugging and ambiguous requests

### Performance

- 3B: default for nearly all requests
- 7B: explicit quality request or critical complex routing

### Quality

- 7B: primary model for conversation, planning and execution

## Routing inputs

The deterministic router inspects:

- Explicit quality language
- Professional document terms
- Debugging, architecture and reasoning terms
- Distinct requested action count
- Simple app-launch and greeting patterns
- The selected strategy
- Per-request 3B/7B override
- Current active model

It does not add an extra model call for routing.

## Per-request override

The Settings interface includes a per-request override for 3B or 7B. The override is consumed for the next ULTRON request and reset to "Use strategy"; it does not change the persisted strategy.

## Model consistency

The selected model is passed into plain chat and agent workers. Ollama planning, tool selection and agent execution use the selected model. Document generation uses the active request model through the existing `_post_ollama` path.

## Fallback behavior

- Missing 3B: clear setup instruction plus recommendation to continue with the installed 7B.
- Missing 7B: clear setup instruction plus an opportunity to use 3B explicitly.
- Memory pressure: switching is retried three times with a short bounded delay or reported with available RAM/commit information.
- Failed switches: unload/load errors are returned; ULTRON does not silently pretend the target model loaded.

No automatic fallback response repeats tool execution; the caller receives an explicit error or fallback instruction.
