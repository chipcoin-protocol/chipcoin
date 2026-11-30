import asyncio
import json
import sqlite3
import socket
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib import request

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ed25519

from chipcoin.config import MAINNET_CONFIG, get_network_config
from chipcoin.consensus.models import OutPoint
from chipcoin.consensus.params import DEVNET_PARAMS, MAINNET_PARAMS
from chipcoin.consensus.pow import verify_proof_of_work
from chipcoin.consensus.serialization import serialize_transaction
from chipcoin.miner.config import MinerWorkerConfig
from chipcoin.miner.worker import MinerWorker
from chipcoin.node.messages import EmptyPayload, MessageEnvelope
from chipcoin.node.p2p.codec import encode_message
from chipcoin.node.peers import PeerInfo
from chipcoin.node.runtime import NodeRuntime, OutboundPeer
from chipcoin.interfaces.seed_client import SeedPeer
import chipcoin.node.runtime as runtime_module
from chipcoin.node.snapshots import read_snapshot_payload, sign_snapshot_payload, write_snapshot_file
from chipcoin.node.service import NodeService
from chipcoin.node.sync import SyncManager
from chipcoin.storage.db import SCHEMA_STATEMENTS
from tests.helpers import signed_payment, wallet_key


TEST_PARAMS = replace(
    MAINNET_PARAMS,
    coinbase_maturity=0,
    genesis_bits=0x207FFFFF,
    require_pq_standard_transactions=False,
    reward_node_signature_scheme_id=0,
    genesis_miner_subsidy_chipbits=50 * 100_000_000,
    genesis_node_epoch_reward_chipbits=None,
)


def _local_socket_available() -> bool:
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
            sock.bind(("127.0.0.1", 0))
    except OSError:
        return False
    return True


pytestmark = pytest.mark.skipif(
    not _local_socket_available(),
    reason="local TCP binds are unavailable in this environment",
)


def _http_json(method: str, url: str, body: dict[str, object] | None = None) -> dict[str, object]:
    encoded = None if body is None else json.dumps(body, sort_keys=True).encode("utf-8")
    headers = {"Accept": "application/json"}
    if encoded is not None:
        headers["Content-Type"] = "application/json"
    req = request.Request(url, method=method, data=encoded, headers=headers)
    with request.urlopen(req, timeout=10.0) as response:
        raw = response.read()
    return {} if not raw else json.loads(raw.decode("utf-8"))


def test_two_runtimes_complete_handshake_and_sync_blockchain() -> None:
    async def scenario() -> None:
        with TemporaryDirectory() as tempdir:
            source_service = _make_service(Path(tempdir) / "source.sqlite3", start_time=1_700_000_000)
            target_service = _make_service(Path(tempdir) / "target.sqlite3", start_time=1_700_001_000)
            source_runtime = NodeRuntime(service=source_service, listen_host="127.0.0.1", listen_port=0, ping_interval=0.2)
            await source_runtime.start()
            mined_block = _mine_block(source_service.build_candidate_block("CHCminer-a").block)
            source_service.apply_block(mined_block)

            target_runtime = NodeRuntime(
                service=target_service,
                listen_host="127.0.0.1",
                listen_port=0,
                outbound_peers=[OutboundPeer("127.0.0.1", source_runtime.bound_port)],
                connect_interval=0.1,
                ping_interval=0.2,
            )
            await target_runtime.start()
            try:
                await _wait_until(lambda: source_runtime.connected_peer_count() == 1 and target_runtime.connected_peer_count() == 1)
                await _wait_until(lambda: target_service.chain_tip() is not None and target_service.chain_tip().block_hash == mined_block.block_hash())
            finally:
                await target_runtime.stop()
                await source_runtime.stop()

    asyncio.run(scenario())


def test_three_runtimes_recover_malformed_peer_and_incomplete_header_without_restart() -> None:
    """A private Mainnet-profile network recovers ten missing blocks."""

    async def scenario() -> None:
        with TemporaryDirectory() as tempdir:
            source = _make_service(Path(tempdir) / "source.sqlite3", start_time=1_700_000_000)
            target_path = Path(tempdir) / "target.sqlite3"
            with sqlite3.connect(target_path) as legacy:
                legacy.execute(SCHEMA_STATEMENTS[0].replace("raw_header BLOB NOT NULL", "raw_header BLOB"))
            target = _make_service(target_path, start_time=1_700_001_000)
            observer = _make_service(Path(tempdir) / "observer.sqlite3", start_time=1_700_002_000)
            blocks = []
            for _ in range(10):
                block = _mine_block(source.build_candidate_block("CHCminer-a").block)
                source.apply_block(block)
                blocks.append(block)
            target.headers.put(blocks[0].header, height=1, cumulative_work=1000)
            target.headers.connection.execute(
                "UPDATE headers SET raw_header = NULL WHERE block_hash = ?",
                (blocks[0].block_hash(),),
            )
            target.peerbook.add(PeerInfo(host=None, port=8333, network="mainnet"))  # type: ignore[arg-type]
            assert SyncManager(node=target).sync_status()["phase"] == "syncing_from_genesis"

            header_requests = 0
            original_handle_getheaders = source.handle_getheaders

            def count_header_request(message, limit=2000):
                nonlocal header_requests
                header_requests += 1
                return original_handle_getheaders(message, limit=limit)

            source.handle_getheaders = count_header_request

            source_runtime = NodeRuntime(service=source, listen_host="127.0.0.1", listen_port=0, ping_interval=0.2)
            await source_runtime.start()
            target_runtime = NodeRuntime(
                service=target, listen_host="127.0.0.1", listen_port=0,
                outbound_peers=[OutboundPeer("127.0.0.1", source_runtime.bound_port)],
                connect_interval=0.1, ping_interval=0.2, sync_scheduler_interval=0.1,
            )
            observer_runtime = NodeRuntime(
                service=observer, listen_host="127.0.0.1", listen_port=0,
                outbound_peers=[OutboundPeer("127.0.0.1", source_runtime.bound_port)],
                connect_interval=0.1, ping_interval=0.2, sync_scheduler_interval=0.1,
            )
            await target_runtime.start()
            await observer_runtime.start()
            try:
                await _wait_until(
                    lambda: target.chain_tip() is not None
                    and observer.chain_tip() is not None
                    and target.chain_tip().block_hash == blocks[-1].block_hash()
                    and observer.chain_tip().block_hash == blocks[-1].block_hash(),
                    timeout=20.0,
                )
                assert target.headers.get_record(blocks[0].block_hash()) is not None
                assert header_requests > 0  # Repair arrived through the normal P2P getheaders path.
                assert target.status(include_supply=False)["sync_phase"] == "synced"
                assert target.status(include_supply=False)["cumulative_work"] == observer.status(include_supply=False)["cumulative_work"]
            finally:
                await observer_runtime.stop()
                await target_runtime.stop()
                await source_runtime.stop()

    asyncio.run(scenario())


