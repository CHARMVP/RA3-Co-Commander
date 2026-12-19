"""Win32 Named Pipe clients (sync + overlapped asyncio duplex) for 4-byte LE JSON frames."""

from __future__ import annotations

import asyncio
import ctypes
import json
import struct
import threading
import time
from ctypes import wintypes
from typing import Any

from .models import CmdAck, GameEvent, HelloAck, StateSnapshot

GENERIC_READ = 0x80000000
GENERIC_WRITE = 0x40000000
OPEN_EXISTING = 3
FILE_FLAG_OVERLAPPED = 0x40000000
INVALID_HANDLE_VALUE = wintypes.HANDLE(-1).value
ERROR_PIPE_BUSY = 231
ERROR_IO_PENDING = 997
WAIT_OBJECT_0 = 0
WAIT_TIMEOUT = 0x00000102
MAX_FRAME_BYTES = 1024 * 1024


class _OVERLAPPED(ctypes.Structure):
    _fields_ = [
        ("Internal", ctypes.c_size_t),
        ("InternalHigh", ctypes.c_size_t),
        ("Offset", wintypes.DWORD),
        ("OffsetHigh", wintypes.DWORD),
        ("hEvent", wintypes.HANDLE),
    ]


class PipeError(RuntimeError):
    """Raised when Named Pipe communication fails."""


_kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
_kernel32.CreateFileW.argtypes = [
    wintypes.LPCWSTR,
    wintypes.DWORD,
    wintypes.DWORD,
    wintypes.LPVOID,
    wintypes.DWORD,
    wintypes.DWORD,
    wintypes.HANDLE,
]
_kernel32.CreateFileW.restype = wintypes.HANDLE
_kernel32.WaitNamedPipeW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD]
_kernel32.WaitNamedPipeW.restype = wintypes.BOOL
_kernel32.ReadFile.argtypes = [
    wintypes.HANDLE,
    wintypes.LPVOID,
    wintypes.DWORD,
    ctypes.POINTER(wintypes.DWORD),
    ctypes.POINTER(_OVERLAPPED),
]
_kernel32.ReadFile.restype = wintypes.BOOL
_kernel32.WriteFile.argtypes = [
    wintypes.HANDLE,
    wintypes.LPCVOID,
    wintypes.DWORD,
    ctypes.POINTER(wintypes.DWORD),
    ctypes.POINTER(_OVERLAPPED),
]
_kernel32.WriteFile.restype = wintypes.BOOL
_kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
_kernel32.CloseHandle.restype = wintypes.BOOL
_kernel32.CreateEventW.argtypes = [wintypes.LPVOID, wintypes.BOOL, wintypes.BOOL, wintypes.LPCWSTR]
_kernel32.CreateEventW.restype = wintypes.HANDLE
_kernel32.SetEvent.argtypes = [wintypes.HANDLE]
_kernel32.SetEvent.restype = wintypes.BOOL
_kernel32.ResetEvent.argtypes = [wintypes.HANDLE]
_kernel32.ResetEvent.restype = wintypes.BOOL
_kernel32.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
_kernel32.WaitForSingleObject.restype = wintypes.DWORD
_kernel32.WaitForMultipleObjects.argtypes = [
    wintypes.DWORD,
    ctypes.POINTER(wintypes.HANDLE),
    wintypes.BOOL,
    wintypes.DWORD,
]
_kernel32.WaitForMultipleObjects.restype = wintypes.DWORD
_kernel32.GetOverlappedResult.argtypes = [
    wintypes.HANDLE,
    ctypes.POINTER(_OVERLAPPED),
    ctypes.POINTER(wintypes.DWORD),
    wintypes.BOOL,
]
_kernel32.GetOverlappedResult.restype = wintypes.BOOL
_kernel32.CancelIoEx.argtypes = [wintypes.HANDLE, ctypes.POINTER(_OVERLAPPED)]
_kernel32.CancelIoEx.restype = wintypes.BOOL


