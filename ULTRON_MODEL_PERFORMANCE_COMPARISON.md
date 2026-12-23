# ULTRON Model Performance Comparison

## Identical real Ollama prompt

Both models received the same one-sentence local-AI explanation prompt, with context 4096, temperature 0.2 and 80 output-token limit.

| Model | Cold | Warm | Cold available RAM | Warm/after available RAM | Ollama RSS | Answer |
|---|---:|---:|---:|---:|---:|---|
| 3B | 10.182 s | 4.683 s | 2071.7 MB before; 415.3 MB after | 428.1 MB | 2096-2097 MB | Faster and private, but did not mention local hardware privacy in the first sentence |
| 7B | 36.618 s | 17.782 s | 2476.8 MB before; 171.9 MB after | 71.8 MB | 3819-4027 MB | Mentioned local hardware and privacy preservation |

The 7B cold/warm run consumed substantially more memory and took longer. It produced a somewhat more polished answer in this sample. This is one prompt, not a complete quality benchmark.

## Tool selection

Automated unit coverage passed for:

- Simple app launch
- Basic file operation
- Professional document
- Multi-action workflow
- Explicit override
- Performance and quality strategy routing

Real tool-selection accuracy for a broad benchmark was not completed in this phase.

## Switching

Real loaded-model sequence:

1. Start 3B, resident list: `qwen2.5:3b`
2. Switch to 7B, resident list: `qwen2.5:7b-instruct-q4_K_M`
3. Switch to 3B, resident list: `qwen2.5:3b`
4. Explicit cleanup, resident list: none

Every tested target had exactly one approved model resident.

## Quality trade-off

Phase 13 does not change model weights or quantization. The 3B route is intentionally limited to everyday, simple and deterministic workloads. The 7B route remains the quality default for complex work and Quality Mode.
