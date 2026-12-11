from __future__ import annotations

import importlib.util
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory

import pytest

from chipcoin.node.service import NodeService


REPO_ROOT = Path(__file__).resolve().parents[2]
WIZARD_PATH = REPO_ROOT / "scripts" / "setup" / "wizard.py"


def test_passive_mainnet_wizard_imports_without_installed_python_packages() -> None:
    result = subprocess.run(
        [sys.executable, "-S", "-c", "import runpy; w = runpy.run_path('scripts/setup/wizard.py'); w['_require_verified_mainnet_core']()"],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr


def test_mainnet_snapshot_prompt_has_official_url_and_enforced_trust(tmp_path, monkeypatch) -> None:
    wizard = load_wizard_module()
    env_values = dict(wizard.DEFAULTS)
    wizard._apply_network_defaults(env_values, "mainnet")
    monkeypatch.setattr(wizard, "MAINNET_SNAPSHOT_TRUSTED_KEYS_FILE", str(tmp_path / "trusted-signers.txt"))
    env_values["NODE_SNAPSHOT_TRUSTED_KEYS_FILE"] = wizard.MAINNET_SNAPSHOT_TRUSTED_KEYS_FILE
    answers = iter(["snapshot", "", "", ""])
    monkeypatch.setattr("builtins.input", lambda _prompt="": next(answers))
    wizard._configure_node_bootstrap(env_values, setup_mode="quick")
    assert env_values["NODE_SNAPSHOT_MANIFEST_URLS"] == wizard.PUBLIC_MAINNET_SNAPSHOT_MANIFEST_URL
    assert env_values["NODE_SNAPSHOT_TRUST_MODE"] == "enforce"
    assert (tmp_path / "trusted-signers.txt").read_text().strip() == wizard.MAINNET_SNAPSHOT_SIGNER_KEY_HEX


def load_wizard_module():
    spec = importlib.util.spec_from_file_location("chipcoin_setup_wizard", WIZARD_PATH)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _make_snapshot(service: NodeService, snapshot_path: Path) -> dict[str, object]:
    block = service.build_candidate_block("CHCtest-bootstrap").block
    mined = None
    from dataclasses import replace
    from chipcoin.consensus.pow import verify_proof_of_work

    for nonce in range(2_000_000):
        candidate = replace(block.header, nonce=nonce)
        if verify_proof_of_work(candidate):
            mined = replace(block, header=candidate)
            break
    assert mined is not None
    service.apply_block(mined)
    return service.export_snapshot_file(snapshot_path, format_version=2)


def test_quick_mode_same_host_defaults_node_remote_miner_local_http() -> None:
    wizard = load_wizard_module()
    env_values = dict(wizard.DEFAULTS)

    wizard._apply_network_defaults(env_values, "devnet")
    wizard._apply_setup_mode(env_values, "quick", "both")

    assert env_values["NODE_DIRECT_PEERS"] == ""
    assert env_values["NODE_BOOTSTRAP_URL"] == "https://bootstrap.chipcoinprotocol.com"
    assert env_values["MINING_NODE_URLS"] == "http://node:8081"
    assert env_values["DIRECT_PEERS"] == ""
    assert env_values["BOOTSTRAP_URL"] == ""


def test_quick_mode_miner_only_defaults_to_remote_peer() -> None:
    wizard = load_wizard_module()
    env_values = dict(wizard.DEFAULTS)

    wizard._apply_network_defaults(env_values, "devnet")
    wizard._apply_setup_mode(env_values, "quick", "miner")

    assert env_values["NODE_DIRECT_PEERS"] == ""
    assert env_values["NODE_BOOTSTRAP_URL"] == "https://bootstrap.chipcoinprotocol.com"
    assert env_values["MINING_NODE_URLS"] == "https://api.chipcoinprotocol.com"


def test_local_mode_same_host_keeps_node_isolated_and_miner_local_http() -> None:
    wizard = load_wizard_module()
    env_values = dict(wizard.DEFAULTS)

    wizard._apply_network_defaults(env_values, "devnet")
    wizard._apply_setup_mode(env_values, "local", "both")

    assert env_values["NODE_DIRECT_PEERS"] == ""
    assert env_values["NODE_BOOTSTRAP_URL"] == ""
    assert env_values["MINING_NODE_URLS"] == "http://node:8081"
    assert env_values["DIRECT_PEERS"] == ""


def test_testnet_network_defaults_use_public_testnet_bootstrap_and_snapshot() -> None:
    wizard = load_wizard_module()
    env_values = dict(wizard.DEFAULTS)

    wizard._apply_network_defaults(env_values, "testnet")

    assert env_values["CHIPCOIN_NETWORK"] == "testnet"
    assert env_values["NODE_DATA_PATH"] == "/var/lib/chipcoin/data/node-testnet.sqlite3"
    assert env_values["NODE_SNAPSHOT_FILE"] == "/var/lib/chipcoin/data/node-testnet.snapshot"
    assert env_values["NODE_P2P_BIND_PORT"] == "28444"
    assert env_values["NODE_P2P_PUBLISH_HOST"] == "0.0.0.0"
    assert env_values["NODE_PUBLIC_P2P_PORT"] == "28444"
    assert env_values["NODE_HTTP_BIND_PORT"] == "28081"
    assert env_values["NODE_HTTP_PUBLISH_PORT"] == "28081"
    assert "NODE_HTTP_PUBLISH_HOST" not in env_values
    assert env_values["MINING_MIN_INTERVAL_SECONDS"] == "10.0"
    assert env_values["MINING_NONCE_BATCH_SIZE"] == "50000"
    assert env_values["MINING_WORKER_COUNT"] == "1"
    assert env_values["DEFAULT_BOOTSTRAP_PEER"] == "chipcoinprotocol.com:28444"
    assert env_values["NODE_BOOTSTRAP_URL"] == "https://bootstrap.chipcoinprotocol.com"
    assert env_values["NODE_SNAPSHOT_MANIFEST_URLS"] == "https://chipcoinprotocol.com/downloads/snapshots/testnet/latest.manifest.json"
    assert "chipcoinprotocol.com:18444" not in ",".join(env_values.values())
    assert "/snapshots/devnet/" not in ",".join(env_values.values())


def test_mainnet_defaults_use_isolated_full_sync_profile() -> None:
    wizard = load_wizard_module()
    env_values = dict(wizard.DEFAULTS)

    wizard._apply_network_defaults(env_values, "mainnet")

    assert env_values["CHIPCOIN_NETWORK"] == "mainnet"
    assert env_values["COMPOSE_PROJECT_NAME"] == "chipcoin-mainnet"
    assert env_values["NODE_DATA_PATH"] == "/var/lib/chipcoin-mainnet-official/data/node.sqlite3"
    assert env_values["CHIPCOIN_RUNTIME_HOST_DIR"] == "/var/lib/chipcoin-mainnet-official"
    assert env_values["NODE_BOOTSTRAP_MODE"] == "full"
    assert env_values["NODE_SNAPSHOT_MANIFEST_URLS"] == wizard.PUBLIC_MAINNET_SNAPSHOT_MANIFEST_URL
    assert env_values["NODE_P2P_BIND_PORT"] == "8333"
    assert env_values["NODE_P2P_PUBLISH_HOST"] == "127.0.0.1"
    assert env_values["NODE_HTTP_BIND_PORT"] == "8080"
    assert env_values["NODE_HTTP_PUBLISH_PORT"] == "8080"
    assert env_values["MINING_NODE_URLS"] == "http://node:8080"
    assert env_values["NODE_BOOTSTRAP_URL"] == "https://mainnet-bootstrap.chipcoinprotocol.com"
    assert env_values["DEFAULT_EXPLORER_URL"] == "https://explorer.chipcoinprotocol.com/api/mainnet"
    assert env_values["DEFAULT_BOOTSTRAP_PEER"] == ""
    assert env_values["DEFAULT_NODE_ENDPOINT"] == "https://mainnet-api.chipcoinprotocol.com"


def test_mainnet_wizard_rejects_divergent_core(monkeypatch) -> None:
    wizard = load_wizard_module()
    wizard._require_verified_mainnet_core()
    monkeypatch.setattr(wizard, "GENESIS_MESSAGE", "different genesis")
    with pytest.raises(SystemExit):
        wizard._require_verified_mainnet_core()


def test_mainnet_compose_exposure_is_private_by_default() -> None:
    compose = (REPO_ROOT / "docker-compose.yml").read_text(encoding="utf-8")
    mainnet_env = (REPO_ROOT / ".env.mainnet.example").read_text(encoding="utf-8")

    assert '${NODE_P2P_PUBLISH_HOST:-127.0.0.1}' in compose
    assert '127.0.0.1:${NODE_HTTP_PUBLISH_PORT:-${NODE_HTTP_BIND_PORT}}:${NODE_HTTP_BIND_PORT}' in compose
    assert "NODE_HTTP_PUBLISH_HOST" not in compose
    assert "NODE_P2P_PUBLISH_HOST=127.0.0.1" in mainnet_env
    assert "NODE_P2P_BIND_PORT=8333" in mainnet_env
    assert "NODE_HTTP_BIND_PORT=8080" in mainnet_env
    assert "NODE_HTTP_PUBLISH_PORT=8080" in mainnet_env


def test_mainnet_local_wizard_endpoints_use_host_and_container_ports() -> None:
    wizard = load_wizard_module()
    env_values = dict(wizard.DEFAULTS)

    wizard._apply_network_defaults(env_values, "mainnet")
    wizard._apply_setup_mode(env_values, "local", "both", network="mainnet")

    assert env_values["DEFAULT_NODE_ENDPOINT"] == "http://127.0.0.1:8080"
    assert env_values["MINING_NODE_URLS"] == "http://node:8080"


def test_mainnet_wallet_import_writes_canonical_pq_wallet(monkeypatch, tmp_path: Path, capfd) -> None:
    wizard = load_wizard_module()
    wallet_path = tmp_path / "mainnet-wallet.json"
    secret = "42" * 32
    monkeypatch.setattr(wizard.getpass, "getpass", lambda prompt="": secret)

    address, public_key_hex = wizard._handle_wallet("import", wallet_path, network="mainnet")
    payload = __import__("json").loads(wallet_path.read_text(encoding="utf-8"))

    assert address.startswith("CHCQ")
    assert public_key_hex
    assert payload["scheme_id"] == 10
    assert payload["scheme_name"] == "mldsa44"
    assert payload["address_kind"] == "pq"
    assert payload["private_seed_hex"] == secret
    assert "private_key_hex" not in payload
    assert wallet_path.stat().st_mode & 0o777 == 0o600

    env_values = dict(wizard.DEFAULTS)
    wizard._apply_network_defaults(env_values, "mainnet")
    wizard._apply_setup_mode(env_values, "local", "miner", network="mainnet")
    wizard._print_success(
        "miner", "mainnet", "foreground", tmp_path / ".env.mainnet",
        wallet_path, address, None, None, None, False, "local", env_values, [],
    )
    captured = capfd.readouterr()
    assert secret not in captured.out
    assert secret not in captured.err
    assert "private key:" not in captured.out.lower()


def test_invalid_wallet_key_error_does_not_echo_secret(monkeypatch, tmp_path: Path, capfd) -> None:
    wizard = load_wizard_module()
    secret = "RC6_PRIVATE_SENTINEL_NOT_FOR_OUTPUT"
    monkeypatch.setattr(wizard.getpass, "getpass", lambda prompt="": secret)

    try:
        wizard._handle_wallet("import", tmp_path / "wallet.json", network="mainnet")
    except SystemExit as exc:
        assert exc.code == 1
    else:
        raise AssertionError("Invalid wallet material must be rejected.")

    captured = capfd.readouterr()
    assert secret not in captured.out
    assert secret not in captured.err


def test_wizard_rejects_credential_bearing_urls_without_echo(monkeypatch, capfd) -> None:
    wizard = load_wizard_module()
    credential_url = "https://operator-secret.example/?access_token=RC6_URL_SECRET_SENTINEL"
    answers = iter([credential_url, "https://bootstrap.example"])
    monkeypatch.setattr("builtins.input", lambda prompt="": next(answers))

    assert wizard._ask_http_url("Bootstrap URL", "https://default.example") == "https://bootstrap.example"
    with pytest.raises(ValueError):
        wizard._parse_http_urls(credential_url)
    captured = capfd.readouterr()
    assert "RC6_URL_SECRET_SENTINEL" not in captured.out
    assert "RC6_URL_SECRET_SENTINEL" not in captured.err
    assert "URLs containing credentials are not accepted." in captured.out


def test_testnet_env_path_defaults_to_standard_env_file(monkeypatch) -> None:
    wizard = load_wizard_module()
    monkeypatch.setattr("builtins.input", lambda prompt="": "")

    env_path = wizard._ask_env_path("testnet")

    assert env_path == REPO_ROOT / ".env"


def test_devnet_env_path_defaults_to_dedicated_legacy_env_file(monkeypatch) -> None:
    wizard = load_wizard_module()
    monkeypatch.setattr("builtins.input", lambda prompt="": "")

    env_path = wizard._ask_env_path("devnet")

    assert env_path == REPO_ROOT / ".env.devnet"


def test_mainnet_env_path_defaults_to_distinct_mainnet_file(monkeypatch) -> None:
    wizard = load_wizard_module()
    monkeypatch.setattr("builtins.input", lambda prompt="": "")

    assert wizard._ask_env_path("mainnet") == REPO_ROOT / ".env.mainnet"


def test_unknown_network_has_no_environment_path_fallback(monkeypatch, capfd) -> None:
    wizard = load_wizard_module()
    monkeypatch.setattr("builtins.input", lambda prompt="": "")

    try:
        wizard._ask_env_path("unknown")
    except SystemExit as exc:
        assert exc.code == 1
    else:
        raise AssertionError("Unknown networks must not fall back to a network env file.")

    assert "Unsupported network" in capfd.readouterr().err


def test_network_prompt_keeps_testnet_default_but_accepts_explicit_mainnet(monkeypatch) -> None:
    wizard = load_wizard_module()
    choices = {"mainnet": "Mainnet", "devnet": "Devnet", "testnet": "Testnet"}

    monkeypatch.setattr("builtins.input", lambda prompt="": "")
    assert wizard._ask_choice("network", choices, "testnet") == "testnet"

    monkeypatch.setattr("builtins.input", lambda prompt="": "mainnet")
    assert wizard._ask_choice("network", choices, "testnet") == "mainnet"


def test_mainnet_env_overwrite_requires_explicit_confirmation(tmp_path: Path, monkeypatch) -> None:
    wizard = load_wizard_module()
    env_path = tmp_path / ".env.mainnet"
    env_path.write_text("preserve-me\n", encoding="utf-8")
    monkeypatch.setattr("builtins.input", lambda prompt="": "n")

    try:
        wizard._write_env(dict(wizard.DEFAULTS), env_path)
    except SystemExit as exc:
        assert exc.code == 1
    else:
        raise AssertionError("Existing configuration must not be overwritten implicitly.")

    assert env_path.read_text(encoding="utf-8") == "preserve-me\n"


def test_detect_cpu_core_count_falls_back_to_one(monkeypatch) -> None:
    wizard = load_wizard_module()
    monkeypatch.setattr(wizard.os, "cpu_count", lambda: None)

    assert wizard._detect_cpu_core_count() == 1


def test_configure_miner_workers_defaults_to_one(monkeypatch) -> None:
    wizard = load_wizard_module()
    env_values = dict(wizard.DEFAULTS)
    monkeypatch.setattr(wizard, "_detect_cpu_core_count", lambda: 8)
    monkeypatch.setattr("builtins.input", lambda prompt="": "")

    wizard._configure_miner_workers(env_values)

    assert env_values["MINING_WORKER_COUNT"] == "1"


def test_configure_miner_workers_accepts_multicore_choice(monkeypatch) -> None:
    wizard = load_wizard_module()
    env_values = dict(wizard.DEFAULTS)
    monkeypatch.setattr(wizard, "_detect_cpu_core_count", lambda: 8)
    monkeypatch.setattr("builtins.input", lambda prompt="": "4")

    wizard._configure_miner_workers(env_values)

    assert env_values["MINING_WORKER_COUNT"] == "4"


def test_configure_miner_workers_retries_above_detected_cores(monkeypatch) -> None:
    wizard = load_wizard_module()
    env_values = dict(wizard.DEFAULTS)
    answers = iter(["9", "2"])
    monkeypatch.setattr(wizard, "_detect_cpu_core_count", lambda: 4)
    monkeypatch.setattr("builtins.input", lambda prompt="": next(answers))

    wizard._configure_miner_workers(env_values)

    assert env_values["MINING_WORKER_COUNT"] == "2"


def test_write_env_supports_dedicated_testnet_env_file(monkeypatch) -> None:
    wizard = load_wizard_module()
    with TemporaryDirectory() as tempdir:
        env_path = Path(tempdir) / ".env.testnet"
        env_values = dict(wizard.DEFAULTS)
        wizard._apply_network_defaults(env_values, "testnet")
        wizard._apply_setup_mode(env_values, "quick", "both", network="testnet")
        monkeypatch.setattr("builtins.input", lambda prompt="": "y")

        wizard._write_env(env_values, env_path)

        content = env_path.read_text(encoding="utf-8")
        assert "CHIPCOIN_NETWORK=testnet" in content
        assert "NODE_P2P_BIND_PORT=28444" in content
        assert "NODE_P2P_PUBLISH_HOST=0.0.0.0" in content
        assert "NODE_HTTP_PUBLISH_PORT=28081" in content
        assert "MINING_NODE_URLS=http://node:8081" not in content


def test_testnet_quick_mode_uses_public_wallet_api_and_bootstrap_defaults() -> None:
    wizard = load_wizard_module()
    env_values = dict(wizard.DEFAULTS)

    wizard._apply_network_defaults(env_values, "testnet")
    wizard._apply_setup_mode(env_values, "quick", "both", network="testnet")

    assert env_values["DEFAULT_NODE_ENDPOINT"] == "http://127.0.0.1:28081"
    assert env_values["BROWSER_WALLET_DEFAULT_NODE_ENDPOINT"] == "https://testnet-api.chipcoinprotocol.com"
    assert env_values["MINING_NODE_URLS"] == "http://node:28081"
    assert env_values["DEFAULT_BOOTSTRAP_PEER"] == "chipcoinprotocol.com:28444"
    assert env_values["NODE_BOOTSTRAP_URL"] == "https://bootstrap.chipcoinprotocol.com"
    assert env_values["NODE_SNAPSHOT_MANIFEST_URLS"] == "https://chipcoinprotocol.com/downloads/snapshots/testnet/latest.manifest.json"
    assert env_values["DEFAULT_EXPLORER_URL"] == "https://explorer.chipcoinprotocol.com/api/testnet"


def test_testnet_success_output_uses_env_file_and_project(capsys) -> None:
    wizard = load_wizard_module()
    env_values = dict(wizard.DEFAULTS)
    wizard._apply_network_defaults(env_values, "testnet")
    wizard._apply_setup_mode(env_values, "quick", "node", network="testnet")

    wizard._print_success(
        "reward-node",
        "testnet",
        "background",
        REPO_ROOT / ".env",
        None,
        None,
        Path("/var/lib/chipcoin/wallets/testnet-reward-node-wallet.json"),
        "CHCCtestrewardaddress",
        "02" + ("11" * 32),
        True,
        "quick",
        {
            **env_values,
            "REWARD_NODE_AUTO_NODE_ID": "testnet-reward-node-example",
            "REWARD_NODE_AUTO_DECLARED_HOST": "node.example.com",
            "REWARD_NODE_AUTO_DECLARED_PORT": "28444",
            "REWARD_NODE_AUTO_OWNER_WALLET_FILE": "/var/lib/chipcoin/wallets/testnet-reward-node-wallet.json",
            "REWARD_NODE_AUTO_ATTEST_WALLET_FILE": "/var/lib/chipcoin/wallets/testnet-reward-node-wallet.json",
        },
        bootstrap_notes=[],
    )

    output = capsys.readouterr().out
    assert "Role: reward-node" in output
    assert "Environment file:" in output
    assert " up -d node" in output
    assert "docker-compose.yml" in output
    assert "Reward-node registration command (run after the reward-node wallet is funded):" in output
    assert "--node-pubkey-hex 021111111111111111111111111111111111111111111111111111111111111111" in output
    assert "--declared-port 28444" in output
    assert "Testnet faucet note:" in output
    assert "Devnet note:" not in output


def test_testnet_discovery_defaults_to_bootstrap_when_public_bootstrap_exists(monkeypatch) -> None:
    wizard = load_wizard_module()
    env_values = dict(wizard.DEFAULTS)
    wizard._apply_network_defaults(env_values, "testnet")
    answers = iter([
        "",  # bootstrap default
        "",  # default bootstrap URL
        "no",
    ])
    monkeypatch.setattr("builtins.input", lambda prompt="": next(answers))

    wizard._configure_node_discovery(env_values, setup_mode="quick")

    assert env_values["NODE_DIRECT_PEERS"] == ""
    assert env_values["NODE_BOOTSTRAP_URL"] == "https://bootstrap.chipcoinprotocol.com"
    assert env_values["BOOTSTRAP_ANNOUNCE_ENABLED"] == "false"
    assert env_values["NODE_PUBLIC_P2P_PORT"] == "28444"


def test_testnet_bootstrap_defaults_to_auto_when_snapshot_manifest_exists(monkeypatch) -> None:
    wizard = load_wizard_module()
    env_values = dict(wizard.DEFAULTS)
    wizard._apply_network_defaults(env_values, "testnet")
    answers = iter([
        "",  # auto default
        "",  # default manifest URL
        "",  # trust mode warn default
        "",  # no trusted keys file
    ])
    monkeypatch.setattr("builtins.input", lambda prompt="": next(answers))

    wizard._configure_node_bootstrap(env_values, setup_mode="quick")

    assert env_values["NODE_BOOTSTRAP_MODE"] == "auto"
    assert env_values["NODE_SNAPSHOT_MANIFEST_URLS"] == "https://chipcoinprotocol.com/downloads/snapshots/testnet/latest.manifest.json"
    assert env_values["NODE_SNAPSHOT_TRUST_MODE"] == "warn"


def test_env_examples_expose_service_specific_discovery_defaults() -> None:
    for env_path in [REPO_ROOT / ".env.example", REPO_ROOT / "config" / "env" / ".env.example"]:
        content = env_path.read_text(encoding="utf-8")
        assert "NODE_DIRECT_PEERS=" in content
        assert "NODE_BOOTSTRAP_URL=" in content
        assert "NODE_HTTP_PUBLISH_HOST" not in content
        assert "NODE_P2P_BIND_PORT=28444" in content
        assert "NODE_HTTP_BIND_PORT=28081" in content
        assert "MINING_MIN_INTERVAL_SECONDS=10.0" in content
        assert "MINING_NONCE_BATCH_SIZE=50000" in content
        assert "MINING_WORKER_COUNT=1" in content
        assert "BOOTSTRAP_ANNOUNCE_ENABLED=" in content
        assert "NODE_PUBLIC_HOST=" in content
        assert "NODE_PUBLIC_P2P_PORT=" in content
        assert "MINING_NODE_URLS=" in content
        assert "REWARD_NODE_AUTO_NODE_ID=" in content
        assert "REWARD_NODE_AUTO_OWNER_WALLET_FILE=" in content
        assert "REWARD_NODE_AUTO_ATTEST_WALLET_FILE=" in content
        assert "REWARD_NODE_AUTO_DECLARED_HOST=" in content
        assert "REWARD_NODE_AUTO_DECLARED_PORT=" in content


def test_configure_node_discovery_defaults_to_bootstrap_and_public_standard_port(monkeypatch) -> None:
    wizard = load_wizard_module()
    env_values = dict(wizard.DEFAULTS)
    wizard._apply_network_defaults(env_values, "devnet")
    answers = iter([
        "",  # bootstrap seed default
        "",  # default bootstrap URL
        "yes",
        "node.example.com",
        "",  # default public port from NODE_P2P_BIND_PORT
    ])
    monkeypatch.setattr("builtins.input", lambda prompt="": next(answers))

    wizard._configure_node_discovery(env_values, setup_mode="quick")

    assert env_values["NODE_DIRECT_PEERS"] == ""
    assert env_values["NODE_BOOTSTRAP_URL"] == "https://bootstrap.chipcoinprotocol.com"
    assert env_values["BOOTSTRAP_ANNOUNCE_ENABLED"] == "true"
    assert env_values["NODE_PUBLIC_HOST"] == "node.example.com"
    assert env_values["NODE_PUBLIC_P2P_PORT"] == env_values["NODE_P2P_BIND_PORT"] == "18444"


def test_configure_node_discovery_requires_explicit_public_host(monkeypatch) -> None:
    wizard = load_wizard_module()
    env_values = dict(wizard.DEFAULTS)
    wizard._apply_network_defaults(env_values, "devnet")
    monkeypatch.setattr(wizard, "_detect_public_ip", lambda: "")
    answers = iter([
        "",   # bootstrap seed default
        "",   # default bootstrap URL
        "yes",
        "tilt.example.net",
        "",   # accept standard public port default
    ])
    monkeypatch.setattr("builtins.input", lambda prompt="": next(answers))

    wizard._configure_node_discovery(env_values, setup_mode="quick")

    assert env_values["BOOTSTRAP_ANNOUNCE_ENABLED"] == "true"
    assert env_values["NODE_PUBLIC_HOST"] == "tilt.example.net"
    assert env_values["NODE_PUBLIC_P2P_PORT"] == "18444"


def test_configure_node_discovery_uses_detected_public_ip_as_default(monkeypatch) -> None:
    wizard = load_wizard_module()
    env_values = dict(wizard.DEFAULTS)
    wizard._apply_network_defaults(env_values, "devnet")
    monkeypatch.setattr(wizard, "_detect_public_ip", lambda: "198.51.100.10")
    answers = iter([
        "",   # bootstrap seed default
        "",   # default bootstrap URL
        "yes",
        "",   # accept detected public IP
        "",   # accept standard public port default
    ])
    monkeypatch.setattr("builtins.input", lambda prompt="": next(answers))

    wizard._configure_node_discovery(env_values, setup_mode="quick")

    assert env_values["BOOTSTRAP_ANNOUNCE_ENABLED"] == "true"
    assert env_values["NODE_PUBLIC_HOST"] == "198.51.100.10"
    assert env_values["NODE_PUBLIC_P2P_PORT"] == "18444"


def test_configure_node_discovery_manual_mode_disables_bootstrap_url(monkeypatch) -> None:
    wizard = load_wizard_module()
    env_values = dict(wizard.DEFAULTS)
    wizard._apply_network_defaults(env_values, "devnet")
    answers = iter([
        "manual",
        "",
        "no",
    ])
    monkeypatch.setattr("builtins.input", lambda prompt="": next(answers))

    wizard._configure_node_discovery(env_values, setup_mode="quick")

    assert env_values["NODE_DIRECT_PEERS"] == "chipcoinprotocol.com:18444"
    assert env_values["NODE_BOOTSTRAP_URL"] == ""
    assert env_values["BOOTSTRAP_ANNOUNCE_ENABLED"] == "false"


def test_prepare_runtime_files_skips_node_db_for_miner_only() -> None:
    wizard = load_wizard_module()
    with TemporaryDirectory() as tempdir:
        node_data_path = Path(tempdir) / "node-devnet.sqlite3"
        env_values = dict(wizard.DEFAULTS)
        env_values["NODE_DATA_PATH"] = str(node_data_path)

        wizard._prepare_runtime_files(env_values, role="miner")

        assert node_data_path.exists() is False


def test_preflight_rejects_invalid_miner_worker_count() -> None:
    wizard = load_wizard_module()
    env_values = dict(wizard.DEFAULTS)
    env_values["MINING_WORKER_COUNT"] = "0"

    try:
        wizard._preflight_validate(env_values, role="miner")
    except SystemExit as exc:
        assert exc.code == 1
    else:
        raise AssertionError("Expected invalid worker count to abort preflight.")


def test_prepare_runtime_files_creates_node_db_for_node_role() -> None:
    wizard = load_wizard_module()
    with TemporaryDirectory() as tempdir:
        node_data_path = Path(tempdir) / "node-devnet.sqlite3"
        env_values = dict(wizard.DEFAULTS)
        env_values["NODE_DATA_PATH"] = str(node_data_path)

        wizard._prepare_runtime_files(env_values, role="node")

        assert node_data_path.is_file()


def test_configure_reward_node_sets_reward_automation_env_and_writes_wallet(monkeypatch) -> None:
    wizard = load_wizard_module()
    with TemporaryDirectory() as tempdir:
        reward_wallet_path = Path(tempdir) / "reward-node.json"
        monkeypatch.setattr(wizard, "REWARD_WALLET_PATH", str(reward_wallet_path))
        env_values = dict(wizard.DEFAULTS)
        env_values["NODE_P2P_BIND_PORT"] = "18444"
        env_values["NODE_PUBLIC_P2P_PORT"] = "18444"
        answers = iter(
            [
                "generate",
                "reward-node-test",
                "reward-node.example.com",
                "",
            ]
        )
        monkeypatch.setattr("builtins.input", lambda prompt="": next(answers))

        wallet_path, wallet_address, wallet_public_key_hex = wizard._configure_reward_node(env_values, setup_mode="quick")

        assert wallet_path == reward_wallet_path
        assert reward_wallet_path.exists()
        assert wallet_address.startswith("CHCC")
        assert wallet_public_key_hex
        assert env_values["REWARD_NODE_AUTO_NODE_ID"] == "reward-node-test"
        assert env_values["REWARD_NODE_OWNER_WALLET_SOURCE"] == str(reward_wallet_path)
        assert env_values["REWARD_NODE_ATTEST_WALLET_SOURCE"] == str(reward_wallet_path)
        assert env_values["REWARD_NODE_AUTO_OWNER_WALLET_FILE"] == "/runtime/reward-owner-wallet.json"
        assert env_values["REWARD_NODE_AUTO_ATTEST_WALLET_FILE"] == "/runtime/reward-attest-wallet.json"
        assert env_values["REWARD_NODE_AUTO_DECLARED_HOST"] == "reward-node.example.com"
        assert env_values["REWARD_NODE_AUTO_DECLARED_PORT"] == "18444"


def test_preflight_rejects_reward_node_mode_without_wallet(monkeypatch) -> None:
    wizard = load_wizard_module()
    with TemporaryDirectory() as tempdir:
        temp_root = Path(tempdir)
        env_values = dict(wizard.DEFAULTS)
        env_values["NODE_DATA_PATH"] = str(temp_root / "node.sqlite3")
        env_values["REWARD_NODE_AUTO_NODE_ID"] = "reward-node-test"
        env_values["REWARD_NODE_AUTO_OWNER_WALLET_FILE"] = str(temp_root / "missing-wallet.json")
        env_values["REWARD_NODE_AUTO_DECLARED_HOST"] = "reward-node.example.com"
        env_values["REWARD_NODE_AUTO_DECLARED_PORT"] = "18444"

        try:
            wizard._preflight_validate(env_values, role="node")
        except SystemExit as exc:
            assert exc.code == 1
        else:
            raise AssertionError("Expected reward-node preflight validation to fail when the wallet file is missing.")


def test_parse_snapshot_manifest_and_select_latest_compatible_snapshot() -> None:
    wizard = load_wizard_module()
    manifest = {
        "snapshots": [
            {
                "network": "devnet",
                "snapshot_url": "https://snapshots.example/devnet-100.snapshot",
                "format_version": 2,
                "snapshot_height": 100,
                "snapshot_block_hash": "aa" * 32,
                "created_at": 1000,
                "checksum_sha256": "11" * 32,
            },
            {
                "network": "devnet",
                "snapshot_url": "https://snapshots.example/devnet-120.snapshot",
                "format_version": 2,
                "snapshot_height": 120,
                "snapshot_block_hash": "bb" * 32,
                "created_at": 2000,
                "checksum_sha256": "22" * 32,
            },
            {
                "network": "devnet",
                "snapshot_url": "https://snapshots.example/devnet-130.snapshot",
                "format_version": 3,
                "snapshot_height": 130,
                "snapshot_block_hash": "dd" * 32,
                "created_at": 2500,
                "checksum_sha256": "44" * 32,
            },
            {
                "network": "mainnet",
                "snapshot_url": "https://snapshots.example/mainnet-500.snapshot",
                "format_version": 3,
                "snapshot_height": 500,
                "snapshot_block_hash": "cc" * 32,
                "created_at": 3000,
                "checksum_sha256": "33" * 32,
            },
        ]
    }

    entries = wizard._parse_snapshot_manifest(manifest, manifest_url="https://manifest.example")
    assert len(entries) == 4

    wizard._fetch_json_from_url = lambda url: manifest
    selected = wizard._select_latest_compatible_snapshot(["https://manifest.example"], network="devnet")
    assert selected.snapshot_height == 130
    assert selected.snapshot_url == "https://snapshots.example/devnet-130.snapshot"


def test_select_latest_compatible_snapshot_tries_manifest_urls_in_order() -> None:
    wizard = load_wizard_module()
    manifest_a = {"snapshots": [{"network": "mainnet", "snapshot_url": "https://a", "format_version": 2, "snapshot_height": 1, "snapshot_block_hash": "aa" * 32, "created_at": 1, "checksum_sha256": "11" * 32}]}
    manifest_b = {"snapshots": [{"network": "devnet", "snapshot_url": "https://b", "format_version": 2, "snapshot_height": 50, "snapshot_block_hash": "bb" * 32, "created_at": 2, "checksum_sha256": "22" * 32}]}

    def _fetch(url: str):
        if url == "https://manifest-a.example":
            return manifest_a
        if url == "https://manifest-b.example":
            return manifest_b
        raise AssertionError(url)

    wizard._fetch_json_from_url = _fetch
    selected = wizard._select_latest_compatible_snapshot(
        ["https://manifest-a.example", "https://manifest-b.example"],
        network="devnet",
    )
    assert selected.manifest_url == "https://manifest-b.example"
    assert selected.snapshot_url == "https://b"


def test_prepare_node_bootstrap_auto_imports_snapshot() -> None:
    wizard = load_wizard_module()
    with TemporaryDirectory() as tempdir:
        temp_root = Path(tempdir)
        node_data_path = temp_root / "node.sqlite3"
        snapshot_path = temp_root / "snapshot.snapshot"
        source_service = NodeService.open_sqlite(temp_root / "source.sqlite3", network="devnet")
        metadata = _make_snapshot(source_service, snapshot_path)

        env_values = dict(wizard.DEFAULTS)
        env_values["NODE_DATA_PATH"] = str(node_data_path)
        env_values["NODE_BOOTSTRAP_MODE"] = "auto"
        env_values["NODE_SNAPSHOT_MANIFEST_URLS"] = "https://manifest.example"
        env_values["NODE_SNAPSHOT_FILE"] = str(temp_root / "downloaded.snapshot")
        env_values["NODE_SNAPSHOT_TRUST_MODE"] = "off"

        wizard._prepare_runtime_files(env_values, role="node")
        wizard._fetch_json_from_url = lambda url: {
            "snapshots": [
                {
                    "network": "devnet",
                    "snapshot_url": "https://snapshots.example/devnet.snapshot",
                    "format_version": 2,
                    "snapshot_height": metadata["snapshot_height"],
                    "snapshot_block_hash": metadata["snapshot_block_hash"],
                    "created_at": metadata["created_at"],
                    "checksum_sha256": wizard._file_sha256(snapshot_path),
                }
            ]
        }
        wizard._download_snapshot_file = lambda url, destination: destination.write_bytes(snapshot_path.read_bytes())

        notes = wizard._prepare_node_bootstrap(env_values, network="devnet")

        assert env_values["NODE_BOOTSTRAP_MODE"] == "snapshot"
        assert "Snapshot selected:" in " ".join(notes)
        imported = NodeService.open_sqlite(node_data_path, network="devnet")
        assert imported.chain_tip() is not None
        assert imported.chain_tip().height == metadata["snapshot_height"]
        metadata_path = wizard._snapshot_metadata_path(node_data_path)
        assert metadata_path.is_file()
        snapshot_metadata = __import__("json").loads(metadata_path.read_text(encoding="utf-8"))
        assert snapshot_metadata["bootstrap_mode"] == "snapshot"
        assert snapshot_metadata["snapshot_height"] == metadata["snapshot_height"]


def test_prepare_node_bootstrap_auto_falls_back_when_download_fails() -> None:
    wizard = load_wizard_module()
    with TemporaryDirectory() as tempdir:
        temp_root = Path(tempdir)
        node_data_path = temp_root / "node.sqlite3"
        env_values = dict(wizard.DEFAULTS)
        env_values["NODE_DATA_PATH"] = str(node_data_path)
        env_values["NODE_BOOTSTRAP_MODE"] = "auto"
        env_values["NODE_SNAPSHOT_MANIFEST_URLS"] = "https://manifest.example"
        env_values["NODE_SNAPSHOT_FILE"] = str(temp_root / "downloaded.snapshot")
        wizard._prepare_runtime_files(env_values, role="node")
        wizard._fetch_json_from_url = lambda url: {
            "snapshots": [
                {
                    "network": "devnet",
                    "snapshot_url": "https://snapshots.example/devnet.snapshot",
                    "format_version": 2,
                    "snapshot_height": 10,
                    "snapshot_block_hash": "aa" * 32,
                    "created_at": 1000,
                    "checksum_sha256": "11" * 32,
                }
            ]
        }

        def _fail_download(url: str, destination: Path) -> None:
            raise RuntimeError("download failed")

        wizard._download_snapshot_file = _fail_download
        notes = wizard._prepare_node_bootstrap(env_values, network="devnet")

        assert env_values["NODE_BOOTSTRAP_MODE"] == "full"
        assert "Falling back to full sync" in " ".join(notes)


def test_prepare_node_bootstrap_warns_when_snapshot_is_stale_but_valid(monkeypatch) -> None:
    wizard = load_wizard_module()
    with TemporaryDirectory() as tempdir:
        temp_root = Path(tempdir)
        node_data_path = temp_root / "node.sqlite3"
        snapshot_path = temp_root / "snapshot.snapshot"
        source_service = NodeService.open_sqlite(temp_root / "source.sqlite3", network="devnet")
        metadata = _make_snapshot(source_service, snapshot_path)

        env_values = dict(wizard.DEFAULTS)
        env_values["NODE_DATA_PATH"] = str(node_data_path)
        env_values["NODE_BOOTSTRAP_MODE"] = "snapshot"
        env_values["NODE_SNAPSHOT_MANIFEST_URLS"] = "https://manifest.example"
        env_values["NODE_SNAPSHOT_FILE"] = str(temp_root / "downloaded.snapshot")
        env_values["NODE_SNAPSHOT_TRUST_MODE"] = "off"

        wizard._prepare_runtime_files(env_values, role="node")
        wizard._fetch_json_from_url = lambda url: {
            "snapshots": [
                {
                    "network": "devnet",
                    "snapshot_url": "https://snapshots.example/devnet.snapshot",
                    "format_version": 2,
                    "snapshot_height": metadata["snapshot_height"],
                    "snapshot_block_hash": metadata["snapshot_block_hash"],
                    "created_at": 1,
                    "checksum_sha256": wizard._file_sha256(snapshot_path),
                }
            ]
        }
        wizard._download_snapshot_file = lambda url, destination: destination.write_bytes(snapshot_path.read_bytes())
        actual_now = int(wizard.time.time())
        monkeypatch.setattr(wizard.time, "time", lambda: actual_now + wizard.SNAPSHOT_LARGE_DELTA_WARNING_SECONDS + 5)

        notes = wizard._prepare_node_bootstrap(env_values, network="devnet")

        notes_text = " ".join(notes)
        assert "still valid" in notes_text
        assert "large post-anchor delta sync" in notes_text
        imported = NodeService.open_sqlite(node_data_path, network="devnet")
        assert imported.chain_tip() is not None


def test_preflight_rejects_invalid_trusted_keys_path() -> None:
    wizard = load_wizard_module()
    with TemporaryDirectory() as tempdir:
        temp_root = Path(tempdir)
        env_values = dict(wizard.DEFAULTS)
        env_values["NODE_DATA_PATH"] = str(temp_root / "node.sqlite3")
        env_values["NODE_BOOTSTRAP_MODE"] = "snapshot"
        env_values["NODE_SNAPSHOT_MANIFEST_URLS"] = "https://manifest.example"
        env_values["NODE_SNAPSHOT_FILE"] = str(temp_root / "node.snapshot")
        env_values["NODE_SNAPSHOT_TRUST_MODE"] = "enforce"
        env_values["NODE_SNAPSHOT_TRUSTED_KEYS_FILE"] = str(temp_root / "missing-keys.txt")

        try:
            wizard._preflight_validate(env_values, role="node")
        except SystemExit as exc:
            assert exc.code == 1
        else:
            raise AssertionError("Expected preflight validation to fail for a missing trusted keys file.")


def test_preflight_rejects_invalid_manifest_url_syntax() -> None:
    wizard = load_wizard_module()
    with TemporaryDirectory() as tempdir:
        temp_root = Path(tempdir)
        env_values = dict(wizard.DEFAULTS)
        env_values["NODE_DATA_PATH"] = str(temp_root / "node.sqlite3")
        env_values["NODE_BOOTSTRAP_MODE"] = "snapshot"
        env_values["NODE_SNAPSHOT_MANIFEST_URLS"] = "not-a-url"
        env_values["NODE_SNAPSHOT_FILE"] = str(temp_root / "node.snapshot")
        env_values["NODE_SNAPSHOT_TRUST_MODE"] = "off"

        try:
            wizard._preflight_validate(env_values, role="node")
        except SystemExit as exc:
            assert exc.code == 1
        else:
            raise AssertionError("Expected preflight validation to fail for an invalid manifest URL.")


def test_preflight_rejects_invalid_public_announce_host() -> None:
    wizard = load_wizard_module()
    with TemporaryDirectory() as tempdir:
        temp_root = Path(tempdir)
        env_values = dict(wizard.DEFAULTS)
        env_values["NODE_DATA_PATH"] = str(temp_root / "node.sqlite3")
        env_values["BOOTSTRAP_ANNOUNCE_ENABLED"] = "true"
        env_values["NODE_BOOTSTRAP_URL"] = "http://bootstrap.example:28080"
        env_values["NODE_PUBLIC_HOST"] = "127.0.0.1"
        env_values["NODE_PUBLIC_P2P_PORT"] = "18444"

        try:
            wizard._preflight_validate(env_values, role="node")
        except SystemExit as exc:
            assert exc.code == 1
        else:
            raise AssertionError("Expected preflight validation to fail for a non-public announce host.")


def test_both_role_snapshot_bootstrap_keeps_local_miner_endpoint() -> None:
    wizard = load_wizard_module()
    with TemporaryDirectory() as tempdir:
        temp_root = Path(tempdir)
        node_data_path = temp_root / "node.sqlite3"
        snapshot_path = temp_root / "snapshot.snapshot"
        source_service = NodeService.open_sqlite(temp_root / "source.sqlite3", network="devnet")
        metadata = _make_snapshot(source_service, snapshot_path)

        env_values = dict(wizard.DEFAULTS)
        wizard._apply_network_defaults(env_values, "devnet")
        wizard._apply_setup_mode(env_values, "quick", "both")
        env_values["NODE_DATA_PATH"] = str(node_data_path)
        env_values["NODE_BOOTSTRAP_MODE"] = "snapshot"
        env_values["NODE_SNAPSHOT_MANIFEST_URLS"] = "https://manifest.example"
        env_values["NODE_SNAPSHOT_FILE"] = str(temp_root / "downloaded.snapshot")
        env_values["NODE_SNAPSHOT_TRUST_MODE"] = "off"

        wizard._preflight_validate(env_values, role="both")
        wizard._prepare_runtime_files(env_values, role="both")
        wizard._fetch_json_from_url = lambda url: {
            "snapshots": [
                {
                    "network": "devnet",
                    "snapshot_url": "https://snapshots.example/devnet.snapshot",
                    "format_version": 2,
                    "snapshot_height": metadata["snapshot_height"],
                    "snapshot_block_hash": metadata["snapshot_block_hash"],
                    "created_at": metadata["created_at"],
                    "checksum_sha256": wizard._file_sha256(snapshot_path),
                }
            ]
        }
        wizard._download_snapshot_file = lambda url, destination: destination.write_bytes(snapshot_path.read_bytes())

        notes = wizard._prepare_node_bootstrap(env_values, network="devnet")

        assert env_values["MINING_NODE_URLS"] == "http://node:8081"
        assert env_values["NODE_BOOTSTRAP_MODE"] == "snapshot"
        assert "Manifest source used:" in " ".join(notes)


def test_prepare_node_bootstrap_auto_cleans_partial_failure_state() -> None:
    wizard = load_wizard_module()
    with TemporaryDirectory() as tempdir:
        temp_root = Path(tempdir)
        node_data_path = temp_root / "node.sqlite3"
        snapshot_target = temp_root / "downloaded.snapshot"
        env_values = dict(wizard.DEFAULTS)
        env_values["NODE_DATA_PATH"] = str(node_data_path)
        env_values["NODE_BOOTSTRAP_MODE"] = "auto"
        env_values["NODE_SNAPSHOT_MANIFEST_URLS"] = "https://manifest.example"
        env_values["NODE_SNAPSHOT_FILE"] = str(snapshot_target)
        env_values["NODE_SNAPSHOT_TRUST_MODE"] = "off"

        wizard._prepare_runtime_files(env_values, role="node")
        node_data_path.write_text("dirty", encoding="utf-8")
        wizard._fetch_json_from_url = lambda url: {
            "snapshots": [
                {
                    "network": "devnet",
                    "snapshot_url": "https://snapshots.example/devnet.snapshot",
                    "format_version": 2,
                    "snapshot_height": 10,
                    "snapshot_block_hash": "aa" * 32,
                    "created_at": 1000,
                    "checksum_sha256": "11" * 32,
                }
            ]
        }

        def _bad_download(url: str, destination: Path) -> None:
            destination.write_text("corrupt", encoding="utf-8")
            raise RuntimeError("download interrupted")

        wizard._download_snapshot_file = _bad_download
        notes = wizard._prepare_node_bootstrap(env_values, network="devnet")

        assert env_values["NODE_BOOTSTRAP_MODE"] == "full"
        assert node_data_path.is_file()
        assert node_data_path.stat().st_size == 0
        assert not snapshot_target.exists()
        assert not wizard._snapshot_metadata_path(node_data_path).exists()
        assert "Falling back to full sync" in " ".join(notes)
