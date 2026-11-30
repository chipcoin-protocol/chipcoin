"""Isolated Phase-6B diagnostics tests; no sockets, keys or production data."""
import asyncio
import sqlite3
from types import SimpleNamespace

from chipcoin.node import runtime as runtime_module
from chipcoin.node import sync as sync_module
from chipcoin.node.diagnostics import BROADCAST_SCOPE, INBOUND_FRAME_BYTES, DiagnosticProbe
from chipcoin.node.p2p import protocol as protocol_module
from chipcoin.node.messages import MessageEnvelope, PingMessage
from chipcoin.node.p2p.codec import encode_message
from chipcoin.node.p2p.protocol import LocalPeerIdentity, PeerProtocol
from chipcoin.storage import db as db_module


def test_fixed_cardinality_and_live_gauges():
    probe = DiagnosticProbe()
    for _ in range(10000):
        probe.sqlite_query(1.5, 7)
        probe.http_start(); probe.http_response(50); probe.http_end(2.0)
    assert probe.snapshot()['sqlite_rows_total'] == 70000
    assert 'sqlite_rows_total' not in probe.snapshot()  # interval counters reset
    probe.payload_start('inbound', 100)
    probe.payload_start('outbound', 200, broadcast=True)
    probe.broadcast_start(2)
    live = probe.snapshot()
    assert live['inbound_payload_bytes_now'] == 100
    assert live['outbound_payload_bytes_now'] == 200
    assert live['broadcast_frame_bytes_now'] == 200
    assert live['broadcast_active_now'] == 1
    probe.payload_end('inbound', 100)
    probe.payload_end('outbound', 200, broadcast=True)
    probe.broadcast_end()
    after = probe.snapshot()
    assert after['inbound_payload_bytes_now'] == 0
    assert after['outbound_payload_bytes_now'] == 0
    assert after['broadcast_frame_bytes_now'] == 0
    assert after['broadcast_active_now'] == 0
    assert len(live) < 40  # fixed schema, independent of event count


def test_sqlite_materialized_rows_exact(monkeypatch):
    probe = DiagnosticProbe()
    monkeypatch.setattr(db_module, 'PROBE', probe)
    conn = sqlite3.connect(':memory:', factory=db_module.LockedSQLiteConnection)
    try:
        conn.execute('CREATE TABLE data(value INTEGER)')
        conn.executemany('INSERT INTO data VALUES (?)', [(i,) for i in range(11)])
        assert len(conn.execute('SELECT value FROM data').fetchall()) == 11
        sample = probe.snapshot()
        assert sample['sqlite_rows_max'] == 11
        assert sample['sqlite_rows_total'] == 11
        assert sample['sqlite_count'] == 2
    finally:
        conn.close()


def test_p2p_payload_bytes_rise_and_fall(monkeypatch):
    probe = DiagnosticProbe()
    monkeypatch.setattr(protocol_module, 'PROBE', probe)
    async def scenario():
        ready, release = asyncio.Event(), asyncio.Event()
        class Transport:
            async def send(self, frame):
                ready.set()
                await release.wait()
            async def receive(self):
                raise AssertionError('not used')
            async def close(self):
                pass
        identity = LocalPeerIdentity(node_id='test', network='devnet', start_height=0, user_agent='/test/')
        peer = PeerProtocol(transport=Transport(), identity=identity, inbound=False)
        message = MessageEnvelope(command='ping', payload=PingMessage(nonce=42))
        frame_size = len(encode_message(message, magic=identity.network_magic))
        token = BROADCAST_SCOPE.set(True)
        try:
            task = asyncio.create_task(peer.send_message(message))
            await asyncio.wait_for(ready.wait(), 2)
            held = probe.snapshot()
            assert held['outbound_payload_bytes_now'] == frame_size
            assert held['broadcast_frame_bytes_now'] == frame_size
            release.set()
            await task
            assert probe.snapshot()['outbound_payload_bytes_now'] == 0
        finally:
            BROADCAST_SCOPE.reset(token)
    asyncio.run(scenario())


def test_inbound_frame_is_counted_only_while_dispatching(monkeypatch):
    probe = DiagnosticProbe()
    monkeypatch.setattr(protocol_module, 'PROBE', probe)
    async def scenario():
        ready, release = asyncio.Event(), asyncio.Event()
        frame = encode_message(MessageEnvelope(command='ping', payload=PingMessage(nonce=7)))
        class Transport:
            async def receive(self):
                return frame
            async def close(self):
                pass
        peer = PeerProtocol(
            transport=Transport(),
            identity=LocalPeerIdentity(node_id='test', network='devnet', start_height=0, user_agent='/test/'),
            inbound=True,
        )
        async def handle(_message):
            assert INBOUND_FRAME_BYTES.get() == len(frame)
            ready.set()
            await release.wait()
            peer.state.closed = True
        peer.handle_message = handle
        task = asyncio.create_task(peer._reader_loop())
        await asyncio.wait_for(ready.wait(), 2)
        assert probe.snapshot()['inbound_payload_bytes_now'] == len(frame)
        release.set()
        await asyncio.wait_for(task, 2)
        assert probe.snapshot()['inbound_payload_bytes_now'] == 0
    asyncio.run(scenario())


