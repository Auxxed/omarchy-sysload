// Tests for Model.js. Run: node tests/test_model.js
const fs = require("fs")
const path = require("path")
const assert = require("assert")

const src = fs.readFileSync(path.join(__dirname, "..", "Model.js"), "utf8").replace(/^\.pragma library\s*/, "")
const exported = "return {" + [...src.matchAll(/^(?:function|var) (\w+)/gm)].map(m => m[1]).join(",") + "}"
const M = new Function(src + "\n" + exported)()

let passed = 0
function test(name, fn) {
  try {
    fn()
    passed++
  } catch (e) {
    console.error("FAIL " + name)
    throw e
  }
}

const GB = 1024 ** 3

// A sample shaped like bin/sampler.py's, with overrides.
function sample(over) {
  const s = {
    ok: true, detail: false, uptime: 7920, cores: 16,
    cpu: { busy: 0.2, mhz: 4600, maxMhz: 5000, running: 3, throttleKnown: true, throttling: false, throttledAgo: null },
    load: [1.5, 1, 0.5],
    mem: { total: 32 * GB, available: 20 * GB, swapTotal: 8 * GB, swapFree: 8 * GB },
    psi: {},
    net: { rx: 1000, tx: 2000 },
    disk: { read: 0, write: 0 },
    temp: { cpu: 60, cpuLimit: 100, nvme: null },
    gpu: null,
    flags: {}
  }
  for (const k in over || {}) s[k] = over[k]
  return s
}

const GPU = { vendor: "nvidia", name: "RTX 3080", util: 0.95, memUsed: 7 * GB, memTotal: 10 * GB, temp: 62, tempLimit: 93, power: 257, powerLimit: 370, throttle: "" }

test("nothing yet is a calm, empty state", () => {
  const d = M.empty()
  assert.strictEqual(d.ok, false)
  assert.strictEqual(M.moodFor(d), "Sampling")
  assert.strictEqual(M.tooltip(d), "System load · starting…")
  assert.strictEqual(M.derive({ ok: false }).ok, false)
})

test("strain is the max, and names the leader", () => {
  const d = M.derive(sample({ cpu: { busy: 0.4 }, gpu: GPU }))
  assert.strictEqual(d.driver, "gpu")
  assert.strictEqual(d.driverLabel, "GPU")
  assert.strictEqual(d.strain, 0.95)
  assert.strictEqual(M.metaLine(d), "GPU leading · 95%")
})

test("flat out is not struggling", () => {
  const d = M.derive(sample({ cpu: { busy: 0.98 } }))
  assert.strictEqual(M.moodFor(d), "Flat out")
  assert.strictEqual(d.stalled, false)
})

test("moods follow strain", () => {
  const quiet = { total: 32 * GB, available: 30 * GB, swapTotal: 0, swapFree: 0 }
  const mood = b => M.moodFor(M.derive(sample({ cpu: { busy: b }, mem: quiet })))
  assert.deepStrictEqual([0.1, 0.3, 0.6, 0.8].map(mood), ["Idle", "Working", "Busy", "Flat out"])
})

test("a stall outranks a bigger number and names the stuck resource", () => {
  const d = M.derive(sample({ cpu: { busy: 0.99 }, flags: { memStall: true } }))
  assert.strictEqual(M.moodFor(d), "Struggling")
  assert.strictEqual(d.driver, "memory")
  assert.strictEqual(M.rowStalled(d, "memory"), true)
  assert.strictEqual(M.rowStalled(d, "cpu"), false)
})

test("throttling pins heat and leads", () => {
  const d = M.derive(sample({ cpu: { busy: 0.5, throttling: true, throttleKnown: true }, flags: { cpuThrottling: true } }))
  assert.strictEqual(d.scores.heat, 1)
  assert.strictEqual(d.driver, "heat")
  assert.match(M.heatNote(d), /^CPU throttling now/)
})

test("heat is measured against TjMax, from 50°C", () => {
  const d = M.derive(sample({ temp: { cpu: 83, cpuLimit: 100 } }))
  assert.ok(Math.abs(d.scores.heat - 0.66) < 1e-9)
  assert.strictEqual(M.heatNote(d), "throttles at 100°C · never throttled")
  const before = M.derive(sample({ cpu: { busy: 0.2, throttleKnown: true, throttledBefore: true }, temp: { cpu: 83, cpuLimit: 100 } }))
  assert.strictEqual(M.heatNote(before), "throttles at 100°C · throttled earlier")
  const amd = M.derive(sample({ temp: { cpu: 90, cpuLimit: null } }))
  assert.strictEqual(amd.scores.heat, 0)
})

