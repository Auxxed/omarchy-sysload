#!/usr/bin/python3 -I
"""Live counters for the auxxed.sysload bar widget.

The shell starts this once and keeps it running. Each line it writes to our
stdin asks for one sample:

    sample            CPU, memory, pressure, disk, network, heat and GPU
    sample detail     the same, plus the process tables and the reason line

and gets exactly one JSON line back. Rates, per-process CPU and throttle
events all need the previous reading, which is why this is one long-lived
process rather than a script per tick: the state lives here, in memory, and
nothing is written to disk. EOF on stdin ends it, so it goes when the shell
does.

It reads only /proc and /sys, plus NVIDIA's own libnvidia-ml when that is
installed. No network, no privileges, no files written.

    python3 -I sampler.py --once [--detail]   one sample, for a quick look
"""

import ctypes
import heapq
import json
import math
import os
import re
import select
import stat
import sys
import time

sys.dont_write_bytecode = True

READ_LIMIT = 256 * 1024
NAME_MAX = 48
TOP_N = 6
# Per-process CPU wants two readings close together. Further apart than this
# (suspend, a panel reopened much later) the delta is an average over
# minutes, which is the wrong answer to "what is busy right now".
MAX_WINDOW = 30.0
MIN_WINDOW = 0.25
# Work budgets for per-sample process and thread walks so a huge /proc or slow
# I/O cannot stall a sample indefinitely.
MAX_WALK_PROCS = 2048
MAX_WALK_SECONDS = 1.5
MAX_SHADER_THREADS = 4096
MAX_SHADER_SECONDS = 0.5
# Cap on already-queued commands coalesced per turn so stale backlog stays bounded.
MAX_QUEUED_DRAIN = 256


# ------------------------------------------------------------------ reading

def read_bytes(path, limit=READ_LIMIT):
    """One bounded read through one descriptor. None on any failure, and on
    anything that is not a regular file (a FIFO would block us forever)."""
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC)
    except OSError:
        return None
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            return None
        chunks, total = [], 0
        while total <= limit:
            chunk = os.read(fd, min(65536, limit + 1 - total))
            if not chunk:
                break
            chunks.append(chunk)
            total += len(chunk)
        return None if total > limit else b"".join(chunks)
    except OSError:
        return None
    finally:
        os.close(fd)


def read_text(path, limit=READ_LIMIT):
    raw = read_bytes(path, limit)
    return None if raw is None else raw.decode("utf-8", "replace")


def read_int(path):
    text = read_text(path, 64)
    if text is None:
        return None
    try:
        return int(text.strip())
    except ValueError:
        return None


def listdir(path):
    try:
        return os.listdir(path)
    except OSError:
        return []


# Controls, bidi overrides and markup characters never leave this process:
# names end up in the bar tooltip, which the shell renders itself.
UNSAFE = re.compile("[\x00-\x1f\x7f-\x9f\u061c\u200b-\u200f\u202a-\u202e\u2060-\u2069\ufeff<>&]")
_SPACES = re.compile(r"\s+")
_SPLIT_SLASH = re.compile(r"[\\/]")
_EXE_END = re.compile(r"(?i)\.exe$")
_SHIP_END = re.compile(r"(?i)[-_](?:win64|win32|x64)?[-_]?shipping$")
_UNDER = re.compile(r"_+")
_DRIVE_RE = re.compile(r"[a-z]:")
_UPPER_RE = re.compile(r"[A-Z]")
_PY3_RE = re.compile(r"python3\.\d+")
_GPU_NV = re.compile(r"(?i)^(nvidia\s+)?(geforce\s+)?")
_GPU_AMD = re.compile(r"(?i)^(amd\s+)?(radeon\s+)?(?=rx|pro|vii)")
_GPU_LHR = re.compile(r"(?i)\s+lite hash rate$")
_CPU_RE = re.compile(r"cpu\d+")
_DISK_RE = re.compile(r"nvme\d+n\d+|sd[a-z]+|vd[a-z]+|xvd[a-z]+|mmcblk\d+")
_PSI_RE = re.compile(r"avg10=([0-9.]+)")
_TEMP_LABEL_RE = re.compile(r"(temp\d+)_label")
_CARD_RE = re.compile(r"card\d+")


def clean(text, limit=NAME_MAX):
    text = UNSAFE.sub("", str(text or ""))
    text = _SPACES.sub(" ", text).strip()
    return text[:limit].rstrip()


def finite(v, digits=2):
    if v is None or isinstance(v, bool):
        return None
    try:
        v = float(v)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(v):
        return None
    return round(v, digits)


# ------------------------------------------------------------------- naming

# Folder names that say nothing about the program they hold.
GENERIC_DIRS = {
    "game", "games", "bin", "bin32", "bin64", "binaries", "win32", "win64", "x64", "x86",
    "x86_64", "amd64", "retail", "release", "shipping", "launcher", "client", "app", "apps",
    "program files", "program files (x86)", "common", "steamapps", "drive_c", "pfx", "prefix",
    "users", "data", "build", "dist", "sp", "mp", "windows", "windowsnoeditor", "engine",
    "content", "base", "main", "system", "system32", "syswow64", "exe", "files", "steamuser",
    "public", "games-pc",
}

# Wine's own processes: worth grouping, never worth calling a game.
WINE_PARTS = {
    "services.exe", "explorer.exe", "winedevice.exe", "plugplay.exe", "svchost.exe",
    "rpcss.exe", "tabtip.exe", "conhost.exe", "start.exe", "wineboot.exe",
    "winemenubuilder.exe", "rundll32.exe", "mscorsvw.exe", "steam.exe", "crashpad_handler.exe",
    "unitycrashhandler64.exe", "easyanticheat.exe", "cmd.exe", "steamwebhelper.exe",
    "uplaywebcore.exe", "upc.exe", "eadesktop.exe", "epicgameslauncher.exe",
}