def test_runtime_uses_optional_seed_candidates_but_still_requires_p2p_handshake(monkeypatch) -> None:
    async def scenario() -> None:
        with TemporaryDirectory() as tempdir:
            source_service = _make_service(Path(tempdir) / "seed-source.sqlite3", start_time=1_700_000_000)
            target_service = _make_service(Path(tempdir) / "seed-target.sqlite3", start_time=1_700_001_000)
            source_runtime = NodeRuntime(service=source_service, listen_host="127.0.0.1", listen_port=0, ping_interval=0.2)
            await source_runtime.start()

            class FakeSeedClient:
                def __init__(self, _url: str, *, timeout: float):
                    assert timeout == 5.0

                def list_peers(self, _network: str):
                    return [
                        SeedPeer("127.0.0.1", source_runtime.bound_port, "mainnet", "untrusted-hint", "test", 1),
                        SeedPeer("127.0.0.1", source_runtime.bound_port, "testnet", "wrong-network", "test", 1),
                    ]

            monkeypatch.setattr(runtime_module, "SeedClient", FakeSeedClient)
            target_runtime = NodeRuntime(
                service=target_service,
                listen_host="127.0.0.1",
                listen_port=0,
                connect_interval=0.1,
                ping_interval=0.2,
                bootstrap_url="https://seed.example",
                bootstrap_refresh_interval_seconds=0.5,
            )
            await target_runtime.start()
            try:
                await _wait_until(
                    lambda: source_runtime.connected_peer_count() == 1
                    and target_runtime.connected_peer_count() == 1,
                    timeout=6.0,
                )
                peers = target_service.list_peers()
                assert [(peer.host, peer.port, peer.network, peer.source) for peer in peers] == [
                    ("127.0.0.1", source_runtime.bound_port, "mainnet", "seed")
                ]
                assert target_runtime.connected_peer_count() == 1
            finally:
                await target_runtime.stop()
                await source_runtime.stop()

    asyncio.run(scenario())


def test_runtime_relays_transaction_between_two_nodes() -> None:
    async def scenario() -> None:
        with TemporaryDirectory() as tempdir:
            source_service = _make_service(Path(tempdir) / "source.sqlite3", start_time=1_700_000_000)
            target_service = _make_service(Path(tempdir) / "target.sqlite3", start_time=1_700_001_000)
            source_runtime = NodeRuntime(service=source_service, listen_host="127.0.0.1", listen_port=0, ping_interval=0.2)
            await source_runtime.start()
            funding_block = _mine_block(source_service.build_candidate_block(wallet_key(0).address).block)
            source_service.apply_block(funding_block)

            target_runtime = NodeRuntime(
                service=target_service,
                listen_host="127.0.0.1",
                listen_port=0,
                outbound_peers=[OutboundPeer("127.0.0.1", source_runtime.bound_port)],
                connect_interval=0.1,
                ping_interval=0.2,
            )
            await target_runtime.start()
            try:
                await _wait_until(lambda: target_service.chain_tip() is not None and target_service.chain_tip().block_hash == funding_block.block_hash())

                coinbase_txid = funding_block.transactions[0].txid()
                transaction = signed_payment(
                    OutPoint(txid=coinbase_txid, index=0),
                    value=int(funding_block.transactions[0].outputs[0].value),
                    sender=wallet_key(0),
                    fee=10,
                )

                await source_runtime.submit_transaction(transaction)
                await _wait_until(lambda: target_service.find_transaction(transaction.txid()) is not None)
                result = target_service.find_transaction(transaction.txid())
                assert result is not None
                assert result["location"] == "mempool"
            finally:
                await target_runtime.stop()
                await source_runtime.stop()

    asyncio.run(scenario())


def test_runtime_http_submit_tx_relays_between_two_nodes() -> None:
    async def scenario() -> None:
        _require_local_socket_support()
        with TemporaryDirectory() as tempdir:
            source_service = _make_service(Path(tempdir) / "source.sqlite3", start_time=1_700_000_000)
            target_service = _make_service(Path(tempdir) / "target.sqlite3", start_time=1_700_001_000)
            http_port = _free_port()
            source_runtime = NodeRuntime(
                service=source_service,
                listen_host="127.0.0.1",
                listen_port=0,
                http_host="127.0.0.1",
                http_port=http_port,
                ping_interval=0.2,
            )
            await source_runtime.start()
            funding_block = _mine_block(source_service.build_candidate_block(wallet_key(0).address).block)
            source_service.apply_block(funding_block)

            target_runtime = NodeRuntime(
                service=target_service,
                listen_host="127.0.0.1",
                listen_port=0,
                outbound_peers=[OutboundPeer("127.0.0.1", source_runtime.bound_port)],
                connect_interval=0.1,
                ping_interval=0.2,
            )
            await target_runtime.start()
            try:
                await _wait_until(lambda: target_service.chain_tip() is not None and target_service.chain_tip().block_hash == funding_block.block_hash())

                coinbase_txid = funding_block.transactions[0].txid()
                transaction = signed_payment(
                    OutPoint(txid=coinbase_txid, index=0),
                    value=int(funding_block.transactions[0].outputs[0].value),
                    sender=wallet_key(0),
                    fee=10,
                )

                result = await asyncio.to_thread(
                    _http_json,
                    "POST",
                    f"http://127.0.0.1:{source_runtime.http_bound_port}/v1/tx/submit",
                    {"raw_hex": serialize_transaction(transaction).hex()},
                )
                assert result["accepted"] is True
                await _wait_until(lambda: target_service.find_transaction(transaction.txid()) is not None)
                propagated = target_service.find_transaction(transaction.txid())
                assert propagated is not None
                assert propagated["location"] == "mempool"
            finally:
                await target_runtime.stop()
                await source_runtime.stop()

    asyncio.run(scenario())


def test_runtime_relays_new_block_between_two_connected_nodes() -> None:
    async def scenario() -> None:
        with TemporaryDirectory() as tempdir:
            source_service = _make_service(Path(tempdir) / "source.sqlite3", start_time=1_700_000_000)
            target_service = _make_service(Path(tempdir) / "target.sqlite3", start_time=1_700_001_000)
            source_runtime = NodeRuntime(service=source_service, listen_host="127.0.0.1", listen_port=0, ping_interval=0.2)
            await source_runtime.start()
            genesis_successor = _mine_block(source_service.build_candidate_block("CHCminer-a").block)
            source_service.apply_block(genesis_successor)

            target_runtime = NodeRuntime(
                service=target_service,
                listen_host="127.0.0.1",
                listen_port=0,
                outbound_peers=[OutboundPeer("127.0.0.1", source_runtime.bound_port)],
                connect_interval=0.1,
                ping_interval=0.2,
            )
            await target_runtime.start()
            try:
                await _wait_until(lambda: target_service.chain_tip() is not None and target_service.chain_tip().block_hash == genesis_successor.block_hash())

                next_block = _mine_block(source_service.build_candidate_block("CHCminer-b").block)
                await source_runtime.announce_block(next_block)

                await _wait_until(lambda: target_service.chain_tip() is not None and target_service.chain_tip().block_hash == next_block.block_hash())
            finally:
                await target_runtime.stop()
                await source_runtime.stop()

    asyncio.run(scenario())


