#!/usr/bin/python3 -I
"""Tests for bin/sampler.py against a fake /proc and /sys.

    python3 -I tests/test_sampler.py
"""

import contextlib
import importlib.machinery
import importlib.util
import io
import json
import os
import pathlib
import subprocess
import sys
import tempfile
import unittest

sys.dont_write_bytecode = True
ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "bin"))
import sampler  # noqa: E402

GB = 1 << 30


class Clock:
    def __init__(self):
        self.t = 1000.0

    def __call__(self):
        return self.t


class FakeNvml:
    def __init__(self, data=None):
        self.data = data
        self.asked = 0

    def ready(self, now):
        return self.data is not None

    def read(self, with_procs):
        self.asked += 1
        out = dict(self.data)
        if not with_procs:
            out.pop("procs", None)
        else:
            out["procs"] = dict(self.data.get("procs", {}))
        return out


class Tree:
    """A minimal /proc and /sys the sampler can read."""

    def __init__(self, base):
        self.base = pathlib.Path(base)

    def write(self, rel, text):
        p = self.base / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text)

    def link(self, rel, target):
        p = self.base / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        if p.is_symlink() or p.exists():
            p.unlink()
        p.symlink_to(target)

    def stat(self, user, idle, guest=0):
        self.write("proc/stat", (
            "cpu  %d 0 0 %d 0 0 0 0 %d 0\n"
            "cpu0 1 0 0 1 0 0 0 0 0 0\ncpu1 1 0 0 1 0 0 0 0 0 0\n"
            "cpu2 1 0 0 1 0 0 0 0 0 0\ncpu3 1 0 0 1 0 0 0 0 0 0\n"
            "procs_running 5\nprocs_blocked 1\n") % (user, idle, guest))

    def process(self, pid, comm, utime, start=100, rss_pages=1000, ppid=1, cmdline=b"", threads=None):
        rest = ["S", str(ppid)] + ["0"] * 9 + [str(utime), "0"] + ["0"] * 6 + [str(start), "0", str(rss_pages)] + ["0"] * 20
        self.write("proc/%d/stat" % pid, "%d (%s) %s\n" % (pid, comm, " ".join(rest)))
        (self.base / ("proc/%d/cmdline" % pid)).write_bytes(cmdline)
        for tid, (tcomm, tticks) in (threads or {}).items():
            trest = ["S", str(ppid)] + ["0"] * 9 + [str(tticks), "0"] + ["0"] * 30
            self.write("proc/%d/task/%d/stat" % (pid, tid), "%d (%s) %s\n" % (tid, tcomm, " ".join(trest)))

    def basics(self):
        self.stat(100, 900)
        self.write("proc/meminfo", "MemTotal: 32000000 kB\nMemFree: 1000000 kB\nMemAvailable: 16000000 kB\n"
                                   "SwapTotal: 8000000 kB\nSwapFree: 7000000 kB\n")
        self.write("proc/loadavg", "1.50 1.00 0.50 2/300 4000\n")
        self.write("proc/uptime", "7200.55 50000.00\n")
        for res in ("cpu", "memory", "io"):
            self.write("proc/pressure/" + res, "some avg10=1.00 avg60=0.00 avg300=0.00 total=0\n"
                                               "full avg10=0.00 avg60=0.00 avg300=0.00 total=0\n")
        self.net(1000, 2000, 50000, 60000)
        self.write("proc/diskstats",
                   " 259 0 nvme0n1 10 0 1000 0 10 0 2000 0 0 0 0\n"
                   " 259 1 nvme0n1p1 10 0 999999 0 10 0 999999 0 0 0 0\n"
                   " 254 0 dm-0 10 0 999999 0 10 0 999999 0 0 0 0\n")
        for i in range(4):
            self.write("sys/devices/system/cpu/cpu%d/cpufreq/scaling_cur_freq" % i, "4600000\n")
            self.write("sys/devices/system/cpu/cpu%d/cpufreq/cpuinfo_max_freq" % i, "5000000\n")
            self.write("sys/devices/system/cpu/cpu%d/thermal_throttle/core_throttle_count" % i, "0\n")
            self.write("sys/devices/system/cpu/cpu%d/thermal_throttle/package_throttle_count" % i, "0\n")
        hw = "sys/class/hwmon/hwmon4/"
        self.write(hw + "name", "coretemp\n")
        self.write(hw + "temp1_label", "Package id 0\n")
        self.write(hw + "temp1_input", "83000\n")
        self.write(hw + "temp1_max", "84000\n")
        self.write(hw + "temp1_crit", "100000\n")
        self.write("sys/class/hwmon/hwmon1/name", "nvme\n")
        self.write("sys/class/hwmon/hwmon1/temp1_label", "Composite\n")
        self.write("sys/class/hwmon/hwmon1/temp1_input", "35850\n")
        (self.base / "proc").mkdir(exist_ok=True)

    def net(self, eth_rx, eth_tx, vpn_rx, vpn_tx):
        self.write("proc/net/dev",
                   "Inter-|   Receive |  Transmit\n face |bytes packets|bytes\n"
                   "    lo: 999 0 0 0 0 0 0 0 999 0 0 0 0 0 0 0\n"
                   "enp4s0: %d 0 0 0 0 0 0 0 %d 0 0 0 0 0 0 0\n"
                   "proton0: %d 0 0 0 0 0 0 0 %d 0 0 0 0 0 0 0\n" % (eth_rx, eth_tx, vpn_rx, vpn_tx))
        (self.base / "sys/class/net/enp4s0/device").mkdir(parents=True, exist_ok=True)
        (self.base / "sys/class/net/proton0").mkdir(parents=True, exist_ok=True)


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.tree = Tree(self.tmp.name)
        self.tree.basics()
        self.clock = Clock()
        self.nvml = FakeNvml()

    def tearDown(self):
        self.tmp.cleanup()

    def sampler(self):
        s = sampler.Sampler(root=self.tmp.name, clock=self.clock, nvml=self.nvml)
        s.hz = 100
        s.page = 4096
        return s

    def two(self, s, detail=False, step=2.0, between=None):
        s.sample(detail)
        if between:
            between()
        self.clock.t += step
        return s.sample(detail)


