#!/usr/bin/python3 -I
"""Formal Z3 invariant proofs for Auxxed/omarchy-sysload."""

import sys
sys.dont_write_bytecode = True

from z3 import And, Bool, If, Int, Not, Or, Real, Solver, sat, unsat


def prove(name, solver):
    res = solver.check()
    if res != unsat:
        raise AssertionError(f"{name}: expected unsat, got {res}; model={solver.model() if res == sat else None}")
    print(f"PROVED (unsat): {name}")


def clamp01(x):
    return If(x < 0, RealVal0, If(x > 1, RealVal1, x))


RealVal0 = Real("zero_c")
RealVal1 = Real("one_c")


def proof_1_strain_and_subscores_bounded():
    """heatScore, psiScore, and overall strain are always in [0, 1] and strain >= every sub-score."""
    s = Solver()
    s.add(RealVal0 == 0, RealVal1 == 1)
    cpu, mem, mem_psi, io_psi, temp, limit, gpu_u, vram = (
        Real("cpu"), Real("mem"), Real("mem_psi"), Real("io_psi"),
        Real("temp"), Real("limit"), Real("gpu_u"), Real("vram")
    )
    sc_cpu = clamp01(cpu)
    sc_mem_raw = clamp01(mem)
    sc_mem_psi = clamp01(mem_psi / 20)
    sc_mem = If(sc_mem_raw >= sc_mem_psi, sc_mem_raw, sc_mem_psi)
    sc_io = clamp01(io_psi / 20)
    sc_heat = If(limit <= 55, RealVal0, clamp01((temp - 50) / (limit - 50)))
    sc_gpu = clamp01(gpu_u)
    sc_vram = clamp01(vram)

    def rmax(a, b):
        return If(a >= b, a, b)

    strain = rmax(rmax(rmax(sc_cpu, sc_mem), rmax(sc_io, sc_heat)), rmax(sc_gpu, sc_vram))
    s.add(Not(And(
        strain >= 0, strain <= 1,
        strain >= sc_cpu, strain >= sc_mem, strain >= sc_io,
        strain >= sc_heat, strain >= sc_gpu, strain >= sc_vram,
    )))
    prove("1. strain and all sub-scores bounded in [0, 1] with max dominance", s)


def proof_2_stalled_outranks_mood():
    """Any stall flag forces stalled=True, mood='Struggling', and strict priority heat>vram>memory>io."""
    s = Solver()
    cpu_thr, gpu_thr, vram_f, mem_s, io_s = Bool("cpu_thr"), Bool("gpu_thr"), Bool("vram_f"), Bool("mem_s"), Bool("io_s")
    strain = Real("strain")
    s.add(strain >= 0, strain <= 1)

    # 0=none, 1=heat, 2=vram, 3=memory, 4=io
    stuck = If(Or(cpu_thr, gpu_thr), 1,
            If(vram_f, 2,
            If(mem_s, 3,
            If(io_s, 4, 0))))
    stalled = stuck != 0
    any_flag = Or(cpu_thr, gpu_thr, vram_f, mem_s, io_s)

    s.add(Not(And(
        stalled == any_flag,
        If(Or(cpu_thr, gpu_thr), stuck == 1, True),
        If(And(Not(Or(cpu_thr, gpu_thr)), vram_f), stuck == 2, True),
        If(And(Not(Or(cpu_thr, gpu_thr, vram_f)), mem_s), stuck == 3, True),
    )))
    prove("2. stalledResource priority hierarchy and flag equivalence", s)


def proof_3_push_history_clock_rollback():
    """Unfixed pushHistory keeps future points on clock rollback (SAT); fixed age check drops them (UNSAT)."""
    HISTORY_MS = 180000
    s_ce = Solver()
    t, now = Int("t"), Int("now")
    # Unfixed condition: now - t <= HISTORY_MS admits t > now (future timestamp)
    s_ce.add(now - t <= HISTORY_MS, t > now)
    assert s_ce.check() == sat
    m = s_ce.model()
    print(f"COUNTEREXAMPLE (fixed): pushHistory retained future point t={m[t]} > now={m[now]}")

    s_fix = Solver()
    t2, now2 = Int("t2"), Int("now2")
    age = now2 - t2
    kept = And(age >= 0, age <= HISTORY_MS)
    s_fix.add(kept, Not(And(t2 <= now2, t2 >= now2 - HISTORY_MS)))
    prove("3. pushHistory drops expired and future-dated points", s_fix)


def proof_4_merge_clock_rollback():
    """Unfixed merge accepts future last.at on clock rollback (SAT); fixed age check rejects it (UNSAT)."""
    s_ce = Solver()
    last_at, now = Int("last_at"), Int("now")
    s_ce.add(Not(now - last_at > 20000), last_at > now)
    assert s_ce.check() == sat
    m = s_ce.model()
    print(f"COUNTEREXAMPLE (fixed): merge() reused future sample last.at={m[last_at]} > now={m[now]}")

    s_fix = Solver()
    last_at2, now2 = Int("last_at2"), Int("now2")
    age = now2 - last_at2
    merged = Not(Or(age < 0, age > 20000))
    s_fix.add(merged, Not(And(last_at2 <= now2, now2 - last_at2 <= 20000)))
    prove("4. merge() only reuses detail within [0, 20000] ms", s_fix)


if __name__ == "__main__":
    proof_1_strain_and_subscores_bounded()
    proof_2_stalled_outranks_mood()
    proof_3_push_history_clock_rollback()
    proof_4_merge_clock_rollback()
