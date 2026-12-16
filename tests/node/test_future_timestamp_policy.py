"""Local-only regression coverage for transient future-dated chain data."""

from dataclasses import replace
from pathlib import Path
import asyncio

import pytest

from chipcoin.node import time_policy
from chipcoin.node.service import NodeService
from chipcoin.node.runtime import NodeRuntime, SessionHandle
from chipcoin.node.messages import BlockMessage, HeadersMessage, MessageEnvelope
from chipcoin.node.sync import SyncManager
from chipcoin.node.snapshots import SnapshotHeaderRecord, _validate_snapshot_headers
from chipcoin.consensus.pow import header_work
from tests.node.test_sync import MAINNET_PARAMS, _mine_block, _mine_chain


NOW = 1_800_000_000
WINDOW = time_policy.MAX_FUTURE_BLOCK_SECONDS


def _service(path, clock):
    node = NodeService.open_sqlite(path, params=MAINNET_PARAMS, time_provider=lambda: clock[0])
    node._enforce_future_time = True  # Explicitly exercise admission with easy local PoW.
    return node


def test_future_boundary_is_inclusive_and_retryable():
    time_policy.require_admissible_timestamp(NOW + WINDOW, now=NOW)
    with pytest.raises(time_policy.FutureTimestampError) as caught:
        time_policy.require_admissible_timestamp(NOW + WINDOW + 1, now=NOW)
    assert caught.value.retry_after == NOW + 1
    time_policy.require_admissible_timestamp(NOW + WINDOW + 1, now=NOW + 1)


def test_future_block_and_header_are_deferred_then_accepted(tmp_path):
    clock = [NOW]
    source = _service(tmp_path / 'source.sqlite3', clock)
    target = _service(tmp_path / 'target.sqlite3', clock)
    try:
        _mine_chain(source, 1, 'CHCminer-local')
        SyncManager(node=target).synchronize(source)
        candidate = source.build_candidate_block('CHCminer-local').block
        future = _mine_block(replace(candidate,
            header=replace(candidate.header, timestamp=NOW + WINDOW + 1)))
        with pytest.raises(time_policy.FutureTimestampError):
            source.apply_block(future)
        assert source.get_block_by_hash(future.block_hash()) is None
        manager = SyncManager(node=target)
        with pytest.raises(time_policy.FutureTimestampError):
            manager.ingest_headers((future.header,))
        assert target.headers.get_record(future.block_hash()) is None
        response = target.accept_full_block(future, sync_manager=manager)
        assert response['consensus_validity'] == 'not_validated'
        assert response['reason'] == 'future_timestamp'
        assert target.get_block_by_hash(future.block_hash()) is None
        clock[0] = NOW + 1
        manager.ingest_headers((future.header,))
        request_args = dict(peer_ids=('peer-local',), max_window_size=4,
                            max_inflight_per_peer=2, timeout_seconds=5.0, now=1.0)
        assert manager.reserve_block_downloads(**request_args)
        clock[0] = NOW
        with pytest.raises(time_policy.FutureTimestampError):
            manager.receive_block(future)
        assert future.block_hash() not in manager._inflight_blocks
        assert manager.reserve_block_downloads(**request_args) == ()
        clock[0] = NOW + 1
        result = manager.receive_block(future)
        assert result.activated_tip == future.block_hash()
        assert target.chain_tip().block_hash == future.block_hash()
    finally:
        source.connection.close(); target.connection.close()


def test_future_tip_templates_respect_existing_lower_bound(tmp_path):
    clock = [NOW]
    node = _service(tmp_path / 'node.sqlite3', clock)
    try:
        _mine_chain(node, 1, 'CHCminer-local')
        candidate = node.build_candidate_block('CHCminer-local').block
        future = _mine_block(replace(candidate,
            header=replace(candidate.header, timestamp=NOW + WINDOW)))
        node.apply_block(future)
        next_candidate = node.build_candidate_block('CHCminer-local')
        assert next_candidate.block.header.timestamp >= future.header.timestamp
        template = node.get_block_template(payout_address='CHCminer-local', miner_id='test-miner')
        assert template['curtime'] >= future.header.timestamp
        assert template['mintime'] >= future.header.timestamp
        clock[0] = NOW - 1
        with pytest.raises(time_policy.FutureTimestampError):
            node.build_candidate_block('CHCminer-local')
    finally:
        node.connection.close()