class Counters(Base):
    def test_cpu_busy_from_the_delta_and_guest_not_counted_twice(self):
        s = self.sampler()
        out = self.two(s, between=lambda: self.tree.stat(400, 1000, guest=10000))
        # 300 busy ticks of 400 total; guest time is already inside user.
        self.assertAlmostEqual(out["cpu"]["busy"], 0.75, places=3)
        self.assertEqual(out["cores"], 4)
        self.assertEqual(out["cpu"]["running"], 5)

    def test_first_sample_has_no_rates(self):
        out = self.sampler().sample()
        self.assertIsNone(out["cpu"]["busy"])
        self.assertIsNone(out["net"]["rx"])

    def test_network_counts_only_real_interfaces(self):
        s = self.sampler()
        out = self.two(s, between=lambda: self.tree.net(3000, 4000, 9e9, 9e9))
        # The VPN tunnel restates traffic the NIC already carried.
        self.assertEqual(out["net"]["rx"], 1000.0)
        self.assertEqual(out["net"]["tx"], 1000.0)

    def test_disk_counts_whole_disks_only(self):
        s = self.sampler()
        def more():
            self.tree.write("proc/diskstats",
                            " 259 0 nvme0n1 10 0 3000 0 10 0 2000 0 0 0 0\n"
                            " 259 1 nvme0n1p1 10 0 1 0 10 0 1 0 0 0 0\n")
        out = self.two(s, between=more)
        self.assertEqual(out["disk"]["read"], 2000 * 512 / 2)
        self.assertEqual(out["disk"]["write"], 0)

    def test_counter_reset_gives_no_rate(self):
        s = self.sampler()
        out = self.two(s, between=lambda: self.tree.net(10, 10, 0, 0))
        self.assertIsNone(out["net"]["rx"])

    def test_memory_and_load(self):
        out = self.sampler().sample()
        self.assertEqual(out["mem"]["total"], 32000000 * 1024)
        self.assertEqual(out["mem"]["available"], 16000000 * 1024)
        self.assertEqual(out["load"], [1.5, 1.0, 0.5])
        self.assertEqual(out["psi"]["cpuSome"], 1.0)

    def test_clocks(self):
        out = self.sampler().sample()
        self.assertEqual(out["cpu"]["mhz"], 4600)
        self.assertEqual(out["cpu"]["maxMhz"], 5000)


