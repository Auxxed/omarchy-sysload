#!/usr/bin/python3 -I
"""Hypothesis property tests for bin/sampler.py (historical fixes & edge cases)."""

import sys
sys.dont_write_bytecode = True

import importlib.util
import math
import os
import pathlib
import tempfile
from hypothesis import given, settings, strategies as st

ROOT = pathlib.Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("sysload_sampler", ROOT / "bin" / "sampler.py")
S = importlib.util.module_from_spec(spec)
spec.loader.exec_module(S)


@settings(max_examples=100, deadline=None)
@given(
    v=st.one_of(
        st.floats(allow_nan=True, allow_infinity=True),
        st.integers(-1000000, 1000000),
        st.booleans(),
        st.none(),
        st.text(max_size=12),
    )
)
def test_finite_rejects_bool_nan_inf(v):
    res = S.finite(v)
    if isinstance(v, bool) or v is None:
        assert res is None
    else:
        try:
            f = float(v)
        except (TypeError, ValueError):
            assert res is None
            return
        if not math.isfinite(f):
            assert res is None
        else:
            assert res == round(f, 2)


@settings(max_examples=80, deadline=None)
@given(
    mem_total=st.one_of(st.none(), st.integers(0, 1 << 40)),
    mem_avail=st.one_of(st.none(), st.integers(0, 1 << 40)),
    vram_total=st.one_of(st.none(), st.integers(0, 1 << 36)),
    vram_used=st.one_of(st.none(), st.integers(0, 1 << 36)),
    mem_psi=st.one_of(st.none(), st.floats(0, 100, allow_nan=False)),
    io_psi=st.one_of(st.none(), st.floats(0, 100, allow_nan=False)),
    cpu_thr=st.booleans(),
    gpu_thr=st.sampled_from(["", "thermal", "power"]),
)
def test_flags_never_raises_on_none_fields(mem_total, mem_avail, vram_total, vram_used, mem_psi, io_psi, cpu_thr, gpu_thr):
    sample = {
        "cpu": {"throttling": cpu_thr},
        "mem": {"total": mem_total, "available": mem_avail},
        "psi": {"memFull": mem_psi, "ioFull": io_psi},
        "gpu": {"memTotal": vram_total, "memUsed": vram_used, "throttle": gpu_thr},
    }
    f = S.flags(sample)
    assert set(f) == {"cpuThrottling", "gpuThermal", "memStall", "ioStall", "vramFull"}
    assert all(isinstance(v, bool) for v in f.values())
    assert f["cpuThrottling"] is cpu_thr
    assert f["gpuThermal"] is (gpu_thr == "thermal")


@settings(max_examples=80, deadline=None)
@given(
    stat_text=st.text(alphabet="cpu0123456789 \n_procsrunningblockedxyz", max_size=200),
    disk_text=st.text(alphabet="nvme0123456789sda \nxyz", max_size=200),
    task_stat=st.text(alphabet="0123456789() Sshaderxyz\n", max_size=120),
)
def test_malformed_proc_and_shader_stat_never_crash_commit_84ac77b(stat_text, disk_text, task_stat):
    # Commit 84ac77b: guard shader_cpu stat parsing + malformed /proc/stat & /proc/diskstats
    with tempfile.TemporaryDirectory() as td:
        os.makedirs(f"{td}/proc/100/task/101", exist_ok=True)
        with open(f"{td}/proc/stat", "w") as f:
            f.write(stat_text)
        with open(f"{td}/proc/diskstats", "w") as f:
            f.write(disk_text)
        with open(f"{td}/proc/100/task/101/stat", "w") as f:
            f.write(task_stat)
        s = S.Sampler(root=td, clock=lambda: 10.0)
        st_res = s.read_stat()
        assert isinstance(st_res["cores"], int)
        rd, wr = s.read_disk()
        assert rd >= 0 and wr >= 0
        assert s.shader_cpu(10.0, 100) >= 0.0
        assert s.shader_cpu(11.0, 100) >= 0.0


@settings(max_examples=80, deadline=None)
@given(
    comm=st.text(max_size=60),
    argv=st.lists(st.text(max_size=80), max_size=6),
    kthread=st.booleans(),
)
def test_describe_sanitizes_and_bounds_name(comm, argv, kthread):
    name, game = S.describe(comm, argv, kthread)
    assert isinstance(name, str) and len(name) <= S.NAME_MAX
    assert isinstance(game, bool)
    assert not S.UNSAFE.search(name)


@settings(max_examples=80, deadline=None)
@given(
    v1=st.integers(0, 10**12),
    v2=st.integers(0, 10**12),
    dt=st.floats(-10.0, 200.0, allow_nan=False, allow_infinity=False),
)
def test_rate_monotonicity_and_window_bounds(v1, v2, dt):
    s = S.Sampler(root="/nonexistent")
    assert s.rate("k", v1, 100.0) is None
    r = s.rate("k", v2, 100.0 + dt)
    if S.MIN_WINDOW <= dt <= 120 and v2 >= v1:
        assert r is not None and r >= 0.0
    else:
        assert r is None


if __name__ == "__main__":
    test_finite_rejects_bool_nan_inf()
    test_flags_never_raises_on_none_fields()
    test_malformed_proc_and_shader_stat_never_crash_commit_84ac77b()
    test_describe_sanitizes_and_bounds_name()
    test_rate_monotonicity_and_window_bounds()
    print("OK: all 5 Hypothesis property suites passed")
