# Setup Wizard

## Purpose

The recommended setup runs the existing wizard inside a disposable Docker image. From a clean checkout:

```sh
git clone https://github.com/chipcoin-protocol/chipcoin.git
cd chipcoin
./setup.sh
```

Prerequisites are Git, a working Docker Engine or Docker Desktop daemon, Compose v2, an interactive terminal, and a recognized Linux x86_64/AArch64 or macOS Intel/Apple Silicon host. Official Release also needs `curl` and `sha256sum` or `shasum`. Host Python, a virtual environment, GCC and Python headers are **not** needed for this path. Mainnet is selected on Enter; Testnet and Devnet require an explicit choice. The wizard does not start the node, miner, or reward automation. It prints startup, status, and registration commands for the selected role, plus a build command only in source mode. Architecture recognition alone is not an official platform validation; see the test matrix below.

`setup.sh` checks the Git checkout, host and Docker architectures, and a writable persistent storage base. It asks for network, installation mode and new installation versus update. **Mainnet on AMD64 defaults to Official Release**: the launcher downloads `mainnet-v0.1.4.1-docker-linux-amd64.tar.gz` from the published `mainnet-v0.1.4.1` GitHub Release, checks its SHA-256 against the independently committed pin in `config/releases/mainnet-current.conf`, verifies that the local Git tag resolves to the pinned commit, then imports the archive. It checks the OCI revision and architecture after import. It builds only `Dockerfile.setup` from that verified Core image. Future releases update the pin file rather than installer logic. The downloaded `SHA256SUMS` alone is not used as an authenticity root. No `latest` image is pulled.

**Build from Source** is the advanced option and the default for Testnet and Devnet. It retains the existing pinned-base Core build from the clean checkout and verifies the build revision. The setup container receives a read-only checkout and a writable selected storage base; it receives no Docker socket, privileged flag, or host home mount. The selected image runs the project's ML-DSA-44 known-answer test before any Mainnet wallet generation or import. The current official archive is **linux/amd64 only**; ARM64 hosts must explicitly select a native source build. macOS Docker Desktop behavior remains unverified on physical hardware. If the download fails, the tag or digest mismatches, or the image revision is wrong, setup stops without switching modes.

The default Linux storage base is `${XDG_DATA_HOME:-$HOME/.local/share}/chipcoin`; the default macOS base is `~/Library/Application Support/Chipcoin`. The launcher prompts for another absolute base; `/var/lib/chipcoin` requires explicit administrator provisioning and must be writable by the operator. For each selected network it creates a separate `mainnet/`, `testnet/` or `devnet/` tree with `wallets/miner/`, `wallets/reward/`, `chain/`, `runtime/`, and `config/`. The environment file is `<base>/<network>/config/.env`. New wallet and config files use mode 0600; new sensitive directories use 0700. The Compose override `docker-compose.setup-runtime.yml` binds the selected `runtime/` to `/runtime` and assigns the host UID/GID to new services. The base Compose file continues to support existing deployments at their existing paths.

For backup, copy the entire selected network tree to encrypted offline storage while the node is stopped or use a consistent SQLite backup for the chain database. Protect `wallets/` and `config/`; retain the wallet seeds and owner wallet identity. Never use `docker compose down -v` for routine upgrades. A rerun reuses a valid existing wallet and identical config; it refuses to replace changed settings, invalid wallets, or an existing database with a snapshot. It does not migrate active Linux installations.

To prepare an update of a **wizard-created** Mainnet installation, rerun `./setup.sh`, choose Mainnet, Official Release, **update**, and the same storage base. If a node or miner container exists, the launcher tags its current image for rollback before importing the new image. It verifies the release image and existing Compose configuration without touching wallets, config or database, then prints an explicit `up -d --no-build node` command; add `miner` if configured. A missing previous container is reported. For a custom or legacy Compose installation, review mounts and service settings manually rather than applying the wizard's new-install override. `git pull` only changes source files; it does not update a running container. After an update, check `/v1/status`, P2P peers and reward automation before discarding the previous image. To roll back, restore the previous image reference in the reviewed Compose command; do not delete persistent data.

Advanced host-Python setup remains supported: `python3 scripts/setup/wizard.py`. For wallet generation/import, create an isolated `.venv` and install this checkout with `.venv/bin/python -m pip install -e .` using a compiler and Python headers supplied by the operator. Then use `.venv/bin/python scripts/setup/wizard.py`. The wizard checks the pinned native backend and known-answer vector before handling Mainnet keys and gives a clear remediation message if it is missing. The host-Python path retains legacy `.env.mainnet`, `.env` and `.env.devnet` defaults and runtime locations. Do not use system Python with `sudo pip`.