class Heat(Base):
    def test_the_throttle_point_is_tjmax_not_the_fan_target(self):
        out = self.sampler().sample()
        self.assertEqual(out["temp"]["cpu"], 83.0)
        # coretemp's _max (84) is the fan target; _crit (100) is TjMax.
        self.assertEqual(out["temp"]["cpuLimit"], 100.0)

    def test_throttling_comes_from_the_kernel_counters(self):
        s = self.sampler()
        out = s.sample()
        self.assertTrue(out["cpu"]["throttleKnown"])
        self.assertFalse(out["cpu"]["throttling"])
        self.assertFalse(out["cpu"]["throttledBefore"])
        self.assertIsNone(out["cpu"]["throttledAgo"])
        self.tree.write("sys/devices/system/cpu/cpu2/thermal_throttle/core_throttle_count", "3\n")
        self.clock.t += 2
        out = s.sample()
        self.assertTrue(out["cpu"]["throttling"])
        self.assertTrue(out["flags"]["cpuThrottling"])
        self.clock.t += 120
        out = s.sample()
        self.assertFalse(out["cpu"]["throttling"])
        self.assertTrue(out["cpu"]["throttledBefore"])
        self.assertEqual(out["cpu"]["throttledAgo"], 120)

    def test_no_counters_means_unknown_not_fine(self):
        for i in range(4):
            os.unlink(os.path.join(self.tmp.name, "sys/devices/system/cpu/cpu%d/thermal_throttle/core_throttle_count" % i))
            os.unlink(os.path.join(self.tmp.name, "sys/devices/system/cpu/cpu%d/thermal_throttle/package_throttle_count" % i))
        out = self.sampler().sample()
        self.assertFalse(out["cpu"]["throttleKnown"])

    def test_nvme_is_read_only_while_detailed_and_at_most_twice_a_minute(self):
        s = self.sampler()
        self.assertIsNone(s.sample()["temp"]["nvme"])
        self.assertEqual(s.sample(True)["temp"]["nvme"], 35.85)
        self.tree.write("sys/class/hwmon/hwmon1/temp1_input", "50000\n")
        self.clock.t += 10
        self.assertEqual(s.sample(True)["temp"]["nvme"], 35.85)
        self.clock.t += 25
        self.assertEqual(s.sample(True)["temp"]["nvme"], 50.0)

    def test_amd_has_no_invented_limit(self):
        hw = "sys/class/hwmon/hwmon4/"
        self.tree.write(hw + "name", "k10temp\n")
        self.tree.write(hw + "temp1_label", "Tctl\n")
        out = self.sampler().sample()
        self.assertEqual(out["temp"]["cpu"], 83.0)
        self.assertIsNone(out["temp"]["cpuLimit"])