SCRIPT_HOSTS = {"python", "python3", "node", "bun", "deno", "bash", "sh", "zsh", "perl", "ruby"}
SCRIPT_FILE = re.compile(r"[\w.+-]+\.(?:py|js|mjs|cjs|ts|sh|pl|rb)")


def pretty_stem(filename):
    stem = _EXE_END.sub("", filename)
    stem = _SHIP_END.sub("", stem)
    stem = _UNDER.sub(" ", stem).strip()
    if stem and stem == stem.lower():
        stem = stem[0].upper() + stem[1:]
    return clean(stem)


def exe_title(argv0):
    """A Windows program's name from its path. The nearest folder that reads
    like a title wins (.../Borderlands 4/OakGame/Binaries/Win64/Borderlands4.exe
    is Borderlands 4); else the file name. Only that one name is kept, never
    the path."""
    parts = [p for p in _SPLIT_SLASH.split(argv0 or "") if p]
    if not parts or not parts[-1].lower().endswith(".exe") or len(parts[-1]) <= 4:
        return ""
    stem = parts[-1][:-4].lower()
    folders = parts[:-1]
    for i in range(len(folders) - 1, max(-1, len(folders) - 8), -1):
        folder = folders[i]
        low = folder.lower()
        child = folders[i + 1].lower() if i + 1 < len(folders) else ""
        if child == "binaries":
            continue  # Unreal: <Title>/<Project>/Binaries/Win64, and the project is a code name
        if (low in GENERIC_DIRS or _DRIVE_RE.fullmatch(low) or len(folder) < 3 or len(folder) > 60
                or low.startswith(".")):
            continue
        if " " in folder or _UPPER_RE.search(folder):
            return clean(_UNDER.sub(" ", folder))
        if stem.startswith(low) or low.startswith(stem):
            continue  # sp26\sp26-cod.exe: the folder is just the program's own
        break
    return pretty_stem(parts[-1])


def describe(comm, argv, kthread):
    """(display name, is a Windows program that is not part of Wine)."""
    if kthread:
        return clean(comm.split("/")[0]) or "kernel", False
    argv0 = argv[0] if argv else ""
    base0 = _SPLIT_SLASH.split(argv0)[-1] if argv0 else ""
    if base0.lower().endswith(".exe"):
        if base0.lower() in WINE_PARTS:
            return clean(base0.lower()), False
        title = exe_title(argv0)
        if title:
            return title, True
    if comm in SCRIPT_HOSTS or _PY3_RE.fullmatch(comm):
        args = argv[1:6]
        for i, arg in enumerate(args):
            if arg in ("-c", "-e"):
                break
            if arg == "-m" and i + 1 < len(args):
                return clean(args[i + 1]), False
            if arg.startswith("-"):
                continue
            base = os.path.basename(arg)
            if SCRIPT_FILE.fullmatch(base):
                return clean(base), False
            break
        return clean(comm), False
    # comm is cut at 15 bytes; the program's own file name is not.
    if len(comm.encode()) >= 15 and base0.startswith(comm):
        return clean(base0), False
    return clean(comm) or "?", False


# ------------------------------------------------------------- explanations

# Threads that compile shaders: Unreal's PSO precompile and shader workers,
# DXVK and VKD3D's compilers, the Steam shader pre-cache.
SHADER_THREAD = re.compile(r"(?i)(pso|shader|dxvk-shader|vkd3d.*(?:shader|pipe)|pipeline.?comp|fossilize)")
BUILDERS = {"cc1", "cc1plus", "rustc", "clang", "clang++", "ld", "ld.lld", "mold", "ld.bfd", "ld.gold",
            "go", "javac", "ninja", "make", "cargo", "gcc", "g++", "cicc", "nvcc", "zig", "lto1",
            "lto-wrapper", "tsc", "esbuild", "webpack", "vite"}
ENCODERS = {"ffmpeg", "x264", "x265", "handbrakecli", "ghb", "av1an", "svtav1encapp", "rav1e",
            "aomenc", "kdenlive", "melt", "obs", "blender"}
INSTALLERS = {"pacman", "makepkg", "yay", "paru", "flatpak", "pamac", "dkms", "mkinitcpio"}
INDEXERS = {"baloo_file", "baloo_file_extractor", "tracker-miner-fs-3", "tracker-extract-3",
            "updatedb", "plocate-build", "localsearch-3"}