class Win32PipeClient:
    """Synchronous framed JSON client for the x86 C++ native bridge Named Pipe."""

    def __init__(self, pipe_name: str) -> None:
        self.pipe_name = pipe_name
        self._handle: int | None = None

    @property
    def connected(self) -> bool:
        return self._handle is not None

    def connect(self, timeout_s: float = 5.0) -> None:
        deadline = time.monotonic() + timeout_s
        last_err = 0
        while time.monotonic() < deadline:
            handle = _kernel32.CreateFileW(
                self.pipe_name,
                GENERIC_READ | GENERIC_WRITE,
                0,
                None,
                OPEN_EXISTING,
                0,
                None,
            )
            if handle != INVALID_HANDLE_VALUE:
                self._handle = handle
                return
            last_err = ctypes.get_last_error()
            if last_err == ERROR_PIPE_BUSY:
                _kernel32.WaitNamedPipeW(self.pipe_name, 200)
            else:
                time.sleep(0.05)
        raise PipeError(f"Timed out connecting to {self.pipe_name} (winerr={last_err})")

    def close(self) -> None:
        if self._handle is not None:
            _kernel32.CloseHandle(self._handle)
            self._handle = None

    def __enter__(self) -> Win32PipeClient:
        self.connect()
        return self

    def __exit__(self, *_: object) -> None:
        self.close()

    def _write_exact(self, data: bytes) -> None:
        if self._handle is None:
            raise PipeError("Pipe not connected")
        view = memoryview(data)
        total = 0
        written = wintypes.DWORD(0)
        while total < len(data):
            chunk = bytes(view[total:])
            ok = _kernel32.WriteFile(self._handle, chunk, len(chunk), ctypes.byref(written), None)
            if not ok or written.value == 0:
                err = ctypes.get_last_error()
                self.close()
                raise PipeError(f"WriteFile failed (winerr={err})")
            total += written.value

    def _read_exact(self, n: int) -> bytes:
        if self._handle is None:
            raise PipeError("Pipe not connected")
        buf = bytearray()
        read_n = wintypes.DWORD(0)
        while len(buf) < n:
            need = n - len(buf)
            tmp = ctypes.create_string_buffer(need)
            ok = _kernel32.ReadFile(self._handle, tmp, need, ctypes.byref(read_n), None)
            if not ok or read_n.value == 0:
                err = ctypes.get_last_error()
                self.close()
                raise PipeError(f"ReadFile failed (winerr={err})")
            buf.extend(tmp.raw[: read_n.value])
        return bytes(buf)

    def request(self, payload: dict[str, Any]) -> dict[str, Any]:
        raw = json.dumps(payload, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
        if len(raw) > MAX_FRAME_BYTES:
            raise PipeError(f"Request exceeds max frame size: {len(raw)}")
        self._write_exact(struct.pack("<I", len(raw)) + raw)
        header = self._read_exact(4)
        (resp_len,) = struct.unpack("<I", header)
        if resp_len == 0 or resp_len > MAX_FRAME_BYTES:
            raise PipeError(f"Invalid response frame length: {resp_len}")
        resp_raw = self._read_exact(resp_len)
        return json.loads(resp_raw.decode("utf-8"))

    # --- Typed protocol helpers ---
    def hello(self) -> HelloAck:
        return HelloAck.model_validate(self.request({"type": "hello", "protocol_version": 1}))

    def heartbeat(self) -> dict[str, Any]:
        return self.request({"type": "heartbeat"})

    def get_snapshot(self) -> StateSnapshot:
        return StateSnapshot.model_validate(self.request({"type": "get_snapshot"}))

    def lease_acquire(
        self, lease_id: str, task_id: str, unit_ids: list[int], ttl_frames: int = 450
    ) -> CmdAck:
        return CmdAck.model_validate(
            self.request(
                {
                    "type": "lease_acquire",
                    "lease_id": lease_id,
                    "task_id": task_id,
                    "unit_ids": unit_ids,
                    "ttl_frames": ttl_frames,
                }
            )
        )

    def lease_renew(self, lease_id: str, ttl_frames: int = 450) -> CmdAck:
        return CmdAck.model_validate(
            self.request({"type": "lease_renew", "lease_id": lease_id, "ttl_frames": ttl_frames})
        )

    def lease_release(self, lease_id: str) -> CmdAck:
        return CmdAck.model_validate(self.request({"type": "lease_release", "lease_id": lease_id}))

    def squad_order(
        self,
        lease_id: str,
        action: str,
        unit_ids: list[int],
        *,
        x: float = 0.0,
        y: float = 0.0,
        z: float = 0.0,
        target_id: int = 0,
        ability_msg_kind: int = 0,
    ) -> CmdAck:
        payload: dict[str, Any] = {
            "type": "squad_order",
            "lease_id": lease_id,
            "action": action,
            "unit_ids": unit_ids,
            "x": x,
            "y": y,
            "z": z,
            "target_id": target_id,
        }
        if ability_msg_kind:
            payload["ability_msg_kind"] = ability_msg_kind
        return CmdAck.model_validate(self.request(payload))

    def delegation_update(
        self, *, ai_paused: bool | None = None, macro_gate: str | None = None
    ) -> CmdAck:
        payload: dict[str, Any] = {"type": "delegation_update"}
        if ai_paused is not None:
            payload["ai_paused"] = ai_paused
        if macro_gate is not None:
            payload["macro_gate"] = macro_gate
        return CmdAck.model_validate(self.request(payload))

    def subscribe_push(self, enabled: bool = True) -> CmdAck:
        return CmdAck.model_validate(self.request({"type": "subscribe_push", "enabled": enabled}))

    def attach_native_ai(self) -> CmdAck:
        return CmdAck.model_validate(self.request({"type": "attach_native_ai"}))

    def build_order(
        self,
        op: str,
        *,
        structure: str = "",
        producer_id: int = 0,
        template_id: int = 0,
        slot_or_count: int = 1,
        x: float | None = None,
        y: float | None = None,
        z: float = 0.0,
        angle: float = 0.0,
    ) -> CmdAck:
        payload: dict[str, Any] = {
            "type": "build_order",
            "op": op,
            "structure": structure,
            "producer_id": producer_id,
            "template_id": template_id,
            "slot_or_count": slot_or_count,
            "z": z,
            "angle": angle,
        }
        if x is not None and y is not None:
            payload["x"] = x
            payload["y"] = y
        return CmdAck.model_validate(self.request(payload))

    def set_capture_mode(self, enabled: bool) -> CmdAck:
        return CmdAck.model_validate(self.request({"type": "set_capture_mode", "enabled": enabled}))

    def estop(self, *, pause_native_ai: bool = False) -> CmdAck:
        return CmdAck.model_validate(
            self.request({"type": "estop", "pause_native_ai": pause_native_ai})
        )


def _overlapped_write_exact(handle: int, data: bytes, timeout_ms: int = 2000) -> None:
    ev = _kernel32.CreateEventW(None, True, False, None)
    if not ev:
        raise PipeError("CreateEventW failed for write")
    try:
        view = memoryview(data)
        total = 0
        while total < len(data):
            _kernel32.ResetEvent(ev)
            ov = _OVERLAPPED()
            ov.hEvent = ev
            written = wintypes.DWORD(0)
            chunk = bytes(view[total:])
            ok = _kernel32.WriteFile(handle, chunk, len(chunk), ctypes.byref(written), ctypes.byref(ov))
            if not ok:
                err = ctypes.get_last_error()
                if err != ERROR_IO_PENDING:
                    raise PipeError(f"Overlapped WriteFile failed (winerr={err})")
                w = _kernel32.WaitForSingleObject(ev, timeout_ms)
                if w != WAIT_OBJECT_0 or not _kernel32.GetOverlappedResult(
                    handle, ctypes.byref(ov), ctypes.byref(written), False
                ):
                    _kernel32.CancelIoEx(handle, ctypes.byref(ov))
                    raise PipeError("Overlapped WriteFile timed out or failed")
            if written.value == 0:
                raise PipeError("Overlapped WriteFile wrote 0 bytes")
            total += written.value
    finally:
        _kernel32.CloseHandle(ev)


def _overlapped_read_exact(handle: int, n: int, stop_ev: int, timeout_ms: int = 2000) -> bytes | None:
    ev = _kernel32.CreateEventW(None, True, False, None)
    if not ev:
        return None
    try:
        buf = bytearray()
        waits = (wintypes.HANDLE * 2)(ev, stop_ev)
        while len(buf) < n:
            _kernel32.ResetEvent(ev)
            ov = _OVERLAPPED()
            ov.hEvent = ev
            need = n - len(buf)
            tmp = ctypes.create_string_buffer(need)
            got = wintypes.DWORD(0)
            ok = _kernel32.ReadFile(handle, tmp, need, ctypes.byref(got), ctypes.byref(ov))
            if not ok:
                err = ctypes.get_last_error()
                if err != ERROR_IO_PENDING:
                    return None
                w = _kernel32.WaitForMultipleObjects(2, waits, False, timeout_ms)
                if w == WAIT_OBJECT_0 + 1:
                    _kernel32.CancelIoEx(handle, ctypes.byref(ov))
                    return None
                if w == WAIT_TIMEOUT:
                    _kernel32.CancelIoEx(handle, ctypes.byref(ov))
                    dummy = wintypes.DWORD(0)
                    _kernel32.GetOverlappedResult(handle, ctypes.byref(ov), ctypes.byref(dummy), True)
                    if len(buf) == 0:
                        return b""  # idle timeout between frames
                    return None
                if w != WAIT_OBJECT_0 or not _kernel32.GetOverlappedResult(
                    handle, ctypes.byref(ov), ctypes.byref(got), False
                ):
                    _kernel32.CancelIoEx(handle, ctypes.byref(ov))
                    return None
            if got.value == 0:
                return None
            buf.extend(tmp.raw[: got.value])
        return bytes(buf)
    finally:
        _kernel32.CloseHandle(ev)


class AsyncPipeClient:
    """Asyncio full-duplex Named Pipe client supporting both RPC and pushed snapshots/events."""

    def __init__(self, pipe_name: str, *, request_timeout_s: float = 3.0) -> None:
        self.pipe_name = pipe_name
        self.request_timeout_s = request_timeout_s
        self._handle: int | None = None
        self._stop_ev: int | None = None
        self._reader_thread: threading.Thread | None = None
        self._loop: asyncio.AbstractEventLoop | None = None
        self._req_lock: asyncio.Lock | None = None
        self._pending_mu = threading.Lock()
        self._pending_future: asyncio.Future[dict[str, Any]] | None = None
        self._pending_expect_snapshot = False
        self.snapshots: asyncio.Queue[StateSnapshot] = asyncio.Queue(maxsize=32)
        self.events: asyncio.Queue[GameEvent] = asyncio.Queue(maxsize=128)
        self.latest_snapshot: StateSnapshot | None = None

    @property
    def connected(self) -> bool:
        return self._handle is not None

    async def connect(self, timeout_s: float = 5.0) -> None:
        self._loop = asyncio.get_running_loop()
        self._req_lock = asyncio.Lock()
        handle = await asyncio.to_thread(self._open_overlapped, timeout_s)
        stop_ev = _kernel32.CreateEventW(None, True, False, None)
        if not stop_ev:
            _kernel32.CloseHandle(handle)
            raise PipeError("CreateEventW failed for stop event")
        self._handle = handle
        self._stop_ev = stop_ev
        self._reader_thread = threading.Thread(
            target=self._reader_loop, name="ra3cc-pipe-reader", daemon=True
        )
        self._reader_thread.start()

    def _open_overlapped(self, timeout_s: float) -> int:
        deadline = time.monotonic() + timeout_s
        last_err = 0
        while time.monotonic() < deadline:
            handle = _kernel32.CreateFileW(
                self.pipe_name,
                GENERIC_READ | GENERIC_WRITE,
                0,
                None,
                OPEN_EXISTING,
                FILE_FLAG_OVERLAPPED,
                None,
            )
            if handle != INVALID_HANDLE_VALUE:
                return handle
            last_err = ctypes.get_last_error()
            if last_err == ERROR_PIPE_BUSY:
                _kernel32.WaitNamedPipeW(self.pipe_name, 200)
            else:
                time.sleep(0.05)
        raise PipeError(f"Timed out connecting to {self.pipe_name} (winerr={last_err})")

    async def close(self) -> None:
        if self._stop_ev:
            _kernel32.SetEvent(self._stop_ev)
        if self._handle is not None:
            _kernel32.CancelIoEx(self._handle, None)
        if self._reader_thread and self._reader_thread.is_alive():
            await asyncio.to_thread(self._reader_thread.join, 2.0)
        self._reader_thread = None
        if self._handle is not None:
            _kernel32.CloseHandle(self._handle)
            self._handle = None
        if self._stop_ev:
            _kernel32.CloseHandle(self._stop_ev)
            self._stop_ev = None
        self._fail_pending(PipeError("Pipe closed"))

    async def __aenter__(self) -> AsyncPipeClient:
        await self.connect()
        return self

    async def __aexit__(self, *_: object) -> None:
        await self.close()

    def _fail_pending(self, exc: Exception) -> None:
        with self._pending_mu:
            fut = self._pending_future
            self._pending_future = None
            self._pending_expect_snapshot = False
        if fut is not None and self._loop is not None and not fut.done():
            self._loop.call_soon_threadsafe(fut.set_exception, exc)

    def _enqueue_snapshot_threadsafe(self, snap: StateSnapshot) -> None:
        self.latest_snapshot = snap
        if self._loop is None:
            return

        def _put() -> None:
            if self.snapshots.full():
                try:
                    self.snapshots.get_nowait()
                except asyncio.QueueEmpty:
                    pass
            self.snapshots.put_nowait(snap)

        self._loop.call_soon_threadsafe(_put)

    def _enqueue_event_threadsafe(self, ev: GameEvent) -> None:
        if self._loop is None:
            return

        def _put() -> None:
            if self.events.full():
                try:
                    self.events.get_nowait()
                except asyncio.QueueEmpty:
                    pass
            self.events.put_nowait(ev)

        self._loop.call_soon_threadsafe(_put)

    def _reader_loop(self) -> None:
        assert self._handle is not None and self._stop_ev is not None
        while True:
            hdr = _overlapped_read_exact(self._handle, 4, self._stop_ev, timeout_ms=250)
            if hdr is None:
                break
            if hdr == b"":
                continue
            (length,) = struct.unpack("<I", hdr)
            if length == 0 or length > MAX_FRAME_BYTES:
                break
            body = _overlapped_read_exact(self._handle, length, self._stop_ev, timeout_ms=2000)
            if not body:
                break
            try:
                msg = json.loads(body.decode("utf-8"))
            except json.JSONDecodeError:
                continue

            mtype = msg.get("type")
            if mtype == "game_event":
                try:
                    self._enqueue_event_threadsafe(GameEvent.model_validate(msg))
                except Exception:
                    pass
                continue

            if mtype == "state_snapshot":
                snap: StateSnapshot | None = None
                try:
                    snap = StateSnapshot.model_validate(msg)
                    self._enqueue_snapshot_threadsafe(snap)
                except Exception:
                    pass
                with self._pending_mu:
                    if self._pending_future is not None and self._pending_expect_snapshot:
                        fut = self._pending_future
                        self._pending_future = None
                        self._pending_expect_snapshot = False
                    else:
                        fut = None
                if fut is not None and self._loop is not None and not fut.done():
                    self._loop.call_soon_threadsafe(fut.set_result, msg)
                continue

            with self._pending_mu:
                fut = self._pending_future
                self._pending_future = None
                self._pending_expect_snapshot = False
            if fut is not None and self._loop is not None and not fut.done():
                self._loop.call_soon_threadsafe(fut.set_result, msg)

        self._fail_pending(PipeError("Pipe reader terminated"))

    async def request(self, payload: dict[str, Any], *, expect_snapshot: bool = False) -> dict[str, Any]:
        if self._handle is None or self._loop is None or self._req_lock is None:
            raise PipeError("AsyncPipeClient not connected")
        raw = json.dumps(payload, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
        if len(raw) > MAX_FRAME_BYTES:
            raise PipeError(f"Request exceeds max frame size: {len(raw)}")
        framed = struct.pack("<I", len(raw)) + raw

        async with self._req_lock:
            fut: asyncio.Future[dict[str, Any]] = self._loop.create_future()
            with self._pending_mu:
                self._pending_future = fut
                self._pending_expect_snapshot = expect_snapshot
            try:
                await asyncio.to_thread(_overlapped_write_exact, self._handle, framed)
                return await asyncio.wait_for(fut, timeout=self.request_timeout_s)
            except Exception:
                with self._pending_mu:
                    if self._pending_future is fut:
                        self._pending_future = None
                        self._pending_expect_snapshot = False
                raise

    # --- Typed async protocol helpers ---
    async def hello(self) -> HelloAck:
        return HelloAck.model_validate(await self.request({"type": "hello", "protocol_version": 1}))

    async def heartbeat(self) -> dict[str, Any]:
        return await self.request({"type": "heartbeat"})

    async def subscribe_push(self, enabled: bool = True) -> CmdAck:
        return CmdAck.model_validate(
            await self.request({"type": "subscribe_push", "enabled": enabled})
        )

    async def get_snapshot(self) -> StateSnapshot:
        return StateSnapshot.model_validate(
            await self.request({"type": "get_snapshot"}, expect_snapshot=True)
        )

    async def lease_acquire(
        self, lease_id: str, task_id: str, unit_ids: list[int], ttl_frames: int = 450
    ) -> CmdAck:
        return CmdAck.model_validate(
            await self.request(
                {
                    "type": "lease_acquire",
                    "lease_id": lease_id,
                    "task_id": task_id,
                    "unit_ids": unit_ids,
                    "ttl_frames": ttl_frames,
                }
            )
        )

    async def lease_renew(self, lease_id: str, ttl_frames: int = 450) -> CmdAck:
        return CmdAck.model_validate(
            await self.request({"type": "lease_renew", "lease_id": lease_id, "ttl_frames": ttl_frames})
        )

    async def lease_release(self, lease_id: str) -> CmdAck:
        return CmdAck.model_validate(await self.request({"type": "lease_release", "lease_id": lease_id}))

    async def squad_order(
        self,
        lease_id: str,
        action: str,
        unit_ids: list[int],
        *,
        x: float = 0.0,
        y: float = 0.0,
        z: float = 0.0,
        target_id: int = 0,
        ability_msg_kind: int = 0,
    ) -> CmdAck:
        payload: dict[str, Any] = {
            "type": "squad_order",
            "lease_id": lease_id,
            "action": action,
            "unit_ids": unit_ids,
            "x": x,
            "y": y,
            "z": z,
            "target_id": target_id,
        }
        if ability_msg_kind:
            payload["ability_msg_kind"] = ability_msg_kind
        return CmdAck.model_validate(await self.request(payload))

    async def delegation_update(
        self, *, ai_paused: bool | None = None, macro_gate: str | None = None
    ) -> CmdAck:
        payload: dict[str, Any] = {"type": "delegation_update"}
        if ai_paused is not None:
            payload["ai_paused"] = ai_paused
        if macro_gate is not None:
            payload["macro_gate"] = macro_gate
        return CmdAck.model_validate(await self.request(payload))

    async def attach_native_ai(self) -> CmdAck:
        return CmdAck.model_validate(await self.request({"type": "attach_native_ai"}))

    async def build_order(
        self,
        op: str,
        *,
        structure: str = "",
        producer_id: int = 0,
        template_id: int = 0,
        slot_or_count: int = 1,
        x: float | None = None,
        y: float | None = None,
        z: float = 0.0,
        angle: float = 0.0,
    ) -> CmdAck:
        payload: dict[str, Any] = {
            "type": "build_order",
            "op": op,
            "structure": structure,
            "producer_id": producer_id,
            "template_id": template_id,
            "slot_or_count": slot_or_count,
            "z": z,
            "angle": angle,
        }
        if x is not None and y is not None:
            payload["x"] = x
            payload["y"] = y
        return CmdAck.model_validate(await self.request(payload))

    async def estop(self, *, pause_native_ai: bool = False) -> CmdAck:
        return CmdAck.model_validate(
            await self.request({"type": "estop", "pause_native_ai": pause_native_ai})
        )
