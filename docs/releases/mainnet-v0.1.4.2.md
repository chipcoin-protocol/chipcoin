# Mainnet v0.1.4.2 — timestamp security hotfix

Release preparation only; not yet published. Functional candidate ea6809532f5023ad0e11da8162baeee991695c83.

Limits future-dated chain admission and mining-template timestamps. Future data is deferred rather than permanently invalidated. No ASERT, J04, reward accounting, wire or database schema change. Legacy and updated nodes can temporarily follow different tips for blocks more than two hours in the future: coordinate rollout and clock checks. No consensus-equivalence guarantee during mixed-version operation.

External pilot reported by maintainer: Julien / Crypto Connection, December 14 15:33 UTC–December 16 10:02 UTC (42.5h), 2549 samples, 22 blocks. RSS median218/max262/final259 MiB, stable plateau. Zero restart/OOM/Traceback/MemoryError/runtime task failed. Same tip as production2540/2549; max propagation difference1 block. All15281 getblocktemplate requests HTTP200; median702ms/p95 2.5s/p99 3.7s/max15.9s. Template timestamps coherent with clock; no future/defer messages or declared blocker. Julien authorizes publication; Mitch confirms RC functionality. These are operator-supplied results, not independently remeasured; reviewer artifact hashes/raw logs not supplied. The maximum is not a percentile or a guarantee against TTL exceedance.

Distribution scope: AMD64 only until final image/license/asset gates pass. Public ARM64 not certified. Back up database, wallet, identity and configuration cold before each coordinated node upgrade. Preserve previous image; revert only that service image if needed, retain current database unless integrity requires a verified restore. No automatic rollout.
