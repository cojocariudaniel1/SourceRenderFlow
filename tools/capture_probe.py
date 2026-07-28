#!/usr/bin/env python3
r"""Strict Windows controller for the SourceRenderFlow D3D11 capture probe.

The controller attaches only to a live, x64 ``momentum.exe`` whose canonical
path ends in ``Momentum Mod Playtest\bin\win64\momentum.exe`` and whose command
line contains the exact ``-insecure`` argument.  There is intentionally no
override for either safety check.

The native DLL and this controller exchange durable state under:

    %LOCALAPPDATA%\SourceRenderFlow\capture_probe

The DLL writes ``capture_probe_<pid>.jsonl`` and watches the
``snapshot_<pid>.request`` / ``stop_<pid>.request`` files.
"""

from __future__ import annotations

import argparse
import ctypes
from ctypes import wintypes
import json
import os
from pathlib import Path, PureWindowsPath
import shutil
import struct
import sys
import time
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from typing import Any, Mapping, Sequence
import uuid


CONTROLLER_VERSION = 1
DLL_NAME = "SourceRenderFlowCapture.dll"
TARGET_SUFFIX = (
    "momentum mod playtest",
    "bin",
    "win64",
    "momentum.exe",
)
IMAGE_FILE_MACHINE_AMD64 = 0x8664
PE32_PLUS_MAGIC = 0x20B


class ProbeError(RuntimeError):
    """An expected, user-facing controller failure."""


class PEFormatError(ProbeError):
    """A file is not a valid PE image of the required type."""


@dataclass(frozen=True)
class PEInfo:
    machine: int
    optional_header_magic: int

    @property
    def is_x64(self) -> bool:
        return (
            self.machine == IMAGE_FILE_MACHINE_AMD64
            and self.optional_header_magic == PE32_PLUS_MAGIC
        )


@dataclass(frozen=True)
class ProcessRecord:
    pid: int
    name: str
    exe: str
    cmdline: tuple[str, ...]
    create_time: float | None = None


@dataclass(frozen=True)
class TargetAssessment:
    process: ProcessRecord
    canonical_exe: str | None
    process_x64: bool | None
    pe_x64: bool
    insecure: bool
    reasons: tuple[str, ...]

    @property
    def eligible(self) -> bool:
        return not self.reasons

    def to_dict(self) -> dict[str, Any]:
        return {
            "pid": self.process.pid,
            "name": self.process.name,
            "exe": self.canonical_exe or self.process.exe,
            "process_x64": self.process_x64,
            "pe_x64": self.pe_x64,
            "insecure": self.insecure,
            "eligible": self.eligible,
            "reasons": list(self.reasons),
        }


@dataclass(frozen=True)
class ModuleInfo:
    name: str
    path: str
    base_address: int
    size: int

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "path": self.path,
            "base_address": f"0x{self.base_address:x}",
            "size": self.size,
        }


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def command_line_has_insecure(cmdline: Sequence[str]) -> bool:
    """Return True only for an exact, case-insensitive ``-insecure`` token."""

    return any(str(argument).casefold() == "-insecure" for argument in cmdline)


def is_expected_momentum_path(path: str | os.PathLike[str]) -> bool:
    """Check the required path suffix using Windows path semantics."""

    text = os.fspath(path).strip().strip('"').replace("/", "\\")
    parts = tuple(part.casefold() for part in PureWindowsPath(text).parts)
    return len(parts) >= len(TARGET_SUFFIX) and parts[-4:] == TARGET_SUFFIX


def canonical_existing_file(path: str | os.PathLike[str]) -> Path:
    try:
        resolved = Path(path).expanduser().resolve(strict=True)
    except (OSError, RuntimeError) as error:
        raise ProbeError(f"File does not exist or cannot be resolved: {path}") from error
    if not resolved.is_file():
        raise ProbeError(f"Expected a regular file: {resolved}")
    return resolved


def normalized_path(path: str | os.PathLike[str]) -> str:
    """Normalize an existing or remembered Windows path for identity checks."""

    return os.path.normcase(os.path.normpath(os.path.realpath(os.fspath(path))))


def paths_equal(left: str | os.PathLike[str], right: str | os.PathLike[str]) -> bool:
    return normalized_path(left) == normalized_path(right)


def read_pe_info(path: str | os.PathLike[str]) -> PEInfo:
    """Read only the DOS, COFF, and optional-header markers needed here."""

    try:
        with open(path, "rb") as file:
            dos = file.read(64)
            if len(dos) < 64 or dos[:2] != b"MZ":
                raise PEFormatError(f"Not a PE file (missing MZ header): {path}")

            pe_offset = struct.unpack_from("<I", dos, 0x3C)[0]
            if pe_offset < 64 or pe_offset > 64 * 1024 * 1024:
                raise PEFormatError(f"Invalid PE header offset in: {path}")

            file.seek(pe_offset)
            header = file.read(26)
    except PEFormatError:
        raise
    except OSError as error:
        raise PEFormatError(f"Could not read PE file {path}: {error}") from error

    if len(header) < 26 or header[:4] != b"PE\0\0":
        raise PEFormatError(f"Not a PE file (missing PE signature): {path}")

    machine = struct.unpack_from("<H", header, 4)[0]
    optional_magic = struct.unpack_from("<H", header, 24)[0]
    return PEInfo(machine=machine, optional_header_magic=optional_magic)


def require_x64_pe(path: str | os.PathLike[str], label: str) -> PEInfo:
    info = read_pe_info(path)
    if not info.is_x64:
        raise PEFormatError(
            f"{label} must be an x64 PE32+ image "
            f"(machine=0x{info.machine:04x}, magic=0x{info.optional_header_magic:03x})"
        )
    return info


def assess_process(
    process: ProcessRecord,
    process_x64: bool | None,
) -> TargetAssessment:
    """Apply all injection eligibility checks except DLL validation."""

    reasons: list[str] = []
    canonical_exe: str | None = None
    pe_x64 = False
    insecure = command_line_has_insecure(process.cmdline)

    if process.name.casefold() != "momentum.exe":
        reasons.append("process name is not exactly momentum.exe")

    if not process.exe:
        reasons.append("executable path is unavailable")
    else:
        try:
            executable = canonical_existing_file(process.exe)
            canonical_exe = str(executable)
            if not is_expected_momentum_path(executable):
                reasons.append(
                    "executable is not under Momentum Mod Playtest\\bin\\win64"
                )
            try:
                pe_x64 = read_pe_info(executable).is_x64
            except PEFormatError as error:
                reasons.append(str(error))
            else:
                if not pe_x64:
                    reasons.append("momentum.exe is not an x64 PE32+ image")
        except ProbeError as error:
            reasons.append(str(error))

    if process_x64 is not True:
        if process_x64 is False:
            reasons.append("live Momentum process is not x64")
        else:
            reasons.append("live Momentum process architecture could not be verified")

    if not insecure:
        reasons.append("command line does not contain the exact -insecure argument")

    return TargetAssessment(
        process=process,
        canonical_exe=canonical_exe,
        process_x64=process_x64,
        pe_x64=pe_x64,
        insecure=insecure,
        reasons=tuple(reasons),
    )


def relocate_remote_address(
    local_address: int,
    local_module_base: int,
    remote_module_base: int,
    remote_module_size: int,
) -> int:
    """Relocate a local export by RVA, refusing addresses outside the module."""

    rva = local_address - local_module_base
    if rva < 0 or rva >= remote_module_size:
        raise ProbeError("LoadLibraryW address is outside its owning remote module")
    return remote_module_base + rva


def probe_root(environment: Mapping[str, str] | None = None) -> Path:
    env = os.environ if environment is None else environment
    local_app_data = env.get("LOCALAPPDATA", "").strip()
    if not local_app_data:
        raise ProbeError("LOCALAPPDATA is not defined")
    return Path(local_app_data) / "SourceRenderFlow" / "capture_probe"


def session_path(root: Path, pid: int) -> Path:
    return root / f"session_{positive_pid(pid)}.json"


def log_path(root: Path, pid: int) -> Path:
    return root / f"capture_probe_{positive_pid(pid)}.jsonl"


def snapshot_request_path(root: Path, pid: int) -> Path:
    return root / f"snapshot_{positive_pid(pid)}.request"


def capture_start_request_path(root: Path, pid: int) -> Path:
    return root / f"capture_start_{positive_pid(pid)}.request"


def capture_config_path(root: Path, pid: int) -> Path:
    return root / f"capture_config_{positive_pid(pid)}.bin"