def test_orphan_wire_bytes_are_bounded_and_removed(monkeypatch):
    probe = DiagnosticProbe()
    monkeypatch.setattr(sync_module, 'PROBE', probe)
    manager = sync_module.SyncManager(node=None)
    class Block:
        def __init__(self, hash_value):
            self.header = SimpleNamespace(previous_block_hash='parent')
            self.hash_value = hash_value
        def block_hash(self):
            return self.hash_value
    token = INBOUND_FRAME_BYTES.set(717)
    try:
        for i in range(1100):
            manager._remember_orphan(Block(f'{i:064x}'))
    finally:
        INBOUND_FRAME_BYTES.reset(token)
    held = probe.snapshot()
    assert held['orphan_wire_count_tracked'] == 1024
    assert held['orphan_wire_bytes_tracked'] == 1024 * 717
    manager.receive_block = lambda block: sync_module.BlockIngestResult(
        block_hash=block.block_hash(), activated_tip=None, reorged=False, accepted_blocks=0,
    )
    manager._accept_pending_children('parent')
    assert probe.snapshot()['orphan_wire_count_tracked'] == 0


def test_orphan_wire_bytes_forget_evicted_parent(monkeypatch):
    probe = DiagnosticProbe()
    monkeypatch.setattr(sync_module, 'PROBE', probe)
    manager = sync_module.SyncManager(node=None)
    manager._MAX_ORPHAN_BLOCKS = 2
    class Block:
        def __init__(self, index):
            self.header = SimpleNamespace(previous_block_hash=f'parent-{index}')
            self.hash_value = f'{index:064x}'
        def block_hash(self):
            return self.hash_value
    token = INBOUND_FRAME_BYTES.set(717)
    try:
        for index in range(3):
            manager._remember_orphan(Block(index))
    finally:
        INBOUND_FRAME_BYTES.reset(token)
    assert set(manager._orphan_blocks) == {'parent-1', 'parent-2'}
    assert probe.snapshot()['orphan_wire_count_tracked'] == 2


def test_diagnostic_probe_exception_does_not_break_sqlite_or_transport(monkeypatch):
    class BrokenProbe:
        def sqlite_query(self, *_args):
            raise RuntimeError('probe failed')
        def payload_start(self, *_args, **_kwargs):
            raise RuntimeError('probe failed')
    monkeypatch.setattr(db_module, 'PROBE', BrokenProbe())
    monkeypatch.setattr(protocol_module, 'PROBE', BrokenProbe())
    conn = sqlite3.connect(':memory:', factory=db_module.LockedSQLiteConnection)
    try:
        assert conn.execute('SELECT 1').fetchone() == (1,)
    finally:
        conn.close()
    async def scenario():
        class Transport:
            async def send(self, _frame):
                return None
        peer = PeerProtocol(
            transport=Transport(),
            identity=LocalPeerIdentity(node_id='test', network='devnet', start_height=0, user_agent='/test/'),
            inbound=False,
        )
        await peer.send_message(MessageEnvelope(command='ping', payload=PingMessage(nonce=1)))
    asyncio.run(scenario())


def test_diagnostic_loop_recovers_from_probe_error_and_stops(monkeypatch):
    class BrokenProbe:
        def event_loop_lag(self, *_args):
            raise RuntimeError('probe failed')
    monkeypatch.setattr(runtime_module, 'PROBE', BrokenProbe())
    runtime = object.__new__(runtime_module.NodeRuntime)
    runtime._running = True
    runtime._p0_diagnostic_interval_seconds = .01
    runtime.logger = SimpleNamespace(debug=lambda *_args: None)
    async def scenario():
        task = asyncio.create_task(runtime._p0_diagnostics_loop())
        await asyncio.sleep(.035)
        assert not task.done()
        runtime._running = False
        await asyncio.wait_for(task, .1)
    asyncio.run(scenario())


def test_runtime_snapshot_reads_buffers_without_db(monkeypatch):
    probe = DiagnosticProbe()
    monkeypatch.setattr(runtime_module, 'PROBE', probe)
    runtime = object.__new__(runtime_module.NodeRuntime)
    class Peer:
        pass
    peer = Peer()
    peer.state = SimpleNamespace(closed=False, errors=[], error_causes=[])
    write_size = [123]
    read_buffer = bytearray(77)
    peer.transport = SimpleNamespace(
        writer=SimpleNamespace(transport=SimpleNamespace(get_write_buffer_size=lambda: write_size[0])),
        reader=SimpleNamespace(_buffer=read_buffer),
    )
    runtime._sessions = {peer: SimpleNamespace(headers_sync_active=True, inflight_block_hashes={'a'})}
    runtime.sync_manager = SimpleNamespace(_orphan_blocks={'parent': {'child': object()}}, _inflight_blocks={'a': object()})
    runtime._task_categories = {}
    data = runtime._p0_diagnostic_snapshot()
    assert data['p2p_write_buffer_bytes_total'] == 123
    assert data['p2p_reader_buffer_bytes_total'] == 77
    assert data['header_download_sessions'] == 1
    assert data['block_download_requests'] == 1
    assert data['orphan_children'] == 1
    assert data['orphan_wire_untracked_children'] == 1
    write_size[0] = 0
    read_buffer.clear()
    released = runtime._p0_diagnostic_snapshot()
    assert released['p2p_write_buffer_bytes_total'] == 0
    assert released['p2p_reader_buffer_bytes_total'] == 0
