from contextlib import redirect_stderr
import io
import struct
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import patch
from pathlib import Path

from tools.capture_probe import (
    DLL_NAME,
    IMAGE_FILE_MACHINE_AMD64,
    PE32_PLUS_MAGIC,
    PEFormatError,
    ProbeError,
    ProcessRecord,
    assess_process,
    atomic_write_json,
    build_parser,
    command_inject,
    command_stop,
    capture_start_request_path,
    capture_config_path,
    capture_ffmpeg_path,
    capture_output_path,
    capture_stop_request_path,
    command_line_has_insecure,
    is_expected_momentum_path,
    jsonl_events_since,
    latest_jsonl_event,
    latest_probe_lifecycle_event,
    log_path,
    pair_request_path,
    probe_root,
    read_json_object,
    read_pe_info,
    relocate_remote_address,
    require_live_session,
    resolve_session,
    session_identity_matches,
    session_path,
    snapshot_request_path,
    stop_request_path,
    write_capture_config,
)


def write_test_pe(
    path: Path,
    *,
    machine: int = IMAGE_FILE_MACHINE_AMD64,
    optional_magic: int = PE32_PLUS_MAGIC,
) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = bytearray(0x200)
    payload[:2] = b"MZ"
    struct.pack_into("<I", payload, 0x3C, 0x80)
    payload[0x80:0x84] = b"PE\0\0"
    struct.pack_into("<H", payload, 0x84, machine)
    struct.pack_into("<H", payload, 0x98, optional_magic)
    path.write_bytes(payload)


