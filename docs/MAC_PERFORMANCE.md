# macOS performance and CPU parallelism

## This machine

- Apple M5 MacBook Air, 16 GB RAM
- CPU topology: 4 performance cores + 6 efficiency cores (10 cores, no SMT)
- Game: Stellaris `Corona Borealis v4.6.2 (9281)`, native `arm64`
- Renderer: OpenGL (`gfx_opengl`), composited by macOS `WindowServer`

`WindowServer` is macOS's display compositor, not a Stellaris process. Its CPU
or GPU usage rising while a full-screen game is running is normal.

## What the vanilla game does

Stellaris 4.3 added multithreading for the economy and modifier updates. The
thread pool size can be checked in the console:

```text
threading.taskthreadcount
```

and set at launch with:

```text
-threads=<N>
```

Relevant facts:

- The main simulation still has serial sections. More threads do not scale
  linearly; the main thread is often the limit.
- Worker count is capped by physical cores, not logical threads. This machine
  has 10 physical cores.
- On Apple Silicon, mixing work across P and E cores can help throughput but can
  hurt main-thread latency if the scheduler puts critical work on E cores.

For this machine, benchmark the same late-game save at `-threads=4`, `6`, `8`,
and `10`. `4` matches the P-core count and is the value recommended by the
TrueMultiThreadingStellaris macOS installer. Do not set the value above the
physical core count.

## Optional: TrueMultiThreadingStellaris

This is the only third-party macOS-arm64 multithread optimizer found in the
survey. It is not a Steam Workshop mod and is not installed with `git pull`; it
is a prebuilt `libstellaris_mt.dylib` loaded with `DYLD_INSERT_LIBRARIES`.

- Repository: <https://github.com/tom63001/TrueMultiThreadingStellaris>
- Release used for the current check: `v1.2.0`
- Asset: `stellaris_mt_v462_macos_arm64.zip`
- Scope: **Apple Silicon arm64, Stellaris 4.6.2 (9281) only**
- License: MIT

Basic install:

```bash
cd ~/Downloads/stellaris_mt_v462_macos_arm64
xattr -cr .
bash ./install_macos.sh
```

The installer writes to `~/Library/Application Support/Stellaris_MT/` and does
not modify `Stellaris.app`.

### Important macOS Steam pitfall

The installer also prints a line in the form:

```text
DYLD_INSERT_LIBRARIES="..." %command% -threads=4
```

That is Linux-style environment assignment. The macOS Steam client does not
run launch options through a shell, so this form fails with:

```text
Failed to start process for this game: OS error 260
```

Use one of these instead.

**Option A — direct launcher (tested):**

```bash
open "$HOME/Library/Application Support/Stellaris_MT/run_stellaris_mt_macos.command"
```

or double-click `run_stellaris_mt_macos.command` in Finder.

**Option B — Steam launches the tested wrapper script:**

Clear the old environment-assignment line and use:

```text
/bin/bash "/Users/<you>/Library/Application Support/Stellaris_MT/run_stellaris_mt_macos.command"
```

The script sets `DYLD_INSERT_LIBRARIES`, passes `-threads=<P>` and
`-NSAppSleepDisabled YES`, and launches the game itself. Steam overlay/playtime
tracking may differ from a normal Steam launch; the direct launcher is the
verified path.

Verify: look for `stellaris_mt.log` in the game directory and a line containing
`Stellaris v4.6.2 (9281) arm64 verified`, plus `READY modules_installed=6/6`
and `hooks_failed=0`.

Uninstall:

```bash
bash ./install_macos.sh --uninstall
```

Then clear any Steam launch option.

The plugin uses P-cores for the main simulation worker pool and E-cores for
background worker batches through different QoS classes. Its own configuration
is in `~/Library/Application Support/Stellaris_MT/stellaris_mt.ini`; the default
`MTS_P_THREADS = 0` auto-detects the P/E topology. Only tune the optional
presets after measuring the same save with the default configuration.

## MacBook Air-specific notes

The MacBook Air is fanless. Sustained late-game simulation will eventually
throttle, unlike a fan-cooled MacBook Pro. That is a thermal limit, not a reason
the game cannot use multiple cores.

To make measurements fair:

- connect the charger;
- turn off Low Power Mode;
- close browser windows and other heavy apps;
- test the same save, same date range, same speed setting;
- let the machine cool between runs;
- compare wall-clock time for a fixed number of in-game days.

16 GB is enough for vanilla Stellaris. Modded games and very large galaxies can
drive memory pressure and swap; close background apps or reduce mod count if
swap is active.

## Practical recommendation

1. First measure the vanilla game with `-threads=4` and `-threads=10` on a
   late-game save.
2. If the late-game speed is still unacceptable, install
   TrueMultiThreadingStellaris and use the launch option it prints.
3. Keep the plugin version matched to the game version. Every game patch can
   invalidate native hooks; unrecognized builds should pass through with no
   hooks rather than patch a different binary.
4. Do not expect 10 cores to show 100% utilization. The game's serial main loop
   and the Python/LLM bridge are separate limits from the native simulation.