def test_runtime_accepts_http_mined_block_and_relays_it_to_connected_peers() -> None:
    async def scenario() -> None:
        _require_local_socket_support()
        with TemporaryDirectory() as tempdir:
            node_a_service = _make_service(Path(tempdir) / "node-a.sqlite3", start_time=1_700_000_000)
            node_b_service = _make_service(Path(tempdir) / "node-b.sqlite3", start_time=1_700_001_000)
            node_a_runtime = NodeRuntime(
                service=node_a_service,
                listen_host="127.0.0.1",
                listen_port=0,
                http_host="127.0.0.1",
                http_port=_free_port(),
                ping_interval=0.2,
            )
            await node_a_runtime.start()
            node_b_runtime = NodeRuntime(
                service=node_b_service,
                listen_host="127.0.0.1",
                listen_port=0,
                outbound_peers=[OutboundPeer("127.0.0.1", node_a_runtime.bound_port)],
                connect_interval=0.1,
                ping_interval=0.2,
            )
            await node_b_runtime.start()
            try:
                await _wait_until(lambda: node_a_runtime.connected_peer_count() == 1 and node_b_runtime.connected_peer_count() == 1)
                worker = MinerWorker(
                    MinerWorkerConfig(
                        network="mainnet",
                        payout_address=wallet_key(1).address,
                        node_urls=(f"http://127.0.0.1:{node_a_runtime.http_bound_port}",),
                        miner_id="worker-a",
                        nonce_batch_size=2_000_000,
                        mining_min_interval_seconds=5.0,
                        run_seconds=0.3,
                    )
                )

                result = await asyncio.to_thread(worker.run)

                assert result["accepted_blocks"] >= 1
                await _wait_until(
                    lambda: node_a_service.chain_tip() is not None
                    and node_b_service.chain_tip() is not None
                    and node_a_service.chain_tip().block_hash == node_b_service.chain_tip().block_hash,
                    timeout=10.0,
                )
            finally:
                await node_b_runtime.stop()
                await node_a_runtime.stop()

    asyncio.run(scenario())


def test_runtime_http_miner_end_to_end_over_real_http_and_p2p() -> None:
    async def scenario() -> None:
        _require_local_socket_support()
        with TemporaryDirectory() as tempdir:
            node_a_service = _make_service(Path(tempdir) / "node-a.sqlite3", start_time=1_700_000_000)
            node_b_service = _make_service(Path(tempdir) / "node-b.sqlite3", start_time=1_700_001_000)
            http_port = _free_port()
            node_a_runtime = NodeRuntime(
                service=node_a_service,
                listen_host="127.0.0.1",
                listen_port=0,
                http_host="127.0.0.1",
                http_port=http_port,
                ping_interval=0.2,
            )
            await node_a_runtime.start()
            node_b_runtime = NodeRuntime(
                service=node_b_service,
                listen_host="127.0.0.1",
                listen_port=0,
                outbound_peers=[OutboundPeer("127.0.0.1", node_a_runtime.bound_port)],
                connect_interval=0.1,
                ping_interval=0.2,
            )
            await node_b_runtime.start()
            try:
                await _wait_until(lambda: node_a_runtime.connected_peer_count() == 1 and node_b_runtime.connected_peer_count() == 1)
                worker = MinerWorker(
                    MinerWorkerConfig(
                        network="mainnet",
                        payout_address=wallet_key(1).address,
                        node_urls=(f"http://127.0.0.1:{node_a_runtime.http_bound_port}",),
                        miner_id="worker-http",
                        nonce_batch_size=2_000_000,
                        mining_min_interval_seconds=5.0,
                        run_seconds=0.3,
                    )
                )
                result = await asyncio.to_thread(worker.run)
                assert result["accepted_blocks"] >= 1
                await _wait_until(
                    lambda: node_a_service.chain_tip() is not None
                    and node_b_service.chain_tip() is not None
                    and node_a_service.chain_tip().block_hash == node_b_service.chain_tip().block_hash
                )
                status = await asyncio.to_thread(
                    _http_json,
                    "GET",
                    f"http://127.0.0.1:{node_a_runtime.http_bound_port}/mining/status",
                )
                assert status["best_tip_hash"] == node_a_service.chain_tip().block_hash
            finally:
                await node_b_runtime.stop()
                await node_a_runtime.stop()

    asyncio.run(scenario())


def test_runtime_deduplicates_duplicate_connections_between_same_two_nodes() -> None:
    async def scenario() -> None:
        with TemporaryDirectory() as tempdir:
            left_service = _make_service(Path(tempdir) / "left.sqlite3", start_time=1_700_000_000)
            right_service = _make_service(Path(tempdir) / "right.sqlite3", start_time=1_700_001_000)
            left_runtime = NodeRuntime(
                service=left_service,
                listen_host="127.0.0.1",
                listen_port=0,
                connect_interval=0.1,
                ping_interval=0.2,
            )
            right_runtime = NodeRuntime(
                service=right_service,
                listen_host="127.0.0.1",
                listen_port=0,
                connect_interval=0.1,
                ping_interval=0.2,
            )
            await left_runtime.start()
            await right_runtime.start()
            left_runtime._outbound_targets[("127.0.0.1", right_runtime.bound_port)] = OutboundPeer("127.0.0.1", right_runtime.bound_port)
            right_runtime._outbound_targets[("127.0.0.1", left_runtime.bound_port)] = OutboundPeer("127.0.0.1", left_runtime.bound_port)

            try:
                await _wait_until(lambda: left_runtime.connected_peer_count() == 1 and right_runtime.connected_peer_count() == 1)
                await _wait_until(
                    lambda: any(
                        peer.protocol_error_class == "duplicate_connection"
                        for peer in left_service.list_peers() + right_service.list_peers()
                    )
                )
            finally:
                await right_runtime.stop()
                await left_runtime.stop()

    asyncio.run(scenario())


