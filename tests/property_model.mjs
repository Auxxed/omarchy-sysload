// Property-based oracle tests for Model.js. Run: node --test tests/property_model.mjs
import test from "node:test"
import assert from "node:assert/strict"
import fs from "node:fs"
import path from "node:path"
import { fileURLToPath } from "node:url"

const __dirname = path.dirname(fileURLToPath(import.meta.url))
const src = fs.readFileSync(path.join(__dirname, "..", "Model.js"), "utf8").replace(/^\.pragma library\s*/, "")
const exported = "return {" + [...src.matchAll(/^(?:function|var) (\w+)/gm)].map(m => m[1]).join(",") + "}"
const M = new Function(src + "\n" + exported)()

function mulberry32(seed) {
  let a = seed >>> 0
  return () => {
    a |= 0; a = (a + 0x6D2B79F5) | 0
    let t = Math.imul(a ^ (a >>> 15), 1 | a)
    t = (t + Math.imul(t ^ (t >>> 7), 61 | t)) ^ t
    return ((t ^ (t >>> 14)) >>> 0) / 4294967296
  }
}

test("derive() invariants across 300 random samples (incl. commit fa3b6e1 topReady)", () => {
  const rng = mulberry32(2026)
  for (let i = 0; i < 300; i++) {
    const hasGpu = rng() < 0.7
    const asleep = rng() < 0.2
    const detail = rng() < 0.5
    const topReady = rng() < 0.5
    const sample = {
      ok: true, detail, topReady,
      cores: Math.floor(rng() * 32),
      uptime: rng() * 1e6,
      load: [rng() * 20, rng() * 20, rng() * 20],
      cpu: { busy: rng() * 1.3 - 0.1, mhz: rng() * 6000, throttling: rng() < 0.1, throttleKnown: true, throttledBefore: rng() < 0.3 },
      mem: { total: 32e9, available: rng() * 35e9, swapTotal: 8e9, swapFree: rng() * 8e9 },
      gpu: hasGpu ? { asleep, name: "RTX 4090", util: rng() * 1.2, memUsed: rng() * 24e9, memTotal: 24e9, temp: 30 + rng() * 70, tempLimit: 84 } : null,
      temp: { cpu: 30 + rng() * 75, cpuLimit: 100 },
      psi: { memFull: rng() * 30, ioFull: rng() * 30 },
      flags: {
        cpuThrottling: rng() < 0.1, gpuThermal: rng() < 0.1,
        memStall: rng() < 0.1, ioStall: rng() < 0.1, vramFull: rng() < 0.1
      }
    }
    const d = M.derive(sample)
    assert.ok(d.strain >= 0 && d.strain <= 1, `strain=${d.strain}`)
    assert.ok(d.driver in M.LABELS, `driver=${d.driver}`)
    assert.strictEqual(d.topReady, detail && topReady)
    const anyStall = Object.values(d.flags).some(Boolean)
    assert.strictEqual(d.stalled, anyStall)
    if (d.stalled) assert.strictEqual(M.moodFor(d), "Struggling")
    for (const k of Object.keys(d.scores)) {
      assert.ok(d.scores[k] >= 0 && d.scores[k] <= 1)
      assert.ok(d.strain >= d.scores[k] - 1e-12)
    }
  }
})

test("pushHistory() and merge() drop future points on clock rollback", () => {
  const okD = M.derive({ ok: true, cpu: { busy: 0.4 }, mem: { total: 100, available: 50 }, flags: {} })
  let hist = []
  hist = M.pushHistory(hist, okD, 500000)
  hist = M.pushHistory(hist, okD, 510000)
  assert.strictEqual(hist.length, 2)
  // Clock rolls back by 10 minutes
  hist = M.pushHistory(hist, okD, 100000)
  assert.strictEqual(hist.length, 1)
  assert.strictEqual(hist[0].t, 100000)
  // Normal expiry beyond HISTORY_MS
  hist = M.pushHistory(hist, okD, 100000 + M.HISTORY_MS + 1)
  assert.strictEqual(hist.length, 1)

  // merge() must not reuse future-dated last sample
  const d0 = M.derive({ ok: true, detail: false, cpu: { busy: 0.2 }, mem: { total: 100, available: 80 }, flags: {} })
  const lastFuture = { detail: true, topReady: true, at: 900000, top: { cpu: [{ name: "X", cpu: 50 }], mem: [], vram: [] }, why: { text: "stale", warn: false } }
  const m = M.merge(d0, lastFuture, 500000)
  assert.strictEqual(m.topReady, false)
  assert.deepStrictEqual(m.top.cpu, [])
})

test("alerts() streak machine fires cpuThrottle immediately and requires 2 ticks for others", () => {
  const streaks = {}
  const d1 = M.derive({ ok: true, temp: { cpu: 95 }, gpu: { temp: 85 }, flags: { cpuThrottling: true, gpuThermal: true, memStall: true, vramFull: true } })
  const first = M.alerts(d1, streaks)
  assert.deepStrictEqual(first.map(a => a.key), ["cpuThrottle"])
  const second = M.alerts(d1, streaks)
  assert.deepStrictEqual(second.map(a => a.key).sort(), ["gpuThermal", "memory", "vram"])
  // Third consecutive tick does not re-fire
  assert.deepStrictEqual(M.alerts(d1, streaks), [])
  // Clearing flags resets streaks
  const calm = M.derive({ ok: true, flags: {} })
  assert.deepStrictEqual(M.alerts(calm, streaks), [])
  assert.deepStrictEqual(M.alerts(d1, streaks).map(a => a.key), ["cpuThrottle"])
})
