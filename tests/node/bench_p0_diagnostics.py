"""Bounded synthetic concurrent P2P/SQLite/HTTP benchmark; no real sockets."""
from __future__ import annotations

import argparse
import asyncio
from collections import deque
import json
import os
import resource
import sqlite3
import statistics
import tempfile
import threading
import time
from pathlib import Path
from types import SimpleNamespace

from chipcoin.interfaces.http_api import HttpApiApp
from chipcoin.node.messages import EmptyPayload, MessageEnvelope, PingMessage
from chipcoin.node.p2p.codec import encode_message
from chipcoin.node.p2p.protocol import LocalPeerIdentity, PeerProtocol
from chipcoin.node.runtime import NodeRuntime
from chipcoin.storage.db import LockedSQLiteConnection

try:
    from chipcoin.node.diagnostics import PROBE
except ImportError:
    PROBE = None

argp = argparse.ArgumentParser()
argp.add_argument('--seconds', type=int, default=45)
argp.add_argument('--profile', choices=('stress', 'representative'), default='stress')
a = argp.parse_args()
assert 5 <= a.seconds <= 610
resource.setrlimit(resource.RLIMIT_AS, (512 * 1024**2, 512 * 1024**2))
resource.setrlimit(resource.RLIMIT_CPU, (min(450, a.seconds + 40), min(450, a.seconds + 40)))


def p95(values):
    data = sorted(values)
    return round(data[int((len(data)-1)*.95)], 4) if data else None