def test_runtime_sync_continues_when_headers_arrive_in_multiple_batches() -> None:
    async def scenario() -> None:
        with TemporaryDirectory() as tempdir:
            source_service = _make_service(Path(tempdir) / "source.sqlite3", start_time=1_700_000_000)
            target_service = _make_service(Path(tempdir) / "target.sqlite3", start_time=1_700_001_000)
            source_runtime = NodeRuntime(service=source_service, listen_host="127.0.0.1", listen_port=0, ping_interval=0.2)
            original_handle_getheaders = source_service.handle_getheaders
            source_service.handle_getheaders = lambda request, limit=2000: original_handle_getheaders(request, limit=2)
            await source_runtime.start()
            latest_block = None
            for _ in range(5):
                latest_block = _mine_block(source_service.build_candidate_block("CHCminer-a").block)
                source_service.apply_block(latest_block)
            assert latest_block is not None

            target_runtime = NodeRuntime(
                service=target_service,
                listen_host="127.0.0.1",
                listen_port=0,
                outbound_peers=[OutboundPeer("127.0.0.1", source_runtime.bound_port)],
                connect_interval=0.1,
                ping_interval=0.2,
            )
            target_runtime.sync_manager.max_headers = 2
            await target_runtime.start()
            try:
                await _wait_until(lambda: target_service.chain_tip() is not None and target_service.chain_tip().block_hash == latest_block.block_hash())
            finally:
                await target_runtime.stop()
                await source_runtime.stop()

    asyncio.run(scenario())


def test_runtime_chunks_getdata_requests_to_inventory_limit() -> None:
    async def scenario() -> None:
        with TemporaryDirectory() as tempdir:
            source_service = _make_service(Path(tempdir) / "source.sqlite3", start_time=1_700_000_000)
            target_service = _make_service(Path(tempdir) / "target.sqlite3", start_time=1_700_001_000)
            source_runtime = NodeRuntime(service=source_service, listen_host="127.0.0.1", listen_port=0, ping_interval=0.2)
            await source_runtime.start()
            latest_block = None
            for _ in range(5):
                latest_block = _mine_block(source_service.build_candidate_block("CHCminer-a").block)
                source_service.apply_block(latest_block)
            assert latest_block is not None

            target_runtime = NodeRuntime(
                service=target_service,
                listen_host="127.0.0.1",
                listen_port=0,
                outbound_peers=[OutboundPeer("127.0.0.1", source_runtime.bound_port)],
                connect_interval=0.1,
                ping_interval=0.2,
                max_inventory_items=2,
            )
            await target_runtime.start()
            try:
                await _wait_until(lambda: target_service.chain_tip() is not None and target_service.chain_tip().block_hash == latest_block.block_hash())
            finally:
                await target_runtime.stop()
                await source_runtime.stop()

    asyncio.run(scenario())


def test_runtime_sync_downloads_blocks_from_multiple_peers() -> None:
    async def scenario() -> None:
        with TemporaryDirectory() as tempdir:
            source_service = _make_service(Path(tempdir) / "source.sqlite3", start_time=1_700_000_000)
            latest_block = None
            for _ in range(6):
                latest_block = _mine_block(source_service.build_candidate_block("CHCminer-a").block)
                source_service.apply_block(latest_block)
            assert latest_block is not None

            source_runtime_a = NodeRuntime(service=source_service, listen_host="127.0.0.1", listen_port=0, ping_interval=0.2)
            source_runtime_b = NodeRuntime(service=source_service, listen_host="127.0.0.1", listen_port=0, ping_interval=0.2)
            await source_runtime_a.start()
            await source_runtime_b.start()

            target_service = _make_service(Path(tempdir) / "target.sqlite3", start_time=1_700_001_000)
            target_runtime = NodeRuntime(
                service=target_service,
                listen_host="127.0.0.1",
                listen_port=0,
                outbound_peers=[
                    OutboundPeer("127.0.0.1", source_runtime_a.bound_port),
                    OutboundPeer("127.0.0.1", source_runtime_b.bound_port),
                ],
                connect_interval=0.1,
                ping_interval=0.2,
                headers_sync_parallel_peers=2,
                block_download_window_size=4,
                block_max_inflight_per_peer=2,
            )
            await target_runtime.start()
            try:
                await _wait_until(lambda: target_service.chain_tip() is not None and target_service.chain_tip().block_hash == latest_block.block_hash())
                sync_status = target_service.status()["sync"]
                assert sync_status["mode"] == "synced"
                assert sync_status["best_header_hash"] == latest_block.block_hash()
                assert len(sync_status["block_peers"]) == 2
            finally:
                await target_runtime.stop()
                await source_runtime_b.stop()
                await source_runtime_a.stop()

    asyncio.run(scenario())


def test_runtime_applies_bounded_backoff_without_penalty_after_pre_handshake_close() -> None:
    async def bad_peer(reader, writer):
        writer.close()
        await writer.wait_closed()

    async def scenario() -> None:
        with TemporaryDirectory() as tempdir:
            service = _make_service(Path(tempdir) / "node.sqlite3", start_time=1_700_000_000)
            server = await asyncio.start_server(bad_peer, "127.0.0.1", 0)
            port = int(server.sockets[0].getsockname()[1])
            runtime = NodeRuntime(
                service=service,
                listen_host="127.0.0.1",
                listen_port=0,
                outbound_peers=[OutboundPeer("127.0.0.1", port)],
                connect_interval=0.05,
                ping_interval=0.2,
            )
            await runtime.start()
            try:
                await _wait_until(
                    lambda: any(
                        peer.host == "127.0.0.1"
                        and peer.port == port
                        and peer.reconnect_attempts is not None
                        and peer.reconnect_attempts >= 1
                        and peer.score in (None, 0)
                        and peer.backoff_until is not None
                        and peer.backoff_until > 0
                        and peer.protocol_error_class == "connection_closed"
                        and peer.misbehavior_score in (None, 0)
                        and peer.ban_until is None
                        for peer in service.list_peers()
                    )
                )
            finally:
                await runtime.stop()
                server.close()
                await server.wait_closed()

    asyncio.run(scenario())


def test_runtime_reconnects_when_temporarily_unreachable_peer_returns() -> None:
    async def scenario() -> None:
        with TemporaryDirectory() as tempdir:
            port = _free_port()
            target_service = _make_service(Path(tempdir) / "target.sqlite3", start_time=1_700_010_000)
            target_runtime = NodeRuntime(
                service=target_service,
                listen_host="127.0.0.1",
                listen_port=0,
                outbound_peers=[OutboundPeer("127.0.0.1", port)],
                connect_interval=0.05,
                peer_retry_backoff_base_seconds=0.5,
                peer_retry_backoff_max_seconds=1.0,
            )
            await target_runtime.start()
            source_runtime = None
            try:
                await _wait_until(
                    lambda: any((peer.reconnect_attempts or 0) >= 1 for peer in target_service.list_peers())
                )
                source_service = _make_service(Path(tempdir) / "source.sqlite3", start_time=1_700_020_000)
                source_runtime = NodeRuntime(service=source_service, listen_host="127.0.0.1", listen_port=port)
                await source_runtime.start()
                await _wait_until(lambda: target_runtime.connected_peer_count() >= 1, timeout=5.0)
            finally:
                if source_runtime is not None:
                    await source_runtime.stop()
                await target_runtime.stop()

    asyncio.run(scenario())


