# Chipcoin Mainnet v0.1.4.1 — reorg atomicity hotfix

This maintenance release corrects a preexisting SQLite transaction-boundary defect during chain reorganization. The outer transaction now begins before nested repository writes, so a failed reorg rolls back its canonical writes together. The PQ orphan counter is updated only after a successful commit. The defect was reproduced on v0.1.2, v0.1.3 and v0.1.4. There is **no evidence that a Mainnet database was corrupted** by it.

No consensus rules, chain identity, database schema, transaction format, reward policy, mining behavior, API contract or P2P wire format are changed. This hotfix does not include v0.1.5 performance or reward candidates.

## Docker update and rollback

The official image is intended for Linux AMD64. Verify the release SHA256SUMS, image OCI revision and `0.1.4.1` version before use. Record the current image ID and persistent mount paths. Stop only the Core container being updated, make verified backups of the database, wallet, node identity and Compose/environment files, then load the verified image and change only that service's image reference. Keep the prior image for rollback. Do not initialize a new chain or wallet.

After starting, check chain ID `chipcoin-mainnet-1`, genesis hash, validated tip, peers, API, reward/mining functions, RSS, restart and OOM counters. Compare tip and reward digests against trusted peers. Observe each updated node before continuing a staged rollout.

If the Core regresses, stop only that container and restore the previous image reference while retaining the persistent volumes. Restore the verified database backup only when integrity checks require it; do not overwrite a newer healthy chain database merely to revert the application. This rollback procedure does not waive the need to inspect any database that encountered a failed reorg before the hotfix.

The Docker image contains third-party software with separate licenses. Its corresponding third-party-sources archive, notices, SBOM, manifest and checksums must be available as release assets when the image is distributed; the sources archive is optional for node installation. The v0.1.4 source bundle may be reused only after confirming exact dependency identity against the v0.1.4.1 image.