class Gpu(Base):
    def card(self, vendor, status="active"):
        dev = "sys/devices/pci0000:00/0000:01:00.0"
        self.tree.write(dev + "/vendor", vendor + "\n")
        self.tree.write(dev + "/power/runtime_status", status + "\n")
        self.tree.link("sys/class/drm/card1/device", os.path.join(self.tmp.name, dev))
        return dev

    def test_nvidia_through_nvml(self):
        self.card("0x10de")
        self.nvml.data = {"vendor": "nvidia", "name": "RTX 3080", "util": 0.95, "memUsed": 7 * GB,
                          "memTotal": 10 * GB, "temp": 62, "tempLimit": 93, "throttle": "", "procs": {42: GB}}
        out = self.sampler().sample()
        self.assertEqual(out["gpu"]["util"], 0.95)
        self.assertNotIn("procs", out["gpu"])

    def test_a_sleeping_gpu_is_not_woken(self):
        self.card("0x10de", status="suspended")
        self.nvml.data = {"vendor": "nvidia", "util": 0.5}
        out = self.sampler().sample()
        self.assertEqual(out["gpu"], {"vendor": "nvidia", "asleep": True})
        self.assertEqual(self.nvml.asked, 0)

    def test_amd_from_sysfs(self):
        dev = self.card("0x1002")
        self.tree.write(dev + "/gpu_busy_percent", "64\n")
        self.tree.write(dev + "/mem_info_vram_used", str(4 * GB) + "\n")
        self.tree.write(dev + "/mem_info_vram_total", str(16 * GB) + "\n")
        self.tree.write(dev + "/hwmon/hwmon9/temp2_label", "junction\n")
        self.tree.write(dev + "/hwmon/hwmon9/temp2_input", "71000\n")
        self.tree.write(dev + "/hwmon/hwmon9/temp2_crit", "110000\n")
        self.tree.write(dev + "/hwmon/hwmon9/power1_average", "180000000\n")
        out = self.sampler().sample()
        g = out["gpu"]
        self.assertEqual((g["vendor"], g["util"], g["memUsed"], g["temp"], g["tempLimit"], g["power"]),
                         ("amd", 0.64, 4 * GB, 71.0, 110.0, 180))

    def test_vram_full_is_a_flag(self):
        self.card("0x10de")
        self.nvml.data = {"vendor": "nvidia", "util": 0.2, "memUsed": int(9.8 * GB), "memTotal": 10 * GB, "throttle": ""}
        self.assertTrue(self.sampler().sample()["flags"]["vramFull"])

    def test_gpu_names_are_short(self):
        self.assertEqual(sampler.short_gpu_name("NVIDIA GeForce RTX 3080 Lite Hash Rate"), "RTX 3080")
        self.assertEqual(sampler.short_gpu_name("AMD Radeon RX 7900 XTX"), "RX 7900 XTX")


BL4 = (b"X:\\Pirate-Games\\Repack\\Borderlands-4-Repack\\Borderlands 4\\OakGame\\Binaries\\Win64\\"
       b"Borderlands4.exe\0OakGame\0")


class Names(unittest.TestCase):
    def name(self, comm, argv, kthread=False):
        return sampler.describe(comm, argv, kthread)

    def test_a_proton_game_gets_its_title_not_its_thread_name(self):
        self.assertEqual(self.name("GameThread", [a.decode() for a in BL4.split(b"\0") if a]), ("Borderlands 4", True))

    def test_titles_from_common_layouts(self):
        cases = {
            "C:\\Games\\Call of Duty 4\\game\\sp\\cod-sp.exe": "Call of Duty 4",
            "Z:\\home\\me\\.steam\\steamapps\\common\\ELDEN RING\\Game\\eldenring.exe": "ELDEN RING",
            "/srv/games/Cyberpunk 2077/bin/x64/Cyberpunk2077.exe": "Cyberpunk 2077",
            "C:\\x\\sp26\\sp26-cod.exe": "Sp26-cod",
            "C:\\Games\\OakGame-Win64-Shipping.exe": "OakGame",
        }
        for argv0, want in cases.items():
            self.assertEqual(sampler.exe_title(argv0), want, argv0)

    def test_wine_plumbing_is_grouped_but_never_a_game(self):
        self.assertEqual(self.name("services.exe", ["C:\\windows\\system32\\services.exe"]), ("services.exe", False))

    def test_cut_off_names_get_their_full_file_name(self):
        self.assertEqual(self.name("steamwebhelper", ["/usr/lib/steam/steamwebhelper"])[0], "steamwebhelper")
        self.assertEqual(self.name("xdg-desktop-por", ["/usr/lib/xdg-desktop-portal-hyprland"])[0],
                         "xdg-desktop-portal-hyprland")

    def test_scripts_are_named_by_the_script(self):
        self.assertEqual(self.name("python3", ["/usr/bin/python3", "-I", "-S", "/x/sampler.py"])[0], "sampler.py")
        self.assertEqual(self.name("python3", ["python3", "-m", "http.server"])[0], "http.server")
        self.assertEqual(self.name("python3", ["python3", "-c", "secret-looking code"])[0], "python3")
        self.assertEqual(self.name("node", ["node", "--token=abc"])[0], "node")

    def test_kernel_threads_lose_their_suffix(self):
        self.assertEqual(self.name("kworker/u32:5-events", [], True), ("kworker", False))

    def test_names_cannot_carry_markup_or_controls(self):
        self.assertEqual(sampler.clean("a<img src=x>b\u202e\x07c&"), "aimg src=xbc")
        self.assertEqual(len(sampler.clean("x" * 500)), sampler.NAME_MAX)


