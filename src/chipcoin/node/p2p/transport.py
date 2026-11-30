"""Async TCP transport for framed P2P sessions."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass

from .errors import ConnectionClosedError, TransportError, TransportTimeoutError


FRAME_HEADER_SIZE = 24
MAX_P2P_FRAME_PAYLOAD_SIZE = 8_000_000


class Transport:
    """Send and receive framed bytes over the network."""

    async def send(self, payload: bytes) -> None:
        """Transmit raw bytes to a peer."""

        raise NotImplementedError

    async def receive(self) -> bytes:
        """Receive a complete framed payload from a peer."""

        raise NotImplementedError

    async def close(self) -> None:
        """Close the underlying transport."""

        raise NotImplementedError


@dataclass(frozen=True)
class PeerEndpoint:
    """Resolved peer socket endpoint."""

    host: str
    port: int


class TCPTransport(Transport):
    """Asyncio stream transport for framed P2P messages."""

    def __init__(
        self,
        reader: asyncio.StreamReader,
        writer: asyncio.StreamWriter,
        *,
        read_timeout: float = 5.0,
        write_timeout: float = 5.0,
    ) -> None:
        self.reader = reader
        self.writer = writer
        self.read_timeout = read_timeout
        self.write_timeout = write_timeout

    @classmethod
    async def connect(
        cls,
        host: str,
        port: int,
        *,
        connect_timeout: float = 5.0,
        read_timeout: float = 5.0,
        write_timeout: float = 5.0,
    ) -> "TCPTransport":
        """Open an outbound TCP connection to a peer."""

        try:
            reader, writer = await asyncio.wait_for(
                asyncio.open_connection(host, port),
                timeout=connect_timeout,
            )
        except TimeoutError as exc:
            raise TransportTimeoutError("Timed out while connecting to peer.") from exc
        return cls(reader, writer, read_timeout=read_timeout, write_timeout=write_timeout)

    def peer_endpoint(self) -> PeerEndpoint:
        """Return the remote socket endpoint when available."""

        peer = self.writer.get_extra_info("peername")
        if not peer:
            return PeerEndpoint(host="unknown", port=0)
        host, port = peer[0], peer[1]
        return PeerEndpoint(host=host, port=port)

    async def send(self, payload: bytes) -> None:
        """Transmit a complete framed message."""

        if len(payload) > FRAME_HEADER_SIZE + MAX_P2P_FRAME_PAYLOAD_SIZE:
            raise TransportError(
                f"P2P frame exceeds maximum size: "
                f"{len(payload) - FRAME_HEADER_SIZE} > {MAX_P2P_FRAME_PAYLOAD_SIZE} bytes."
            )
        try:
            self.writer.write(payload)
            await asyncio.wait_for(self.writer.drain(), timeout=self.write_timeout)
        except TimeoutError as exc:
            raise TransportTimeoutError("Timed out while sending data to peer.") from exc
        except (ConnectionError, OSError) as exc:
            raise ConnectionClosedError("Peer connection closed during send.") from exc

    async def receive(self) -> bytes:
        """Receive a complete framed message using the header length field."""

        async def read_part(size: int, *, allow_idle_timeout: bool) -> bytes:
            # wait_for cancels its read task on a genuine deadline. A TimeoutError
            # raised by StreamReader itself leaves that task completed instead;
            # treating the stored exception as idle would spin indefinitely.
            error_getter = getattr(self.reader, "exception", None)
            stored_error = error_getter() if callable(error_getter) else None
            if stored_error is not None:
                raise ConnectionClosedError("Peer stream failed while reading frame.") from stored_error
            read_task = asyncio.create_task(self.reader.readexactly(size))
            try:
                return await asyncio.wait_for(read_task, timeout=self.read_timeout)
            except TimeoutError as exc:
                buffer = getattr(self.reader, "_buffer", None)
                if read_task.cancelled() and allow_idle_timeout and buffer is not None and len(buffer) == 0:
                    raise TransportTimeoutError("Timed out while receiving data from peer.") from exc
                raise ConnectionClosedError("Peer stream timed out during a partial frame or failed.") from exc

        try:
            header = await read_part(FRAME_HEADER_SIZE, allow_idle_timeout=True)
            payload_length = int.from_bytes(header[16:20], byteorder="little", signed=False)
            if payload_length > MAX_P2P_FRAME_PAYLOAD_SIZE:
                raise TransportError(
                    f"P2P frame payload exceeds maximum size: "
                    f"{payload_length} > {MAX_P2P_FRAME_PAYLOAD_SIZE} bytes."
                )
            payload = await read_part(payload_length, allow_idle_timeout=False)
        except asyncio.IncompleteReadError as exc:
            raise ConnectionClosedError("Peer connection closed while reading frame.") from exc
        except (ConnectionError, OSError) as exc:
            raise ConnectionClosedError("Peer connection failed while reading frame.") from exc
        return header + payload

    async def close(self) -> None:
        """Close the underlying writer cleanly."""

        self.writer.close()
        try:
            await asyncio.wait_for(
                self.writer.wait_closed(),
                timeout=max(1.0, self.write_timeout),
            )
        except (TimeoutError, ConnectionError, OSError):
            return None
