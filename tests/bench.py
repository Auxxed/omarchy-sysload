#!/usr/bin/python3 -I
"""Baseline/after benchmark for bin/sampler.py."""

import sys
sys.dont_write_bytecode = True

import importlib.util
import os
import pathlib
import tempfile
import time

ROOT = pathlib.Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("sysload_sampler", ROOT / "bin" / "sampler.py")
S = importlib.util.module_from_spec(spec)
spec.loader.exec_module(S)


def build_fake_root(td, n_procs=300, n_cpus=16):
    os.makedirs(f"{td}/proc/pressure", exist_ok=True)
    os.makedirs(f"{td}/proc/net", exist_ok=True)
    with open(f"{td}/proc/stat", "w") as f:
        f.write("cpu  1000 10 500 8000 50 0 10 0 0 0\n")
        for i in range(n_cpus):
            f.write(f"cpu{i} 100 1 50 800 5 0 1 0 0 0\n")
        f.write("procs_running 3\nprocs_blocked 0\n")
    with open(f"{td}/proc/meminfo", "w") as f:
        f.write("MemTotal:       32768000 kB\nMemAvailable:   16384000 kB\nSwapTotal: 8192000 kB\nSwapFree: 8192000 kB\n")
    for r in ("cpu", "memory", "io"):
        with open(f"{td}/proc/pressure/{r}", "w") as f:
            f.write("some avg10=0.50 avg60=0.20 avg300=0.10 total=100\nfull avg10=0.10 avg60=0.05 avg300=0.02 total=50\n")
    with open(f"{td}/proc/loadavg", "w") as f:
        f.write("1.25 1.10 0.95 2/300 5000\n")
    with open(f"{td}/proc/uptime", "w") as f:
        f.write("12345.67 98765.43\n")
    with open(f"{td}/proc/net/dev", "w") as f:
        f.write("Inter-|\n face |\n  eth0: 1000000 100 0 0 0 0 0 0 500000 50 0 0 0 0 0 0\n")
    with open(f"{td}/proc/diskstats", "w") as f:
        for i in range(4):
            f.write(f" 259 {i} nvme{i}n1 100 0 2000 50 80 0 1500 40 0 30 90\n")
            f.write(f" 259 {i+10} nvme{i}n1p1 100 0 2000 50 80 0 1500 40 0 30 90\n")
    os.makedirs(f"{td}/sys/class/net/eth0/device", exist_ok=True)
    for i in range(n_cpus):
        d = f"{td}/sys/devices/system/cpu/cpu{i}"
        os.makedirs(f"{d}/cpufreq", exist_ok=True)
        os.makedirs(f"{d}/thermal_throttle", exist_ok=True)
        with open(f"{d}/cpufreq/scaling_cur_freq", "w") as f:
            f.write("4200000\n")
        with open(f"{d}/cpufreq/cpuinfo_max_freq", "w") as f:
            f.write("5500000\n")
        with open(f"{d}/thermal_throttle/core_throttle_count", "w") as f:
            f.write("0\n")
        with open(f"{d}/thermal_throttle/package_throttle_count", "w") as f:
            f.write("0\n")
    for p in range(100, 100 + n_procs):
        pd = f"{td}/proc/{p}"
        os.makedirs(pd, exist_ok=True)
        comm = f"worker_{p % 25}" if p % 10 else "Borderlands4.ex"
        utime = 500 + p * 3
        rss = 20000 if p % 8 == 0 else 2000
        with open(f"{pd}/stat", "w") as f:
            f.write(f"{p} ({comm}) S 1 1 1 0 -1 4194304 0 0 0 0 {utime} 50 0 0 20 0 1 0 {1000+p} 0 {rss} 0\n")
        with open(f"{pd}/cmdline", "wb") as f:
            if p % 10 == 0:
                f.write(b"Z:\\Games\\Borderlands 4\\OakGame\\Binaries\\Win64\\Borderlands4.exe\0")
            else:
                f.write(f"/usr/bin/worker_{p % 25}\0--run\0".encode())


def main():
    with tempfile.TemporaryDirectory() as td:
        build_fake_root(td)
        now = [100.0]
        class DummyNvml:
            def ready(self, t): return False
        sampler = S.Sampler(root=td, clock=lambda: now[0], nvml=DummyNvml())
        sampler.sample(detail=True)
        now[0] += 1.0
        sampler.sample(detail=True)

        iters = 40
        t0 = time.perf_counter()
        sink = 0
        for _ in range(iters):
            now[0] += 1.0
            res = sampler.sample(detail=True)
            sink += len(res["top"]["mem"]) + res["cores"]
        dt = (time.perf_counter() - t0) * 1000
        print(f"Sampler.sample(detail=True, 300 procs, 16 cpus): {dt:.2f} ms total ({dt/iters:.2f} ms/op, sink={sink})")

        iters2 = 200
        t0 = time.perf_counter()
        sink2 = 0
        for _ in range(iters2):
            now[0] += 1.0
            res = sampler.sample(detail=False)
            sink2 += res["cores"]
        dt2 = (time.perf_counter() - t0) * 1000
        print(f"Sampler.sample(detail=False, 16 cpus): {dt2:.2f} ms total ({dt2/iters2:.2f} ms/op, sink={sink2})")


if __name__ == "__main__":
    main()