class Processes(Base):
    def test_per_process_cpu_grouping_and_reuse(self):
        t = self.tree
        t.process(10, "steamwebhelper", 100, cmdline=b"/usr/lib/steam/steamwebhelper\0")
        t.process(11, "steamwebhelper", 100, cmdline=b"/usr/lib/steam/steamwebhelper\0")
        t.process(20, "GameThread", 1000, rss_pages=2_000_000, cmdline=BL4)
        t.process(30, "bash", 50, cmdline=b"bash\0")
        self.nvml.data = None
        s = self.sampler()
        first = s.sample(True)
        self.assertFalse(first["topReady"])
        self.assertEqual(first["top"]["cpu"], [])
        t.process(10, "steamwebhelper", 120, cmdline=b"/usr/lib/steam/steamwebhelper\0")
        t.process(11, "steamwebhelper", 110, cmdline=b"/usr/lib/steam/steamwebhelper\0")
        t.process(20, "GameThread", 3000, rss_pages=2_000_000, cmdline=BL4)
        # pid 30 was reused by a new process with fewer ticks: no negative,
        # no inherited history.
        t.process(30, "bash", 5, start=999, cmdline=b"bash\0")
        self.clock.t += 2
        out = s.sample(True)
        rows = {r["name"]: r for r in out["top"]["cpu"]}
        self.assertEqual(rows["Borderlands 4"]["cpu"], 1000.0)
        self.assertTrue(rows["Borderlands 4"]["game"])
        self.assertEqual(rows["steamwebhelper"]["n"], 2)
        self.assertEqual(rows["steamwebhelper"]["cpu"], 15.0)
        self.assertNotIn("bash", rows)
        self.assertEqual(out["top"]["mem"][0]["name"], "Borderlands 4")

    def test_a_stale_window_gives_no_cpu_figures(self):
        self.tree.process(20, "GameThread", 1000, cmdline=BL4)
        s = self.sampler()
        s.sample(True)
        self.tree.process(20, "GameThread", 9000, cmdline=BL4)
        self.clock.t += 600
        out = s.sample(True)
        self.assertEqual(out["top"]["cpu"], [])

    def test_shader_compiles_are_explained(self):
        t = self.tree
        threads = {201: ("PSOPrecompile 1", 0), 202: ("PSOPrecompile 2", 0), 203: ("RenderThread", 0)}
        t.process(20, "GameThread", 0, cmdline=BL4, threads=threads)
        self.nvml.data = None
        s = self.sampler()
        s.sample(True)
        threads = {201: ("PSOPrecompile 1", 190), 202: ("PSOPrecompile 2", 190), 203: ("RenderThread", 100)}
        t.process(20, "GameThread", 480, cmdline=BL4, threads=threads)
        self.clock.t += 2
        s.sample(True)  # the thread pass needs a window of its own
        threads = {201: ("PSOPrecompile 1", 380), 202: ("PSOPrecompile 2", 380), 203: ("RenderThread", 200)}
        t.process(20, "GameThread", 960, cmdline=BL4, threads=threads)
        self.clock.t += 2
        out = s.sample(True)
        self.assertEqual(out["shaderCpu"], 190.0)
        self.assertEqual(out["why"]["level"], "info")
        self.assertIn("Borderlands 4 is compiling shaders", out["why"]["text"])
        self.assertFalse(out["topTruncated"])

    def test_walk_respects_process_count_budget(self):
        t = self.tree
        for pid in range(100, 125):
            t.process(pid, "worker%d" % pid, 50, rss_pages=20000, cmdline=b"/usr/bin/worker\0")
        s = sampler.Sampler(root=self.tmp.name, clock=self.clock, nvml=self.nvml, max_walk_procs=5)
        s.hz, s.page = 100, 4096
        out = s.sample(True)
        self.assertTrue(out["ok"])
        self.assertTrue(out["topTruncated"])
        self.assertLessEqual(len(s.proc_prev[1]), 5)
        self.assertLessEqual(len(s.names), 5)

        full = self.sampler()
        out_full = full.sample(True)
        self.assertFalse(out_full["topTruncated"])
        self.assertEqual(len(full.proc_prev[1]), 25)

    def test_walk_respects_monotonic_time_budget(self):
        t = self.tree
        for pid in range(200, 220):
            threads = {pid * 10 + 1: ("PSOPrecompile 1", 500)}
            t.process(pid, "GameThread", 100, rss_pages=20000, cmdline=BL4, threads=threads)

        class SteppingClock:
            def __init__(self):
                self.t = 1000.0

            def __call__(self):
                self.t += 0.4
                return self.t

        clock = SteppingClock()
        s = sampler.Sampler(root=self.tmp.name, clock=clock, nvml=self.nvml, max_walk_seconds=1.0)
        s.hz, s.page = 100, 4096
        out = s.sample(True)
        self.assertTrue(out["ok"])
        self.assertTrue(out["topTruncated"])
        self.assertGreater(len(s.proc_prev[1]), 0)
        self.assertLess(len(s.proc_prev[1]), 20)
        self.assertEqual(out["shaderCpu"], 0)

    def test_shader_cpu_respects_thread_and_time_budgets(self):
        t = self.tree
        threads = {300 + i: ("PSOPrecompile %d" % i, 100) for i in range(12)}
        t.process(20, "GameThread", 500, cmdline=BL4, threads=threads)

        s = sampler.Sampler(root=self.tmp.name, clock=self.clock, nvml=self.nvml, max_shader_threads=4)
        s.hz, s.page = 100, 4096
        s.shader_cpu(self.clock.t, 20)
        self.assertLessEqual(len(s.thread_prev[2]), 4)

        s_zero = sampler.Sampler(root=self.tmp.name, clock=self.clock, nvml=self.nvml, max_shader_seconds=0.0)
        s_zero.hz, s_zero.page = 100, 4096
        self.assertEqual(s_zero.shader_cpu(self.clock.t, 20), 0.0)
        self.assertEqual(len(s_zero.thread_prev[2]), 0)