def capture_ffmpeg_path(root: Path, pid: int) -> Path:
    return root / f"capture_ffmpeg_{positive_pid(pid)}.txt"


def capture_output_path(root: Path, pid: int) -> Path:
    return root / f"capture_output_{positive_pid(pid)}.txt"


def capture_stop_request_path(root: Path, pid: int) -> Path:
    return root / f"capture_stop_{positive_pid(pid)}.request"


def pair_request_path(root: Path, pid: int) -> Path:
    return root / f"pair_{positive_pid(pid)}.request"


def stop_request_path(root: Path, pid: int) -> Path:
    return root / f"stop_{positive_pid(pid)}.request"


def positive_pid(value: int | str) -> int:
    try:
        pid = int(value)
    except (TypeError, ValueError) as error:
        raise argparse.ArgumentTypeError("PID must be an integer") from error
    if pid <= 0:
        raise argparse.ArgumentTypeError("PID must be greater than zero")
    return pid


def positive_timeout(value: float | str) -> float:
    try:
        timeout = float(value)
    except (TypeError, ValueError) as error:
        raise argparse.ArgumentTypeError("timeout must be a number") from error
    if timeout <= 0 or timeout > 120:
        raise argparse.ArgumentTypeError("timeout must be greater than 0 and at most 120")
    return timeout


def positive_rate(value: int | str) -> int:
    try:
        rate = int(value)
    except (TypeError, ValueError) as error:
        raise argparse.ArgumentTypeError("frame rate must be an integer") from error
    if rate <= 0 or rate > 100000:
        raise argparse.ArgumentTypeError(
            "frame rate must be greater than 0 and at most 100000"
        )
    return rate


def exposure_fraction(value: float | str) -> float:
    try:
        exposure = float(value)
    except (TypeError, ValueError) as error:
        raise argparse.ArgumentTypeError("exposure must be a number") from error
    if exposure <= 0.0 or exposure > 1.0:
        raise argparse.ArgumentTypeError("exposure must be greater than 0 and at most 1")
    return exposure


def write_capture_config(
    path: Path,
    source_fps: int,
    output_fps: int,
    exposure: float,
    encoder: str = "dnxhr",
) -> None:
    if source_fps % output_fps != 0:
        raise ProbeError(
            "source FPS must be an exact multiple of output FPS in this build"
        )
    encoder_ids = {"dnxhr": 1, "youtube": 2}
    if encoder not in encoder_ids:
        raise ProbeError(f"Unsupported GPU capture encoder: {encoder}")
    payload = struct.pack(
        "<4sIIIfI",
        b"SRFC",
        3,
        source_fps,
        output_fps,
        exposure,
        encoder_ids[encoder],
    )
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.{os.getpid()}.{uuid.uuid4().hex}.tmp")
    try:
        with open(temporary, "xb") as file:
            file.write(payload)
            file.flush()
            os.fsync(file.fileno())
        os.replace(temporary, path)
    finally:
        try:
            temporary.unlink()
        except FileNotFoundError:
            pass


def resolve_ffmpeg(value: str) -> Path:
    candidate = Path(value)
    if candidate.parent != Path(".") or candidate.is_absolute():
        resolved = candidate.expanduser().resolve(strict=True)
    else:
        found = shutil.which(value)
        if found is None:
            raise ProbeError(
                f"FFmpeg executable {value!r} was not found; use --ffmpeg"
            )
        resolved = Path(found).resolve(strict=True)
    if not resolved.is_file():
        raise ProbeError(f"FFmpeg executable is not a file: {resolved}")
    return resolved


def write_utf8_control(path: Path, value: str) -> None:
    encoded = value.encode("utf-8")
    if not encoded or len(encoded) > 32760 or b"\0" in encoded:
        raise ProbeError("FFmpeg path is empty or too long")
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.{os.getpid()}.{uuid.uuid4().hex}.tmp")
    try:
        with open(temporary, "xb") as file:
            file.write(encoded)
            file.flush()
            os.fsync(file.fileno())
        os.replace(temporary, path)
    finally:
        try:
            temporary.unlink()
        except FileNotFoundError:
            pass


def atomic_write_json(path: Path, payload: Mapping[str, Any]) -> None:
    """Atomically publish a JSON control/session file in its final directory."""

    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.{os.getpid()}.{uuid.uuid4().hex}.tmp")
    try:
        with open(temporary, "x", encoding="utf-8", newline="\n") as file:
            json.dump(dict(payload), file, indent=2, sort_keys=True)
            file.write("\n")
            file.flush()
            os.fsync(file.fileno())
        os.replace(temporary, path)
    finally:
        try:
            temporary.unlink()
        except FileNotFoundError:
            pass


def read_json_object(path: Path) -> dict[str, Any]:
    try:
        with open(path, "r", encoding="utf-8") as file:
            payload = json.load(file)
    except (OSError, json.JSONDecodeError) as error:
        raise ProbeError(f"Could not read {path}: {error}") from error
    if not isinstance(payload, dict):
        raise ProbeError(f"Expected a JSON object in {path}")
    return payload


def latest_jsonl_event(path: Path) -> dict[str, Any] | None:
    """Return the last complete JSON object, ignoring partial/malformed lines."""

    try:
        with open(path, "r", encoding="utf-8", errors="replace") as file:
            lines = file.readlines()
    except FileNotFoundError:
        return None
    except OSError as error:
        raise ProbeError(f"Could not read probe log {path}: {error}") from error

    for line in reversed(lines):
        try:
            payload = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(payload, dict):
            return payload
    return None


def jsonl_events_since(
    path: Path,
    offset: int = 0,
) -> tuple[list[dict[str, Any]], int]:
    """Read complete JSONL objects added at or after a byte offset."""

    try:
        with open(path, "rb") as file:
            file.seek(max(0, offset))
            data = file.read()
    except FileNotFoundError:
        return [], max(0, offset)
    except OSError as error:
        raise ProbeError(f"Could not read probe log {path}: {error}") from error

    complete_end = data.rfind(b"\n")
    if complete_end < 0:
        return [], max(0, offset)

    consumed = complete_end + 1
    events: list[dict[str, Any]] = []
    for raw_line in data[:consumed].splitlines():
        try:
            payload = json.loads(raw_line.decode("utf-8", errors="replace"))
        except json.JSONDecodeError:
            continue
        if isinstance(payload, dict):
            events.append(payload)
    return events, max(0, offset) + consumed


def log_size(path: Path) -> int:
    try:
        return path.stat().st_size
    except FileNotFoundError:
        return 0
    except OSError as error:
        raise ProbeError(f"Could not inspect probe log {path}: {error}") from error


def wait_for_probe_hook(
    api: "WindowsAPI",
    pid: int,
    dll: Path,
    path: Path,
    offset: int,
    timeout: float,
) -> dict[str, Any]:
    """Wait until the injected worker confirms that DXGI hooks are enabled."""

    cursor = offset
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        events, cursor = jsonl_events_since(path, cursor)
        for event in events:
            name = str(event.get("event", ""))
            if name == "hooked":
                return event
            if name in {"refused", "error"}:
                detail = event.get("message") or event.get("reason") or event
                raise ProbeError(f"Native capture probe failed: {detail}")

        if api.find_module(pid, exact_path=dll) is None:
            raise ProbeError(
                "The capture DLL unloaded before confirming that hooks were ready"
            )
        time.sleep(0.05)

    raise ProbeError(
        f"Timed out after {timeout:g}s waiting for the native 'hooked' handshake"
    )


def wait_for_probe_event(
    path: Path,
    offset: int,
    timeout: float,
    success_events: set[str],
    failure_events: set[str],
) -> dict[str, Any]:
    cursor = offset
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        events, cursor = jsonl_events_since(path, cursor)
        for event in events:
            name = str(event.get("event", ""))
            if name in success_events:
                return event
            if name in failure_events:
                detail = event.get("message") or event
                raise ProbeError(f"Native capture probe reported failure: {detail}")
        time.sleep(0.05)
    expected = ", ".join(sorted(success_events))
    raise ProbeError(
        f"Timed out after {timeout:g}s waiting for probe event: {expected}"
    )


def latest_probe_lifecycle_event(path: Path) -> dict[str, Any] | None:
    """Return the latest event that changes the native worker lifecycle."""

    events, _ = jsonl_events_since(path)
    lifecycle: dict[str, Any] | None = None
    for event in events:
        if str(event.get("event", "")) in {
            "loaded",
            "hooked",
            "stopping",
            "stopped",
            "refused",
            "error",
        }:
            lifecycle = event
    return lifecycle