def test_snapshot_path_temporarily_defers_future_header(tmp_path):
    clock = [NOW + 1]
    node = _service(tmp_path / 'node.sqlite3', clock)
    try:
        blocks = _mine_chain(node, 1, 'CHCminer-local')
        candidate = node.build_candidate_block('CHCminer-local').block
        future = _mine_block(replace(candidate,
            header=replace(candidate.header, timestamp=NOW + WINDOW + 1)))
        node.apply_block(future)
        records = tuple(node.headers.get_record(block.block_hash()) for block in (blocks[0], future))
        snapshot_headers = [SnapshotHeaderRecord(header=record.header, height=record.height,
            cumulative_work=record.cumulative_work) for record in records]
        with pytest.raises(time_policy.FutureTimestampError):
            _validate_snapshot_headers(snapshot_headers, params=MAINNET_PARAMS, now=NOW)
        _validate_snapshot_headers(snapshot_headers, params=MAINNET_PARAMS, now=NOW + 1)
    finally:
        node.connection.close()


def test_reorg_future_tip_does_not_poison_then_activates(tmp_path):
    clock = [NOW + 1]
    target = _service(tmp_path / 'target.sqlite3', clock)
    side = _service(tmp_path / 'side.sqlite3', clock)
    try:
        common = _mine_chain(target, 2, 'CHCminer-common')
        SyncManager(node=side).synchronize(target)
        _mine_chain(target, 1, 'CHCminer-main')
        old_tip = target.chain_tip().block_hash
        branch = _mine_chain(side, 2, 'CHCminer-side')
        for block in branch:
            record = side.headers.get_record(block.block_hash())
            target.headers.put(block.header, height=record.height,
                cumulative_work=record.cumulative_work, is_main_chain=False)
            target.blocks.put(block)
        future_candidate = side.build_candidate_block('CHCminer-side').block
        future = _mine_block(replace(future_candidate,
            header=replace(future_candidate.header, timestamp=NOW + WINDOW + 1)))
        record = side.headers.get_record(branch[-1].block_hash())
        target.headers.put(future.header, height=record.height + 1,
            cumulative_work=record.cumulative_work + header_work(future.header), is_main_chain=False)
        target.blocks.put(future)
        clock[0] = NOW
        manager = SyncManager(node=target)
        deferred = manager.activate_best_chain_if_ready()
        assert deferred.activated_tip == old_tip
        assert future.block_hash() not in manager._invalid_activation_tips
        assert target.chain_tip().block_hash == old_tip
        clock[0] = NOW + 1
        accepted = manager.activate_best_chain_if_ready()
        assert accepted.activated_tip == future.block_hash()
        assert target.chain_tip().block_hash == future.block_hash()
    finally:
        target.connection.close(); side.connection.close()


def test_runtime_future_data_does_not_penalize_or_disconnect_peer(tmp_path, monkeypatch):
    class State:
        closed = False
        handshake_complete = True
        remote_version = type('Remote', (), {'node_id': 'peer-local', 'start_height': 10})()
        errors = []
        error_causes = []

    class Session:
        inbound = False
        state = State()

        async def close(self, **kwargs):
            self.state.closed = True

    async def scenario():
        node = _service(tmp_path / 'runtime.sqlite3', [NOW])
        try:
            runtime = NodeRuntime(service=node)
            peer = Session()
            handle = SessionHandle(protocol=peer, outbound=True)
            runtime._sessions[peer] = handle
            penalties = []
            monkeypatch.setattr(runtime, '_apply_session_penalty',
                lambda *args, **kwargs: penalties.append(kwargs))
            future_error = time_policy.FutureTimestampError(NOW + WINDOW + 1, NOW)

            def deferred(*args, **kwargs):
                raise future_error

            monkeypatch.setattr(runtime.sync_manager, 'ingest_headers', deferred)
            await runtime._on_peer_message(peer,
                MessageEnvelope(command='headers', payload=HeadersMessage(headers=())))
            block = node.build_candidate_block('CHCminer-local').block
            handle.inflight_block_hashes.add(block.block_hash())
            monkeypatch.setattr(runtime.sync_manager, 'receive_block', deferred)
            await runtime._on_peer_message(peer,
                MessageEnvelope(command='block', payload=BlockMessage(block=block)))
            assert not peer.state.closed and penalties == []
            assert block.block_hash() not in handle.inflight_block_hashes
        finally:
            node.connection.close()

    asyncio.run(scenario())