The wizard:

- it validates that the repository `docker-compose.yml` exists
- it prepares the runtime files that the compose stack actually mounts
- it prepares the node database before the first `docker compose up`
- it does not start services automatically
- it ends by printing the exact commands the operator should run next
- it never prints private keys, seeds, or credentials; wallet files are written
  with owner-only permissions
- it can now prepare either a passive node or a reward-participating node
- it offers explicit roles for full node, miner, and reward node

Existing host-Python and deployed Mainnet paths remain unchanged. They are not automatically migrated into the new storage tree. If Docker Desktop rejects a bind mount, enable sharing of the selected storage base and checkout in Docker Desktop, then rerun setup. If Docker uses the wrong architecture, fix the Docker installation instead of using emulation. If a directory is unwritable or has broad permissions, choose a new user-owned base or correct its permissions explicitly. If the backend check fails, retry the verified release or choose Build from Source explicitly; never select a legacy key as a Mainnet fallback. Download interruption, checksum mismatch and missing assets require correcting the network/release source or pin, not bypassing verification.

Platform validation and exact test results are in [setup-wizard-validation.md](setup-wizard-validation.md). Linux x86_64 has been exercised on Tobia; ARM and macOS hardware checks remain pending. The public Run a Node page is maintained in the separate `chipcoin-website` repository and links directly to the v0.1.4 release. The v0.1.4 tag itself is immutable and predates this postrelease installer; use a clean checkout containing this installer commit for the guided Official Release path.

## When To Use It

Use the wizard when:

- you want the fastest path from clone to running services
- you want guided prompts for wallet creation or import
- you want `.env` generated with a consistent runtime layout

Prefer the manual setup flow from `README.md` when:

- you want full control over every `.env` value
- you are reviewing all runtime paths explicitly
- you are integrating Chipcoin into an existing operator setup

## Setup Modes

### Quick Start

The default network is Mainnet. Its wallet-safe API is `https://mainnet-api.chipcoinprotocol.com`, seed is `https://mainnet-bootstrap.chipcoinprotocol.com`, P2P port is `8333`, and local HTTP is `127.0.0.1:8080`. Mainnet starts with full sync from genesis and private P2P exposure. If snapshot bootstrap is selected, the wizard suggests `https://chipcoinprotocol.com/downloads/snapshots/mainnet/latest.manifest.json` and prepares the approved signer public key under the isolated Mainnet runtime. Signature enforcement is required. The following apply only when Testnet is explicitly selected:

- wallet-safe endpoint: `https://testnet-api.chipcoinprotocol.com`
- P2P port: `28444`
- HTTP port: `28081`, published on `127.0.0.1` only
- bootstrap URL: `https://bootstrap.chipcoinprotocol.com`
- snapshot manifest URL: `https://chipcoinprotocol.com/downloads/snapshots/testnet/latest.manifest.json`
- explorer status API: `https://explorer.chipcoinprotocol.com/api/testnet/v1/status`
- miner minimum block interval: `10.0` seconds
- miner nonce batch size: `50000`
- miner worker count: `1` by default

The wizard marks testnet/devnet P2P publication explicitly. Mainnet is private
by default: P2P stays on loopback until an operator deliberately changes
`NODE_P2P_PUBLISH_HOST` to `0.0.0.0` and applies the reviewed firewall policy.
Mainnet node HTTP maps container `8080` to host `127.0.0.1:8080`; the miner
uses the in-network URL `http://node:8080`.

The Mainnet quick start connects to the official Mainnet bootstrap service.
Select Testnet explicitly for the public Testnet endpoints above.

### Custom Configuration

This mode prompts for:

- node endpoint
- startup peer or peers
- explorer URL

Use it when you want guided setup but do not want the public defaults.

### Local/Self-Hosted

This mode writes local-first defaults:

- node endpoint: selected network localhost HTTP, for testnet `http://127.0.0.1:28081`
- bootstrap peer: empty
- explorer URL: empty

Use it when you want a local node/miner stack without depending on public bootstrap or public inspection endpoints.

## Public Reachability Note

After you choose your node setup, keep this practical distinction in mind:

- outbound-only nodes can still connect to the network and sync
- publicly reachable nodes are strongly preferred for network health
- when possible, open and forward the selected network P2P port so other peers can reach your node
- mainnet uses `TCP 8333`; testnet uses `TCP 28444`; devnet uses `TCP 18444`
- do not expose the HTTP API port directly; keep it bound to `127.0.0.1` and use a reverse proxy only when intentional

The wizard does not require public exposure, but public reachability is the main way an operator contributes an additional resilient peer to the mesh.

## Node Bootstrap Modes

When the wizard configures a node, it now asks how the node should bootstrap:

- `full`
  - start from genesis
  - no snapshot manifest fetch
- `snapshot`
  - require a compatible snapshot manifest and snapshot download
  - verify checksum
  - verify snapshot signature according to the chosen trust mode
  - import snapshot into the node database
  - fail explicitly if any snapshot step fails
- `auto`
  - prefer snapshot bootstrap
  - if manifest fetch, snapshot download, checksum verification, signature verification, or import fails, fall back to full sync

For public devnet setups, the default manifest is:

- `https://chipcoinprotocol.com/downloads/snapshots/devnet/latest.manifest.json`

For Mainnet, the wizard defaults to full sync. For Testnet, it offers the
network-specific snapshot manifest; signed snapshot import requires the configured trust policy.
The current public testnet manifest target is:

- `https://chipcoinprotocol.com/downloads/snapshots/testnet/latest.manifest.json`

The public testnet manifest may advertise a signed snapshot. In that case the
wizard records the signer metadata and applies the selected trust mode. Operators
who want signer enforcement must provide a trusted keys file and choose
`enforce`; otherwise checksum verification still runs before import.

The user can:

- press Enter to accept the default official manifest URL
- provide one or more custom manifest URLs

If multiple manifest URLs are configured, the wizard tries them in order until one yields a compatible snapshot.

The manifest can advertise one or more snapshots. The wizard selects the latest compatible snapshot for the configured network.

The wizard stores these node bootstrap settings in `.env`:

Operational wizard inputs:

- `NODE_BOOTSTRAP_MODE`
- `NODE_SNAPSHOT_MANIFEST_URLS`
- `NODE_SNAPSHOT_FILE`
- `NODE_SNAPSHOT_TRUST_MODE`
- `NODE_SNAPSHOT_TRUSTED_KEYS_FILE`

Audit/debug fields:

- `NODE_SNAPSHOT_SELECTED_URL`
- `NODE_SNAPSHOT_SELECTED_HEIGHT`
- `NODE_SNAPSHOT_SELECTED_HASH`

Important:

- these snapshot-related `.env` keys are consumed by the container during
  first bootstrap when `NODE_BOOTSTRAP_MODE` is `snapshot` or `auto`
- selected URL/height/hash fields also provide audit/debug visibility
- the running node relies on the database state mounted from `NODE_DATA_PATH`
- after the wizard finishes, the database is the single source of truth

Trust handling follows the same snapshot trust modes supported by the node CLI:

- `off`
- `warn`
- `enforce`

In `warn` mode, the wizard continues but prints explicit warnings when:

- the snapshot is unsigned
- the signature is invalid
- the signer is not trusted
- the snapshot is old enough that post-anchor delta sync may be large

In `auto` mode, any snapshot bootstrap failure falls back to `full`.
In `snapshot` mode, the wizard exits with a clear error instead.

The wizard also guarantees clean first-run state:

- `full`
  - leaves the node database empty and ready for normal first start
- `snapshot`
  - imports the selected snapshot into `NODE_DATA_PATH` before first start
  - fails hard if manifest fetch, download, checksum verification, signature verification, or import fails
- `auto`
  - attempts snapshot bootstrap first
  - if anything fails, resets the node database back to a clean empty file and falls back to `full`

No half-imported node database should remain after an `auto` fallback.

## Wallet Handling

If you run `miner` or `both`, the wizard also offers:

- `Generate new wallet`
- `Import existing private key`

The wallet file is written to the configured runtime directory, not intended for version control.

The wizard also detects the local CPU core count and asks how many cores the
miner should use. The default is `1`; choosing a higher value writes
`MINING_WORKER_COUNT` and lets one miner container run multiple local mining
worker processes.

If you run `node` or `both`, the wizard now also asks whether the node should be:

- a passive full node
- a reward node that will later register on-chain

If you choose the explicit `reward-node` role, the wizard skips the passive-node
question and configures reward-node automation directly.

If reward-node mode is selected, the wizard also:

- creates or imports a reward-node wallet
- writes `REWARD_NODE_AUTO_*` values into `.env`
- asks for the declared reward-node host and port
- reminds the operator that CHC is required only for reward registration and renewal, not for ordinary full-node operation
- suggests the testnet faucet or another funded testnet wallet when using `testnet`
- prints a ready-to-run registration command for after the wallet is funded, including the reward-node public key

## Output

The wizard writes:

- `.env` in the repository root by default, or a custom env path if you choose one
- runtime data file paths under the configured runtime directory
- miner wallet file under the configured runtime directory when needed
- reward-node wallet file under the configured runtime directory when reward-node mode is selected

The wizard does not create:

- browser wallet extension state
- explorer browser runtime overrides
- a mandatory bootstrap dependency

Bootstrap remains optional. If you later run with a healthy persisted peerbook or manually configured peers, bootstrap is no longer required for normal operation.

For clean installs, prefer multiple known-good startup peers when you have them. The wizard now writes:

- `NODE_DIRECT_PEERS` for the node
- `MINING_NODE_URLS` for the miner
- legacy shared `DIRECT_PEERS` and `DIRECT_PEER` stay empty unless you choose to use one shared fallback

Wizard defaults by operator mode:

- `node` + `miner` on one host
  - node uses public testnet bootstrap discovery
  - miner uses `http://node:28081`
  - miner uses conservative public-testnet defaults to avoid one-to-two-second block production
  - miner uses one CPU core unless you choose a higher worker count
- miner-only host
  - miner must use a private/full node API, not `https://testnet-api.chipcoinprotocol.com`
- local/self-hosted node + miner
  - node starts isolated
  - miner uses the selected network's Compose node HTTP port

Practical rule:

- if the wizard is configuring both `node` and `miner` on the same host, `MINING_NODE_URLS` points at the local node service name
- if the wizard is configuring `miner` only, `MINING_NODE_URLS` points at the remote authoritative node API

Snapshot bootstrap rule:

- if the wizard is configuring a node and `NODE_BOOTSTRAP_MODE` is `snapshot` or `auto`, it downloads and imports the selected snapshot into `NODE_DATA_PATH` before the first node start
- after that, the node still connects to peers and delta-syncs from the snapshot anchor to the current tip

## What The Wizard Prepares

Operationally, the wizard prepares:

- `.env`
- the node SQLite file at `NODE_DATA_PATH`
- the miner wallet file when `miner` or `both` is selected
- the downloaded snapshot cache file at `NODE_SNAPSHOT_FILE` when snapshot bootstrap succeeds
- the node database content itself when snapshot bootstrap succeeds
- a small audit file next to the node DB when snapshot bootstrap succeeds:
  - `<NODE_DATA_PATH>.snapshot.meta.json`

The wizard does not:

- start containers
- modify `docker-compose.yml`
- create extra YAML configuration files
- change consensus or network behavior
- move snapshot logic into container startup

## Preflight Validation

Before writing `.env`, the wizard validates:

- the repository `docker-compose.yml` exists
- the selected role is valid
- the runtime parent directories exist or can be created
- the node database path is writable for node roles
- the snapshot cache path is writable for snapshot or auto modes
- the manifest URL list is syntactically valid
- the trusted keys file exists when required
- miner roles have at least one mining node endpoint

If preflight fails, the wizard exits before leaving an invalid installation behind.

## Runtime Contract

The current design is explicit:

- snapshot bootstrap is an installation-time optimization
- the wizard performs snapshot selection, download, verification, and import
- the node container does not read snapshot manifest or trust settings from `.env`
- at runtime, the node only uses:
  - the mounted SQLite DB from `NODE_DATA_PATH`
  - normal compose/network environment for P2P and HTTP

If you want to re-bootstrap from a different snapshot later, do one of these:

- rerun the wizard
- replace the node DB manually and restart the container

After the wizard completes, the normal next step is:

```bash
docker compose up -d node
docker compose logs -f node
docker compose logs -f miner
docker compose down
```

For a clean devnet restart that preserves wallets but resets chain state using the current `.env`, use:

```bash
bash scripts/runtime/reset-chain.sh
```

Expected first-start logs:

- `full`
  - `bootstrap_mode=full`
  - sync starts from the local empty database and catches up from genesis
- `snapshot`
  - `bootstrap_mode=snapshot`
  - startup begins at or near `snapshot_anchor_height`
  - only the post-anchor delta should sync if the remote tip is newer