def test_runtime_reconnects_after_repeated_temporary_dns_failures(monkeypatch) -> None:
    resolution_available = False
    original_getaddrinfo = asyncio.BaseEventLoop.getaddrinfo

    async def controlled_getaddrinfo(self, host, port, *args, **kwargs):
        if host == "peer.test":
            if not resolution_available:
                raise socket.gaierror(-3, "Temporary failure in name resolution")
            host = "127.0.0.1"
        return await original_getaddrinfo(self, host, port, *args, **kwargs)

    monkeypatch.setattr(asyncio.BaseEventLoop, "getaddrinfo", controlled_getaddrinfo)

    async def scenario() -> None:
        nonlocal resolution_available
        with TemporaryDirectory() as tempdir:
            port = _free_port()
            target_service = _make_service(Path(tempdir) / "target.sqlite3", start_time=1_700_011_000)
            target_runtime = NodeRuntime(
                service=target_service,
                listen_host="127.0.0.1",
                listen_port=0,
                outbound_peers=[OutboundPeer("peer.test", port)],
                connect_interval=0.02,
                peer_retry_backoff_base_seconds=0.02,
                peer_retry_backoff_max_seconds=0.05,
            )
            await target_runtime.start()
            source_runtime = None
            try:
                await _wait_until(
                    lambda: any((peer.reconnect_attempts or 0) >= 3 for peer in target_service.list_peers()),
                    timeout=2.0,
                )
                failed_peer = next(peer for peer in target_service.list_peers() if peer.host == "peer.test")
                assert failed_peer.protocol_error_class == "connection_failed"
                assert failed_peer.score == 0
                assert failed_peer.misbehavior_score in (None, 0)
                assert failed_peer.ban_until is None

                source_service = _make_service(Path(tempdir) / "source.sqlite3", start_time=1_700_021_000)
                source_runtime = NodeRuntime(service=source_service, listen_host="127.0.0.1", listen_port=port)
                await source_runtime.start()
                resolution_available = True
                await _wait_until(lambda: target_runtime.connected_peer_count() >= 1, timeout=2.0)

                recovered_peer = next(peer for peer in target_service.list_peers() if peer.host == "peer.test")
                assert recovered_peer.handshake_complete is True
                assert recovered_peer.reconnect_attempts == 0
                assert recovered_peer.backoff_until == 0
                assert recovered_peer.score is not None and recovered_peer.score >= 0
                assert recovered_peer.misbehavior_score in (None, 0)
            finally:
                if source_runtime is not None:
                    await source_runtime.stop()
                await target_runtime.stop()

    asyncio.run(scenario())


def test_runtime_reconnects_after_established_peer_is_stopped_and_restored() -> None:
    async def scenario() -> None:
        with TemporaryDirectory() as tempdir:
            port = _free_port()
            source_service = _make_service(Path(tempdir) / "source.sqlite3", start_time=1_700_030_000)
            target_service = _make_service(Path(tempdir) / "target.sqlite3", start_time=1_700_040_000)
            source_runtime = NodeRuntime(service=source_service, listen_host="127.0.0.1", listen_port=port)
            target_runtime = NodeRuntime(
                service=target_service,
                listen_host="127.0.0.1",
                listen_port=0,
                outbound_peers=[OutboundPeer("127.0.0.1", port)],
                connect_interval=0.05,
                ping_interval=0.05,
                peer_retry_backoff_base_seconds=0.5,
                peer_retry_backoff_max_seconds=1.0,
            )
            await source_runtime.start()
            await target_runtime.start()
            try:
                await _wait_until(lambda: target_runtime.connected_peer_count() >= 1)
                await source_runtime.stop()
                await _wait_until(lambda: target_runtime.connected_peer_count() == 0)
                source_runtime = NodeRuntime(service=source_service, listen_host="127.0.0.1", listen_port=port)
                await source_runtime.start()
                await _wait_until(lambda: target_runtime.connected_peer_count() >= 1, timeout=5.0)
            finally:
                await target_runtime.stop()
                await source_runtime.stop()

    asyncio.run(scenario())


def test_runtime_recovers_multiple_outbound_peers_after_total_loss() -> None:
    async def scenario() -> None:
        with TemporaryDirectory() as tempdir:
            ports = [_free_port(), _free_port()]
            sources = [
                NodeRuntime(
                    service=NodeService.open_sqlite(Path(tempdir) / f"source-{index}.sqlite3", params=TEST_PARAMS),
                    listen_host="127.0.0.1",
                    listen_port=port,
                )
                for index, port in enumerate(ports)
            ]
            target = NodeRuntime(
                service=NodeService.open_sqlite(Path(tempdir) / "target.sqlite3", params=TEST_PARAMS),
                listen_host="127.0.0.1",
                listen_port=0,
                outbound_peers=[OutboundPeer("127.0.0.1", port) for port in ports],
                connect_interval=0.05,
                ping_interval=0.05,
                peer_retry_backoff_base_seconds=0.5,
                peer_retry_backoff_max_seconds=1.0,
            )
            for source in sources:
                await source.start()
            await target.start()
            try:
                await _wait_until(lambda: target.connected_peer_count() == 2)
                for source in sources:
                    await source.stop()
                await _wait_until(lambda: target.connected_peer_count() == 0)
                sources = [
                    NodeRuntime(
                        service=source.service,
                        listen_host="127.0.0.1",
                        listen_port=port,
                    )
                    for source, port in zip(sources, ports, strict=True)
                ]
                for source in sources:
                    await source.start()
                await _wait_until(lambda: target.connected_peer_count() >= 1, timeout=5.0)
                assert target.runtime_memory_metrics()["tasks_by_category"]["connect"] == 1
                assert target.runtime_memory_metrics()["reconnect_tasks"] == 0
                assert target.runtime_memory_metrics()["connect_loops"] == 1
                assert target.runtime_memory_metrics()["active_connection_attempts"] == 0
                assert target.runtime_memory_metrics()["backed_off_peer_count"] <= 1
            finally:
                await target.stop()
                for source in sources:
                    await source.stop()

    asyncio.run(scenario())


