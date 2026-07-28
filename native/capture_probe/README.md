# D3D11 Capture Probe

This is a proof of concept for replacing Momentum's TGA output with direct
D3D11 backbuffer capture. It does not encode a movie yet.

The probe answers the first critical question: does Momentum call
`IDXGISwapChain::Present` once for every high-rate offline-rendered sample?
It hooks `Present`, `Present1`, and `ResizeBuffers`, records one statistics
event per second, and can save one diagnostic BMP from the selected
backbuffer.

`Present` and `Present1` are both mandatory. Injection is reported as ready
only after the native worker confirms that both hooks were installed.

## Safety

The controller and DLL both refuse to attach unless all of these are true:

- The target is a 64-bit PE executable named `momentum.exe`.
- Its canonical path ends in
  `Momentum Mod Playtest\bin\win64\momentum.exe`.
- Its command line contains the exact `-insecure` argument.

Use the probe only for offline demo rendering. Close Momentum and add
`-insecure` to its Steam launch options before testing. The controller has no
flag that bypasses these checks.

DLL injection can trigger antivirus heuristics. The implementation is
game-specific, contains no networking, and can only be armed through local
control files.

Run only one controller command at a time. If `inject` reports an error after
loading may have started, run `stop --pid <PID>` as a recovery attempt. Close
Momentum if stop cannot obtain the native acknowledgement.

## Build

Requirements:

- Visual Studio 2022 Build Tools or Visual Studio
- Desktop development with C++
- A Windows 10 or Windows 11 SDK

From the repository root:

```powershell
powershell.exe -NoProfile -ExecutionPolicy Bypass `
  -File .\native\capture_probe\build.ps1 -Configuration Release
```

Outputs:

```text
native\capture_probe\build\x64\SourceRenderFlowCapture.dll
native\capture_probe\build\x64\test-target\Momentum Mod Playtest\bin\win64\momentum.exe
```

MinHook is vendored under `third_party/minhook` under its own BSD license.
No SourceDemoRender application source is included.

## Safe synthetic test

The build includes a small D3D11 test host in a Momentum-shaped directory.
It allows the complete controller, injector, hook, log, acknowledged snapshot,
and hook-deactivation flow to be checked without touching the real game:

```powershell
$hostExe = Resolve-Path `
  '.\native\capture_probe\build\x64\test-target\Momentum Mod Playtest\bin\win64\momentum.exe'
$hostProcess = Start-Process -FilePath $hostExe `
  -ArgumentList '-insecure --frames 15000 --sleep-ms 1 --startup-delay-ms 3000' `
  -WindowStyle Hidden -PassThru

.\.venv\Scripts\python.exe .\tools\capture_probe.py inject --pid $hostProcess.Id
.\.venv\Scripts\python.exe .\tools\capture_probe.py status --pid $hostProcess.Id
.\.venv\Scripts\python.exe .\tools\capture_probe.py snapshot --pid $hostProcess.Id
.\.venv\Scripts\python.exe .\tools\capture_probe.py stop --pid $hostProcess.Id
Wait-Process -Id $hostProcess.Id
```

The `snapshot` command waits until the native probe reports
`snapshot_saved` or `snapshot_failed`, so let it finish before running
`stop`. The `stop` command waits for the native `stopped` acknowledgement and
disables the hooks. It deliberately leaves the DLL loaded but inert until the
test host exits.

## Momentum cadence test

1. Launch Momentum with `-insecure`.
2. Verify that the controller identifies exactly one eligible process:

   ```powershell
   .\.venv\Scripts\python.exe .\tools\capture_probe.py discover
   ```

3. Attach the probe. The command waits for the native `hooked`
   acknowledgement before returning:

   ```powershell
   .\.venv\Scripts\python.exe .\tools\capture_probe.py inject
   ```

4. Run `status` immediately before the movie and note the latest
   `total_presents` value:

   ```powershell
   .\.venv\Scripts\python.exe .\tools\capture_probe.py status
   ```

5. Run a short recording using the existing TGA command. For example:

   ```text
   sv_cheats 1;fps_max 0;host_framerate 3600;startmovie gpu_probe tga
   ```

6. Stop the movie, wait for the next one-second statistics event, then inspect
   the probe again:

   ```powershell
   .\.venv\Scripts\python.exe .\tools\capture_probe.py status
   ```