test("heat names the hotter part relative to its own limit", () => {
  const d = M.derive(sample({ temp: { cpu: 55, cpuLimit: 100, nvme: 40 }, gpu: Object.assign({}, GPU, { temp: 88 }) }))
  assert.strictEqual(d.heatSource, "GPU")
  assert.strictEqual(M.heatValue(d), "GPU 88°C")
  assert.strictEqual(M.heatNote(d), "CPU 55°C, throttles at 100°C · never throttled · NVMe 40°C")
  const cpuLeads = M.derive(sample({ temp: { cpu: 83, cpuLimit: 100, nvme: 40 }, gpu: GPU }))
  assert.strictEqual(M.heatNote(cpuLeads), "throttles at 100°C · never throttled · GPU 62°C · NVMe 40°C")
})

test("past throttling is remembered", () => {
  const d = M.derive(sample({ cpu: { busy: 0.2, throttleKnown: true, throttledAgo: 600 } }))
  assert.match(M.heatNote(d), /last throttled 10 min ago/)
})

test("a sleeping GPU adds nothing to the dial", () => {
  const d = M.derive(sample({ gpu: { vendor: "nvidia", asleep: true } }))
  assert.strictEqual(d.gpu, true)
  assert.strictEqual(d.gpuAsleep, true)
  assert.strictEqual("gpu" in d.scores, false)
  assert.strictEqual(M.gpuNote(d), "asleep · not woken to ask")
})

test("memory uses MemAvailable and PSI", () => {
  const d = M.derive(sample({ psi: { memFull: 10 } }))
  assert.strictEqual(d.memUsedBytes, 12 * GB)
  assert.strictEqual(d.scores.memory, 0.5)
  assert.strictEqual(M.memNote(d), "stalling 10.0%")
})

test("rows are cleaned and capped", () => {
  const rows = Array.from({ length: 20 }, (_, i) => ({ name: "<b>x</b>" + i, pid: i, n: 1, cpu: i, rss: 1, vram: 0 }))
  const d = M.derive(sample({ detail: true, top: { cpu: rows, mem: "junk", vram: [null, 5] } }))
  assert.strictEqual(d.top.cpu.length, 8)
  assert.strictEqual(d.top.cpu[0].name, "bx/b0")
  assert.deepStrictEqual(d.top.mem, [])
  assert.deepStrictEqual(d.top.vram, [])
})

test("the last detailed tables carry over briefly", () => {
  const detail = M.derive(sample({ detail: true, top: { cpu: [{ name: "Borderlands 4", pid: 1, n: 1, cpu: 500, rss: GB, vram: 0 }], mem: [], vram: [] },
    why: { level: "info", text: "Borderlands 4 is compiling shaders." } }))
  const last = { at: 1000, detail: true, top: detail.top, why: detail.why }
  const cheap = M.derive(sample())
  const merged = M.merge(cheap, last, 5000)
  assert.strictEqual(merged.top.cpu[0].name, "Borderlands 4")
  assert.strictEqual(merged.why.text, "Borderlands 4 is compiling shaders.")
  assert.deepStrictEqual(M.merge(M.derive(sample()), last, 30000).top.cpu, [])
  // A fresh warning is never replaced by an old explanation.
  const warn = M.derive(sample({ why: { level: "warn", text: "Video memory is full." } }))
  assert.strictEqual(M.merge(warn, last, 5000).why.text, "Video memory is full.")
})

test("tooltip says mood, why, and the numbers, with no markup", () => {
  const d = M.derive(sample({ gpu: GPU, why: { level: "info", text: "Borderlands 4 is keeping the <GPU> busy." } }))
  const tip = M.tooltip(d)
  assert.strictEqual(tip.split("\n")[0], "Flat out · GPU 95%")
  assert.strictEqual(tip.split("\n")[1], "Borderlands 4 is keeping the GPU busy.")
  assert.match(tip, /CPU 20% {3}GPU 95% {3}Mem 38% {3}60°C/)
  assert.doesNotMatch(tip, /[<>&]/)
})