class CaptureProbeParsingTests(unittest.TestCase):
    def test_insecure_must_be_an_exact_argument(self):
        self.assertTrue(command_line_has_insecure(("momentum.exe", "-InSeCuRe")))
        self.assertFalse(command_line_has_insecure(("momentum.exe", "+foo=-insecure")))
        self.assertFalse(command_line_has_insecure(("momentum.exe", "-insecure-mode")))
        self.assertFalse(command_line_has_insecure(("momentum.exe",)))

    def test_target_path_requires_exact_playtest_suffix(self):
        valid = (
            r"D:\Steam\steamapps\common\Momentum Mod Playtest"
            r"\bin\win64\momentum.exe"
        )
        self.assertTrue(is_expected_momentum_path(valid))
        self.assertTrue(is_expected_momentum_path(valid.upper()))
        self.assertFalse(
            is_expected_momentum_path(
                r"D:\Steam\Momentum Mod\bin\win64\momentum.exe"
            )
        )
        self.assertFalse(
            is_expected_momentum_path(
                r"D:\Momentum Mod Playtest\bin\win32\momentum.exe"
            )
        )
        self.assertFalse(
            is_expected_momentum_path(
                r"D:\Momentum Mod Playtest\bin\win64\not_momentum.exe"
            )
        )

    def test_pe_reader_accepts_only_amd64_pe32_plus(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            x64 = root / "x64.dll"
            x86 = root / "x86.dll"
            invalid = root / "invalid.dll"
            write_test_pe(x64)
            write_test_pe(x86, machine=0x014C, optional_magic=0x10B)
            invalid.write_bytes(b"not a PE")

            self.assertTrue(read_pe_info(x64).is_x64)
            self.assertFalse(read_pe_info(x86).is_x64)
            with self.assertRaises(PEFormatError):
                read_pe_info(invalid)

    def test_assessment_enforces_path_pe_architecture_and_insecure(self):
        with tempfile.TemporaryDirectory() as directory:
            executable = (
                Path(directory)
                / "Momentum Mod Playtest"
                / "bin"
                / "win64"
                / "momentum.exe"
            )
            write_test_pe(executable)
            process = ProcessRecord(
                pid=123,
                name="momentum.exe",
                exe=str(executable),
                cmdline=(str(executable), "-insecure"),
                create_time=42.5,
            )

            eligible = assess_process(process, process_x64=True)
            self.assertTrue(eligible.eligible, eligible.reasons)

            secure = assess_process(
                ProcessRecord(
                    pid=process.pid,
                    name=process.name,
                    exe=process.exe,
                    cmdline=(process.exe,),
                    create_time=process.create_time,
                ),
                process_x64=True,
            )
            self.assertFalse(secure.eligible)
            self.assertIn(
                "command line does not contain the exact -insecure argument",
                secure.reasons,
            )

            wrong_arch = assess_process(process, process_x64=False)
            self.assertFalse(wrong_arch.eligible)
            self.assertIn("live Momentum process is not x64", wrong_arch.reasons)

    def test_remote_address_relocation_checks_module_bounds(self):
        self.assertEqual(
            relocate_remote_address(
                local_address=0x10001234,
                local_module_base=0x10000000,
                remote_module_base=0x70000000,
                remote_module_size=0x2000,
            ),
            0x70001234,
        )
        with self.assertRaises(ProbeError):
            relocate_remote_address(
                local_address=0x10003000,
                local_module_base=0x10000000,
                remote_module_base=0x70000000,
                remote_module_size=0x2000,
            )

    def test_parser_exposes_no_insecure_bypass(self):
        parser = build_parser()
        args = parser.parse_args(["inject", "--pid", "123"])
        self.assertEqual(args.pid, 123)
        self.assertFalse(hasattr(args, "allow_secure"))
        self.assertFalse(hasattr(args, "force"))
        with redirect_stderr(io.StringIO()):
            with self.assertRaises(SystemExit):
                parser.parse_args(["inject", "--allow-secure"])

    def test_snapshot_parser_accepts_positive_timeout(self):
        parser = build_parser()
        args = parser.parse_args(
            ["snapshot", "--pid", "123", "--timeout", "2.5"]
        )
        self.assertEqual(args.pid, 123)
        self.assertEqual(args.timeout, 2.5)

        default_args = parser.parse_args(["snapshot", "--pid", "123"])
        self.assertEqual(default_args.timeout, 10.0)

        with redirect_stderr(io.StringIO()):
            with self.assertRaises(SystemExit):
                parser.parse_args(["snapshot", "--timeout", "0"])

    def test_capture_trace_commands_accept_pid_and_timeout(self):
        parser = build_parser()
        start = parser.parse_args(
            ["capture-start", "--pid", "123", "--timeout", "2.5"]
        )
        stop = parser.parse_args(
            ["capture-stop", "--pid", "123", "--timeout", "3"]
        )
        self.assertEqual(start.pid, 123)
        self.assertEqual(start.timeout, 2.5)
        self.assertEqual(stop.pid, 123)
        self.assertEqual(stop.timeout, 3.0)


class CaptureProbeFileContractTests(unittest.TestCase):
    def test_local_app_data_and_native_file_names(self):
        root = probe_root({"LOCALAPPDATA": r"C:\Users\Test\AppData\Local"})
        self.assertEqual(root.name, "capture_probe")
        self.assertEqual(root.parent.name, "SourceRenderFlow")
        self.assertEqual(session_path(root, 42).name, "session_42.json")
        self.assertEqual(log_path(root, 42).name, "capture_probe_42.jsonl")
        self.assertEqual(
            snapshot_request_path(root, 42).name,
            "snapshot_42.request",
        )
        self.assertEqual(stop_request_path(root, 42).name, "stop_42.request")
        self.assertEqual(
            capture_start_request_path(root, 42).name,
            "capture_start_42.request",
        )
        self.assertEqual(
            capture_config_path(root, 42).name,
            "capture_config_42.bin",
        )
        self.assertEqual(
            capture_ffmpeg_path(root, 42).name,
            "capture_ffmpeg_42.txt",
        )
        self.assertEqual(
            capture_output_path(root, 42).name,
            "capture_output_42.txt",
        )
        self.assertEqual(
            capture_stop_request_path(root, 42).name,
            "capture_stop_42.request",
        )
        self.assertEqual(pair_request_path(root, 42).name, "pair_42.request")
        with self.assertRaises(ProbeError):
            probe_root({})

    def test_atomic_json_and_latest_complete_jsonl_event(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            control = root / "snapshot_10.request"
            atomic_write_json(
                control,
                {"command": "snapshot", "pid": 10, "dll": DLL_NAME},
            )
            self.assertEqual(read_json_object(control)["command"], "snapshot")

            log = root / "capture_probe_10.jsonl"
            log.write_text(
                '{"event":"attached","count":1}\n'
                "not-json\n"
                '{"event":"present","count":2}\n'
                '{"event":"partial"',
                encoding="utf-8",
            )
            self.assertEqual(
                latest_jsonl_event(log),
                {"event": "present", "count": 2},
            )
            self.assertIsNone(latest_jsonl_event(root / "missing.jsonl"))

    def test_capture_config_binary_contract(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "capture.bin"
            write_capture_config(path, 3600, 60, 0.5)
            magic, version, source, output, exposure, encoder = struct.unpack(
                "<4sIIIfI", path.read_bytes()
            )
            self.assertEqual(
                (magic, version, source, output, encoder),
                (b"SRFC", 3, 3600, 60, 1),
            )
            self.assertAlmostEqual(exposure, 0.5)
            with self.assertRaisesRegex(ProbeError, "exact multiple"):
                write_capture_config(path, 1000, 60, 0.5)

    def test_jsonl_events_since_honors_offset_and_retains_partial_line(self):
        with tempfile.TemporaryDirectory() as directory:
            log = Path(directory) / "capture_probe_10.jsonl"
            old_line = b'{"event":"old"}\n'
            new_line = b'{"event":"hooked","ready":true}\n'
            partial = b'{"event":"stopped","hooks_disabled":true'
            log.write_bytes(old_line)
            offset = len(old_line)

            with open(log, "ab") as file:
                file.write(new_line)
                file.write(partial)

            events, cursor = jsonl_events_since(log, offset)
            self.assertEqual(
                events,
                [{"event": "hooked", "ready": True}],
            )
            self.assertEqual(cursor, offset + len(new_line))

            with open(log, "ab") as file:
                file.write(b',"dll_resident":true}\n')

            events, final_cursor = jsonl_events_since(log, cursor)
            self.assertEqual(
                events,
                [
                    {
                        "event": "stopped",
                        "hooks_disabled": True,
                        "dll_resident": True,
                    }
                ],
            )
            self.assertEqual(final_cursor, log.stat().st_size)

    def test_latest_probe_lifecycle_ignores_statistics(self):
        with tempfile.TemporaryDirectory() as directory:
            log = Path(directory) / "capture_probe_10.jsonl"
            log.write_text(
                '{"event":"loaded"}\n'
                '{"event":"hooked"}\n'
                '{"event":"stats","total_presents":100}\n'
                '{"event":"stopping"}\n'
                '{"event":"stats","total_presents":101}\n'
                '{"event":"stopped","hooks_disabled":true,'
                '"dll_resident":true}\n'
                '{"event":"stats","total_presents":101}\n',
                encoding="utf-8",
            )

            self.assertEqual(
                latest_probe_lifecycle_event(log),
                {
                    "event": "stopped",
                    "hooks_disabled": True,
                    "dll_resident": True,
                },
            )

    def test_resolve_session_prefers_one_active_over_historical_stopped(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            atomic_write_json(
                session_path(root, 10),
                {"pid": 10, "state": "stopped"},
            )
            atomic_write_json(
                session_path(root, 20),
                {"pid": 20, "state": "hooked", "marker": "active"},
            )
            atomic_write_json(
                session_path(root, 30),
                {"pid": 30, "state": "stopped"},
            )

            pid, session = resolve_session(root, None)
            self.assertEqual(pid, 20)
            self.assertEqual(session["marker"], "active")

    def test_session_identity_rejects_pid_reuse(self):
        target = ProcessRecord(
            pid=99,
            name="momentum.exe",
            exe=r"D:\Momentum Mod Playtest\bin\win64\momentum.exe",
            cmdline=("momentum.exe", "-insecure"),
            create_time=100.0,
        )
        assessment = assess_process(target, process_x64=False)
        # Identity matching is deliberately independent from eligibility so it
        # can also identify stopped/refused sessions in status output.
        session = {
            "pid": 99,
            "exe": target.exe,
            "process_create_time": 100.0,
        }
        assessment = type(assessment)(
            process=assessment.process,
            canonical_exe=target.exe,
            process_x64=True,
            pe_x64=True,
            insecure=True,
            reasons=(),
        )
        self.assertTrue(session_identity_matches(session, assessment))
        session["process_create_time"] = 101.0
        self.assertFalse(session_identity_matches(session, assessment))
        session["process_create_time"] = 100.0
        session["exe"] = r"D:\Other\momentum.exe"
        self.assertFalse(session_identity_matches(session, assessment))


class CaptureProbeLifecycleTests(unittest.TestCase):
    @staticmethod
    def make_eligible_assessment(
        root: Path,
        *,
        pid: int,
        create_time: float,
    ):
        executable = (
            root
            / "Momentum Mod Playtest"
            / "bin"
            / "win64"
            / "momentum.exe"
        )
        write_test_pe(executable)
        process = ProcessRecord(
            pid=pid,
            name="momentum.exe",
            exe=str(executable),
            cmdline=(str(executable), "-insecure"),
            create_time=create_time,
        )
        assessment = assess_process(process, process_x64=True)
        if not assessment.eligible:
            raise AssertionError(assessment.reasons)
        return assessment

    def test_require_live_session_rejects_stopped_resident_probe(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            atomic_write_json(
                session_path(root, 77),
                {
                    "schema_version": 1,
                    "pid": 77,
                    "state": "stopped",
                    "dll": str(root / DLL_NAME),
                },
            )

            with self.assertRaisesRegex(
                ProbeError,
                "already been stopped.*restart Momentum",
            ):
                require_live_session(root, 77, object())

    def test_require_live_session_allows_error_and_injecting_for_recovery(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            assessment = self.make_eligible_assessment(
                root,
                pid=78,
                create_time=78.5,
            )
            dll = root / DLL_NAME

            class ResidentAPI:
                def find_module(self, *_args, **_kwargs):
                    return object()

            for state in ("error", "injecting"):
                with self.subTest(state=state):
                    atomic_write_json(
                        session_path(root, 78),
                        {
                            "schema_version": 1,
                            "pid": 78,
                            "state": state,
                            "exe": str(assessment.canonical_exe),
                            "process_create_time": 78.5,
                            "dll": str(dll),
                        },
                    )
                    with patch(
                        "tools.capture_probe.discover_assessments",
                        return_value=[assessment],
                    ):
                        pid, session, _target, _module = require_live_session(
                            root,
                            78,
                            ResidentAPI(),
                            allow_recovery=True,
                        )
                    self.assertEqual(pid, 78)
                    self.assertEqual(session["state"], state)

    def test_inject_preserves_existing_stopped_session(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            assessment = self.make_eligible_assessment(
                root,
                pid=79,
                create_time=79.5,
            )
            dll = root / DLL_NAME
            write_test_pe(dll)
            stopped_session = {
                "schema_version": 1,
                "pid": 79,
                "state": "stopped",
                "exe": str(assessment.canonical_exe),
                "process_create_time": 79.5,
                "dll": str(dll),
                "stop_event": {
                    "event": "stopped",
                    "hooks_disabled": True,
                    "dll_resident": True,
                },
            }
            atomic_write_json(session_path(root, 79), stopped_session)

            class ExistingModuleAPI:
                def find_module(self, *_args, **_kwargs):
                    return object()

                def inject_library(self, *_args, **_kwargs):
                    raise AssertionError("stopped resident DLL must not be reinjected")

            args = SimpleNamespace(pid=79, dll=dll, timeout=1.0, json=True)
            with (
                patch(
                    "tools.capture_probe.discover_assessments",
                    return_value=[assessment],
                ),
                self.assertRaisesRegex(
                    ProbeError,
                    "stop is pending.*restart Momentum",
                ),
            ):
                command_inject(args, ExistingModuleAPI(), root)

            self.assertEqual(
                read_json_object(session_path(root, 79)),
                stopped_session,
            )

    def test_inject_rejects_readiness_without_present1_hook(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            assessment = self.make_eligible_assessment(
                root,
                pid=80,
                create_time=80.5,
            )
            dll = root / DLL_NAME
            write_test_pe(dll)

            class NewModuleAPI:
                def find_module(self, *_args, **_kwargs):
                    return None

                def inject_library(self, *_args, **_kwargs):
                    return object(), True

            args = SimpleNamespace(pid=80, dll=dll, timeout=1.0, json=True)
            with (
                patch(
                    "tools.capture_probe.discover_assessments",
                    return_value=[assessment],
                ),
                patch(
                    "tools.capture_probe.wait_for_probe_hook",
                    return_value={
                        "event": "hooked",
                        "present1_hooked": False,
                    },
                ),
                self.assertRaisesRegex(ProbeError, "required Present1 hook"),
            ):
                command_inject(args, NewModuleAPI(), root)

            failed_session = read_json_object(session_path(root, 80))
            self.assertEqual(failed_session["state"], "error")
            self.assertIn("Present1 hook", failed_session["error"])

    def test_stop_acknowledgement_keeps_module_resident(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            session = {
                "schema_version": 1,
                "pid": 88,
                "state": "hooked",
                "dll": str(root / DLL_NAME),
            }
            args = SimpleNamespace(pid=88, timeout=1.0, json=True)
            stopped_event = {
                "event": "stopped",
                "hooks_disabled": True,
                "dll_resident": True,
                "total_presents": 123,
            }

            class ResidentAPI:
                def find_module(self, *_args, **_kwargs):
                    raise AssertionError(
                        "stop must not poll for resident DLL unload"
                    )

            with (
                patch(
                    "tools.capture_probe.require_live_session",
                    return_value=(88, session, object(), object()),
                ) as require_session,
                patch(
                    "tools.capture_probe.wait_for_probe_event",
                    return_value=stopped_event,
                ) as wait_for_event,
                patch("tools.capture_probe.emit") as emit,
            ):
                self.assertEqual(command_stop(args, ResidentAPI(), root), 0)

            saved_session = read_json_object(session_path(root, 88))
            self.assertEqual(saved_session["state"], "stopped")
            self.assertEqual(saved_session["stop_event"], stopped_event)

            self.assertTrue(
                require_session.call_args.kwargs["allow_recovery"]
            )
            wait_for_event.assert_called_once()
            call = wait_for_event.call_args
            self.assertEqual(call.kwargs["success_events"], {"stopped"})
            self.assertEqual(call.kwargs["failure_events"], {"error"})

            payload = emit.call_args.args[0]
            self.assertEqual(payload["state"], "stopped")
            self.assertTrue(payload["hooks_disabled"])
            self.assertTrue(payload["dll_resident"])


if __name__ == "__main__":
    unittest.main()