def sample(**over):
    s = {
        "cores": 16,
        "cpu": {"busy": 0.2},
        "mem": {"total": 32 * GB, "available": 16 * GB},
        "psi": {},
        "temp": {"cpuLimit": 100.0},
        "gpu": None,
        "flags": {},
        "top": {"cpu": [], "mem": [], "vram": []},
    }
    s.update(over)
    return s


def row(name, cpu=0.0, rss=0, vram=0, game=False):
    return {"name": name, "pid": 1, "n": 1, "cpu": cpu, "rss": rss, "vram": vram, "game": game}


class Explain(unittest.TestCase):
    def test_warnings_come_first(self):
        s = sample(flags={"cpuThrottling": True, "vramFull": True},
                   top={"cpu": [row("fossilize_replay", 900)], "mem": [], "vram": []})
        why = sampler.explain(s)
        self.assertEqual(why["level"], "warn")
        self.assertIn("throttling at 100°C", why["text"])

    def test_vram_full_names_the_holder(self):
        why = sampler.explain(sample(flags={"vramFull": True}, top={"cpu": [], "mem": [], "vram": [row("Borderlands 4", vram=9 * GB)]}))
        self.assertIn("Borderlands 4 holds 9.0 GB", why["text"])
        self.assertIn("popups", why["text"])

    def test_steam_shader_precache(self):
        why = sampler.explain(sample(top={"cpu": [row("fossilize_replay", 800)], "mem": [], "vram": []}))
        self.assertIn("Steam is pre-compiling shaders", why["text"])

    def test_builds(self):
        why = sampler.explain(sample(top={"cpu": [row("cc1plus", 300), row("ld", 90)], "mem": [], "vram": []}))
        self.assertEqual(why["text"], "A build is running (cc1plus).")

    def test_a_game_on_the_gpu_is_normal(self):
        why = sampler.explain(sample(gpu={"util": 0.97}, top={"cpu": [row("Borderlands 4", 250, game=True)], "mem": [],
                                                             "vram": [row("Borderlands 4", vram=6 * GB, game=True)]}))
        self.assertIn("keeping the GPU busy. That's normal", why["text"])

    def test_one_hungry_program(self):
        why = sampler.explain(sample(cpu={"busy": 0.8}, top={"cpu": [row("blender", 1200)], "mem": [], "vram": []}))
        self.assertEqual(why["text"], "blender is encoding.")
        why = sampler.explain(sample(cpu={"busy": 0.8}, top={"cpu": [row("myapp", 1200)], "mem": [], "vram": []}))
        self.assertEqual(why["text"], "myapp is using 12.0 cores.")

    def test_quiet_machines_say_nothing(self):
        self.assertIsNone(sampler.explain(sample(top={"cpu": [row("Hyprland", 8)], "mem": [], "vram": []})))


