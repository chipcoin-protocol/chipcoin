"""Fault injection across every persistent write stage of a chain reorg."""

from pathlib import Path
from io import BytesIO
import subprocess
import sys
from tempfile import TemporaryDirectory
import threading

import pytest

from chipcoin.interfaces.http_api import HttpApiApp
from chipcoin.node.sync import SyncManager
from tests.node.test_sync import _make_service, _mine_chain


STATE_TABLES = (
    "headers", "blocks", "utxos", "chain_meta", "mempool_transactions",
    "node_registry", "reward_attestation_bundles", "reward_attestation_entries",
    "epoch_settlements", "epoch_settlement_entries",
)
WRITE_STAGES = (
    ("chainstate", "replace_all"),
    ("node_registry", "replace_all"),
    ("reward_attestations", "replace_all"),
    ("reward_settlements", "replace_all"),
    ("headers", "set_main_chain"),
    ("mempool", "reconcile"),
)


def _state(service):
    connection = service.connection
    tables = {
        table: sorted((tuple(row) for row in connection.execute(f"SELECT * FROM {table}")), key=repr)
        for table in STATE_TABLES
    }
    return {
        "tables": tables,
        "tip": service.chain_tip(),
        "supply": service.supply_snapshot(),
        "pq_metrics": service.mempool.pq_metrics_snapshot(),
    }


def _prepare(path: Path):
    target = _make_service(path / "target.sqlite3", start_time=1_700_000_000)
    side = _make_service(path / "side.sqlite3", start_time=1_700_010_000)
    _mine_chain(target, 3, "CHCminer-common")
    SyncManager(node=side).synchronize(target)
    _mine_chain(target, 1, "CHCminer-main")
    branch = _mine_chain(side, 2, "CHCminer-side")
    for block in branch:
        record = side.headers.get_record(block.block_hash())
        assert record is not None
        target.headers.put(block.header, height=record.height,
                           cumulative_work=record.cumulative_work, is_main_chain=False)
        target.blocks.put(block)
    return target, side, branch[-1].block_hash()


@pytest.mark.parametrize("owner_name,method_name", WRITE_STAGES)
def test_reorg_fault_rolls_back_all_canonical_tables_and_reopens(monkeypatch, owner_name, method_name) -> None:
    with TemporaryDirectory() as tempdir:
        target, side, new_tip_hash = _prepare(Path(tempdir))
        before = _state(target)
        owner = getattr(target, owner_name)
        original = getattr(owner, method_name)

        def fail_after_write(*args, **kwargs):
            original(*args, **kwargs)
            raise RuntimeError(f"injected {owner_name}.{method_name}")

        monkeypatch.setattr(owner, method_name, fail_after_write)
        with pytest.raises(RuntimeError, match="injected"):
            target.activate_chain(new_tip_hash)
        assert not target.connection.in_transaction
        assert _state(target) == before
        assert target.connection.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
        target.connection.close()
        reopened = _make_service(Path(tempdir) / "target.sqlite3", start_time=1_700_000_000)
        assert _state(reopened) == before
        reopened.connection.close()
        side.connection.close()


def test_process_exit_during_reorg_recovers_previous_chain() -> None:
    with TemporaryDirectory() as tempdir:
        path = Path(tempdir) / "target.sqlite3"
        target, side, new_tip_hash = _prepare(Path(tempdir))
        before = _state(target)
        target.connection.close()
        side.connection.close()
        child = """
import os, sys
from pathlib import Path
from tests.node.test_sync import _make_service
node = _make_service(Path(sys.argv[1]), start_time=1_700_000_000)
original = node.headers.set_main_chain
def crash_after_header_write(path_hashes):
    original(path_hashes)
    os._exit(47)
node.headers.set_main_chain = crash_after_header_write
node.activate_chain(sys.argv[2])
"""
        result = subprocess.run([sys.executable, "-c", child, str(path), new_tip_hash],
                                check=False, capture_output=True, text=True, timeout=15)
        assert result.returncode == 47, result.stderr
        reopened = _make_service(path, start_time=1_700_000_000)
        assert _state(reopened) == before
        assert reopened.connection.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
        reopened.connection.close()


def test_successful_reorg_after_rolled_back_failure(monkeypatch) -> None:
    with TemporaryDirectory() as tempdir:
        target, side, new_tip_hash = _prepare(Path(tempdir))
        old_tip_hash = target.chain_tip().block_hash
        original = target.headers.set_main_chain

        def fail_once(path_hashes):
            original(path_hashes)
            raise RuntimeError("injected before commit")

        with monkeypatch.context() as patch:
            patch.setattr(target.headers, "set_main_chain", fail_once)
            with pytest.raises(RuntimeError, match="injected before commit"):
                target.activate_chain(new_tip_hash)
        assert target.chain_tip().block_hash == old_tip_hash
        result = target.activate_chain(new_tip_hash)
        assert result.reorged and target.chain_tip().block_hash == new_tip_hash
        assert target.connection.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
        target.connection.close(); side.connection.close()


def test_concurrent_api_and_p2p_reads_observe_rolled_back_tip(monkeypatch) -> None:
    with TemporaryDirectory() as tempdir:
        target, side, new_tip_hash = _prepare(Path(tempdir))
        old_tip_hash = target.chain_tip().block_hash
        app = HttpApiApp(target, status_cache_ttl_seconds=0)
        begin_reads = threading.Event()
        reads_started = threading.Event()
        results = []
        errors = []

        def api_reader():
            try:
                begin_reads.wait(2)
                reads_started.set()
                statuses = []
                body = b"".join(app({"REQUEST_METHOD": "GET", "PATH_INFO": "/v1/tip",
                                     "QUERY_STRING": "", "CONTENT_LENGTH": "0",
                                     "wsgi.input": BytesIO()},
                                    lambda status, _headers: statuses.append(status)))
                results.append(("api", statuses, body))
            except BaseException as exc:
                errors.append(exc)

        def p2p_reader():
            try:
                begin_reads.wait(2)
                reads_started.set()
                results.append(("p2p", target.chain_tip().block_hash))
            except BaseException as exc:
                errors.append(exc)

        workers = [threading.Thread(target=api_reader), threading.Thread(target=p2p_reader)]
        for worker in workers:
            worker.start()
        original = target.headers.set_main_chain

        def fail_after_header_update(path_hashes):
            original(path_hashes)
            begin_reads.set()
            assert reads_started.wait(2)
            assert not results  # the RC2 shared lock covers the full outer transaction
            raise RuntimeError("injected before commit")

        monkeypatch.setattr(target.headers, "set_main_chain", fail_after_header_update)
        with pytest.raises(RuntimeError, match="injected before commit"):
            target.activate_chain(new_tip_hash)
        for worker in workers:
            worker.join(timeout=3)
        assert not errors and all(not worker.is_alive() for worker in workers)
        assert ("p2p", old_tip_hash) in results
        assert any(kind == "api" and statuses == ["200 OK"] and old_tip_hash.encode() in body
                   for kind, statuses, body in (item for item in results if item[0] == "api"))
        target.connection.close(); side.connection.close()
