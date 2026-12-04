# Chipcoin Mainnet v0.1.4-rc.1 — private release candidate

Status: private candidate for controlled review. No public tag, release, or deployment is implied. The P0 investigation remains open.

## Changes from v0.1.3

- Stop retrying a P2P stream with a stored permanent error or an incomplete frame. Idle timeouts after a completed handshake remain recoverable; write and callback timeouts close their session.
- Bound per-session error messages to 64 entries of at most 512 characters.
- Include optional aggregate P0 diagnostics, disabled by default. `CHIPCOIN_P0_DIAGNOSTICS=1` enables them; the interval defaults to five seconds and accepts values from one to sixty seconds. It does not enable tracemalloc.

The Python package version is `0.1.4rc1`. The previously deployed Janus and Tilt pilot image has the same Phase 7E application code but retains Python package metadata `0.1.3`; its immutable image ID must not be confused with the image built for this candidate.

## Evidence and limits

The persistent P0 reports document an independently reproduced transport-error/traceback growth mechanism, local regression tests, an isolated Devnet smoke test, and stable Janus/Tilt pilots. The comparative Mainnet events favor the candidate but do not prove that the exact exception caused every historical incident. The release gate must record tests, image provenance and a staged rollback plan before any pilot expansion.

No consensus, chain selection, block or transaction validation, wire format, API contract, database schema, mining or reward rule is changed by this candidate. SQLite optimization, scheduler/reorg performance and reward automation work remain outside v0.1.4.