def readiness_for_loaded_probe(
    api: "WindowsAPI",
    pid: int,
    dll: Path,
    path: Path,
    offset: int,
    timeout: float,
) -> dict[str, Any]:
    """Confirm that an already loaded probe is active or still starting."""

    lifecycle = latest_probe_lifecycle_event(path)
    lifecycle_name = (
        str(lifecycle.get("event", "")) if lifecycle is not None else ""
    )
    if lifecycle_name == "hooked":
        return lifecycle
    if lifecycle_name in {"stopping", "stopped"}:
        raise ProbeError(
            "The capture DLL is resident but its hooks were already disabled; "
            "restart Momentum before starting another session"
        )
    if lifecycle_name in {"refused", "error"}:
        detail = lifecycle.get("message") or lifecycle.get("reason") or lifecycle
        raise ProbeError(f"Resident capture probe is not active: {detail}")

    # Another controller may have observed the module between LoadLibrary and
    # the native worker handshake. Only a new event after our offset is valid.
    return wait_for_probe_hook(api, pid, dll, path, offset, timeout)


def default_dll_path() -> Path:
    repository = Path(__file__).resolve().parents[1]
    candidates = [
        repository / "native" / "capture_probe" / "build" / "x64" / DLL_NAME,
        repository / "native" / "capture_probe" / "build" / "Release" / DLL_NAME,
        repository / "native" / "capture_probe" / "build" / DLL_NAME,
        repository / "native" / "capture_probe" / "bin" / DLL_NAME,
        repository / "native" / "capture_probe" / DLL_NAME,
    ]
    return next((path for path in candidates if path.is_file()), candidates[0])


class MODULEENTRY32W(ctypes.Structure):
    _fields_ = [
        ("dwSize", wintypes.DWORD),
        ("th32ModuleID", wintypes.DWORD),
        ("th32ProcessID", wintypes.DWORD),
        ("GlblcntUsage", wintypes.DWORD),
        ("ProccntUsage", wintypes.DWORD),
        ("modBaseAddr", ctypes.POINTER(ctypes.c_ubyte)),
        ("modBaseSize", wintypes.DWORD),
        ("hModule", wintypes.HMODULE),
        ("szModule", wintypes.WCHAR * 256),
        ("szExePath", wintypes.WCHAR * 260),
    ]


