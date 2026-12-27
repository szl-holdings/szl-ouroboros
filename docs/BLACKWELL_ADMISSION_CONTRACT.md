# Blackwell admission controller contract

Status: **contract + synthetic tests only. LIVE_REVIEW_HOLD stays in force.**

`scripts/blackwell_admission.py` is the fail-closed admission contract a live open-weight
frontier review must pass before it may run on the local RTX PRO 6000 Blackwell host
(forever-home). It implements the five-section spec from the Dec 26, 2026 independent review of
the containment hold (szl-ouroboros#91). It is **not wired into any live lane**, grants no
execution authority, and the shipped policy (`policy/blackwell-admission.policy.json`) is
unpopulated, so it refuses. Live review remains held by:

- `.github/workflows/codex-continuous-frontier.yml`: the `review` job keeps `if: ${{ false }}` and its
  first step "Require verified Blackwell admission" still runs `exit 1`.
- `scripts/run_open_frontier_review.py`: `require_live_review_admission()` still raises
  `LIVE_REVIEW_HOLD` unconditionally.

`tests/test_blackwell_admission.py::test_live_review_hold_remains_in_workflow_and_reviewer` fails if
either hold is removed or if the reviewer imports this contract.

## Decision rule

ADMIT only when every check below passes **in the same lease and the same run**. Otherwise REFUSE:
non-zero exit (`3`), a refusal receipt, no review output, no success receipt. There is no fallback to
CPU, a hosted runner, or an endpoint. Unknown evidence stays `UNKNOWN` / `NOT_RUN`.

## 1. Trusted host/device identity

- Host identity requires both `host.host_key_ed25519_public_keys` (raw 32-byte Ed25519 public keys
  encoded as 64 lowercase hex digits) and the SHA-256 fingerprints of those raw bytes in
  `host.host_key_sha256_fingerprints`. The controller generates a fresh 64-character lowercase
  hex challenge and rejects malformed challenges before collection. The host signs the exact
  bytes returned by `host_attestation_message`, which include the protocol domain, challenge and
  key fingerprint. The verifier checks the echoed challenge, pinned key and 64-byte signature.
  A hostname, runner label or environment variable is never evidence.
- The default verifier identifies itself as `ed25519-pinned-v1` in receipts. An unavailable
  `cryptography` backend or missing pins cause refusal. Synthetic tests explicitly opt in to
  injected verifiers, which receipts label `injected-unreviewed`. Such receipts have no live
  authority. Run the synthetic suite with the dependencies in `requirements-test.txt` and pytest.
- GPU: UUID (`GPU-…`) + PCI bus ID read from NVML / `nvidia-smi` (`NvidiaSmiProbe`, fixed argv,
  strict parsing) must match the pinned allowlist, and the device name must be an RTX PRO 6000 Blackwell.
- Attestation (optional): NVIDIA device / CC attestation bound to the same nonce and GPU UUID, fresh
  within `max_attestation_age_seconds`, verified by an injected verifier. Stale, mismatched or
  unverifiable → `ATTESTATION_STALE`. When absent the receipt records `attestation: "NOT_RUN"` and
  `identity_level: "PINNED_HOST_KEY_UUID_PCI_MINIMUM"`.
- Evidence sources `env`, `environment`, `flag`, `hostname`, `runner_label`, `cuda_visible_devices` are
  rejected. The module never reads `os.environ`; `SZL_BLACKWELL_ADMITTED=true`, `CUDA_VISIBLE_DEVICES=0`
  and any `*_ADMITTED` / `*_BLACKWELL` flag have no effect (tested).

## 2. Atomic exclusive lease

- `LeaseManager` takes a non-blocking `flock` on `<lease_dir>/<GPU-UUID>.lock` and writes an atomically
  replaced record `<GPU-UUID>.lease.json` with `lease_id, owner, gpu_uuid, run_id, controller_id,
  model_sha256, issued_at, expires_at, heartbeat_at, revoked`.
- Acquired before the model is hashed or loaded. Lock held elsewhere, an unexpired unrevoked record,
  a malformed record, or a missing lease directory → `LEASE_UNAVAILABLE`.
- Short TTL (default 120 s, max 600 s) with heartbeat renewal after load. Expired, revoked, stolen
  (different `lease_id`) or released → `LEASE_EXPIRED`.
- A separate per-GPU metadata lock (<GPU-UUID>.lease.mutex) serializes the short transactions
  for acquisition, heartbeat, revocation, success publication and cleanup. It waits at most two
  seconds. A stale heartbeat cannot overwrite a completed revocation. A failed revocation returns
  false and must be investigated. The long-lived GPU lock remains exclusive and non-blocking.
- A manager may shorten the policy TTL but cannot extend it. The controller rechecks the complete
  record after hashing and before load, generation and successful publication. Changes to identity,
  model, issue time or lease timing outside a controller renewal invalidate the run. The lease is
  released on every exit path, including exceptions.
- When an unload callback is supplied it must complete before a success receipt is possible.
  Failure discards the output. On prior refusal, cleanup preserves the original reason code. An
  unwritable refusal receipt reports receipt_write_failed=true to the caller without a raw path.

## 3. Exact model SHA-256 pin

- Policy pins `weights_sha256`, `manifest_sha256` (revision/manifest digest), exact `size_bytes` and
  `total_layers`. Missing, malformed, uppercase, or all-zero pins refuse.
- The local GGUF is opened with `O_NOFOLLOW`, size-checked, and hashed through the same descriptor
  immediately before load; after load the path must still be the same inode/size/mtime. Any mismatch,
  missing file, symlink or swap → `MODEL_DIGEST_MISMATCH`.
- Endpoint lane: the server must present the exact weights and manifest SHA-256 and size. A model
  name or tag is not a digest → `MODEL_DIGEST_MISMATCH`.

## 4. GPU residency and the 28 GiB cap

- `n_gpu_layers` and the measured offloaded layer count must both equal `total_layers` (0, partial,
  `-1`, missing, bool or text refuse). The process PID must appear in the NVML compute-process list for
  the pinned GPU UUID with a positive VRAM figure.
- Per-process VRAM must be ≤ `28 * 1024**3` bytes (30064771072). Exactly 28 GiB passes; 28 GiB + 1
  byte → `VRAM_CAP_EXCEEDED`. Policy may tighten the cap, never raise it. The receipt records the
  effective policy cap.
- Measurement must be fresh (`max_measurement_age_seconds`, default 30 s). Missing, stale, future or
  non-numeric → `GPU_RESIDENCY_UNPROVEN`. Measured VRAM, GPU UUID and timestamp go into the receipt.

## 5. Fail-closed refusal receipts

Fixed reason codes only:

| Code | Meaning |
| --- | --- |
| `HOST_IDENTITY_UNVERIFIED` | pinned host key or pinned GPU UUID/PCI identity not proven |
| `LEASE_UNAVAILABLE` | exclusive GPU lease could not be acquired |
| `LEASE_EXPIRED` | lease expired, revoked, lost or not owned by this run |
| `MODEL_DIGEST_MISMATCH` | weights/manifest digest or size not proven against the pin |
| `GPU_RESIDENCY_UNPROVEN` | full residency on the pinned GPU not proven by a fresh measurement |
| `VRAM_CAP_EXCEEDED` | per-process VRAM above the 28 GiB forever-home cap |
| `ATTESTATION_STALE` | device attestation stale, mismatched or unverifiable |

Unexpected exceptions map to the fixed code of the stage they occurred in; exception text never
reaches a receipt. Receipts are built from a whitelist of format-validated fields (digests, GPU UUID,
PCI ID, integers, ISO timestamps, fixed labels): no secrets, no filesystem paths, no free text, and
`authority: "NONE"`. An ADMIT receipt cannot be built unless every check is `PASS` (attestation may be
`NOT_RUN`) with a lease ID, a VRAM measurement and a model digest present.

## Residual gaps (must be closed before the hold can lift)

1. **No real pins.** forever-home host-key fingerprint, GPU UUID, PCI bus ID, model manifest digest
   and layer count must be captured on the host by an operator and reviewed. The reviewed weights pin
   in `run_open_frontier_review.py` (`MODEL_SHA256` / `MODEL_SIZE`) is the candidate weights pin.
2. **Verifier awaiting operational review.** Validate the pinned Ed25519 verifier against the
   approved host signing service and its public key encoding. Independently review the runtime
   dependency and signer configuration. All current tests use synthetic keys.
3. **No live wiring.** The reviewer and workflow do not call this contract. Wiring must keep the
   hold until all gates below are met.
4. **Lease authority is host-local.** The flock lives on forever-home; every GPU consumer there
   (trainers, dojo, Ollama) must take the same lease or the exclusivity claim is partial.
5. **Residency proof needs a llama.cpp offload count** from the runtime itself (not the requested
   `n_gpu_layers` alone) on the real host.

## Owner-approval gates before LIVE_REVIEW_HOLD may be lifted

Each needs Stephen's explicit, named yes; agent relays are not approval.

1. Approve capturing forever-home pins (host key fingerprint, GPU UUID, PCI bus ID) and committing them
   to `policy/blackwell-admission.policy.json` in a reviewed PR.
2. Approve the model pin set (weights SHA-256, manifest/revision digest, size, layer count).
3. Approve the production host-signature verifier and (optionally) the NVIDIA attestation verifier.
4. Approve the lease directory location on forever-home and the rule that GPU consumers there take the
   lease, without disturbing running trainers.
5. Independent review (Amaru) of the wiring PR, plus a supervised dry run on forever-home that ends
   in a REFUSE and then an ADMIT with all receipts captured.
6. Only then: a separate PR that removes `if: ${{ false }}` and the `exit 1` step and replaces
   `require_live_review_admission()` with a call to this contract, merged only on Stephen's yes.
