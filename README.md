# System Load (for Linux & Omarchy)

**One intelligent system-strain dial covering CPU, GPU, VRAM, RAM, Disk, and Linux PSI — separating "working hard" from "actually struggling" on any Linux desktop via CLI/Waybar or the Omarchy bar.**

### Key Use Cases
- **Gaming & Workstation Strain Monitor** — Combines CPU, NVIDIA/GPU utilization, VRAM pressure (95%+ alerts), memory/disk PSI stalls, and thermal throttling into one clear readout.
- **Plain-English Bottleneck Diagnosis** — Tells you *why* the machine is loaded (e.g., shader compile vs. thermal throttle vs. memory swap stall) and highlights the top offending processes.
- **Standalone Linux / Waybar CLI** — Query live metrics on **any Linux desktop** with pure Python stdlib (`bin/sysload-cli --waybar` / `--json` / `--detail`).

```bash
./bin/sysload-cli                   # plain-English mood + CPU/GPU/RAM summary
./bin/sysload-cli --waybar          # Waybar JSON {text, tooltip, class}
./bin/sysload-cli --json --detail   # full telemetry JSON including top processes
```

---

How hard your machine is working, in one dial. Hover it for the summary,
click it for the meters, the last three minutes and the programs behind it,
right-click it for btop.

![System Load during a shader compile: the dial, the reason line, the history, the meters and the programs](preview.png)

