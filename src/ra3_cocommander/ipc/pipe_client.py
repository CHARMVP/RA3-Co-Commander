"""Win32 Named Pipe client using ctypes (4-byte LE length-prefixed UTF-8 JSON)."""

from __future__ import annotations

import ctypes
import json
import struct
import time
from ctypes import wintypes
from typing import Any

from .models import CmdAck, HelloAck, StateSnapshot

GENERIC_READ = 0x80000000
GENERIC_WRITE = 0x40000000
OPEN_EXISTING = 3
INVALID_HANDLE_VALUE = wintypes.HANDLE(-1).value
ERROR_PIPE_BUSY = 231
MAX_FRAME_BYTES = 1024 * 1024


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
    wintypes.LPVOID,
]
_kernel32.ReadFile.restype = wintypes.BOOL
_kernel32.WriteFile.argtypes = [
    wintypes.HANDLE,
    wintypes.LPCVOID,
    wintypes.DWORD,
    ctypes.POINTER(wintypes.DWORD),
    wintypes.LPVOID,
]
_kernel32.WriteFile.restype = wintypes.BOOL
_kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
_kernel32.CloseHandle.restype = wintypes.BOOL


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
        target_id: int = 0,
    ) -> CmdAck:
        return CmdAck.model_validate(
            self.request(
                {
                    "type": "squad_order",
                    "lease_id": lease_id,
                    "action": action,
                    "unit_ids": unit_ids,
                    "x": x,
                    "y": y,
                    "target_id": target_id,
                }
            )
        )

    def delegation_update(
        self, *, ai_paused: bool | None = None, macro_gate: str | None = None
    ) -> CmdAck:
        payload: dict[str, Any] = {"type": "delegation_update"}
        if ai_paused is not None:
            payload["ai_paused"] = ai_paused
        if macro_gate is not None:
            payload["macro_gate"] = macro_gate
        return CmdAck.model_validate(self.request(payload))

    def estop(self, *, pause_native_ai: bool = False) -> CmdAck:
        return CmdAck.model_validate(
            self.request({"type": "estop", "pause_native_ai": pause_native_ai})
        )
