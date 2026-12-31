import asyncio
import json
from typing import Any

from code_agent.core.lsp.error import LspProtocolError, LspUnavailableError

_MAX_FRAME_BYTES = 32 * 1024 * 1024


class LspTransport:
    def __init__(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        self._reader = reader
        self._writer = writer
        self._write_lock = asyncio.Lock()

    async def send(self, payload: dict[str, Any]) -> None:
        if self._writer.is_closing():
            raise LspUnavailableError("LSP stdin stream is closing")

        body = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        header = f"Content-Length: {len(body)}\r\n\r\n".encode("ascii")

        async with self._write_lock:
            try:
                self._writer.write(header + body)
                await self._writer.drain()
            except (BrokenPipeError, ConnectionResetError, OSError) as exc:
                raise LspUnavailableError(f"Failed to write to Lsp server: {exc}") from exc

    async def receive(self) -> dict[str, Any]:
        headers: dict[str, Any] = {}

        while True:
            try:
                line_bytes = await self._reader.readline()
            except (asyncio.LimitOverrunError, OSError) as exc:
                raise LspProtocolError(f"Failed reading LSP header: {exc}") from exc

            if not line_bytes:
                raise EOFError("LSP server closed stdout")

            line = line_bytes.decode("ascii", errors="replace").strip()
            if not line:
                if headers:
                    break
                continue

            if ":" not in line:
                raise LspProtocolError(f"Malformed LSP header line: {line!r}")

            key, value = line.split(":", 1)
            headers[key.strip().lower()] = value.strip()

        length_str = headers.get("content-length")
        if length_str is None:
            raise LspProtocolError("Missing Content-Length header in LSP frame")

        try:
            content_length = int(length_str)
        except ValueError as exc:
            raise LspProtocolError(f"Invalid Content_Length: {length_str!r}") from exc

        if content_length < 0 or content_length > _MAX_FRAME_BYTES:
            raise LspProtocolError(f"LSP frame size out of bounds : {content_length}")

        try:
            body = await self._reader.readexactly(content_length)
        except asyncio.IncompleteReadError as exc:
            raise EOFError("LSP server closed stdout min_frame") from exc

        try:
            decoded = json.loads(body.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise LspProtocolError(f"Invalid JSON in LSP body: {exc}") from exc

        if not isinstance(decoded, dict):
            raise LspProtocolError("LSP JSON_RPC payload must be an object")

        return decoded