class Flags(unittest.TestCase):
    def flags(self, **over):
        s = {"cpu": {}, "psi": {}, "mem": {"total": 100, "available": 50}, "gpu": None}
        s.update(over)
        return sampler.flags(s)

    def test_busy_is_not_a_stall(self):
        f = self.flags(cpu={"busy": 1.0}, psi={"cpuSome": 90})
        self.assertFalse(any(f.values()))

    def test_stalls(self):
        self.assertTrue(self.flags(psi={"memFull": 6})["memStall"])
        self.assertTrue(self.flags(mem={"total": 100, "available": 2})["memStall"])
        self.assertTrue(self.flags(psi={"ioFull": 12})["ioStall"])
        self.assertTrue(self.flags(gpu={"throttle": "thermal"})["gpuThermal"])
        self.assertFalse(self.flags(gpu={"throttle": "power"})["gpuThermal"])


class Reading(unittest.TestCase):
    def test_refuses_fifos_and_symlinks(self):
        with tempfile.TemporaryDirectory() as d:
            fifo = os.path.join(d, "fifo")
            os.mkfifo(fifo)
            self.assertIsNone(sampler.read_bytes(fifo))
            real = os.path.join(d, "real")
            pathlib.Path(real).write_text("1\n")
            os.symlink(real, os.path.join(d, "link"))
            self.assertIsNone(sampler.read_bytes(os.path.join(d, "link")))
            self.assertEqual(sampler.read_int(real), 1)

    def test_oversized_reads_are_refused_not_truncated(self):
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, "big")
            pathlib.Path(p).write_text("x" * 100)
            self.assertIsNone(sampler.read_bytes(p, limit=99))
            self.assertEqual(len(sampler.read_bytes(p, limit=100)), 100)