def explain(s):
    """One sentence on what is going on, or None when nothing needs saying.
    Warnings come first: they are the ones worth acting on."""
    cpu, mem, gpu, flags = s["cpu"], s["mem"], s.get("gpu"), s["flags"]
    top = s.get("top") or {}
    by_cpu, by_mem, by_vram = top.get("cpu") or [], top.get("mem") or [], top.get("vram") or []
    first = lambda rows: rows[0] if rows else None
    lead_cpu, lead_mem, lead_vram = first(by_cpu), first(by_mem), first(by_vram)

    if flags.get("cpuThrottling"):
        limit = s["temp"].get("cpuLimit")
        at = " at %d°C" % round(limit) if limit else ""
        return {"level": "warn", "text": "The CPU is throttling%s: its cooler can't keep up." % at}
    if flags.get("gpuThermal"):
        return {"level": "warn", "text": "The GPU is slowing itself down to stay cool."}
    if flags.get("vramFull"):
        who = " %s holds %s." % (lead_vram["name"], gb(lead_vram["vram"])) if lead_vram else ""
        return {"level": "warn",
                "text": "Video memory is full.%s New windows and popups can fail to open until it frees up." % who}
    if flags.get("memStall"):
        who = " %s holds %s." % (lead_mem["name"], gb(lead_mem["rss"])) if lead_mem else ""
        return {"level": "warn", "text": "Memory is nearly out and programs are stalling.%s" % who}
    if flags.get("ioStall"):
        return {"level": "warn", "text": "Programs are waiting on the disk."}

    cores = max(1, s.get("cores") or 1)
    names = {r["name"].lower(): r for r in by_cpu}
    if lead_cpu and s.get("shaderCpu", 0) >= 100:
        return {"level": "info",
                "text": "%s is compiling shaders. That's a one-off, and it settles on its own." % lead_cpu["name"]}
    fossil = names.get("fossilize_replay")
    if fossil and fossil["cpu"] >= 50:
        return {"level": "info", "text": "Steam is pre-compiling shaders for a game. It stops on its own."}
    for group, words in ((BUILDERS, "A build is running (%s)."), (ENCODERS, "%s is encoding."),
                         (INSTALLERS, "Packages are being installed (%s)."), (INDEXERS, "Files are being indexed (%s).")):
        hit = next((r for r in by_cpu if r["name"].lower() in group and r["cpu"] >= 50), None)
        if hit:
            return {"level": "info", "text": words % hit["name"]}
    if gpu and (gpu.get("util") or 0) >= 0.85 and lead_vram and (lead_vram.get("game") or lead_vram["vram"] >= 1 << 30):
        return {"level": "info", "text": "%s is keeping the GPU busy. That's normal while it runs." % lead_vram["name"]}
    busy = cpu.get("busy")
    if lead_cpu and busy is not None and busy >= 0.5 and lead_cpu["cpu"] >= 0.4 * cores * 100:
        return {"level": "info", "text": "%s is using %s." % (lead_cpu["name"], cores_text(lead_cpu["cpu"]))}
    avail = mem.get("available") or 0
    if mem.get("total") and avail / mem["total"] < 0.10 and lead_mem:
        return {"level": "info", "text": "Memory is getting full; %s holds %s." % (lead_mem["name"], gb(lead_mem["rss"]))}
    return None


def gb(n):
    n = float(n or 0)
    if n >= 1 << 30:
        return "%.1f GB" % (n / (1 << 30))
    return "%d MB" % round(n / (1 << 20))


def cores_text(pct):
    c = pct / 100.0
    return "%.1f cores" % c if c >= 1.95 else ("a whole core" if c >= 0.95 else "%d%% of a core" % round(pct))


# --------------------------------------------------------------------- NVML

class _Util(ctypes.Structure):
    _fields_ = [("gpu", ctypes.c_uint), ("memory", ctypes.c_uint)]


class _Mem(ctypes.Structure):
    _fields_ = [("total", ctypes.c_ulonglong), ("free", ctypes.c_ulonglong), ("used", ctypes.c_ulonglong)]


class _Proc(ctypes.Structure):
    _fields_ = [("pid", ctypes.c_uint), ("usedGpuMemory", ctypes.c_ulonglong),
                ("gpuInstanceId", ctypes.c_uint), ("computeInstanceId", ctypes.c_uint)]


NVML_NA = 0xFFFFFFFFFFFFFFFF
# Clock event reasons (nvml.h): thermal slowdowns, and the power cap.
NV_THERMAL = 0x8 | 0x20 | 0x40
NV_POWER = 0x4 | 0x80