test("alerts need a streak, then respect it", () => {
  const streaks = {}
  const vram = M.derive(sample({ gpu: Object.assign({}, GPU, { memUsed: 9.9 * GB }), flags: { vramFull: true },
    top: { cpu: [], mem: [], vram: [{ name: "Borderlands 4", pid: 1, n: 1, cpu: 0, rss: 0, vram: 9 * GB }] } }))
  assert.deepStrictEqual(M.alerts(vram, streaks), [])
  const second = M.alerts(vram, streaks)
  assert.strictEqual(second.length, 1)
  assert.strictEqual(second[0].key, "vram")
  assert.match(second[0].body, /^Borderlands 4 holds 9\.0 GB\. New windows/)
  // Still full: no repeat from the streak alone.
  assert.deepStrictEqual(M.alerts(vram, streaks), [])
  // Throttling is an event and goes at once.
  const hot = M.derive(sample({ temp: { cpu: 100, cpuLimit: 100 }, flags: { cpuThrottling: true } }))
  const a = M.alerts(hot, {})
  assert.strictEqual(a[0].title, "CPU is throttling")
  assert.match(a[0].body, /reached 100°C/)
})

test("history keeps three minutes", () => {
  let h = []
  const d = M.derive(sample({ cpu: { busy: 0.5 } }))
  for (let t = 0; t <= 400000; t += 4000) h = M.pushHistory(h, d, t)
  assert.ok(h[0].t >= 400000 - M.HISTORY_MS)
  assert.strictEqual(h[h.length - 1].v, 0.5)
  assert.deepStrictEqual(M.pushHistory([], M.empty(), 1), [])
})

test("formatting", () => {
  assert.strictEqual(M.cpuText(1477), "14.8 cores")
  assert.strictEqual(M.cpuText(16.4), "16%")
  assert.strictEqual(M.bytes(5.9 * GB), "5.9 GB")
  assert.strictEqual(M.bytes(512), "512 B")
  assert.strictEqual(M.tempText(81.4), "81°C")
  assert.strictEqual(M.tempText(null), "–")
  assert.strictEqual(M.uptimeText(7920), "2h 12m")
  assert.strictEqual(M.secondsAgo(2), "now")
  assert.strictEqual(M.secondsAgo(42), "42 s ago")
  assert.strictEqual(M.secondsAgo(150), "2 min 30 s ago")
  assert.strictEqual(M.procName({ name: "steamwebhelper", n: 12 }), "steamwebhelper ×12")
  assert.strictEqual(M.cpuNote(M.derive(sample())), "3 running · 4.6 GHz · load 1.50 on 16 threads")
  assert.strictEqual(M.plain("a\u202eb<c>&d", 160), "abcd")
  assert.strictEqual(M.plain("x".repeat(10), 5), "xxxx…")
})

test("an empty program list says whether it was measured at all", () => {
  // The cheap sample walks no processes: nothing is known about programs.
  assert.strictEqual(M.derive(sample()).topReady, false)
  // The first detailed sample has no window for per-program CPU yet.
  assert.strictEqual(M.derive(sample({ detail: true, topReady: false, top: { cpu: [], mem: [], vram: [] } })).topReady, false)
  const full = M.derive(sample({ detail: true, topReady: true, top: { cpu: [], mem: [], vram: [] } }))
  assert.strictEqual(full.topReady, true, "measured, and nothing was busy")
  // A sampler that claims a list without having walked is not believed.
  assert.strictEqual(M.derive(sample({ detail: false, topReady: true })).topReady, false)
  // Carried over to the cheap samples that follow, then dropped with the list.
  const last = { at: 0, detail: true, top: full.top, topReady: full.topReady, why: null }
  assert.strictEqual(M.merge(M.derive(sample()), last, 5000).topReady, true)
  assert.strictEqual(M.merge(M.derive(sample()), last, 30000).topReady, false)
  assert.strictEqual(M.empty().topReady, false)
})

// Extract a named JS function from Service.qml by brace matching so we can
// test the real stall-recovery state machine under Node without Qt.
function extractQmlFunction(qml, name) {
  const re = new RegExp("function\\s+" + name + "\\s*\\([^)]*\\)\\s*\\{")
  const m = re.exec(qml)
  assert.ok(m, "missing function " + name + " in Service.qml")
  let depth = 1, i = m.index + m[0].length
  while (depth > 0 && i < qml.length) {
    if (qml[i] === "{") depth++
    else if (qml[i] === "}") depth--
    i++
  }
  assert.strictEqual(depth, 0, "unterminated function " + name)
  return qml.slice(m.index, i)
}