class WindowsAPI:
    """Minimal Win32 surface used for architecture checks and DLL injection."""

    PROCESS_CREATE_THREAD = 0x0002
    PROCESS_VM_OPERATION = 0x0008
    PROCESS_VM_READ = 0x0010
    PROCESS_VM_WRITE = 0x0020
    PROCESS_QUERY_INFORMATION = 0x0400
    PROCESS_QUERY_LIMITED_INFORMATION = 0x1000

    TH32CS_SNAPMODULE = 0x00000008
    TH32CS_SNAPMODULE32 = 0x00000010
    ERROR_BAD_LENGTH = 24
    ERROR_PARTIAL_COPY = 299
    ERROR_NO_MORE_FILES = 18

    MEM_COMMIT = 0x1000
    MEM_RESERVE = 0x2000
    MEM_RELEASE = 0x8000
    PAGE_READWRITE = 0x04

    WAIT_OBJECT_0 = 0
    WAIT_TIMEOUT = 258
    WAIT_FAILED = 0xFFFFFFFF

    GET_MODULE_HANDLE_EX_FLAG_UNCHANGED_REFCOUNT = 0x00000002
    GET_MODULE_HANDLE_EX_FLAG_FROM_ADDRESS = 0x00000004
    IMAGE_FILE_MACHINE_UNKNOWN = 0

    def __init__(self) -> None:
        if os.name != "nt":
            raise ProbeError("capture_probe is supported only on Windows")
        if struct.calcsize("P") != 8:
            raise ProbeError("The controller must run under 64-bit Python")

        self.kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        self._bind_functions()

    def _bind_functions(self) -> None:
        k32 = self.kernel32

        k32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        k32.OpenProcess.restype = wintypes.HANDLE
        k32.CloseHandle.argtypes = [wintypes.HANDLE]
        k32.CloseHandle.restype = wintypes.BOOL

        k32.QueryFullProcessImageNameW.argtypes = [
            wintypes.HANDLE,
            wintypes.DWORD,
            wintypes.LPWSTR,
            ctypes.POINTER(wintypes.DWORD),
        ]
        k32.QueryFullProcessImageNameW.restype = wintypes.BOOL

        self.is_wow64_process2 = getattr(k32, "IsWow64Process2", None)
        if self.is_wow64_process2 is not None:
            self.is_wow64_process2.argtypes = [
                wintypes.HANDLE,
                ctypes.POINTER(wintypes.USHORT),
                ctypes.POINTER(wintypes.USHORT),
            ]
            self.is_wow64_process2.restype = wintypes.BOOL
        else:
            k32.IsWow64Process.argtypes = [
                wintypes.HANDLE,
                ctypes.POINTER(wintypes.BOOL),
            ]
            k32.IsWow64Process.restype = wintypes.BOOL

        k32.CreateToolhelp32Snapshot.argtypes = [wintypes.DWORD, wintypes.DWORD]
        k32.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
        k32.Module32FirstW.argtypes = [
            wintypes.HANDLE,
            ctypes.POINTER(MODULEENTRY32W),
        ]
        k32.Module32FirstW.restype = wintypes.BOOL
        k32.Module32NextW.argtypes = [
            wintypes.HANDLE,
            ctypes.POINTER(MODULEENTRY32W),
        ]
        k32.Module32NextW.restype = wintypes.BOOL

        k32.GetModuleHandleW.argtypes = [wintypes.LPCWSTR]
        k32.GetModuleHandleW.restype = wintypes.HMODULE
        k32.GetProcAddress.argtypes = [wintypes.HMODULE, ctypes.c_char_p]
        k32.GetProcAddress.restype = ctypes.c_void_p
        k32.GetModuleHandleExW.argtypes = [
            wintypes.DWORD,
            ctypes.c_void_p,
            ctypes.POINTER(wintypes.HMODULE),
        ]
        k32.GetModuleHandleExW.restype = wintypes.BOOL
        k32.GetModuleFileNameW.argtypes = [
            wintypes.HMODULE,
            wintypes.LPWSTR,
            wintypes.DWORD,
        ]
        k32.GetModuleFileNameW.restype = wintypes.DWORD

        k32.VirtualAllocEx.argtypes = [
            wintypes.HANDLE,
            ctypes.c_void_p,
            ctypes.c_size_t,
            wintypes.DWORD,
            wintypes.DWORD,
        ]
        k32.VirtualAllocEx.restype = ctypes.c_void_p
        k32.VirtualFreeEx.argtypes = [
            wintypes.HANDLE,
            ctypes.c_void_p,
            ctypes.c_size_t,
            wintypes.DWORD,
        ]
        k32.VirtualFreeEx.restype = wintypes.BOOL
        k32.WriteProcessMemory.argtypes = [
            wintypes.HANDLE,
            ctypes.c_void_p,
            ctypes.c_void_p,
            ctypes.c_size_t,
            ctypes.POINTER(ctypes.c_size_t),
        ]
        k32.WriteProcessMemory.restype = wintypes.BOOL
        k32.CreateRemoteThread.argtypes = [
            wintypes.HANDLE,
            ctypes.c_void_p,
            ctypes.c_size_t,
            ctypes.c_void_p,
            ctypes.c_void_p,
            wintypes.DWORD,
            ctypes.POINTER(wintypes.DWORD),
        ]
        k32.CreateRemoteThread.restype = wintypes.HANDLE
        k32.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
        k32.WaitForSingleObject.restype = wintypes.DWORD
        k32.GetExitCodeThread.argtypes = [
            wintypes.HANDLE,
            ctypes.POINTER(wintypes.DWORD),
        ]
        k32.GetExitCodeThread.restype = wintypes.BOOL

    @staticmethod
    def _handle_value(handle: Any) -> int:
        return int(ctypes.cast(handle, ctypes.c_void_p).value or 0)

    @staticmethod
    def _pointer_value(pointer: Any) -> int:
        return int(ctypes.cast(pointer, ctypes.c_void_p).value or 0)

    @staticmethod
    def _last_error(action: str) -> ProbeError:
        code = ctypes.get_last_error()
        return ProbeError(f"{action} failed: {ctypes.WinError(code)}")

    def _open_process(self, pid: int, access: int) -> wintypes.HANDLE:
        handle = self.kernel32.OpenProcess(access, False, positive_pid(pid))
        if not handle:
            raise self._last_error(f"OpenProcess({pid})")
        return handle

    def _process_image(self, process_handle: wintypes.HANDLE) -> str:
        capacity = 32768
        buffer = ctypes.create_unicode_buffer(capacity)
        size = wintypes.DWORD(capacity)
        if not self.kernel32.QueryFullProcessImageNameW(
            process_handle, 0, buffer, ctypes.byref(size)
        ):
            raise self._last_error("QueryFullProcessImageNameW")
        return buffer.value[: size.value]

    def _handle_is_x64(self, process_handle: wintypes.HANDLE) -> bool:
        if self.is_wow64_process2 is not None:
            process_machine = wintypes.USHORT()
            native_machine = wintypes.USHORT()
            if not self.is_wow64_process2(
                process_handle,
                ctypes.byref(process_machine),
                ctypes.byref(native_machine),
            ):
                raise self._last_error("IsWow64Process2")
            return (
                process_machine.value == self.IMAGE_FILE_MACHINE_UNKNOWN
                and native_machine.value == IMAGE_FILE_MACHINE_AMD64
            )

        wow64 = wintypes.BOOL()
        if not self.kernel32.IsWow64Process(process_handle, ctypes.byref(wow64)):
            raise self._last_error("IsWow64Process")
        # This controller is already required to be native x64.
        return not bool(wow64.value)

    def is_process_x64(self, pid: int) -> bool:
        handle = self._open_process(pid, self.PROCESS_QUERY_LIMITED_INFORMATION)
        try:
            return self._handle_is_x64(handle)
        finally:
            self.kernel32.CloseHandle(handle)

    def list_modules(self, pid: int) -> list[ModuleInfo]:
        flags = self.TH32CS_SNAPMODULE | self.TH32CS_SNAPMODULE32
        invalid_handle = ctypes.c_void_p(-1).value

        retryable_errors = {self.ERROR_BAD_LENGTH, self.ERROR_PARTIAL_COPY}
        for attempt in range(10):
            snapshot = self.kernel32.CreateToolhelp32Snapshot(flags, positive_pid(pid))
            if self._handle_value(snapshot) != invalid_handle:
                break
            if ctypes.get_last_error() not in retryable_errors or attempt == 9:
                raise self._last_error(f"CreateToolhelp32Snapshot({pid})")
            time.sleep(0.02)
        else:  # pragma: no cover - loop always breaks or raises
            raise ProbeError("Could not enumerate remote modules")

        modules: list[ModuleInfo] = []
        try:
            entry = MODULEENTRY32W()
            entry.dwSize = ctypes.sizeof(MODULEENTRY32W)
            if not self.kernel32.Module32FirstW(snapshot, ctypes.byref(entry)):
                error = ctypes.get_last_error()
                if error == self.ERROR_NO_MORE_FILES:
                    return []
                raise self._last_error("Module32FirstW")

            while True:
                modules.append(
                    ModuleInfo(
                        name=entry.szModule,
                        path=entry.szExePath,
                        base_address=self._pointer_value(entry.modBaseAddr),
                        size=int(entry.modBaseSize),
                    )
                )
                entry.dwSize = ctypes.sizeof(MODULEENTRY32W)
                if not self.kernel32.Module32NextW(snapshot, ctypes.byref(entry)):
                    error = ctypes.get_last_error()
                    if error != self.ERROR_NO_MORE_FILES:
                        raise self._last_error("Module32NextW")
                    break
        finally:
            self.kernel32.CloseHandle(snapshot)
        return modules

    def find_module(
        self,
        pid: int,
        *,
        exact_path: str | os.PathLike[str] | None = None,
        name: str | None = None,
    ) -> ModuleInfo | None:
        expected_path = normalized_path(exact_path) if exact_path is not None else None
        expected_name = name.casefold() if name is not None else None
        for module in self.list_modules(pid):
            if expected_path is not None and normalized_path(module.path) == expected_path:
                return module
            if expected_name is not None and module.name.casefold() == expected_name:
                return module
        return None

    def _remote_load_library_address(
        self,
        pid: int,
        modules: Sequence[ModuleInfo],
    ) -> int:
        remote_kernel32 = next(
            (module for module in modules if module.name.casefold() == "kernel32.dll"),
            None,
        )
        if remote_kernel32 is None:
            raise ProbeError("Remote kernel32.dll was not found via Toolhelp")

        local_kernel32 = self.kernel32.GetModuleHandleW("kernel32.dll")
        if not local_kernel32:
            raise self._last_error("GetModuleHandleW(kernel32.dll)")
        load_library = self.kernel32.GetProcAddress(local_kernel32, b"LoadLibraryW")
        if not load_library:
            raise self._last_error("GetProcAddress(LoadLibraryW)")

        # GetProcAddress can resolve a forwarded kernel32 export into KernelBase.
        # Find the module that really owns the local address, then relocate its
        # RVA against the matching module in the target process.
        local_owner = wintypes.HMODULE()
        flags = (
            self.GET_MODULE_HANDLE_EX_FLAG_FROM_ADDRESS
            | self.GET_MODULE_HANDLE_EX_FLAG_UNCHANGED_REFCOUNT
        )
        if not self.kernel32.GetModuleHandleExW(
            flags, load_library, ctypes.byref(local_owner)
        ):
            raise self._last_error("GetModuleHandleExW(LoadLibraryW)")

        owner_path_buffer = ctypes.create_unicode_buffer(32768)
        length = self.kernel32.GetModuleFileNameW(
            local_owner, owner_path_buffer, len(owner_path_buffer)
        )
        if not length:
            raise self._last_error("GetModuleFileNameW(LoadLibraryW owner)")
        owner_name = PureWindowsPath(owner_path_buffer.value[:length]).name.casefold()

        remote_owner = next(
            (module for module in modules if module.name.casefold() == owner_name),
            None,
        )
        if remote_owner is None:
            raise ProbeError(
                f"Remote {owner_name} was not found while relocating LoadLibraryW"
            )

        return relocate_remote_address(
            self._pointer_value(load_library),
            self._handle_value(local_owner),
            remote_owner.base_address,
            remote_owner.size,
        )

    def inject_library(
        self,
        pid: int,
        dll_path: Path,
        expected_executable: Path,
        timeout: float,
    ) -> tuple[ModuleInfo, bool]:
        """Load a DLL remotely and verify its exact path in the module snapshot."""

        access = (
            self.PROCESS_CREATE_THREAD
            | self.PROCESS_QUERY_INFORMATION
            | self.PROCESS_VM_OPERATION
            | self.PROCESS_VM_WRITE
            | self.PROCESS_VM_READ
        )
        process = self._open_process(pid, access)
        remote_memory: int | None = None
        remote_thread: wintypes.HANDLE | None = None
        thread_completed = False

        try:
            actual_executable = canonical_existing_file(self._process_image(process))
            if not paths_equal(actual_executable, expected_executable):
                raise ProbeError(
                    "Target executable changed before injection; refusing to continue"
                )
            if not is_expected_momentum_path(actual_executable):
                raise ProbeError("Open process is not the verified Momentum executable")
            require_x64_pe(actual_executable, "momentum.exe")
            if not self._handle_is_x64(process):
                raise ProbeError("Open Momentum process is not native x64")

            modules = self.list_modules(pid)
            existing = next(
                (
                    module
                    for module in modules
                    if normalized_path(module.path) == normalized_path(dll_path)
                ),
                None,
            )
            if existing is not None:
                return existing, False

            conflicting = next(
                (
                    module
                    for module in modules
                    if module.name.casefold() == dll_path.name.casefold()
                ),
                None,
            )
            if conflicting is not None:
                raise ProbeError(
                    f"{DLL_NAME} is already loaded from a different path: "
                    f"{conflicting.path}"
                )

            remote_load_library = self._remote_load_library_address(pid, modules)
            encoded_path = str(dll_path).encode("utf-16-le") + b"\0\0"
            remote_memory = self._pointer_value(
                self.kernel32.VirtualAllocEx(
                    process,
                    None,
                    len(encoded_path),
                    self.MEM_COMMIT | self.MEM_RESERVE,
                    self.PAGE_READWRITE,
                )
            )
            if not remote_memory:
                raise self._last_error("VirtualAllocEx")

            local_buffer = ctypes.create_string_buffer(encoded_path)
            bytes_written = ctypes.c_size_t()
            if not self.kernel32.WriteProcessMemory(
                process,
                ctypes.c_void_p(remote_memory),
                local_buffer,
                len(encoded_path),
                ctypes.byref(bytes_written),
            ):
                raise self._last_error("WriteProcessMemory")
            if bytes_written.value != len(encoded_path):
                raise ProbeError(
                    f"WriteProcessMemory wrote {bytes_written.value} of "
                    f"{len(encoded_path)} bytes"
                )

            thread_id = wintypes.DWORD()
            remote_thread = self.kernel32.CreateRemoteThread(
                process,
                None,
                0,
                ctypes.c_void_p(remote_load_library),
                ctypes.c_void_p(remote_memory),
                0,
                ctypes.byref(thread_id),
            )
            if not remote_thread:
                raise self._last_error("CreateRemoteThread")

            wait_result = self.kernel32.WaitForSingleObject(
                remote_thread, max(1, int(timeout * 1000))
            )
            if wait_result == self.WAIT_TIMEOUT:
                # The remote thread may still be reading this allocation.  It is
                # deliberately left allocated rather than risking a remote UAF.
                remote_memory = None
                raise ProbeError("Timed out waiting for remote LoadLibraryW")
            if wait_result == self.WAIT_FAILED:
                raise self._last_error("WaitForSingleObject")
            if wait_result != self.WAIT_OBJECT_0:
                raise ProbeError(f"Unexpected remote-thread wait result: {wait_result}")
            thread_completed = True

            exit_code = wintypes.DWORD()
            if not self.kernel32.GetExitCodeThread(
                remote_thread, ctypes.byref(exit_code)
            ):
                raise self._last_error("GetExitCodeThread")
            # The API exposes only a DWORD exit code, which truncates an x64
            # HMODULE.  Do not interpret it as a pointer; the exact-path
            # Toolhelp verification below is the authoritative result.
        finally:
            if (
                remote_memory is not None
                and (remote_thread is None or thread_completed)
            ):
                self.kernel32.VirtualFreeEx(
                    process,
                    ctypes.c_void_p(remote_memory),
                    0,
                    self.MEM_RELEASE,
                )
            if remote_thread:
                self.kernel32.CloseHandle(remote_thread)
            self.kernel32.CloseHandle(process)

        deadline = time.monotonic() + timeout
        while True:
            loaded = self.find_module(pid, exact_path=dll_path)
            if loaded is not None:
                return loaded, True
            if time.monotonic() >= deadline:
                break
            time.sleep(0.05)
        raise ProbeError(
            f"LoadLibraryW completed, but {dll_path} was not found in the "
            "remote Toolhelp module list"
        )