async def main():
    stop = threading.Event()
    counts = {'sqlite': 0, 'http': 0, 'p2p_send': 0, 'p2p_receive': 0}
    samples = {'sqlite_ms': deque(maxlen=5000), 'http_ms': deque(maxlen=5000),
               'loop_lag_ms': deque(maxlen=5000), 'diagnostic_sample_ms': deque(maxlen=5000)}
    with tempfile.TemporaryDirectory(prefix='chipcoin-p0-phase6b-') as folder:
        conn = sqlite3.connect(Path(folder)/'test.sqlite3', factory=LockedSQLiteConnection, check_same_thread=False)
        conn.execute('CREATE TABLE data(value INTEGER)')
        row_count = 15000 if a.profile == 'representative' else 300
        conn.executemany('INSERT INTO data VALUES (?)', [(i,) for i in range(row_count)])
        conn.commit()
        app = object.__new__(HttpApiApp)
        app._request_lock = threading.RLock()
        app._dispatch = lambda **_kw: {'ok': True, 'sample': list(range(32))}
        app._cors_headers = lambda _origin: []
        app._log_request = lambda **_kw: None

        def sql_worker():
            while not stop.is_set():
                start = time.perf_counter()
                rows = conn.execute('SELECT value FROM data ORDER BY value DESC LIMIT 64' if a.profile == 'stress'
                                    else 'SELECT value FROM data ORDER BY value DESC').fetchall()
                assert len(rows) == (64 if a.profile == 'stress' else row_count)
                samples['sqlite_ms'].append((time.perf_counter()-start)*1000)
                counts['sqlite'] += 1
                stop.wait(.002 if a.profile == 'stress' else .125)

        def http_worker():
            while not stop.is_set():
                start = time.perf_counter()
                body = app({'REQUEST_METHOD':'GET','PATH_INFO':'/test'}, lambda *_args: None)
                assert body and body[0].startswith(b'{')
                samples['http_ms'].append((time.perf_counter()-start)*1000)
                counts['http'] += 1
                stop.wait(.003 if a.profile == 'stress' else .25)

        threads = [threading.Thread(target=sql_worker), threading.Thread(target=http_worker),
                   threading.Thread(target=http_worker)]
        for thread in threads: thread.start()

        class Transport:
            def __init__(self, frame):
                self.frame = frame
                self.writer = SimpleNamespace(transport=SimpleNamespace(get_write_buffer_size=lambda: 0))
                self.reader = SimpleNamespace(_buffer=bytearray())
            async def send(self, _frame):
                await asyncio.sleep(.003 if a.profile == 'stress' else .1)
            async def receive(self):
                await asyncio.sleep(.003 if a.profile == 'stress' else .1)
                return self.frame
            async def close(self):
                pass

        identity=LocalPeerIdentity(node_id='synthetic',network='devnet',start_height=0,user_agent='/bench/')
        message=MessageEnvelope(command='ping',payload=PingMessage(nonce=1))
        frame=encode_message(message,magic=identity.network_magic)
        inbound_frame=encode_message(MessageEnvelope(command='getaddr',payload=EmptyPayload()),
                                     magic=identity.network_magic)
        sender=PeerProtocol(transport=Transport(frame),identity=identity,inbound=False)
        receiver=PeerProtocol(transport=Transport(inbound_frame),identity=identity,inbound=True)
        async def on_message(_peer, _message):
            counts['p2p_receive']+=1
            if time.monotonic()>=end:
                receiver.state.closed=True
        receiver.on_message=on_message
        runtime=None
        if PROBE is not None:
            runtime=object.__new__(NodeRuntime)
            runtime._sessions={sender: SimpleNamespace(headers_sync_active=False,inflight_block_hashes=set()),
                               receiver: SimpleNamespace(headers_sync_active=False,inflight_block_hashes=set())}
            runtime.sync_manager=SimpleNamespace(_orphan_blocks={},_inflight_blocks={})
            runtime._task_categories={}
        end=time.monotonic()+a.seconds
        async def send_loop():
            while time.monotonic()<end:
                await sender.send_message(message)
                counts['p2p_send']+=1
        async def receive_loop():
            await receiver._reader_loop()
        async def lag_loop():
            while time.monotonic()<end:
                expected=time.monotonic()+.05
                await asyncio.sleep(.05)
                samples['loop_lag_ms'].append(max(0,(time.monotonic()-expected)*1000))
        async def diagnostic_loop():
            while time.monotonic()<end and runtime is not None:
                start=time.perf_counter()
                json.dumps(runtime._p0_diagnostic_snapshot(),sort_keys=True)
                samples['diagnostic_sample_ms'].append((time.perf_counter()-start)*1000)
                await asyncio.sleep(5)

        ru0=resource.getrusage(resource.RUSAGE_SELF)
        wall0=time.monotonic()
        tasks=[asyncio.create_task(send_loop()),asyncio.create_task(receive_loop()),
               asyncio.create_task(lag_loop())]
        if runtime is not None:tasks.append(asyncio.create_task(diagnostic_loop()))
        await asyncio.gather(*tasks)
        stop.set()
        for thread in threads:thread.join(timeout=5)
        assert all(not thread.is_alive() for thread in threads)
        wall=time.monotonic()-wall0
        ru1=resource.getrusage(resource.RUSAGE_SELF)
        rss_end_kib = None
        with open('/proc/self/status', encoding='utf-8') as status:
            for line in status:
                if line.startswith('VmRSS:'):
                    rss_end_kib = int(line.split()[1])
                    break
        result={'mode':'candidate_on' if PROBE is not None else 'baseline_or_off', 'profile':a.profile,
                'seconds':round(wall,3), 'cpu_seconds':round((ru1.ru_utime+ru1.ru_stime)-(ru0.ru_utime+ru0.ru_stime),3),
                'rss_peak_kib':ru1.ru_maxrss, 'rss_end_kib':rss_end_kib, 'counts':counts,
                'sqlite_ms_p95':p95(samples['sqlite_ms']), 'http_ms_p95':p95(samples['http_ms']),
                'loop_lag_ms_p95':p95(samples['loop_lag_ms']),
                'diagnostic_sample_ms_p95':p95(samples['diagnostic_sample_ms'])}
        print(json.dumps(result,sort_keys=True),flush=True)
        conn.close()

asyncio.run(main())