def test_runtime_classifies_handshake_timeout() -> None:
    async def scenario() -> None:
        with TemporaryDirectory() as tempdir:
            release_peer = asyncio.Event()

            async def silent_peer(reader, writer):
                try:
                    # Keep the peer connected until the classification is observed.
                    # A timed close can overwrite the recorded handshake failure.
                    await release_peer.wait()
                finally:
                    writer.close()
                    await writer.wait_closed()

            service = _make_service(Path(tempdir) / "node.sqlite3", start_time=1_700_000_000)
            server = await asyncio.start_server(silent_peer, "127.0.0.1", 0)
            port = int(server.sockets[0].getsockname()[1])
            runtime = NodeRuntime(
                service=service,
                listen_host="127.0.0.1",
                listen_port=0,
                outbound_peers=[OutboundPeer("127.0.0.1", port)],
                connect_interval=0.05,
                ping_interval=0.2,
                handshake_timeout=0.1,
            )
            await runtime.start()
            try:
                await _wait_until(
                    lambda: any(
                        peer.host == "127.0.0.1"
                        and peer.port == port
                        and peer.protocol_error_class == "handshake_failed"
                        for peer in service.list_peers()
                    )
                )
            finally:
                await runtime.stop()
                release_peer.set()
                server.close()
                await server.wait_closed()

    asyncio.run(scenario())


def test_runtime_penalizes_malformed_peer_messages() -> None:
    async def malformed_peer(reader, writer):
        frame = bytearray(encode_message(MessageEnvelope(command="verack", payload=EmptyPayload()), magic=MAINNET_CONFIG.magic))
        frame[20:24] = b"bad!"
        writer.write(bytes(frame))
        await writer.drain()
        writer.close()
        await writer.wait_closed()

    async def scenario() -> None:
        with TemporaryDirectory() as tempdir:
            service = _make_service(Path(tempdir) / "node.sqlite3", start_time=1_700_000_000)
            server = await asyncio.start_server(malformed_peer, "127.0.0.1", 0)
            port = int(server.sockets[0].getsockname()[1])
            runtime = NodeRuntime(
                service=service,
                listen_host="127.0.0.1",
                listen_port=0,
                outbound_peers=[OutboundPeer("127.0.0.1", port)],
                connect_interval=0.05,
                ping_interval=0.2,
            )
            await runtime.start()
            try:
                await _wait_until(
                    lambda: any(
                        peer.host == "127.0.0.1"
                        and peer.port == port
                        and peer.last_error is not None
                        and peer.score is not None
                        and peer.score < 0
                        and peer.protocol_error_class == "checksum_error"
                        for peer in service.list_peers()
                    )
                )
            finally:
                await runtime.stop()
                server.close()
                await server.wait_closed()

    asyncio.run(scenario())


def test_runtimes_on_different_network_magics_fail_fast() -> None:
    async def scenario() -> None:
        with TemporaryDirectory() as tempdir:
            main_service = _make_service(Path(tempdir) / "main.sqlite3", start_time=1_700_000_000)
            dev_service = NodeService.open_sqlite(
                Path(tempdir) / "dev.sqlite3",
                network="devnet",
                params=DEVNET_PARAMS,
                time_provider=lambda: 1_700_001_000,
            )
            main_runtime = NodeRuntime(service=main_service, listen_host="127.0.0.1", listen_port=0, ping_interval=0.2)
            await main_runtime.start()
            dev_runtime = NodeRuntime(
                service=dev_service,
                listen_host="127.0.0.1",
                listen_port=0,
                outbound_peers=[OutboundPeer("127.0.0.1", main_runtime.bound_port)],
                connect_interval=0.1,
                ping_interval=0.2,
            )
            await dev_runtime.start()
            try:
                await _wait_until(
                    lambda: (
                        any(
                            peer.protocol_error_class == "wrong_network_magic"
                            for peer in main_service.list_peers()
                        )
                        or any(
                            peer.host == "127.0.0.1"
                            and peer.port == main_runtime.bound_port
                            and (
                                peer.protocol_error_class == "wrong_network_magic"
                                or peer.protocol_error_class == "connection_closed"
                            )
                            for peer in dev_service.list_peers()
                        )
                    )
                )
                assert main_runtime.connected_peer_count() == 0
                assert dev_runtime.connected_peer_count() == 0
            finally:
                await dev_runtime.stop()
                await main_runtime.stop()

    asyncio.run(scenario())


def test_devnet_runtime_rejects_testnet_peer_before_handshake_or_sync() -> None:
    async def scenario() -> None:
        with TemporaryDirectory() as tempdir:
            dev_service = NodeService.open_sqlite(
                Path(tempdir) / "dev.sqlite3",
                network="devnet",
                time_provider=lambda: 1_700_000_000,
            )
            test_service = NodeService.open_sqlite(
                Path(tempdir) / "test.sqlite3",
                network="testnet",
                time_provider=lambda: 1_700_001_000,
            )
            dev_runtime = NodeRuntime(service=dev_service, listen_host="127.0.0.1", listen_port=0, ping_interval=0.2)
            await dev_runtime.start()
            test_runtime = NodeRuntime(
                service=test_service,
                listen_host="127.0.0.1",
                listen_port=0,
                outbound_peers=[OutboundPeer("127.0.0.1", dev_runtime.bound_port)],
                connect_interval=0.1,
                ping_interval=0.2,
                handshake_timeout=0.5,
            )
            await test_runtime.start()
            try:
                await _wait_until(
                    lambda: dev_service.peer_summary()["error_class_counts"].get("wrong_network_magic", 0) >= 1
                )
                assert dev_runtime.connected_peer_count() == 0
                assert test_runtime.connected_peer_count() == 0
                assert not any(peer.handshake_complete is True for peer in dev_service.list_peers())
                assert not any(peer.handshake_complete is True for peer in test_service.list_peers())
                assert list(dev_service.status()["sync"]["header_peers"]) == []
                assert list(dev_service.status()["sync"]["block_peers"]) == []
                assert list(test_service.status()["sync"]["header_peers"]) == []
                assert list(test_service.status()["sync"]["block_peers"]) == []
            finally:
                await test_runtime.stop()
                await dev_runtime.stop()

    asyncio.run(scenario())


def test_testnet_runtime_rejects_devnet_peer_before_handshake_or_sync() -> None:
    async def scenario() -> None:
        with TemporaryDirectory() as tempdir:
            test_service = NodeService.open_sqlite(
                Path(tempdir) / "test.sqlite3",
                network="testnet",
                time_provider=lambda: 1_700_000_000,
            )
            dev_service = NodeService.open_sqlite(
                Path(tempdir) / "dev.sqlite3",
                network="devnet",
                time_provider=lambda: 1_700_001_000,
            )
            test_runtime = NodeRuntime(service=test_service, listen_host="127.0.0.1", listen_port=0, ping_interval=0.2)
            await test_runtime.start()
            dev_runtime = NodeRuntime(
                service=dev_service,
                listen_host="127.0.0.1",
                listen_port=0,
                outbound_peers=[OutboundPeer("127.0.0.1", test_runtime.bound_port)],
                connect_interval=0.1,
                ping_interval=0.2,
                handshake_timeout=0.5,
            )
            await dev_runtime.start()
            try:
                await _wait_until(
                    lambda: test_service.peer_summary()["error_class_counts"].get("wrong_network_magic", 0) >= 1
                )
                assert test_runtime.connected_peer_count() == 0
                assert dev_runtime.connected_peer_count() == 0
                assert not any(peer.handshake_complete is True for peer in test_service.list_peers())
                assert not any(peer.handshake_complete is True for peer in dev_service.list_peers())
                assert list(test_service.status()["sync"]["header_peers"]) == []
                assert list(test_service.status()["sync"]["block_peers"]) == []
                assert list(dev_service.status()["sync"]["header_peers"]) == []
                assert list(dev_service.status()["sync"]["block_peers"]) == []
            finally:
                await dev_runtime.stop()
                await test_runtime.stop()

    asyncio.run(scenario())