class Stream(unittest.TestCase):
    def test_one_line_per_request_and_eof_ends_it(self):
        proc = subprocess.Popen(["/usr/bin/python3", "-I", "-S", str(ROOT / "bin" / "sampler.py")],
                                stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        try:
            proc.stdin.write(b"sample\nnonsense\nsample detail\n")
            proc.stdin.flush()
            first = json.loads(proc.stdout.readline())
            second = json.loads(proc.stdout.readline())
            proc.stdin.close()
            self.assertEqual(proc.wait(timeout=10), 0)
        finally:
            if proc.poll() is None:
                proc.kill()
        err = proc.stderr.read()
        proc.stdout.close()
        proc.stderr.close()
        self.assertTrue(first["ok"])
        self.assertFalse(first["detail"])
        self.assertTrue(second["detail"])
        self.assertIn("top", second)
        self.assertEqual(err, b"")

    def test_queued_stale_requests_are_coalesced(self):
        proc = subprocess.Popen(["/usr/bin/python3", "-I", "-S", str(ROOT / "bin" / "sampler.py")],
                                stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        try:
            proc.stdin.write(b"sample\n")
            proc.stdin.flush()
            first = json.loads(proc.stdout.readline())
            # Flood stdin with stale requests while the stream is active; all
            # queued lines must coalesce into one fresh sample preserving detail.
            proc.stdin.write(b"sample\n" * 24 + b"sample detail\n")
            proc.stdin.flush()
            proc.stdin.close()
            rest = [json.loads(line) for line in proc.stdout.read().splitlines() if line.strip()]
            self.assertEqual(proc.wait(timeout=10), 0)
        finally:
            if proc.poll() is None:
                proc.kill()
        err = proc.stderr.read()
        proc.stdout.close()
        proc.stderr.close()
        self.assertTrue(first["ok"])
        self.assertFalse(first["detail"])
        self.assertEqual(len(rest), 1)
        self.assertTrue(rest[0]["ok"])
        self.assertTrue(rest[0]["detail"])
        self.assertIn("top", rest[0])
        self.assertEqual(err, b"")

    def test_oversized_stdin_line_is_discarded(self):
        proc = subprocess.Popen(["/usr/bin/python3", "-I", "-S", str(ROOT / "bin" / "sampler.py")],
                                stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        try:
            proc.stdin.write(b"x" * 300 + b"sample\n" + b"sample\n")
            proc.stdin.flush()
            proc.stdin.close()
            lines = [json.loads(line) for line in proc.stdout.read().splitlines() if line.strip()]
            self.assertEqual(proc.wait(timeout=10), 0)
        finally:
            if proc.poll() is None:
                proc.kill()
        err = proc.stderr.read()
        proc.stdout.close()
        proc.stderr.close()
        self.assertEqual(len(lines), 1)
        self.assertTrue(lines[0]["ok"])
        self.assertFalse(lines[0]["detail"])
        self.assertEqual(err, b"")


def load_cli():
    loader = importlib.machinery.SourceFileLoader("sysload_cli", str(ROOT / "bin" / "sysload-cli"))
    module = importlib.util.module_from_spec(importlib.util.spec_from_loader(loader.name, loader))
    loader.exec_module(module)
    return module


class CliTest(unittest.TestCase):
    """The CLI reads what the sampler writes, key for key."""

    def run_cli(self, sample, *args):
        cli = load_cli()
        cli.sample = lambda detail=False: (0, sample)
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.assertEqual(cli.main(list(args)), 0)
        return out.getvalue().strip()

    SAMPLE = {"ok": True, "cpu": {"busy": 0.42}, "gpu": {"util": 0.95, "memUsed": 2 * GB, "memTotal": 8 * GB},
              "mem": {"total": 32 * GB, "available": 24 * GB}, "flags": {}}

    def test_loads_are_percentages(self):
        self.assertEqual(self.run_cli(self.SAMPLE), "Flat out (GPU 95%) \u2014 CPU 42%  GPU 95%  RAM 25%")

    def test_a_stall_reads_as_struggling(self):
        stuck = dict(self.SAMPLE, flags={"memStall": True, "gpuThermal": True, "ioStall": False})
        bar = json.loads(self.run_cli(stuck, "--waybar"))
        self.assertEqual(bar["class"], "critical")
        self.assertIn("Struggling: GPU heat, memory", bar["tooltip"])
        self.assertIn("CPU: 42%", bar["tooltip"])


if __name__ == "__main__":
    unittest.main(verbosity=1)