class Nvml:
    """NVIDIA through its own management library: utilisation, memory,
    temperature, power and per-process video memory, in a millisecond and
    without forking nvidia-smi."""

    def __init__(self):
        self.lib = None
        self.dev = None
        self.failed_at = None
        self.name = ""
        self.limit = None

    def ready(self, now):
        if self.dev is not None:
            return True
        if self.failed_at is not None and now - self.failed_at < 300:
            return False
        try:
            lib = ctypes.CDLL("libnvidia-ml.so.1")
            if lib.nvmlInit_v2() != 0:
                raise OSError("nvmlInit")
            dev = ctypes.c_void_p()
            if lib.nvmlDeviceGetHandleByIndex_v2(0, ctypes.byref(dev)) != 0:
                raise OSError("no device")
            self.lib, self.dev = lib, dev
            buf = ctypes.create_string_buffer(96)
            if lib.nvmlDeviceGetName(dev, buf, 96) == 0:
                self.name = clean(buf.value.decode("utf-8", "replace"))
            self.limit = None
            for which in (3, 1):  # GPU max operating temperature, then slowdown
                v = ctypes.c_uint()
                if lib.nvmlDeviceGetTemperatureThreshold(dev, which, ctypes.byref(v)) == 0 and 40 < v.value < 130:
                    self.limit = v.value
                    break
            self.failed_at = None
            return True
        except (OSError, AttributeError):
            self.lib = self.dev = None
            self.failed_at = now
            return False

    def _uint(self, fn, *args):
        v = ctypes.c_uint()
        return v.value if fn(self.dev, *args, ctypes.byref(v)) == 0 else None

    def read(self, with_procs):
        lib, dev = self.lib, self.dev
        out = {"vendor": "nvidia", "name": short_gpu_name(self.name), "tempLimit": self.limit}
        u = _Util()
        if lib.nvmlDeviceGetUtilizationRates(dev, ctypes.byref(u)) != 0:
            # The driver went away (module reload, GPU lost): start over later.
            self.dev = None
            self.failed_at = time.monotonic()
            return None
        out["util"] = min(100, u.gpu) / 100.0
        m = _Mem()
        if lib.nvmlDeviceGetMemoryInfo(dev, ctypes.byref(m)) == 0 and m.total:
            out["memUsed"], out["memTotal"] = int(m.used), int(m.total)
        out["temp"] = self._uint(lib.nvmlDeviceGetTemperature, 0)
        power = self._uint(lib.nvmlDeviceGetPowerUsage)
        cap = self._uint(lib.nvmlDeviceGetEnforcedPowerLimit)
        out["power"] = finite(power / 1000.0, 0) if power is not None else None
        out["powerLimit"] = finite(cap / 1000.0, 0) if cap is not None else None
        out["fan"] = self._uint(lib.nvmlDeviceGetFanSpeed)
        reasons = ctypes.c_ulonglong()
        fn = getattr(lib, "nvmlDeviceGetCurrentClocksEventReasons", None) or getattr(lib, "nvmlDeviceGetCurrentClocksThrottleReasons", None)
        out["throttle"] = ""
        if fn is not None and fn(dev, ctypes.byref(reasons)) == 0:
            if reasons.value & NV_THERMAL:
                out["throttle"] = "thermal"
            elif reasons.value & NV_POWER:
                out["throttle"] = "power"
        if with_procs:
            out["procs"] = self.processes()
        return out

    def processes(self):
        """Video memory per pid. Graphics and compute lists overlap for a
        process that does both, so a pid keeps the larger figure."""
        used = {}
        version = "_v3" if hasattr(self.lib, "nvmlDeviceGetGraphicsRunningProcesses_v3") else "_v2"
        for kind in ("Graphics", "Compute"):
            fn = getattr(self.lib, "nvmlDeviceGet%sRunningProcesses%s" % (kind, version), None)
            if fn is None:
                continue
            count = ctypes.c_uint(128)
            arr = (_Proc * 128)()
            if fn(self.dev, ctypes.byref(count), arr) != 0:
                continue
            for i in range(min(count.value, 128)):
                mem = arr[i].usedGpuMemory
                if mem and mem != NVML_NA:
                    used[arr[i].pid] = max(used.get(arr[i].pid, 0), int(mem))
        return used


def short_gpu_name(name):
    name = _GPU_NV.sub("", name or "")
    name = _GPU_AMD.sub("", name)
    name = _GPU_LHR.sub("", name)
    return clean(name, 32)


# ------------------------------------------------------------------ sampler