def test_runtime_relays_transaction_inserted_via_shared_node_database() -> None:
    async def scenario() -> None:
        with TemporaryDirectory() as tempdir:
            source_db = Path(tempdir) / "source.sqlite3"
            source_service = _make_service(source_db, start_time=1_700_000_000)
            target_service = _make_service(Path(tempdir) / "target.sqlite3", start_time=1_700_001_000)
            source_runtime = NodeRuntime(service=source_service, listen_host="127.0.0.1", listen_port=0, ping_interval=0.2)
            await source_runtime.start()
            funding_block = _mine_block(source_service.build_candidate_block(wallet_key(0).address).block)
            source_service.apply_block(funding_block)

            target_runtime = NodeRuntime(
                service=target_service,
                listen_host="127.0.0.1",
                listen_port=0,
                outbound_peers=[OutboundPeer("127.0.0.1", source_runtime.bound_port)],
                connect_interval=0.1,
                ping_interval=0.2,
            )
            await target_runtime.start()
            try:
                await _wait_until(
                    lambda: target_service.chain_tip() is not None
                    and target_service.chain_tip().block_hash == funding_block.block_hash()
                )

                http_service = NodeService.open_sqlite(source_db, params=TEST_PARAMS, time_provider=lambda: 1_700_002_000)
                transaction = signed_payment(
                    OutPoint(txid=funding_block.transactions[0].txid(), index=0),
                    value=int(funding_block.transactions[0].outputs[0].value),
                    sender=wallet_key(0),
                    fee=10,
                )
                http_service.receive_transaction(transaction)

                await _wait_until(lambda: (target_service.find_transaction(transaction.txid()) or {}).get("location") == "mempool")
            finally:
                await target_runtime.stop()
                await source_runtime.stop()

    asyncio.run(scenario())


def test_node_restart_preserves_chain_and_miner_reconnects() -> None:
    async def scenario() -> None:
        with TemporaryDirectory() as tempdir:
            source_db = Path(tempdir) / "source.sqlite3"
            miner_db = Path(tempdir) / "miner.sqlite3"
            port = _free_port()
            source_service = _make_service(source_db, start_time=1_700_000_000)
            initial_block = _mine_block(source_service.build_candidate_block(wallet_key(0).address).block)
            source_service.apply_block(initial_block)
            initial_height = source_service.chain_tip().height

            source_runtime = NodeRuntime(
                service=source_service,
                listen_host="127.0.0.1",
                listen_port=port,
                ping_interval=0.2,
                read_timeout=1.0,
                handshake_timeout=1.0,
            )
            miner_service = _make_service(miner_db, start_time=1_700_001_000)
            miner_runtime = NodeRuntime(
                service=miner_service,
                listen_host="127.0.0.1",
                listen_port=0,
                outbound_peers=[OutboundPeer("127.0.0.1", port)],
                connect_interval=0.1,
                ping_interval=0.2,
                read_timeout=1.0,
                handshake_timeout=1.0,
            )
            await source_runtime.start()
            await miner_runtime.start()
            try:
                await _wait_until(
                    lambda: miner_service.chain_tip() is not None
                    and miner_service.chain_tip().height >= initial_height
                )
                await _wait_until(
                    lambda: any(peer.handshake_complete for peer in source_service.list_peers())
                        and any(peer.handshake_complete for peer in miner_service.list_peers()),
                    timeout=10.0,
                )
                pre_restart_tip = source_service.chain_tip()
                assert pre_restart_tip is not None

                await source_runtime.stop()

                restarted_service = NodeService.open_sqlite(
                    source_db,
                    params=TEST_PARAMS,
                    time_provider=lambda: 1_700_002_000,
                )
                assert restarted_service.chain_tip() is not None
                assert restarted_service.chain_tip().block_hash == pre_restart_tip.block_hash

                restarted_runtime = NodeRuntime(
                    service=restarted_service,
                    listen_host="127.0.0.1",
                    listen_port=port,
                    ping_interval=0.2,
                    read_timeout=1.0,
                    handshake_timeout=1.0,
                )
                await restarted_runtime.start()
                try:
                    await _wait_until(
                        lambda: any(peer.handshake_complete for peer in restarted_service.list_peers())
                        and any(peer.handshake_complete for peer in miner_service.list_peers()),
                        timeout=10.0,
                    )
                finally:
                    await restarted_runtime.stop()
            finally:
                await miner_runtime.stop()

    asyncio.run(scenario())


def test_template_miner_restart_resumes_without_chain_sync() -> None:
    async def scenario() -> None:
        _require_local_socket_support()
        with TemporaryDirectory() as tempdir:
            node_service = _make_service(Path(tempdir) / "node.sqlite3", start_time=1_700_000_000)
            node_runtime = NodeRuntime(
                service=node_service,
                listen_host="127.0.0.1",
                listen_port=0,
                http_host="127.0.0.1",
                http_port=_free_port(),
                ping_interval=0.2,
            )
            await node_runtime.start()
            try:
                first_worker = MinerWorker(
                    MinerWorkerConfig(
                        network="mainnet",
                        payout_address=wallet_key(1).address,
                        node_urls=(f"http://127.0.0.1:{node_runtime.http_bound_port}",),
                        miner_id="worker-a",
                        nonce_batch_size=2_000_000,
                        mining_min_interval_seconds=5.0,
                        run_seconds=0.3,
                    )
                )
                first_result = await asyncio.to_thread(first_worker.run)
                assert first_result["accepted_blocks"] >= 1
                first_tip = node_service.chain_tip()
                assert first_tip is not None

                restarted_worker = MinerWorker(
                    MinerWorkerConfig(
                        network="mainnet",
                        payout_address=wallet_key(1).address,
                        node_urls=(f"http://127.0.0.1:{node_runtime.http_bound_port}",),
                        miner_id="worker-a",
                        nonce_batch_size=2_000_000,
                        mining_min_interval_seconds=5.0,
                        run_seconds=0.3,
                    )
                )
                second_result = await asyncio.to_thread(restarted_worker.run)
                assert second_result["accepted_blocks"] >= 1
                assert node_service.chain_tip() is not None
                assert node_service.chain_tip().height > first_tip.height
            finally:
                await node_runtime.stop()

    asyncio.run(scenario())