def load_psutil():
    try:
        import psutil
    except ImportError as error:
        raise ProbeError("psutil is required; install the project requirements") from error
    return psutil


def process_records() -> list[ProcessRecord]:
    psutil = load_psutil()
    records: list[ProcessRecord] = []
    for process in psutil.process_iter(["pid", "name", "exe", "cmdline", "create_time"]):
        try:
            info = process.info
            name = str(info.get("name") or "")
            if name.casefold() != "momentum.exe":
                continue
            raw_cmdline = info.get("cmdline") or []
            if isinstance(raw_cmdline, str):
                raw_cmdline = [raw_cmdline]
            records.append(
                ProcessRecord(
                    pid=int(info["pid"]),
                    name=name,
                    exe=str(info.get("exe") or ""),
                    cmdline=tuple(str(item) for item in raw_cmdline),
                    create_time=(
                        float(info["create_time"])
                        if info.get("create_time") is not None
                        else None
                    ),
                )
            )
        except (psutil.NoSuchProcess, psutil.AccessDenied, KeyError, ValueError):
            continue
    return records


def discover_assessments(api: WindowsAPI) -> list[TargetAssessment]:
    assessments: list[TargetAssessment] = []
    for process in process_records():
        try:
            process_x64: bool | None = api.is_process_x64(process.pid)
        except ProbeError:
            process_x64 = None
        assessments.append(assess_process(process, process_x64))
    return assessments


def select_eligible_target(
    assessments: Sequence[TargetAssessment],
    pid: int | None,
) -> TargetAssessment:
    selected = [
        assessment
        for assessment in assessments
        if pid is None or assessment.process.pid == pid
    ]
    if not selected:
        if pid is None:
            raise ProbeError("No running momentum.exe process was found")
        raise ProbeError(f"PID {pid} is not a running momentum.exe process")

    if pid is None:
        eligible = [assessment for assessment in selected if assessment.eligible]
        if len(eligible) > 1:
            pids = ", ".join(str(item.process.pid) for item in eligible)
            raise ProbeError(f"Multiple eligible Momentum processes found ({pids}); use --pid")
        if len(eligible) == 1:
            return eligible[0]
        details = "; ".join(
            f"PID {item.process.pid}: {', '.join(item.reasons)}" for item in selected
        )
        raise ProbeError(f"No eligible Momentum process: {details}")

    assessment = selected[0]
    if not assessment.eligible:
        raise ProbeError(
            f"PID {assessment.process.pid} is not eligible: "
            + "; ".join(assessment.reasons)
        )
    return assessment


def clear_stale_requests(root: Path, pid: int) -> None:
    for path in (
        snapshot_request_path(root, pid),
        capture_start_request_path(root, pid),
        capture_config_path(root, pid),
        capture_ffmpeg_path(root, pid),
        capture_output_path(root, pid),
        capture_stop_request_path(root, pid),
        pair_request_path(root, pid),
        stop_request_path(root, pid),
    ):
        try:
            path.unlink()
        except FileNotFoundError:
            pass
        except OSError as error:
            raise ProbeError(f"Could not remove stale request {path}: {error}") from error


def session_identity_matches(
    session: Mapping[str, Any],
    target: TargetAssessment,
) -> bool:
    try:
        if int(session["pid"]) != target.process.pid:
            return False
        if not paths_equal(str(session["exe"]), str(target.canonical_exe)):
            return False
        recorded_create_time = session.get("process_create_time")
        actual_create_time = target.process.create_time
        if recorded_create_time is None or actual_create_time is None:
            return recorded_create_time is actual_create_time
        return abs(float(recorded_create_time) - float(actual_create_time)) < 0.001
    except (KeyError, TypeError, ValueError):
        return False


def resolve_session(
    root: Path,
    pid: int | None,
    live_assessments: Sequence[TargetAssessment] | None = None,
) -> tuple[int, dict[str, Any]]:
    if pid is not None:
        path = session_path(root, pid)
        if not path.is_file():
            raise ProbeError(f"No capture session exists for PID {pid}")
        return pid, read_json_object(path)

    candidates: list[tuple[int, Path]] = []
    if root.is_dir():
        for path in root.glob("session_*.json"):
            stem_pid = path.stem.removeprefix("session_")
            if stem_pid.isdigit() and int(stem_pid) > 0:
                candidates.append((int(stem_pid), path))
    if not candidates:
        raise ProbeError("No capture sessions exist; run inject first")
    if live_assessments is not None:
        live_candidates: list[tuple[int, dict[str, Any]]] = []
        assessments_by_pid = {
            assessment.process.pid: assessment
            for assessment in live_assessments
            if assessment.eligible
        }
        for candidate_pid, candidate_path in candidates:
            target = assessments_by_pid.get(candidate_pid)
            if target is None:
                continue
            try:
                candidate_session = read_json_object(candidate_path)
            except ProbeError:
                continue
            if session_identity_matches(candidate_session, target):
                live_candidates.append((candidate_pid, candidate_session))
        if len(live_candidates) == 1:
            return live_candidates[0]
        if len(live_candidates) > 1:
            live_pids = ", ".join(
                str(item[0]) for item in sorted(live_candidates)
            )
            raise ProbeError(
                f"Multiple live capture sessions exist ({live_pids}); use --pid"
            )
    if len(candidates) > 1:
        active_candidates: list[tuple[int, Path, dict[str, Any]]] = []
        for candidate_pid, candidate_path in candidates:
            try:
                candidate_session = read_json_object(candidate_path)
            except ProbeError:
                continue
            if str(candidate_session.get("state", "")) in {
                "injecting",
                "hooked",
                "injected",
                "stop_requested",
            }:
                active_candidates.append(
                    (candidate_pid, candidate_path, candidate_session)
                )
        if len(active_candidates) == 1:
            active_pid, _active_path, active_session = active_candidates[0]
            return active_pid, active_session

        pids = ", ".join(str(item[0]) for item in sorted(candidates))
        raise ProbeError(
            f"Multiple capture sessions exist ({pids}) and no unique active "
            "session can be inferred; use --pid"
        )
    resolved_pid, path = candidates[0]
    return resolved_pid, read_json_object(path)