class Sampler:
    def __init__(self, root="/", clock=time.monotonic, nvml=None,
                 max_walk_procs=MAX_WALK_PROCS, max_walk_seconds=MAX_WALK_SECONDS,
                 max_shader_threads=MAX_SHADER_THREADS, max_shader_seconds=MAX_SHADER_SECONDS):
        self.proc = os.path.join(root, "proc")
        self.sys = os.path.join(root, "sys")
        self.clock = clock
        self.max_walk_procs = max(1, int(max_walk_procs))
        self.max_walk_seconds = max(0.0, float(max_walk_seconds))
        self.max_shader_threads = max(1, int(max_shader_threads))
        self.max_shader_seconds = max(0.0, float(max_shader_seconds))
        self.hz = os.sysconf("SC_CLK_TCK") if hasattr(os, "sysconf") else 100
        self.page = os.sysconf("SC_PAGE_SIZE") if hasattr(os, "sysconf") else 4096
        self.nvml = nvml if nvml is not None else Nvml()
        self.prev = {}
        self.proc_prev = None       # (time, {(pid, start): ticks})
        self.thread_prev = None     # (time, pid, {tid: ticks})
        self.names = {}             # (pid, start) -> (name, game)
        self.throttle_total = None
        self.throttled_at = None
        self.sensors = None
        self.sensors_at = -1e9
        self.nvme_temp = None
        self.nvme_at = -1e9
        self.gpu_dev = None
        self.gpu_at = -1e9
        self.netdev = {}
        self._clean_comm = {}
        self._stat_path = os.path.join(self.proc, "stat")
        self._meminfo_path = os.path.join(self.proc, "meminfo")
        self._loadavg_path = os.path.join(self.proc, "loadavg")
        self._uptime_path = os.path.join(self.proc, "uptime")
        self._netdev_path = os.path.join(self.proc, "net", "dev")
        self._diskstats_path = os.path.join(self.proc, "diskstats")
        self._psi_paths = tuple((os.path.join(self.proc, "pressure", r), k)
                                for r, k in (("cpu", "cpu"), ("memory", "mem"), ("io", "io")))
        cpu_root = os.path.join(self.sys, "devices", "system", "cpu")
        self.cpu_dirs = sorted(os.path.join(cpu_root, d) for d in listdir(cpu_root) if _CPU_RE.fullmatch(d))
        self._cur_freq_paths = tuple(os.path.join(d, "cpufreq", "scaling_cur_freq") for d in self.cpu_dirs)
        self._max_freq_paths = tuple(os.path.join(d, "cpufreq", "cpuinfo_max_freq") for d in self.cpu_dirs)
        self._core_thr_paths = tuple(os.path.join(d, "thermal_throttle", "core_throttle_count") for d in self.cpu_dirs)
        self._pkg_thr_paths = tuple(os.path.join(d, "thermal_throttle", "package_throttle_count") for d in self.cpu_dirs)
        self._max_mhz = None

    # ---- whole-machine counters

    def read_stat(self):
        out = {"total": None, "idle": None, "cores": 0, "running": 0, "blocked": 0}
        for line in (read_text(self._stat_path) or "").splitlines():
            f = line.split()
            if not f:
                continue
            head = f[0]
            if head == "cpu":
                nums = [int(x) for x in f[1:9] if x.isdigit()]
                if len(nums) >= 4:
                    # guest time is already inside user/nice; counting it again
                    # would make a VM host look busier than it is.
                    out["total"] = sum(nums)
                    # iowait is idle: a CPU waiting on the disk is not working,
                    # and counting it as busy makes a disk-bound machine look
                    # compute-bound.
                    out["idle"] = nums[3] + (nums[4] if len(nums) > 4 else 0)
            elif head.startswith("cpu") and head[3:].isdigit():
                out["cores"] += 1
            elif head == "procs_running" and len(f) > 1 and f[1].isdigit():
                out["running"] = int(f[1])
            elif head == "procs_blocked" and len(f) > 1 and f[1].isdigit():
                out["blocked"] = int(f[1])
        return out

    def read_meminfo(self):
        mem = {}
        for line in (read_text(self._meminfo_path) or "").splitlines():
            key, _, rest = line.partition(":")
            if key in ("MemTotal", "MemAvailable", "SwapTotal", "SwapFree"):
                parts = rest.split()
                if parts and parts[0].isdigit():
                    mem[key] = int(parts[0]) * 1024
        return {
            "total": mem.get("MemTotal"), "available": mem.get("MemAvailable"),
            "swapTotal": mem.get("SwapTotal"), "swapFree": mem.get("SwapFree"),
        }

    def read_psi(self):
        out = {}
        for path, key in self._psi_paths:
            for line in (read_text(path, 4096) or "").splitlines():
                kind, _, rest = line.partition(" ")
                if kind in ("some", "full"):
                    m = _PSI_RE.search(rest)
                    if m:
                        out[key + kind.capitalize()] = finite(m.group(1))
        return out

    def read_load(self):
        f = (read_text(self._loadavg_path, 256) or "").split()
        return [finite(x) for x in f[:3]] if len(f) >= 3 else [None, None, None]

    def read_uptime(self):
        f = (read_text(self._uptime_path, 256) or "").split()
        return finite(f[0], 0) if f else None

    def physical(self, iface, now):
        hit = self.netdev.get(iface)
        if hit and now - hit[1] < 60:
            return hit[0]
        # Only real NICs: a VPN tunnel or a bridge restates traffic the
        # physical interface already counted.
        real = os.path.exists(os.path.join(self.sys, "class", "net", iface, "device"))
        self.netdev[iface] = (real, now)
        return real

    def read_net(self, now):
        rx = tx = 0
        for line in (read_text(self._netdev_path) or "").splitlines()[2:]:
            name, _, rest = line.partition(":")
            name = name.strip()
            f = rest.split()
            if len(f) < 9 or not self.physical(name, now):
                continue
            if f[0].isdigit() and f[8].isdigit():
                rx += int(f[0])
                tx += int(f[8])
        return rx, tx

    def read_disk(self):
        rd = wr = 0
        for line in (read_text(self._diskstats_path) or "").splitlines():
            f = line.split()
            # Whole disks only: partitions and dm-* restate their parent's I/O.
            if len(f) < 14 or not _DISK_RE.fullmatch(f[2]):
                continue
            if f[5].isdigit() and f[9].isdigit():
                rd += int(f[5]) * 512
                wr += int(f[9]) * 512
        return rd, wr

    def read_clocks(self):
        cur_sum = cur_n = 0
        for p in self._cur_freq_paths:
            v = read_int(p)
            if v:
                cur_sum += v
                cur_n += 1
        if self._max_mhz is None and self._max_freq_paths:
            top = 0
            for p in self._max_freq_paths:
                m = read_int(p)
                if m and m > top:
                    top = m
            if top:
                self._max_mhz = top / 1000.0
        return (cur_sum / cur_n / 1000.0 if cur_n else None), self._max_mhz

    def read_throttle(self):
        """Thermal throttle events since boot, from the kernel's own counters.
        None where the CPU has none (AMD)."""
        total, package, seen = 0, 0, False
        for cp, pp in zip(self._core_thr_paths, self._pkg_thr_paths):
            core = read_int(cp)
            if core is not None:
                seen = True
                total += core
            pkg = read_int(pp)
            if pkg is not None:
                seen = True
                if pkg > package:
                    package = pkg
        return total + package if seen else None

    # ---- heat

    def find_sensors(self):
        cpu = nvme = None
        hw = os.path.join(self.sys, "class", "hwmon")
        nvmes = []
        for d in sorted(listdir(hw)):
            base = os.path.join(hw, d)
            name = (read_text(os.path.join(base, "name"), 64) or "").strip()
            labels = {}
            for f in listdir(base):
                m = re.fullmatch(r"(temp\d+)_label", f)
                if m:
                    labels[(read_text(os.path.join(base, f), 64) or "").strip()] = os.path.join(base, m.group(1))
            if name == "coretemp" and cpu is None:
                pkg = next((p for l, p in labels.items() if l.startswith("Package id")), None)
                path = pkg or os.path.join(base, "temp1")
                # coretemp's _crit is TjMax, where the CPU starts throttling.
                # _max is only the fan target (TjMax minus an offset), which
                # is why "throttles at 84°C" was wrong.
                limit = read_int(path + "_crit") or read_int(path + "_max")
                cpu = {"input": path + "_input", "limit": limit / 1000.0 if limit else None, "kind": "intel"}
            elif name in ("k10temp", "zenpower") and cpu is None:
                path = labels.get("Tctl") or labels.get("Tdie") or os.path.join(base, "temp1")
                # AMD publishes no throttle point; the row shows the
                # temperature but the dial does not guess at one.
                cpu = {"input": path + "_input", "limit": None, "kind": "amd"}
            elif name == "nvme":
                nvmes.append(labels.get("Composite", os.path.join(base, "temp1")) + "_input")
        if cpu is None:
            for d in sorted(listdir(hw)):
                base = os.path.join(hw, d)
                if (read_text(os.path.join(base, "name"), 64) or "").strip() == "acpitz":
                    cpu = {"input": os.path.join(base, "temp1_input"), "limit": None, "kind": "acpi"}
                    break
        return {"cpu": cpu, "nvme": nvmes}

    def read_temps(self, now, detail):
        if self.sensors is None or (now - self.sensors_at > 300 and not self.sensors["cpu"]):
            self.sensors = self.find_sensors()
            self.sensors_at = now
        out = {"cpu": None, "cpuLimit": None, "nvme": None}
        cpu = self.sensors["cpu"]
        if cpu:
            v = read_int(cpu["input"])
            out["cpu"] = v / 1000.0 if v is not None else None
            out["cpuLimit"] = cpu["limit"]
        # An NVMe temperature read is an admin command to the drive: 10 to
        # 100 ms, and it can wake a drive from its power-saving state. Only
        # while someone is looking, and only twice a minute.
        if detail and now - self.nvme_at >= 30:
            temps = [read_int(p) for p in self.sensors["nvme"]]
            temps = [t for t in temps if t is not None]
            self.nvme_temp = max(temps) / 1000.0 if temps else None
            self.nvme_at = now
        out["nvme"] = self.nvme_temp
        return out

    # ---- GPU

    def find_gpu(self):
        """The first discrete GPU: NVIDIA, else AMD with a busy counter."""
        drm = os.path.join(self.sys, "class", "drm")
        found = []
        for card in sorted(listdir(drm)):
            if not re.fullmatch(r"card\d+", card):
                continue
            dev = os.path.join(drm, card, "device")
            vendor = (read_text(os.path.join(dev, "vendor"), 32) or "").strip().lower()
            if vendor == "0x10de":
                found.append((0, {"vendor": "nvidia", "dev": dev}))
            elif vendor == "0x1002" and os.path.exists(os.path.join(dev, "gpu_busy_percent")):
                found.append((1, {"vendor": "amd", "dev": dev}))
        found.sort(key=lambda x: x[0])
        return found[0][1] if found else None

    def read_gpu(self, now, with_procs):
        if self.gpu_dev is None and now - self.gpu_at > 300:
            self.gpu_dev = self.find_gpu() or False
            self.gpu_at = now
        g = self.gpu_dev
        if not g:
            return None
        # A laptop's discrete GPU sleeps when nothing uses it, and asking it
        # anything wakes it up. Leave it asleep.
        status = (read_text(os.path.join(g["dev"], "power", "runtime_status"), 32) or "").strip()
        if status == "suspended":
            return {"vendor": g["vendor"], "asleep": True}
        if g["vendor"] == "nvidia":
            if not self.nvml.ready(now):
                return None
            return self.nvml.read(with_procs)
        return self.read_amd(g["dev"])

    def read_amd(self, dev):
        out = {"vendor": "amd", "name": "Radeon", "throttle": ""}
        busy = read_int(os.path.join(dev, "gpu_busy_percent"))
        out["util"] = min(100, busy) / 100.0 if busy is not None else None
        used = read_int(os.path.join(dev, "mem_info_vram_used"))
        total = read_int(os.path.join(dev, "mem_info_vram_total"))
        if used is not None and total:
            out["memUsed"], out["memTotal"] = used, total
        for hw in listdir(os.path.join(dev, "hwmon")):
            base = os.path.join(dev, "hwmon", hw)
            labels = {}
            for f in listdir(base):
                m = re.fullmatch(r"(temp\d+)_label", f)
                if m:
                    labels[(read_text(os.path.join(base, f), 64) or "").strip()] = os.path.join(base, m.group(1))
            path = labels.get("junction") or labels.get("edge") or os.path.join(base, "temp1")
            t = read_int(path + "_input")
            crit = read_int(path + "_crit")
            out["temp"] = t / 1000.0 if t is not None else None
            out["tempLimit"] = crit / 1000.0 if crit else None
            p = read_int(os.path.join(base, "power1_average")) or read_int(os.path.join(base, "power1_input"))
            cap = read_int(os.path.join(base, "power1_cap"))
            out["power"] = finite(p / 1e6, 0) if p else None
            out["powerLimit"] = finite(cap / 1e6, 0) if cap else None
            break
        return out

    # ---- processes

    def walk(self, now, vram):
        """Every process's CPU since the last walk, grouped by what a person
        would call the program. Bounded by both process count and monotonic
        wall-clock time so a huge /proc or slow I/O cannot stall the sampler."""
        prev_t, prev = self.proc_prev if self.proc_prev else (None, {})
        window = (now - prev_t) if prev_t is not None else None
        usable = window is not None and MIN_WINDOW <= window <= MAX_WINDOW
        inv_hz_win = (100.0 / (self.hz * window)) if usable else 0.0
        proc = self.proc
        page = self.page
        names = self.names
        clean_comm = self._clean_comm
        clock = self.clock
        deadline = clock() + self.max_walk_seconds
        max_procs = self.max_walk_procs
        ticks, groups, live = {}, {}, set()
        scanned = 0
        non_digits = 0
        truncated = False
        try:
            it = os.scandir(proc)
        except OSError:
            it = None
        if it is not None:
            with it:
                for dent in it:
                    entry = dent.name
                    if not entry.isdigit():
                        non_digits += 1
                        if non_digits % 64 == 0 and clock() >= deadline:
                            truncated = True
                            break
                        continue
                    if scanned >= max_procs or clock() >= deadline:
                        truncated = True
                        break
                    scanned += 1
                    raw = read_bytes(f"{proc}/{entry}/stat", 4096)
                    if not raw:
                        continue
                    lp, rp = raw.find(b"("), raw.rfind(b")")
                    if lp < 0 or rp < lp:
                        continue
                    rest = raw[rp + 2:].split()
                    if len(rest) < 22:
                        continue
                    pid = int(entry)
                    try:
                        key = (pid, int(rest[19]))
                        t = int(rest[11]) + int(rest[12])
                        rss = int(rest[21]) * page
                        ppid = int(rest[1])
                    except ValueError:
                        continue
                    ticks[key] = t
                    live.add(key)
                    prev_ticks = prev.get(key)
                    cpu = (t - prev_ticks) * inv_hz_win if (usable and prev_ticks is not None and t >= prev_ticks) else 0.0
                    pvram = vram.get(pid, 0)
                    kthread = ppid == 2 or pid == 2
                    ng = names.get(key)
                    if ng is None:
                        comm_b = raw[lp + 1:rp]
                        if cpu >= 0.5 or rss >= 64 << 20 or pvram > 0 or kthread:
                            comm = comm_b.decode("utf-8", "replace")
                            if not kthread:
                                if clock() >= deadline:
                                    truncated = True
                                    ng = (clean(comm) or "?", False)
                                else:
                                    craw = read_bytes(os.path.join(proc, entry, "cmdline"), 8192) or b""
                                    argv = [a.decode("utf-8", "replace") for a in craw.split(b"\0")[:8]]
                                    ng = names[key] = describe(comm, argv, kthread)
                            else:
                                ng = names[key] = describe(comm, [], True)
                        else:
                            cn = clean_comm.get(comm_b)
                            if cn is None:
                                cn = clean(comm_b.decode("utf-8", "replace")) or "?"
                                if len(clean_comm) < 2048:
                                    clean_comm[comm_b] = cn
                            ng = (cn, False)
                    name, game = ng
                    g = groups.get(name)
                    if g is None:
                        g = groups[name] = {"name": name, "pid": pid, "n": 0, "cpu": 0.0, "rss": 0, "vram": 0,
                                            "game": False, "_lead": -1.0}
                    g["n"] += 1
                    g["cpu"] += cpu
                    g["rss"] += rss
                    g["vram"] += pvram
                    if game:
                        g["game"] = True
                    weight = cpu * 1e12 + rss
                    if weight > g["_lead"]:
                        g["_lead"], g["pid"] = weight, pid
                    if truncated:
                        break
        self.proc_prev = (now, ticks)
        for key in list(names):
            if key not in live:
                del names[key]

        out = list(groups.values())
        for g in out:
            del g["_lead"]
            g["cpu"] = round(g["cpu"], 1)

        def best(field, floor):
            return heapq.nlargest(TOP_N, (g for g in out if g[field] > floor), key=lambda g: g[field])

        return {"cpu": best("cpu", 0.1) if usable else [], "mem": best("rss", 0), "vram": best("vram", 0)}, usable, truncated

    def shader_cpu(self, now, pid):
        """CPU spent by one process's shader-compiling threads, in % of a core."""
        prev_t, prev_pid, prev = self.thread_prev if self.thread_prev else (None, None, {})
        task = os.path.join(self.proc, str(pid), "task")
        ticks, total = {}, 0.0
        window = now - prev_t if prev_t is not None and prev_pid == pid else None
        clock = self.clock
        deadline = clock() + self.max_shader_seconds
        max_threads = self.max_shader_threads
        scanned = 0
        try:
            it = os.scandir(task)
        except OSError:
            it = None
        if it is not None:
            with it:
                for dent in it:
                    if scanned >= max_threads or clock() >= deadline:
                        break
                    scanned += 1
                    tid = dent.name
                    raw = read_bytes(os.path.join(task, tid, "stat"), 4096)
                    if not raw:
                        continue
                    lp, rp = raw.find(b"("), raw.rfind(b")")
                    rest = raw[rp + 2:].split()
                    if lp < 0 or len(rest) < 13:
                        continue
                    try:
                        t = int(rest[11]) + int(rest[12])
                    except ValueError:
                        continue
                    ticks[tid] = t
                    if window and MIN_WINDOW <= window <= MAX_WINDOW and tid in prev and t >= prev[tid]:
                        if SHADER_THREAD.search(raw[lp + 1:rp].decode("utf-8", "replace")):
                            total += (t - prev[tid]) / self.hz / window * 100.0
        self.thread_prev = (now, pid, ticks)
        return round(total, 1)

    # ---- one sample

    def rate(self, key, value, now):
        """Change per second since the last sample; None for the first one or
        after a counter reset."""
        old = self.prev.get(key)
        self.prev[key] = (value, now)
        if old is None or value is None or old[0] is None:
            return None
        dt = now - old[1]
        if dt < MIN_WINDOW or dt > 120 or value < old[0]:
            return None
        return (value - old[0]) / dt

    def sample(self, detail=False):
        now = self.clock()
        st = self.read_stat()
        busy = None
        old = self.prev.get("cpu")
        self.prev["cpu"] = ((st["total"], st["idle"]), now)
        if old and st["total"] is not None and old[0][0] is not None:
            dt, di = st["total"] - old[0][0], st["idle"] - old[0][1]
            if dt > 0:
                busy = max(0.0, min(1.0, (dt - di) / dt))

        mhz, max_mhz = self.read_clocks()
        throttle = self.read_throttle()
        throttling = False
        if throttle is not None:
            if self.throttle_total is not None and throttle > self.throttle_total:
                throttling = True
                self.throttled_at = now
            self.throttle_total = throttle

        rx, tx = self.read_net(now)
        rd, wr = self.read_disk()

        mem = self.read_meminfo()
        psi = self.read_psi()
        temps = self.read_temps(now, detail)
        gpu = self.read_gpu(now, detail)
        vram = (gpu or {}).pop("procs", None) or {}

        s = {
            "ok": True,
            "detail": bool(detail),
            "uptime": self.read_uptime(),
            "cores": st["cores"] or os.cpu_count() or 1,
            "cpu": {
                "busy": finite(busy, 4), "mhz": finite(mhz, 0), "maxMhz": finite(max_mhz, 0),
                "running": st["running"], "blocked": st["blocked"],
                "throttleKnown": throttle is not None, "throttling": throttling,
                # Throttled at some point since boot (the counters say so),
                # even if before this sampler started watching.
                "throttledBefore": bool(throttle),
                "throttledAgo": finite(now - self.throttled_at, 0) if self.throttled_at is not None else None,
            },
            "load": self.read_load(),
            "mem": mem,
            "psi": psi,
            "net": {"rx": finite(self.rate("rx", rx, now), 0), "tx": finite(self.rate("tx", tx, now), 0)},
            "disk": {"read": finite(self.rate("rd", rd, now), 0), "write": finite(self.rate("wr", wr, now), 0)},
            "temp": temps,
            "gpu": gpu,
        }
        s["flags"] = flags(s)
        if detail:
            top, usable, truncated = self.walk(now, vram)
            s["top"] = top
            s["topReady"] = usable
            s["topTruncated"] = truncated
            s["shaderCpu"] = self.shader_cpu(now, top["cpu"][0]["pid"]) if (
                not truncated and top["cpu"] and top["cpu"][0]["cpu"] >= 100
            ) else 0
            s["why"] = explain(s)
        return s