test("Service.qml cancels and restarts a stalled sampler instead of queuing stale requests", () => {
  const qml = fs.readFileSync(path.join(__dirname, "..", "Service.qml"), "utf8")
  const fnSrc = [
    extractQmlFunction(qml, "cancelStalled"),
    extractQmlFunction(qml, "request"),
    extractQmlFunction(qml, "receive")
  ].join("\n")

  function makeTimer() {
    return {
      running: false, starts: 0, stops: 0,
      restart() { this.running = true; this.starts++ },
      stop() { this.running = false; this.stops++ }
    }
  }

  let nowMs = 1000
  const fakeDate = { now: () => nowMs }
  const sampler = {
    running: true, writes: [], signals: [],
    write(s) { this.writes.push(s) },
    signal(sig) { this.signals.push(sig) }
  }
  const stallTimer = makeTimer()
  const killTimer = makeTimer()
  const primeTimer = makeTimer()
  const firstTimer = makeTimer()
  const healthyTimer = makeTimer()

  const harness = new Function(
    "Date", "Model", "sampler", "stallTimer", "killTimer", "primeTimer", "firstTimer", "healthyTimer",
    `
    let stopping = false, restarting = false, waiting = false, watching = true
    let askedAt = 0, ticks = 0, buf = "", sampledAt = 0
    let d = Model.empty(), lastDetail = null, history = []
    function checkAlerts() {}
    const stallTimeoutMs = 10000
    ${fnSrc}
    return {
      request, cancelStalled, receive,
      state: () => ({ stopping, restarting, waiting, askedAt, ticks, buf, sampledAt, d }),
      onProcessStopped: () => { restarting = false; waiting = false; askedAt = 0; buf = ""; sampler.running = false },
      onProcessStarted: () => { restarting = false; waiting = false; askedAt = 0; buf = ""; sampler.running = true }
    }
    `
  )(fakeDate, M, sampler, stallTimer, killTimer, primeTimer, firstTimer, healthyTimer)

  // 1. Initial request writes once and arms stallTimer.
  harness.request()
  assert.deepStrictEqual(sampler.writes, ["sample detail\n"])
  assert.strictEqual(harness.state().waiting, true)
  assert.strictEqual(stallTimer.running, true)

  // 2. Tick before stall threshold neither writes again nor signals.
  nowMs = 6000
  harness.request()
  assert.strictEqual(sampler.writes.length, 1)
  assert.deepStrictEqual(sampler.signals, [])

  // 3. Tick past stall threshold cancels/restarts instead of writing a 2nd request.
  nowMs = 12000
  harness.request()
  assert.strictEqual(sampler.writes.length, 1, "must not write into a stalled sampler")
  assert.deepStrictEqual(sampler.signals, [15])
  assert.strictEqual(harness.state().restarting, true)
  assert.strictEqual(harness.state().waiting, false)
  assert.strictEqual(killTimer.running, true)
  assert.strictEqual(stallTimer.running, false)

  // 4. Additional ticks while restarting do not write or re-signal.
  nowMs = 15000
  harness.request()
  assert.strictEqual(sampler.writes.length, 1)
  assert.deepStrictEqual(sampler.signals, [15])

  // 5. Late stdout from the dying process is ignored while restarting.
  harness.receive(JSON.stringify(sample({ cpu: { busy: 0.9 } })))
  assert.strictEqual(harness.state().sampledAt, 0)

  // 6. After restart, telemetry resumes normally.
  harness.onProcessStopped()
  harness.onProcessStarted()
  nowMs = 20000
  harness.request()
  assert.strictEqual(sampler.writes.length, 2)
  assert.strictEqual(harness.state().waiting, true)
  harness.receive(JSON.stringify(sample({ cpu: { busy: 0.42 } })))
  assert.strictEqual(harness.state().waiting, false)
  assert.strictEqual(stallTimer.running, false)
  assert.strictEqual(harness.state().sampledAt, 20000)
  assert.strictEqual(harness.state().d.cpu, 0.42)
})

console.log(passed + " passed")