def test_template_miner_fails_over_to_secondary_node_runtime() -> None:
    async def scenario() -> None:
        _require_local_socket_support()
        with TemporaryDirectory() as tempdir:
            secondary_service = _make_service(Path(tempdir) / "node-b.sqlite3", start_time=1_700_001_000)
            secondary_runtime = NodeRuntime(
                service=secondary_service,
                listen_host="127.0.0.1",
                listen_port=0,
                http_host="127.0.0.1",
                http_port=_free_port(),
                ping_interval=0.2,
            )
            await secondary_runtime.start()
            try:
                worker = MinerWorker(
                    MinerWorkerConfig(
                        network="mainnet",
                        payout_address=wallet_key(1).address,
                        node_urls=(
                            "http://127.0.0.1:1",
                            f"http://127.0.0.1:{secondary_runtime.http_bound_port}",
                        ),
                        miner_id="worker-a",
                        nonce_batch_size=2_000_000,
                        mining_min_interval_seconds=5.0,
                        run_seconds=0.3,
                    )
                )

                result = await asyncio.to_thread(worker.run)

                assert result["accepted_blocks"] >= 1
                assert secondary_service.chain_tip() is not None
            finally:
                await secondary_runtime.stop()

    asyncio.run(scenario())


def test_runtime_bootstraps_from_snapshot_and_syncs_only_post_anchor_delta(monkeypatch) -> None:
    import chipcoin.node.snapshots as snapshots_module

    async def scenario() -> None:
        with TemporaryDirectory() as tempdir:
            source_service = _make_service(Path(tempdir) / "source.sqlite3", start_time=1_700_000_000)
            for _ in range(4):
                source_service.apply_block(_mine_block(source_service.build_candidate_block("CHCsource").block))
            snapshot_path = Path(tempdir) / "chain.snapshot.json"
            source_service.export_snapshot_file(snapshot_path)
            signer = ed25519.Ed25519PrivateKey.from_private_bytes(bytes([37]) * 32)
            signer_private = signer.private_bytes(
                encoding=serialization.Encoding.Raw,
                format=serialization.PrivateFormat.Raw,
                encryption_algorithm=serialization.NoEncryption(),
            )
            signer_public = signer.public_key().public_bytes(
                encoding=serialization.Encoding.Raw,
                format=serialization.PublicFormat.Raw,
            )
            original_config_lookup = snapshots_module.get_network_config
            test_mainnet_config = replace(
                get_network_config("mainnet"),
                canonical_genesis_hash=str(read_snapshot_payload(snapshot_path)["metadata"]["genesis_hash"]),
            )
            monkeypatch.setattr(
                snapshots_module,
                "get_network_config",
                lambda network: test_mainnet_config if network == "mainnet" else original_config_lookup(network),
            )
            write_snapshot_file(
                snapshot_path,
                sign_snapshot_payload(read_snapshot_payload(snapshot_path), private_key=signer_private),
            )
            for _ in range(2):
                source_service.apply_block(_mine_block(source_service.build_candidate_block("CHCsource").block))

            target_service = _make_service(Path(tempdir) / "target.sqlite3", start_time=1_700_001_000)
            target_service.import_snapshot_file(snapshot_path, trust_mode="enforce", trusted_keys=(signer_public,))

            source_runtime = NodeRuntime(service=source_service, listen_host="127.0.0.1", listen_port=0, ping_interval=0.2)
            await source_runtime.start()
            target_runtime = NodeRuntime(
                service=target_service,
                listen_host="127.0.0.1",
                listen_port=0,
                outbound_peers=[OutboundPeer("127.0.0.1", source_runtime.bound_port)],
                connect_interval=0.1,
                ping_interval=0.2,
            )
            await target_runtime.start()
            try:
                await _wait_until(
                    lambda: target_service.chain_tip() is not None
                    and source_service.chain_tip() is not None
                    and target_service.chain_tip().block_hash == source_service.chain_tip().block_hash,
                    timeout=10.0,
                )
                assert target_service.snapshot_anchor() is not None
                assert target_service.snapshot_anchor().height == 3
            finally:
                await target_runtime.stop()
                await source_runtime.stop()

    asyncio.run(scenario())


def test_post_handshake_idle_read_timeout_does_not_drop_healthy_sessions() -> None:
    async def scenario() -> None:
        with TemporaryDirectory() as tempdir:
            left_service = _make_service(Path(tempdir) / "left.sqlite3", start_time=1_700_000_000)
            right_service = _make_service(Path(tempdir) / "right.sqlite3", start_time=1_700_001_000)
            port = _free_port()
            left_runtime = NodeRuntime(
                service=left_service,
                listen_host="127.0.0.1",
                listen_port=port,
                connect_interval=0.1,
                ping_interval=2.0,
                read_timeout=0.2,
                handshake_timeout=1.0,
            )
            right_runtime = NodeRuntime(
                service=right_service,
                listen_host="127.0.0.1",
                listen_port=0,
                outbound_peers=[OutboundPeer("127.0.0.1", port)],
                connect_interval=0.1,
                ping_interval=2.0,
                read_timeout=0.2,
                handshake_timeout=1.0,
            )
            await left_runtime.start()
            await right_runtime.start()
            try:
                await _wait_until(lambda: left_runtime.connected_peer_count() == 1 and right_runtime.connected_peer_count() == 1)
                await asyncio.sleep(0.75)
                assert left_runtime.connected_peer_count() == 1
                assert right_runtime.connected_peer_count() == 1
            finally:
                await right_runtime.stop()
                await left_runtime.stop()

    asyncio.run(scenario())


def _make_service(database_path: Path, *, start_time: int) -> NodeService:
    timestamps = iter(range(start_time, start_time + 1000))
    return NodeService.open_sqlite(database_path, params=TEST_PARAMS, time_provider=lambda: next(timestamps))


def _mine_block(block):
    for nonce in range(2_000_000):
        header = replace(block.header, nonce=nonce)
        if verify_proof_of_work(header):
            return replace(block, header=header)
    raise AssertionError("Expected to find a valid nonce for the easy target.")


async def _wait_until(predicate, *, timeout: float = 5.0, interval: float = 0.05) -> None:
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout
    while loop.time() < deadline:
        if predicate():
            return
        await asyncio.sleep(interval)
    raise AssertionError("Condition was not satisfied before timeout.")


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def _require_local_socket_support() -> None:
    try:
        _free_port()
    except OSError as exc:
        pytest.skip(f"local TCP sockets unavailable in this environment: {exc}")