def flags(s):
    """The states that mean the machine is actually struggling, as opposed
    to merely busy. These, and only these, turn the dial urgent."""
    psi, mem, gpu = s["psi"], s["mem"], s.get("gpu") or {}
    avail = mem.get("available")
    total = mem.get("total")
    mem_low = bool(total and avail is not None and avail / total < 0.03)
    vram_full = bool(gpu.get("memTotal") and (gpu.get("memUsed") or 0) / gpu["memTotal"] >= 0.95)
    return {
        "cpuThrottling": bool(s["cpu"].get("throttling")),
        "gpuThermal": gpu.get("throttle") == "thermal",
        # PSI full: the share of the last ten seconds in which every task
        # was stalled. Single digits are already felt.
        "memStall": (psi.get("memFull") or 0) >= 5 or mem_low,
        "ioStall": (psi.get("ioFull") or 0) >= 10,
        "vramFull": vram_full,
    }


def _parse_command(line):
    words = line.decode("ascii", "replace").split()
    if not words or words[0] != "sample":
        return None
    return "detail" in words[1:]


def _stdin_ready(stdin):
    try:
        fd = stdin.fileno()
    except (AttributeError, OSError, ValueError):
        return False
    try:
        readable, _, _ = select.select([fd], [], [], 0)
        return bool(readable)
    except (OSError, ValueError):
        return False


