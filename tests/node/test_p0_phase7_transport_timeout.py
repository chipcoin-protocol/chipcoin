"""Bounded synthetic regressions for P0 transport timeout classification."""

import asyncio

from chipcoin.node.messages import EmptyPayload, MessageEnvelope, PingMessage
from chipcoin.node.p2p.codec import encode_message
from chipcoin.node.p2p.errors import ConnectionClosedError, TransportTimeoutError
from chipcoin.node.p2p.protocol import LocalPeerIdentity, PeerProtocol
from chipcoin.node.p2p.transport import TCPTransport


class Writer:
    def close(self):
        pass

    async def wait_closed(self):
        pass


def identity():
    return LocalPeerIdentity(node_id='synthetic', network='devnet', start_height=0, user_agent='/phase7/')


def test_idle_timeout_then_valid_frame():
    async def scenario():
        reader = asyncio.StreamReader()
        transport = TCPTransport(reader, Writer(), read_timeout=.01)
        try:
            await transport.receive()
            assert False, 'idle read must time out'
        except TransportTimeoutError:
            pass
        frame = encode_message(MessageEnvelope(command='ping', payload=PingMessage(nonce=1)))
        reader.feed_data(frame)
        assert await transport.receive() == frame
    asyncio.run(scenario())


def test_persistent_reader_timeout_closes_once_without_error_growth():
    async def scenario():
        reader = asyncio.StreamReader()
        reader.set_exception(TimeoutError('synthetic permanent failure'))
        transport = TCPTransport(reader, Writer(), read_timeout=.01)
        peer = PeerProtocol(transport=transport, identity=identity(), inbound=True)
        peer.state.handshake_complete = True
        await asyncio.wait_for(peer._reader_loop(), .2)
        assert peer.state.closed
        assert len(peer.state.errors) == 1
        assert len(peer.state.error_causes) == 1
        assert isinstance(peer.state.error_causes[0], ConnectionClosedError)
        assert peer.state.error_causes[0].__cause__ is reader.exception()
    asyncio.run(scenario())


def test_other_persistent_reader_error_is_fatal():
    async def scenario():
        reader = asyncio.StreamReader()
        reader.set_exception(OSError('synthetic reader failure'))
        transport = TCPTransport(reader, Writer(), read_timeout=.01)
        try:
            await transport.receive()
            assert False, 'stored reader failure must be fatal'
        except ConnectionClosedError:
            pass
    asyncio.run(scenario())


def test_reader_without_exception_accessor_still_classifies_internal_timeout_as_fatal():
    async def scenario():
        class Reader:
            async def readexactly(self, _size):
                raise TimeoutError('synthetic stored timeout')
        transport = TCPTransport(Reader(), Writer(), read_timeout=.01)
        try:
            await transport.receive()
            assert False, 'reader error must not become an idle timeout'
        except ConnectionClosedError:
            pass
    asyncio.run(scenario())


def test_partial_header_timeout_is_fatal():
    async def scenario():
        reader = asyncio.StreamReader()
        reader.feed_data(b'CHC')
        transport = TCPTransport(reader, Writer(), read_timeout=.01)
        try:
            await transport.receive()
            assert False, 'partial header cannot be retried as a new frame'
        except ConnectionClosedError:
            pass
    asyncio.run(scenario())


def test_partial_payload_timeout_is_fatal():
    async def scenario():
        frame = encode_message(MessageEnvelope(command='ping', payload=PingMessage(nonce=2)))
        reader = asyncio.StreamReader()
        reader.feed_data(frame[:25])
        transport = TCPTransport(reader, Writer(), read_timeout=.01)
        try:
            await transport.receive()
            assert False, 'partial payload cannot be retried as a header'
        except ConnectionClosedError:
            pass
    asyncio.run(scenario())


def test_send_timeout_from_ping_handler_is_not_an_idle_read():
    async def scenario():
        frame = encode_message(MessageEnvelope(command='ping', payload=PingMessage(nonce=3)))
        class Transport:
            reads = 0
            async def receive(self):
                self.reads += 1
                return frame
            async def send(self, _frame):
                raise TransportTimeoutError('synthetic send timeout')
            async def close(self):
                pass
        transport = Transport()
        peer = PeerProtocol(transport=transport, identity=identity(), inbound=True)
        peer.state.handshake_complete = True
        await asyncio.wait_for(peer._reader_loop(), .2)
        assert peer.state.closed
        assert transport.reads == 1
        assert isinstance(peer.state.error_causes[-1], TransportTimeoutError)
    asyncio.run(scenario())


def test_callback_timeout_is_not_an_idle_read():
    async def scenario():
        frame = encode_message(MessageEnvelope(command='getaddr', payload=EmptyPayload()))
        class Transport:
            reads = 0
            async def receive(self):
                self.reads += 1
                return frame
            async def close(self):
                pass
        transport = Transport()
        async def callback(_peer, _message):
            raise TransportTimeoutError('synthetic callback timeout')
        peer = PeerProtocol(transport=transport, identity=identity(), inbound=True, on_message=callback)
        peer.state.handshake_complete = True
        await asyncio.wait_for(peer._reader_loop(), .2)
        assert peer.state.closed
        assert transport.reads == 1
    asyncio.run(scenario())


def test_graceful_close_cancels_pending_read():
    async def scenario():
        peer = PeerProtocol(
            transport=TCPTransport(asyncio.StreamReader(), Writer(), read_timeout=60),
            identity=identity(), inbound=True,
        )
        peer._reader_task = asyncio.create_task(peer._reader_loop())
        await asyncio.sleep(0)
        await asyncio.wait_for(peer.close(reason='synthetic shutdown'), .2)
        assert peer.state.closed
        assert peer._reader_task.done()
    asyncio.run(scenario())
