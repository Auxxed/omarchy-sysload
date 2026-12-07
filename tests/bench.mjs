// Baseline/after benchmark for Model.js. Run: node tests/bench.mjs
import fs from "node:fs"
import path from "node:path"
import { fileURLToPath } from "node:url"
import { performance } from "node:perf_hooks"

const __dirname = path.dirname(fileURLToPath(import.meta.url))
const src = fs.readFileSync(path.join(__dirname, "..", "Model.js"), "utf8").replace(/^\.pragma library\s*/, "")
const exported = "return {" + [...src.matchAll(/^(?:function|var) (\w+)/gm)].map(m => m[1]).join(",") + "}"
const M = new Function(src + "\n" + exported)()

const sample = {
  ok: true, detail: true, topReady: true, cores: 16, uptime: 50000, load: [2.5, 1.8, 1.2],
  cpu: { busy: 0.65, mhz: 4500, maxMhz: 5500, running: 4, throttleKnown: true, throttling: false, throttledAgo: 120, throttledBefore: true },
  mem: { total: 32e9, available: 10e9, swapTotal: 8e9, swapFree: 7.5e9 },
  gpu: { vendor: "nvidia", name: "RTX 4090", util: 0.88, memUsed: 18e9, memTotal: 24e9, temp: 72, tempLimit: 84, power: 340, powerLimit: 450, throttle: "" },
  temp: { cpu: 68, cpuLimit: 100, nvme: 42 },
  net: { rx: 5e6, tx: 1e6 }, disk: { read: 2e7, write: 5e6 },
  psi: { memFull: 0.2, ioFull: 1.5 },
  flags: { cpuThrottling: false, gpuThermal: false, memStall: false, ioStall: false, vramFull: false },
  top: {
    cpu: Array.from({ length: 6 }, (_, i) => ({ name: `Game ${i}`, pid: 100 + i, n: i + 1, cpu: 200 - i * 20, rss: 2e9, vram: 1e9, game: i === 0 })),
    mem: Array.from({ length: 6 }, (_, i) => ({ name: `App ${i}`, pid: 200 + i, n: 1, cpu: 10, rss: 4e9 - i * 3e8, vram: 0, game: false })),
    vram: Array.from({ length: 6 }, (_, i) => ({ name: `Game ${i}`, pid: 100 + i, n: 1, cpu: 50, rss: 1e9, vram: 6e9 - i * 5e8, game: true }))
  },
  why: { level: "info", text: "Game 0 is keeping the GPU busy." }
}

let hist = []
let now = 1000000
for (let i = 0; i < 200; i++) hist = M.pushHistory(hist, M.derive(sample), now += 1000)

const iters = 5000
const t0 = performance.now()
let sink = 0
for (let i = 0; i < iters; i++) {
  const d = M.derive(sample)
  hist = M.pushHistory(hist, d, now += 1000)
  const tip = M.tooltip(d)
  sink += hist.length + tip.length
}
const dt = performance.now() - t0
console.log(`Model.js derive+pushHistory+tooltip (${iters} iters): ${dt.toFixed(2)} ms total (${(dt / iters * 1000).toFixed(2)} us/op, sink=${sink})`)
