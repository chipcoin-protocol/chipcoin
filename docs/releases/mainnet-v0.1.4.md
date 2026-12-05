# Chipcoin Mainnet v0.1.4

## Changes from v0.1.3

- A persistent P2P transport error now closes the affected session instead of repeatedly entering the reader loop. An incomplete frame is terminal; an idle timeout after a complete handshake remains recoverable.
- Per-session error history is bounded to 64 messages of at most 512 characters.
- Optional aggregate diagnostics can be enabled with `CHIPCOIN_P0_DIAGNOSTICS=1`; the default interval is five seconds. Diagnostics are off by default and do not enable tracemalloc.

The transport-error memory-growth mechanism was reproduced and corrected locally. Controlled Mainnet pilots and comparative incidents favor the mitigation, but do not prove every historical memory incident had the same cause or exclude future memory defects. The P0 investigation remains open for operational surveillance.

No consensus, chain ID, genesis, wire format, API contract, database schema, transaction validation, mining, or reward rule changes. The Docker-first installer and peer-height telemetry changes are not included. The browser-wallet interoperability test was not part of the RC1 Core suite; report its stable-release result separately.

## Installation and update

For a new node, check out the immutable `mainnet-v0.1.4` tag and run `./setup.sh`. The launcher builds the Core from the tagged source; no public binary image is required. Review the generated Compose commands before starting services.

For an existing node, record the current image ID, Compose files, environment and persistent mount paths. Stop only that Core service, back up the database, wallet and configuration with the container stopped, and verify the backup checksum. Build v0.1.4 from the tagged source using the official Dockerfile, then update only the Core image reference in the existing Compose configuration and start that service. Keep the prior image and persistent data for rollback. `git pull` alone does not update a running container.

Check the image's `org.opencontainers.image.revision` and version labels against the official release manifest. Check `/v1/status` for `chipcoin-mainnet-1`, expected genesis, advancing height and a healthy sync state; check peers, mining and reward-node status where applicable. Monitor process RSS, restarts, OOM events and logs for at least 48 hours after update.

On a material regression, stop only the affected Core service, restore its previous image reference, and restart against the preserved volumes. Restore the verified database backup only when required by database corruption; do not overwrite a newer healthy chain database merely to revert the application. Do not regenerate the wallet or node identity.

The combined Docker image has third-party license obligations separate from the MIT grant for original Chipcoin Core. Public image distribution requires resolution of the [distribution backlog](../licensing/DISTRIBUTION_BACKLOG.md).