def require_live_session(
    root: Path,
    pid: int | None,
    api: WindowsAPI,
    *,
    allow_recovery: bool = False,
) -> tuple[int, dict[str, Any], TargetAssessment, ModuleInfo]:
    assessments: Sequence[TargetAssessment] | None = None
    if pid is not None:
        resolved_pid, session = resolve_session(root, pid)
    else:
        assessments = discover_assessments(api)
        resolved_pid, session = resolve_session(root, pid, assessments)
    state = str(session.get("state", ""))
    active_states = {"hooked", "injected"}
    recovery_states = {
        "injecting",
        "error",
        "stop_requested",
        "stop_failed",
        "stopped",
    }
    if state not in active_states and not (
        allow_recovery and state in recovery_states
    ):
        if state in {"stopped", "stop_requested", "stop_failed"}:
            raise ProbeError(
                "The probe has already been stopped and its resident DLL cannot "
                "be rearmed; restart Momentum before starting another session"
            )
        raise ProbeError(
            f"Capture session for PID {resolved_pid} is not active "
            f"(state: {state or 'unknown'})"
        )

    if assessments is None:
        assessments = discover_assessments(api)
    target = select_eligible_target(assessments, resolved_pid)
    if not session_identity_matches(session, target):
        raise ProbeError(
            "Session identity does not match the live process (possible PID reuse)"
        )

    dll = session.get("dll")
    if not isinstance(dll, str) or not dll:
        raise ProbeError("Session does not contain a valid DLL path")
    module = api.find_module(resolved_pid, exact_path=dll)
    if module is None:
        raise ProbeError(f"{DLL_NAME} is not loaded in PID {resolved_pid}")
    return resolved_pid, session, target, module


def emit(payload: Any, json_output: bool, human_lines: Sequence[str]) -> None:
    if json_output:
        print(json.dumps(payload, indent=2, sort_keys=True))
    else:
        for line in human_lines:
            print(line)


def command_discover(args: argparse.Namespace, api: WindowsAPI, root: Path) -> int:
    del root
    assessments = discover_assessments(api)
    payload = [assessment.to_dict() for assessment in assessments]
    if not assessments:
        human = ["No running momentum.exe process found."]
    else:
        human = []
        for assessment in assessments:
            state = "ELIGIBLE" if assessment.eligible else "REFUSED"
            human.append(
                f"{state:8s} PID {assessment.process.pid}  "
                f"{assessment.canonical_exe or assessment.process.exe or '<unknown>'}"
            )
            for reason in assessment.reasons:
                human.append(f"           - {reason}")
    emit(payload, args.json, human)
    return 0


def command_inject(args: argparse.Namespace, api: WindowsAPI, root: Path) -> int:
    assessment = select_eligible_target(discover_assessments(api), args.pid)
    assert assessment.canonical_exe is not None
    target_executable = canonical_existing_file(assessment.canonical_exe)

    dll_candidate = args.dll if args.dll is not None else default_dll_path()
    dll = canonical_existing_file(dll_candidate)
    if dll.name.casefold() != DLL_NAME.casefold():
        raise ProbeError(f"Capture DLL must be named exactly {DLL_NAME}")
    require_x64_pe(dll, DLL_NAME)

    pid = assessment.process.pid
    root.mkdir(parents=True, exist_ok=True)
    native_log = log_path(root, pid)
    log_offset = log_size(native_log)
    target_session_path = session_path(root, pid)
    previous_session: dict[str, Any] | None = None
    if target_session_path.is_file():
        try:
            candidate_session = read_json_object(target_session_path)
        except ProbeError:
            candidate_session = {}
        if session_identity_matches(candidate_session, assessment):
            previous_session = candidate_session

    session: dict[str, Any] = {
        "schema_version": 1,
        "controller_version": CONTROLLER_VERSION,
        "state": "injecting",
        "pid": pid,
        "process_create_time": assessment.process.create_time,
        "exe": str(target_executable),
        "dll": str(dll),
        "insecure_verified": True,
        "started_at": utc_now(),
        "log": str(native_log),
        "snapshot_request": str(snapshot_request_path(root, pid)),
        "capture_start_request": str(capture_start_request_path(root, pid)),
        "capture_config": str(capture_config_path(root, pid)),
        "capture_ffmpeg": str(capture_ffmpeg_path(root, pid)),
        "capture_output": str(capture_output_path(root, pid)),
        "capture_stop_request": str(capture_stop_request_path(root, pid)),
        "pair_request": str(pair_request_path(root, pid)),
        "stop_request": str(stop_request_path(root, pid)),
    }

    try:
        existing_module = api.find_module(pid, exact_path=dll)
        if existing_module is not None:
            previous_state = (
                str(previous_session.get("state", ""))
                if previous_session is not None
                else ""
            )
            if previous_state in {"stop_requested", "stop_failed", "stopped"}:
                raise ProbeError(
                    "A stop is pending or this resident probe was already "
                    "stopped; restart Momentum before starting another session"
                )

            ready_event = readiness_for_loaded_probe(
                api,
                pid,
                dll,
                native_log,
                log_offset,
                args.timeout,
            )
            module = existing_module
            newly_injected = False
            if previous_session is not None:
                session = dict(previous_session)
        else:
            clear_stale_requests(root, pid)
            atomic_write_json(target_session_path, session)
            module, newly_injected = api.inject_library(
                pid,
                dll,
                target_executable,
                args.timeout,
            )
            if newly_injected:
                ready_event = wait_for_probe_hook(
                    api,
                    pid,
                    dll,
                    native_log,
                    log_offset,
                    args.timeout,
                )
            else:
                # A concurrent controller loaded the exact DLL after the
                # preflight snapshot. Never infer readiness from module
                # presence alone.
                ready_event = readiness_for_loaded_probe(
                    api,
                    pid,
                    dll,
                    native_log,
                    log_offset,
                    args.timeout,
                )
        if ready_event.get("present1_hooked") is not True:
            raise ProbeError(
                "Native readiness did not confirm the required Present1 hook; "
                "cadence results would be inconclusive"
            )
    except Exception as error:
        # Preserve a trustworthy stopped/pending session rather than erasing
        # its lifecycle during an accidental reinjection attempt.
        if previous_session is None or str(previous_session.get("state", "")) not in {
            "stop_requested",
            "stop_failed",
            "stopped",
        }:
            session.update(
                {
                    "state": "error",
                    "error": str(error),
                    "updated_at": utc_now(),
                }
            )
            atomic_write_json(target_session_path, session)
        raise

    session.update(
        {
            "state": "hooked",
            "newly_injected": newly_injected,
            "module": module.to_dict(),
            "ready_event": ready_event,
            "updated_at": utc_now(),
        }
    )
    atomic_write_json(target_session_path, session)
    payload = {
        "pid": pid,
        "state": "hooked",
        "newly_injected": newly_injected,
        "module": module.to_dict(),
        "ready_event": ready_event,
        "log": str(native_log),
    }
    emit(
        payload,
        args.json,
        [
            f"{'Injected' if newly_injected else 'Already loaded'} {DLL_NAME} "
            f"in Momentum PID {pid}.",
            "Native Present and Present1 hooks are ready.",
            f"Verified module: {module.path}",
            f"Probe log: {native_log}",
        ],
    )
    return 0