def read_command(stdin, drain=False, max_drain=MAX_QUEUED_DRAIN):
    """Read the next 'sample [detail]' command, returning bool detail or None on EOF.
    Oversized lines (>256 bytes) are discarded safely. When drain is True, any
    already-queued commands on stdin are coalesced into one request (keeping
    detail=True if any queued request asked for it) so stale backlog cannot
    accumulate unboundedly."""
    detail = None
    skip_rest = False
    while detail is None:
        line = stdin.readline(256)
        if not line:
            return None
        ended = line.endswith(b"\n")
        if skip_rest:
            skip_rest = not ended
            continue
        if len(line) == 256 and not ended:
            skip_rest = True
            continue
        parsed = _parse_command(line)
        if parsed is not None:
            detail = parsed
    if drain:
        drained = 0
        while drained < max_drain and _stdin_ready(stdin):
            line = stdin.readline(256)
            if not line:
                break
            drained += 1
            ended = line.endswith(b"\n")
            if skip_rest:
                skip_rest = not ended
                continue
            if len(line) == 256 and not ended:
                skip_rest = True
                continue
            parsed = _parse_command(line)
            if parsed is True:
                detail = True
    return detail


def main(argv):
    sampler = Sampler()
    if "--once" in argv:
        detail = "--detail" in argv
        sampler.sample(detail)
        time.sleep(1.0)
        print(json.dumps(sampler.sample(detail), indent=2, ensure_ascii=False))
        return 0
    # Use the unbuffered raw stream so select() accurately reflects unread
    # kernel pipe backlog rather than bytes pre-fetched into BufferedReader.
    stdin = getattr(sys.stdin.buffer, "raw", sys.stdin.buffer)
    out = sys.stdout
    sampled = False
    while True:
        detail = read_command(stdin, drain=sampled)
        if detail is None:
            return 0
        try:
            s = sampler.sample(detail=detail)
        except Exception as exc:  # one bad read must not end the stream
            s = {"ok": False, "error": clean(type(exc).__name__, 40)}
        sampled = True
        try:
            out.write(json.dumps(s, separators=(",", ":"), ensure_ascii=False) + "\n")
            out.flush()
        except (BrokenPipeError, OSError):
            return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