A rebuild of [System Load](https://github.com/jonspinks/omarchy-sysload) by
Jon Spinks (MIT). Same idea and the same dial, rebuilt around a gaming
desktop: it knows about the GPU, tells busy from struggling, and says what is
going on in plain words.

## What it shows

**One dial, not six graphs.** It watches CPU, GPU, video memory, memory, disk
and heat, and shows whichever is closest to its limit. It is the maximum,
not an average: an idle CPU on a machine that is swapping itself to death
still feels broken.

**Busy is not struggling.** A game holding the GPU at 95% or a shader compile
filling every core is a machine doing its job. The dial fills and takes the
theme's accent colour, and the mood reads *Flat out*. It turns urgent, and
the mood says *Struggling*, only when something is actually stuck:

| Stuck | How it is measured |
|---|---|
| CPU throttling | the kernel's own thermal throttle counters went up since the last sample |
| GPU overheating | NVIDIA's clock event reasons say thermal slowdown |
| Video memory full | 95% or more in use: new windows and popups start failing to open |
| Memory | PSI `full` avg10 at 5% or more, or under 3% available |
| Disk | PSI `full` avg10 at 10% or more |

**It says why.** One sentence under the title, for example:

- *Borderlands 4 is compiling shaders. That's a one-off, and it settles on its own.*
  (the game's shader threads are using a core or more)
- *Steam is pre-compiling shaders for a game. It stops on its own.*
- *Borderlands 4 is keeping the GPU busy. That's normal while it runs.*
- *A build is running (cc1plus).*, *ffmpeg is encoding.*, *Packages are being installed (pacman).*
- *Video memory is full. Borderlands 4 holds 8.9 GB. New windows and popups can fail to open until it frees up.*

**Real names.** Proton and Wine games show as the game, not as `GameThread`
or `Borderlands4.exe`. A program with many processes is one row with a count
(*steamwebhelper ×12*), and CPU past one core reads as cores
(*14.8 cores*, not *1477%*). The list switches between CPU, memory and video
memory.

**Heat, measured right.** Intel's `coretemp` reports two limits: `_max` is
only the fan target, `_crit` is TjMax, where the CPU throttles. The heat
meter uses TjMax and says whether the CPU has actually throttled, and when it
last did. The GPU's own limit counts too, and the hotter part against its
own limit leads.

**The last three minutes**, as one line on a fixed 0 to 100% scale, so a
spike reads as a spike and a plateau as a plateau. Hover it for the value at
any point.

**Alerts**, off with one switch: the CPU throttling, the GPU overheating,
memory or video memory running out. A condition has to hold for two samples
(throttling is an event and goes at once), and each alert waits 15 minutes
before it repeats.

## Interactions

| Gesture | What happens |
|---|---|
| hover | mood, the reason, CPU/GPU/memory/temperature, network |
| left click | the panel |
| right click | btop (launches or focuses it) |
| ← → | switch the program list: CPU, memory, video memory (also C, M, V) |
| R | sample now |
| B | btop |
| S | settings |

`omarchy-shell sysload open|close|toggle|refresh` work from scripts and
bindings, and `omarchy-shell sysload status` prints what the dial shows as
JSON. Its `busiest` list is only filled while the programs are being looked
up (a panel open, or the machine flat out); `busiestMeasured` says whether
an empty list means "nothing is busy" or "not looked up".

## Settings

In the panel (S): the gauge style (a 270° dial or a flat bar), the number
next to it, and alerts. The sample intervals live on the widget's entry in
`~/.config/omarchy/shell.json`:

```json
{ "id": "auxxed.sysload", "style": "arc", "showValue": false, "alerts": true, "interval": 2, "idleInterval": 4 }
```

| Key | Default | Meaning |
|---|---|---|
| `style` | `arc` | `arc` for the dial, `bar` for a flat fill |
| `showValue` | `false` | the strain as a percentage next to the gauge (horizontal bars) |
| `alerts` | `true` | the notifications above |
| `interval` | `2` | seconds between samples while the panel is open (1 to 10) |
| `idleInterval` | `4` | seconds between samples while only the dial is visible (2 to 30) |

## Cost

One sampler for the whole shell, however many monitors: `bin/sampler.py`,
started once by the plugin's service and kept running. Each sample is one
line on its stdin and one JSON line back, so nothing is forked per tick.

- A bar-only sample is about 1.5 ms of CPU (half of it the NVIDIA library);
  with the panel open, the process walk makes it about 6 ms.
- The process tables are only gathered while the panel is open, and every
  other tick while the machine is busy (so the tooltip can say who).
- NVIDIA is read through `libnvidia-ml` in about a millisecond, not by
  forking `nvidia-smi`. A laptop GPU that is asleep is left asleep.
- The NVMe temperature is a command to the drive (10 to 100 ms, and it can
  wake it), so it is read only while the panel is open, twice a minute.
- The sampler holds its previous reading in memory (about 40 MB resident
  with the NVIDIA library loaded) and writes nothing to disk.

## What it reads

Only `/proc` and `/sys`, and `libnvidia-ml.so.1` when it is installed. Every
read goes through one bounded, no-follow, regular-files-only reader. For the
programs that can make a list, it reads `/proc/<pid>/cmdline` (at most
8 kB, the first few arguments) to find a game's title or a script's file
name. Only that one name is kept; the command line itself never leaves the
sampler. No network, no privileges, nothing written.

**GPU:** NVIDIA (load, video memory, temperature against its limit, power,
throttle reasons, video memory per program) and AMD (load, video memory,
junction temperature, power, from sysfs). Intel graphics expose no load
figure without privileges, so there is no GPU row there.

**Heat:** Intel `coretemp` (the package sensor against TjMax) or AMD
`k10temp`/`zenpower` (`Tctl`). AMD publishes no throttle point, so its
temperature is shown but doesn't drive the dial. PSI needs `CONFIG_PSI=y`,
the default on Arch; without it the memory and disk stall checks stay quiet.

## Install

The plugin lives in `~/.config/omarchy/plugins/auxxed.sysload`. Then:

```bash
omarchy plugin enable auxxed.sysload --section right
```

## Removing

```bash
omarchy plugin remove auxxed.sysload
```

That takes it off the bar and deletes the folder. It writes no files, so
nothing else is left behind.

## Tests

```bash
python3 -I tests/test_sampler.py    # the sampler against a fake /proc and /sys
node tests/test_model.js            # scores, moods, alerts, formatting
python3 -I tests/test_hardening.py  # plain-text sinks, argv, read-only, manifest
```

## License

MIT. Copyright Auxxed, and Jon Spinks for the original System Load.