def command_status(args: argparse.Namespace, api: WindowsAPI, root: Path) -> int:
    assessments = discover_assessments(api)
    pid, session = resolve_session(root, args.pid, assessments)
    native_log = log_path(root, pid)
    latest_event = latest_jsonl_event(native_log)
    lifecycle_event = latest_probe_lifecycle_event(native_log)

    process_match = False
    target_reasons: list[str] = []
    try:
        matching = next(
            (item for item in assessments if item.process.pid == pid),
            None,
        )
        if matching is not None:
            process_match = session_identity_matches(session, matching)
            target_reasons = list(matching.reasons)
    except ProbeError as error:
        target_reasons = [str(error)]

    module: ModuleInfo | None = None
    module_check_error: str | None = None
    if process_match and isinstance(session.get("dll"), str):
        try:
            module = api.find_module(pid, exact_path=session["dll"])
        except ProbeError as error:
            module_check_error = str(error)
            target_reasons.append(module_check_error)

    inferred_state = session.get("state", "unknown")
    if module_check_error is not None:
        inferred_state = "module_status_unknown"
    elif (
        process_match
        and module is None
        and inferred_state in {"injected", "hooked"}
    ):
        inferred_state = "unloaded"
    elif not process_match:
        inferred_state = "process_not_running"
    elif (
        lifecycle_event is not None
        and lifecycle_event.get("event") == "stopped"
        and lifecycle_event.get("hooks_disabled") is True
    ):
        inferred_state = "stopped"
    elif (
        module is not None
        and lifecycle_event is not None
        and lifecycle_event.get("event") == "hooked"
    ):
        inferred_state = "hooked"
    elif (
        lifecycle_event is not None
        and lifecycle_event.get("event") == "stopping"
    ):
        inferred_state = "stopping"

    payload = {
        "pid": pid,
        "state": inferred_state,
        "process_identity_matches": process_match,
        "module_loaded": module is not None,
        "module": module.to_dict() if module is not None else None,
        "latest_event": latest_event,
        "lifecycle_event": lifecycle_event,
        "log": str(native_log),
        "diagnostics": target_reasons,
        "session": session,
    }
    human = [
        f"Momentum PID: {pid}",
        f"State: {inferred_state}",
        f"Process identity: {'verified' if process_match else 'not running/mismatch'}",
        f"DLL loaded: {'yes' if module is not None else 'no'}",
        f"Log: {native_log}",
    ]
    if latest_event is not None:
        human.append("Latest event: " + json.dumps(latest_event, sort_keys=True))
    if lifecycle_event is not None and lifecycle_event != latest_event:
        human.append(
            "Lifecycle: " + json.dumps(lifecycle_event, sort_keys=True)
        )
    for reason in target_reasons:
        human.append(f"Diagnostic: {reason}")
    emit(payload, args.json, human)
    return 0


def command_snapshot(args: argparse.Namespace, api: WindowsAPI, root: Path) -> int:
    pid, session, _target, _module = require_live_session(root, args.pid, api)
    request = {
        "schema_version": 1,
        "command": "snapshot",
        "pid": pid,
        "request_id": uuid.uuid4().hex,
        "requested_at": utc_now(),
    }
    path = snapshot_request_path(root, pid)
    native_log = log_path(root, pid)
    log_offset = log_size(native_log)
    atomic_write_json(path, request)
    try:
        event = wait_for_probe_event(
            native_log,
            log_offset,
            args.timeout,
            success_events={"snapshot_saved"},
            failure_events={"snapshot_failed", "error", "stopping", "stopped"},
        )
    except Exception as error:
        session.update(
            {
                "last_snapshot_state": "error",
                "last_snapshot_request_id": request["request_id"],
                "last_snapshot_error": str(error),
                "updated_at": utc_now(),
            }
        )
        atomic_write_json(session_path(root, pid), session)
        raise

    saved_path = event.get("path")
    session.update(
        {
            "last_snapshot_state": "saved",
            "last_snapshot_request_id": request["request_id"],
            "last_snapshot": saved_path,
            "updated_at": utc_now(),
        }
    )
    atomic_write_json(session_path(root, pid), session)
    emit(
        {
            "pid": pid,
            "state": "snapshot_saved",
            "request": str(path),
            "snapshot": saved_path,
            "event": event,
            **request,
        },
        args.json,
        [
            f"Snapshot saved for Momentum PID {pid}.",
            f"Image: {saved_path or '<path unavailable>'}",
        ],
    )
    return 0


def command_capture_start(
    args: argparse.Namespace, api: WindowsAPI, root: Path
) -> int:
    pid, session, _target, _module = require_live_session(root, args.pid, api)
    request = {
        "schema_version": 1,
        "command": "capture_start",
        "mode": "gpu_accumulation",
        "source_fps": args.source_fps,
        "output_fps": args.output_fps,
        "exposure": args.exposure,
        "encoder": args.encoder,
        "pid": pid,
        "request_id": uuid.uuid4().hex,
        "requested_at": utc_now(),
    }
    path = capture_start_request_path(root, pid)
    native_log = log_path(root, pid)
    log_offset = log_size(native_log)
    ffmpeg = resolve_ffmpeg(args.ffmpeg)
    output_directory = (
        Path(args.output_dir).expanduser().resolve()
        if args.output_dir
        else root.resolve()
    )
    output_directory.mkdir(parents=True, exist_ok=True)
    if not output_directory.is_dir():
        raise ProbeError(f"Output directory is not a directory: {output_directory}")
    write_capture_config(
        capture_config_path(root, pid),
        args.source_fps,
        args.output_fps,
        args.exposure,
        args.encoder,
    )
    write_utf8_control(capture_ffmpeg_path(root, pid), str(ffmpeg))
    write_utf8_control(capture_output_path(root, pid), str(output_directory))
    atomic_write_json(path, request)
    event = wait_for_probe_event(
        native_log,
        log_offset,
        args.timeout,
        success_events={"capture_started"},
        failure_events={
            "capture_start_failed",
            "error",
            "stopping",
            "stopped",
        },
    )
    session.update(
        {
            "capture_state": "running",
            "capture_mode": "gpu_accumulation",
            "capture_clock": event.get("capture_clock", "present"),
            "engine_frame_hooked": bool(event.get("engine_frame_hooked", False)),
            "source_fps": args.source_fps,
            "output_fps": args.output_fps,
            "exposure": args.exposure,
            "encoder": args.encoder,
            "ffmpeg": str(ffmpeg),
            "output_directory": str(output_directory),
            "capture_request_id": request["request_id"],
            "updated_at": utc_now(),
        }
    )
    atomic_write_json(session_path(root, pid), session)
    emit(
        {"pid": pid, "state": "capture_started", "event": event, **request},
        args.json,
        [
            f"GPU capture started for Momentum PID {pid}.",
            "Capture clock: "
            + str(event.get("capture_clock", "present")).replace("_", " ")
            + ".",
            f"Play the replay with fps_max 0 and "
            f"host_framerate {args.source_fps}.",
            f"GPU sampling: {args.source_fps} -> {args.output_fps} FPS, "
            f"exposure {args.exposure:.3f}.",
        ],
    )
    return 0


def command_capture_stop(
    args: argparse.Namespace, api: WindowsAPI, root: Path
) -> int:
    pid, session, _target, _module = require_live_session(root, args.pid, api)
    request = {
        "schema_version": 1,
        "command": "capture_stop",
        "pid": pid,
        "request_id": uuid.uuid4().hex,
        "requested_at": utc_now(),
    }
    path = capture_stop_request_path(root, pid)
    native_log = log_path(root, pid)
    log_offset = log_size(native_log)
    atomic_write_json(path, request)
    event = wait_for_probe_event(
        native_log,
        log_offset,
        args.timeout,
        success_events={"capture_stopped"},
        failure_events={"error", "stopping", "stopped"},
    )
    session.update(
        {
            "capture_state": "stopped",
            "capture_stop_request_id": request["request_id"],
            "capture_result": event,
            "updated_at": utc_now(),
        }
    )
    atomic_write_json(session_path(root, pid), session)
    emit(
        {"pid": pid, "state": "capture_stopped", "event": event, **request},
        args.json,
        [
            f"GPU capture finalized for Momentum PID {pid}.",
            "Capture result: " + json.dumps(event, sort_keys=True),
        ],
    )
    return 0


def command_pair(args: argparse.Namespace, api: WindowsAPI, root: Path) -> int:
    pid, session, _target, _module = require_live_session(root, args.pid, api)
    request = {
        "schema_version": 1,
        "command": "pair",
        "pid": pid,
        "request_id": uuid.uuid4().hex,
        "requested_at": utc_now(),
    }
    path = pair_request_path(root, pid)
    native_log = log_path(root, pid)
    log_offset = log_size(native_log)
    atomic_write_json(path, request)
    event = wait_for_probe_event(
        native_log,
        log_offset,
        args.timeout,
        success_events={"pair_saved"},
        failure_events={"pair_failed", "error", "stopping", "stopped"},
    )
    emit(
        {"pid": pid, "state": "pair_saved", "event": event, **request},
        args.json,
        [
            f"Consecutive Present pair saved for Momentum PID {pid}.",
            f"First: {event.get('first', '<path unavailable>')}",
            f"Second: {event.get('second', '<path unavailable>')}",
        ],
    )
    return 0


