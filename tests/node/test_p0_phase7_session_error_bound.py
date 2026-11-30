"""Session error history remains bounded across recoverable idle timeouts."""

import asyncio

from chipcoin.node.p2p.errors import ConnectionClosedError, TransportTimeoutError, protocol_error_class
from chipcoin.node.p2p.protocol import LocalPeerIdentity, PeerProtocol


def test_recoverable_idle_timeouts_keep_recent_bounded_messages_and_final_cause():
    async def scenario():
        class Transport:
            reads = 0

            async def receive(self):
                self.reads += 1
                if self.reads <= 150:
                    raise TransportTimeoutError('idle-' + 'x' * 1000)
                raise ConnectionClosedError('synthetic disconnect')

            async def close(self):
                pass

        transport = Transport()
        peer = PeerProtocol(
            transport=transport,
            identity=LocalPeerIdentity(node_id='synthetic', network='devnet', start_height=0, user_agent='/phase7/'),
            inbound=True,
        )
        peer.state.handshake_complete = True
        await asyncio.wait_for(peer._reader_loop(), 1)
        assert transport.reads == 151
        assert peer.state.closed
        assert len(peer.state.errors) == 64
        assert max(map(len, peer.state.errors)) <= 512
        assert peer.state.errors[-1] == 'synthetic disconnect'
        assert len(peer.state.error_causes) == 1
        assert protocol_error_class(peer.state.error_causes[-1]) == 'connection_closed'

    asyncio.run(scenario())