7. Disable the hooks:

   ```powershell
   .\.venv\Scripts\python.exe .\tools\capture_probe.py stop
   ```

   The command waits for the native `stopped` acknowledgement. The capture
   DLL remains resident but inert; it is not unloaded from the running
   Momentum process.

8. Close Momentum when the test is complete. Start a new Momentum process
   before another probe session. To return to normal play, relaunch Momentum
   without `-insecure`.

State and JSONL statistics are stored under:

```text
%LOCALAPPDATA%\SourceRenderFlow\capture_probe
```

Compare the `total_presents` increase during the recording with the number of
TGAs generated over the same interval. Menu frames before and after the movie
must be excluded from the comparison.

- If the counts match, `Present` is a suitable trigger for GPU accumulation.
- If `Present` runs only at display/output cadence, capture must instead be
  triggered from Momentum's movie-render or engine-frame path.

## Next step after a matching cadence

The production path will keep source samples on the game GPU instead of
performing this probe's synchronous readback:

1. Copy each selected backbuffer into a small, fixed-size GPU texture ring.
2. Accumulate the shutter-weighted samples with a compute or pixel shader.
3. Normalize one completed motion-blurred frame at the requested output rate
   (normally 60 FPS).
4. Hand only completed output frames to an encoder through a bounded shared
   texture/ring.

That removes per-sample TGA creation and keeps memory usage bounded. The
encoder can fall behind only by the fixed ring capacity; it cannot consume the
remaining disk space. This work starts only after the live cadence comparison
confirms whether `Present` is the correct sample boundary.

The `snapshot` command intentionally performs one synchronous GPU readback,
waits for native acknowledgement, and may pause a single frame. Normal
statistics collection performs no pixel readback and does not write per-frame
log entries.

Snapshot acknowledgements are serialized but do not yet carry request IDs. If
a snapshot times out, do not issue another snapshot in that Momentum process;
run `stop` and restart the game.

`stop` is intentionally one-way for the current process: it disables capture
callbacks and leaves the DLL resident and inert to avoid unloading code while
game threads may still be returning from a hook. Restart Momentum before
attaching the probe again.
## Independent GPU replay recording

The probe has an independent arm/disarm path. It does not invoke `startmovie`
and therefore does not create TGAs:

```powershell
.\.venv\Scripts\python.exe .\tools\capture_probe.py capture-start `
    --source-fps 3600 --output-fps 60 --exposure 0.5 --encoder dnxhr
# In Momentum, match host_framerate to --source-fps, then play the replay.
.\.venv\Scripts\python.exe .\tools\capture_probe.py capture-stop
```

The current build treats each successful `Present` as one source sample when
Momentum is running without `startmovie`. It reads the active flip-model
backbuffer using `GetCurrentBackBufferIndex`, blends the exposure samples in
linear light into an FP32 GPU texture, and reads back only completed output
frames. A bounded OS pipe applies backpressure while FFmpeg writes the selected
output under the requested output directory:

- `dnxhr`: DNxHR HQ, BT.709 YUV422 in MOV (default editing master)
- `youtube`: H.264 High at CRF 10, BT.709 YUV420 in MP4

The completed frame is converted to encoder-ready planar YUV by a GPU compute
shader. Buffered staging textures separate GPU copies from CPU readback, so
only one compact output frame crosses the pipe for every completed blur frame.

The capture dimensions match the live D3D11 backbuffer; use a 2560x1440 game
resolution for native 1440p. `capture-stop` closes FFmpeg input, waits for
finalization, and reports the video path and frame counts.

`source-fps` must currently be an exact multiple of `output-fps`. Exposure is
the shutter fraction in `(0, 1]`; `0.5` uses the final half of each output
frame's source samples. For 3600 to 60 FPS, this means 60 source samples per
output frame and 30 accumulated samples at 0.5 exposure.

SourceDemoRecorder was used as the architectural reference: deterministic
engine timing, linear-light high-precision GPU accumulation, and a separate
encoder. Its existing x64 `FilterTime` signature does not match the current
Momentum `engine.dll`, so the probe does not install that guessed engine hook.

If Momentum was running while the DLL was rebuilt, Windows may keep the normal
output DLL locked. Close Momentum and run:

```powershell
powershell -ExecutionPolicy Bypass -File .\native\capture_probe\build.ps1
```