def command_stop(args: argparse.Namespace, api: WindowsAPI, root: Path) -> int:
    pid, session, _target, _module = require_live_session(
        root,
        args.pid,
        api,
        allow_recovery=True,
    )
    native_log = log_path(root, pid)
    lifecycle = latest_probe_lifecycle_event(native_log)
    recorded_stop = session.get("stop_event")
    stopped_event: dict[str, Any] | None = None
    if lifecycle is not None and lifecycle.get("event") == "stopped":
        stopped_event = lifecycle
    elif (
        isinstance(recorded_stop, dict)
        and recorded_stop.get("event") == "stopped"
    ):
        stopped_event = recorded_stop

    if stopped_event is not None:
        if stopped_event.get("hooks_disabled") is not True:
            raise ProbeError(
                "The native probe stopped without confirming hook deactivation; "
                "close Momentum before continuing"
            )
        session.update(
            {
                "state": "stopped",
                "stop_event": stopped_event,
                "updated_at": utc_now(),
            }
        )
        atomic_write_json(session_path(root, pid), session)
        emit(
            {
                "pid": pid,
                "state": "stopped",
                "hooks_disabled": True,
                "dll_resident": True,
                "already_stopped": True,
                "event": stopped_event,
            },
            args.json,
            [
                f"Capture hooks are already disabled for Momentum PID {pid}.",
                f"{DLL_NAME} remains resident and inert until Momentum exits.",
                "Restart Momentum before starting another probe session.",
            ],
        )
        return 0

    if (
        lifecycle is not None
        and lifecycle.get("event") in {"refused", "error"}
        and lifecycle.get("stage") != "disable_hooks"
        and str(session.get("state", "")) == "error"
    ):
        raise ProbeError(
            "The native worker failed before readiness and is no longer "
            "available to acknowledge stop. Close Momentum to unload the "
            "resident probe DLL."
        )

    request = {
        "schema_version": 1,
        "command": "stop",
        "pid": pid,
        "request_id": uuid.uuid4().hex,
        "requested_at": utc_now(),
    }
    path = stop_request_path(root, pid)
    log_offset = log_size(native_log)
    atomic_write_json(path, request)
    session.update(
        {
            "state": "stop_requested",
            "stop_request_id": request["request_id"],
            "updated_at": utc_now(),
        }
    )
    atomic_write_json(session_path(root, pid), session)

    try:
        event = wait_for_probe_event(
            native_log,
            log_offset,
            args.timeout,
            success_events={"stopped"},
            failure_events={"error"},
        )
    except Exception as error:
        session.update(
            {
                "state": "stop_requested",
                "stop_request_id": request["request_id"],
                "stop_error": str(error),
                "updated_at": utc_now(),
            }
        )
        atomic_write_json(session_path(root, pid), session)
        raise

    hooks_disabled = event.get("hooks_disabled") is True
    if not hooks_disabled:
        session.update(
            {
                "state": "stop_failed",
                "stop_request_id": request["request_id"],
                "stop_event": event,
                "updated_at": utc_now(),
            }
        )
        atomic_write_json(session_path(root, pid), session)
        raise ProbeError(
            "The native probe acknowledged stop but could not confirm that "
            "all hooks were disabled; close Momentum before continuing"
        )

    session.update(
        {
            "state": "stopped",
            "stop_request_id": request["request_id"],
            "stop_event": event,
            "updated_at": utc_now(),
        }
    )
    atomic_write_json(session_path(root, pid), session)
    payload = {
        "pid": pid,
        "state": "stopped",
        "hooks_disabled": True,
        "dll_resident": True,
        "request": str(path),
        "event": event,
    }
    human = [
        f"Capture hooks disabled for Momentum PID {pid}.",
        f"{DLL_NAME} remains resident and inert until Momentum exits.",
        "Restart Momentum before starting another probe session.",
    ]
    emit(payload, args.json, human)
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description=(
            "Attach the SourceRenderFlow D3D11 probe to a verified, "
            "-insecure Momentum Mod Playtest process."
        )
    )
    subparsers = parser.add_subparsers(dest="command", required=True)

    discover = subparsers.add_parser("discover", help="list Momentum candidates")
    discover.add_argument("--json", action="store_true", help="emit JSON")
    discover.set_defaults(handler=command_discover)

    inject = subparsers.add_parser("inject", help="inject the capture probe DLL")
    inject.add_argument("--pid", type=positive_pid, help="target a specific PID")
    inject.add_argument(
        "--dll",
        type=Path,
        help=f"path to {DLL_NAME} (defaults to the native build output)",
    )
    inject.add_argument(
        "--timeout",
        type=positive_timeout,
        default=10.0,
        help="remote load and verification timeout in seconds (default: 10)",
    )
    inject.add_argument("--json", action="store_true", help="emit JSON")
    inject.set_defaults(handler=command_inject)

    status = subparsers.add_parser("status", help="show the current probe status")
    status.add_argument("--pid", type=positive_pid, help="capture session PID")
    status.add_argument("--json", action="store_true", help="emit JSON")
    status.set_defaults(handler=command_status)

    snapshot = subparsers.add_parser(
        "snapshot", help="request one diagnostic backbuffer snapshot"
    )
    snapshot.add_argument("--pid", type=positive_pid, help="capture session PID")
    snapshot.add_argument(
        "--timeout",
        type=positive_timeout,
        default=10.0,
        help="seconds to wait for native snapshot acknowledgement (default: 10)",
    )
    snapshot.add_argument("--json", action="store_true", help="emit JSON")
    snapshot.set_defaults(handler=command_snapshot)

    capture_start = subparsers.add_parser(
        "capture-start",
        help="arm independent GPU cadence discovery (does not write video yet)",
    )
    capture_start.add_argument("--pid", type=positive_pid, help="capture session PID")
    capture_start.add_argument(
        "--source-fps",
        type=positive_rate,
        default=3600,
        help="host_framerate/source sampling rate (default: 3600)",
    )
    capture_start.add_argument(
        "--output-fps",
        type=positive_rate,
        default=60,
        help="encoded output frame rate (default: 60)",
    )
    capture_start.add_argument(
        "--exposure",
        type=exposure_fraction,
        default=0.5,
        help="motion-blur shutter fraction in (0, 1] (default: 0.5)",
    )
    capture_start.add_argument(
        "--ffmpeg",
        default="ffmpeg",
        help="FFmpeg executable or absolute path (default: ffmpeg on PATH)",
    )
    capture_start.add_argument(
        "--output-dir",
        default="",
        help="video destination folder (default: probe data directory)",
    )
    capture_start.add_argument(
        "--encoder",
        choices=("dnxhr", "youtube"),
        default="dnxhr",
        help=(
            "DNxHR editing master or compatible YouTube MP4 "
            "(default: dnxhr)"
        ),
    )
    capture_start.add_argument(
        "--timeout",
        type=positive_timeout,
        default=10.0,
        help="seconds to wait for native acknowledgement (default: 10)",
    )
    capture_start.add_argument("--json", action="store_true", help="emit JSON")
    capture_start.set_defaults(handler=command_capture_start)

    capture_stop = subparsers.add_parser(
        "capture-stop", help="stop independent GPU cadence discovery"
    )
    capture_stop.add_argument("--pid", type=positive_pid, help="capture session PID")
    capture_stop.add_argument(
        "--timeout",
        type=positive_timeout,
        default=10.0,
        help="seconds to wait for native acknowledgement (default: 10)",
    )
    capture_stop.add_argument("--json", action="store_true", help="emit JSON")
    capture_stop.set_defaults(handler=command_capture_stop)

    pair = subparsers.add_parser(
        "pair", help="save two consecutive successful Present images"
    )
    pair.add_argument("--pid", type=positive_pid, help="capture session PID")
    pair.add_argument(
        "--timeout",
        type=positive_timeout,
        default=10.0,
        help="seconds to wait for both images (default: 10)",
    )
    pair.add_argument("--json", action="store_true", help="emit JSON")
    pair.set_defaults(handler=command_pair)

    stop = subparsers.add_parser(
        "stop",
        help="disable hooks; the DLL remains inert until Momentum exits",
    )
    stop.add_argument("--pid", type=positive_pid, help="capture session PID")
    stop.add_argument(
        "--timeout",
        type=positive_timeout,
        default=10.0,
        help="seconds to wait for native hook-disable acknowledgement (default: 10)",
    )
    stop.add_argument("--json", action="store_true", help="emit JSON")
    stop.set_defaults(handler=command_stop)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        api = WindowsAPI()
        root = probe_root()
        return int(args.handler(args, api, root))
    except (ProbeError, OSError) as error:
        print(f"capture_probe: {error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
