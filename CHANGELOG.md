# Changelog

## Unreleased

- Wire the optional model-endpoint advisory reviewer lane between the Codex
  and keyless GGUF lanes. When no Codex API authority exists and the owner
  has configured the `OPEN_MODEL_BASE_URL` repository variable, the existing
  `openai-compatible` runner performs one bounded, advisory, fail-closed
  attempt against that endpoint (`OPEN_MODEL_NAME` variable, optional
  `OPEN_MODEL_API_KEY` secret; never recorded). The endpoint must be
  reachable from GitHub-hosted runners, so an OpenAI-compatible aggregator
  qualifies while a device-local Ollama server does not. Manual local-gguf
  dispatch still forces the keyless GGUF lane; pins, budgets, validators,
  and the fail-closed terminal gate are unchanged. Live model qualification
  is pending the owner's variable and secret configuration.
- Repoint the keyless local-gguf reviewer to a stronger exact-pinned GGUF
  (`SZLHOLDINGS/SZL-Qwen2.5-7B-Instruct-GGUF`, an upstream Qwen2.5-7B-Instruct
  republish; no estate training is claimed) after the 1.5B lane produced
  label-only validation steps and failed closed. Pins, generation grammar,
  budgets, admission validators and the fail-closed terminal gate are
  unchanged; live model qualification is pending the next scheduled run.
- Add an optional manual auto/local-gguf reviewer choice. Only manual dispatch
  can force the existing pinned CPU lane; automatic selection remains unchanged.
  Reject invalid manual choices before preparation, suppress Codex authority for
  explicit local runs, and retain a secret-free selection receipt alongside the
  unchanged reviewer admission and terminal gates.
- Bound keyless review generation with a finite ASCII GBNF contract after the
  six-candidate attempt still exhausted its output budget. Preserve the exact
  model/runtime pins, one attempt, token budget and independent admission
  validators. Record the grammar identity; live model qualification is pending.

## 2026-08-28

- Quarantine joblib/pickle: forge no longer dumps `model.joblib`; eval refuses the file; Hub deletion is a dispatched PR with exact parent commit.
Honesty README. Distinguishes this kernel twin from github.com/szl-holdings/ouroboros. No kernel math changed.
