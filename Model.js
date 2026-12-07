.pragma library

// Turning one sample from bin/sampler.py into what the bar and panel say.
//
// The headline is "strain": how hard the machine is working to keep up, on a
// 0..1 scale. It is the MAX of the sub-scores, not an average, because what
// you feel is whichever resource ran out first: an idle CPU on a machine
// that is swapping itself to death still feels broken.
//
// Busy and struggling are different things, and the old dial mixed them up.
// A game holding the GPU at 95% or a shader compile filling every core is a
// machine doing its job: the dial fills and goes to the accent colour. It
// only turns urgent, and the mood only says "Struggling", when something is
// actually stalling: thermal throttling, memory or disk stalls, video memory
// full. Those come from the sampler as flags.

var GLYPH = {
  gauge: "\u{F029A}",
  heat: "\u{F050F}",
  memory: "\u{F035B}",
  gpu: "\u{F08AE}"
}

var LABELS = {
  cpu: "CPU",
  gpu: "GPU",
  vram: "Video memory",
  memory: "Memory",
  io: "Disk",
  heat: "Heat"
}

function clamp01(v) {
  v = Number(v)
  if (!isFinite(v)) return 0
  return v < 0 ? 0 : (v > 1 ? 1 : v)
}

// Number(null) is 0, which would turn "never throttled" into "just now".
function num(v) {
  if (v === null || v === undefined || v === "" || typeof v === "boolean") return null
  v = Number(v)
  return isFinite(v) ? v : null
}

// Text for places the shell renders itself (the bar tooltip, the hero, a
// notification): no markup characters, no controls, a hard length cap. The
// sampler already cleans names; this is the second fence.
function plain(s, max) {
  s = String(s === undefined || s === null ? "" : s)
  s = s.replace(/[\u0000-\u001f\u007f-\u009f\u061c\u200b-\u200f\u202a-\u202e\u2060-\u2069\ufeff<>&]/g, "")
  max = max || 160
  return s.length > max ? s.slice(0, max - 1) + "…" : s
}

function cleanRows(rows) {
  if (!Array.isArray(rows)) return []
  var out = []
  for (var i = 0; i < rows.length && out.length < 8; i++) {
    var r = rows[i]
    if (!r || typeof r !== "object") continue
    out.push({
      name: plain(r.name, 48) || "?",
      pid: Math.max(0, Math.floor(num(r.pid) || 0)),
      n: Math.max(1, Math.floor(num(r.n) || 1)),
      cpu: Math.max(0, num(r.cpu) || 0),
      rss: Math.max(0, num(r.rss) || 0),
      vram: Math.max(0, num(r.vram) || 0),
      game: r.game === true
    })
  }
  return out
}

// A temperature's share of the way from 50°C (below which only the fan
// curve cares) to the point where the part starts slowing itself down.
function heatScore(temp, limit) {
  temp = num(temp)
  limit = num(limit)
  if (temp === null || limit === null || limit <= 55) return 0
  return clamp01((temp - 50) / (limit - 50))
}

// PSI "full" avg10 is the share of the last ten seconds in which every task
// was stalled on that resource. 20% is a machine in real trouble.
function psiScore(full) {
  return clamp01((num(full) || 0) / 20)
}

function empty() {
  return derive(null)
}

function derive(s) {
  var d = {
    ok: false, cores: 1, uptime: 0, load: [0, 0, 0], running: 0,
    cpu: 0, cpuMhz: null, cpuMaxMhz: null,
    memUsed: 0, memUsedBytes: 0, memTotalBytes: 0, swapUsedBytes: 0, swapTotalBytes: 0,
    gpu: false, gpuAsleep: false, gpuName: "", gpuUtil: 0, vramFrac: 0, vramUsed: 0, vramTotal: 0,
    gpuTemp: null, gpuLimit: null, gpuPower: null, gpuPowerLimit: null, gpuThrottle: "",
    temp: null, tempLimit: null, tempNvme: null,
    throttleKnown: false, throttling: false, throttledAgo: null, throttledBefore: false,
    netRx: 0, netTx: 0, diskRead: 0, diskWrite: 0,
    psi: {}, flags: {}, scores: {}, strain: 0, driver: "cpu", driverLabel: "CPU",
    heatSource: "CPU", stalled: false,
    top: { cpu: [], mem: [], vram: [] }, topReady: false, detail: false, why: null
  }
  if (!s || s.ok !== true) return d
  d.ok = true

  d.cores = Math.max(1, Math.floor(num(s.cores) || 1))
  d.uptime = num(s.uptime) || 0
  d.load = Array.isArray(s.load) ? s.load.slice(0, 3).map(function(v) { return num(v) || 0 }) : [0, 0, 0]

  var cpu = s.cpu || {}
  d.cpu = clamp01(cpu.busy)
  d.cpuMhz = num(cpu.mhz)
  d.cpuMaxMhz = num(cpu.maxMhz)
  d.running = Math.max(0, Math.floor(num(cpu.running) || 0))
  d.throttleKnown = cpu.throttleKnown === true
  d.throttling = cpu.throttling === true
  d.throttledAgo = num(cpu.throttledAgo)
  d.throttledBefore = cpu.throttledBefore === true

  // MemAvailable, not MemFree: page cache is not pressure.
  var mem = s.mem || {}
  var total = num(mem.total) || 0
  var avail = num(mem.available) || 0
  if (total > 0) {
    d.memTotalBytes = total
    d.memUsedBytes = Math.max(0, total - avail)
    d.memUsed = clamp01(d.memUsedBytes / total)
  }
  d.swapTotalBytes = num(mem.swapTotal) || 0
  d.swapUsedBytes = Math.max(0, d.swapTotalBytes - (num(mem.swapFree) || 0))

  var g = s.gpu
  if (g && typeof g === "object") {
    d.gpu = true
    d.gpuAsleep = g.asleep === true
    d.gpuName = plain(g.name, 32)
    d.gpuUtil = clamp01(g.util)
    d.vramUsed = num(g.memUsed) || 0
    d.vramTotal = num(g.memTotal) || 0
    d.vramFrac = d.vramTotal > 0 ? clamp01(d.vramUsed / d.vramTotal) : 0
    d.gpuTemp = num(g.temp)
    d.gpuLimit = num(g.tempLimit)
    d.gpuPower = num(g.power)
    d.gpuPowerLimit = num(g.powerLimit)
    d.gpuThrottle = g.throttle === "thermal" || g.throttle === "power" ? g.throttle : ""
  }

  var t = s.temp || {}
  d.temp = num(t.cpu)
  d.tempLimit = num(t.cpuLimit)
  d.tempNvme = num(t.nvme)

  var net = s.net || {}
  var disk = s.disk || {}
  d.netRx = num(net.rx) || 0
  d.netTx = num(net.tx) || 0
  d.diskRead = num(disk.read) || 0
  d.diskWrite = num(disk.write) || 0

  d.psi = s.psi || {}
  var f = s.flags || {}
  d.flags = {
    cpuThrottling: f.cpuThrottling === true,
    gpuThermal: f.gpuThermal === true,
    memStall: f.memStall === true,
    ioStall: f.ioStall === true,
    vramFull: f.vramFull === true
  }

  var cpuHeat = heatScore(d.temp, d.tempLimit)
  var gpuHeat = heatScore(d.gpuTemp, d.gpuLimit)
  if (d.flags.cpuThrottling) cpuHeat = 1
  if (d.flags.gpuThermal) gpuHeat = 1
  d.heatSource = gpuHeat > cpuHeat ? "GPU" : "CPU"

  d.scores = {
    cpu: d.cpu,
    memory: Math.max(d.memUsed, psiScore(d.psi.memFull)),
    io: psiScore(d.psi.ioFull),
    heat: Math.max(cpuHeat, gpuHeat)
  }
  if (d.gpu && !d.gpuAsleep) {
    d.scores.gpu = d.gpuUtil
    if (d.vramTotal > 0) d.scores.vram = d.vramFrac
  }

  var best = "cpu"
  for (var k in d.scores) if (d.scores[k] > d.scores[best]) best = k
  d.strain = clamp01(d.scores[best])
  d.driver = best
  d.driverLabel = LABELS[best]

  // A stall outranks a big number: name the resource that is stuck.
  var stuck = stalledResource(d.flags)
  d.stalled = stuck !== ""
  if (d.stalled) {
    d.driver = stuck
    d.driverLabel = LABELS[stuck]
  }

  d.detail = s.detail === true
  // The program lists come from a walk over every process, which only a
  // detailed sample does, and per-program CPU needs two of them. Until
  // then an empty list means "not measured", not "nothing is busy".
  d.topReady = d.detail && s.topReady === true
  if (s.top && typeof s.top === "object") {
    d.top = { cpu: cleanRows(s.top.cpu), mem: cleanRows(s.top.mem), vram: cleanRows(s.top.vram) }
  }
  if (s.why && typeof s.why === "object" && typeof s.why.text === "string") {
    d.why = { text: plain(s.why.text, 200), warn: s.why.level === "warn" }
  }
  return d
}

function stalledResource(f) {
  if (f.cpuThrottling || f.gpuThermal) return "heat"
  if (f.vramFull) return "vram"
  if (f.memStall) return "memory"
  if (f.ioStall) return "io"
  return ""
}

// Is this meter the one that is stuck? Drives the urgent colour per row.
function rowStalled(d, key) {
  var f = d.flags || {}
  if (key === "heat") return f.cpuThrottling || f.gpuThermal
  if (key === "vram") return f.vramFull
  if (key === "memory") return f.memStall
  if (key === "io") return f.ioStall
  return false
}

function moodFor(d) {
  if (!d.ok) return "Sampling"
  if (d.stalled) return "Struggling"
  var v = d.strain
  if (v < 0.25) return "Idle"
  if (v < 0.50) return "Working"
  if (v < 0.75) return "Busy"
  return "Flat out"
}

function metaLine(d) {
  if (!d.ok) return "Starting the sampler…"
  return d.driverLabel + " leading · " + percent(d.strain)
}

// The previous sample's process tables and reason stay useful for a few
// seconds after the panel closes, so the tooltip can still say who.
function merge(d, last, nowMs) {
  if (d.detail || !last || !last.detail) return d
  var age = nowMs - last.at
  if (age < 0 || age > 20000) return d
  d.top = last.top
  d.topReady = last.topReady === true
  if (!d.why || !d.why.warn) d.why = last.why
  return d
}

// ---------------------------------------------------------------- notes

function cpuNote(d) {
  var parts = []
  if (d.running > 0) parts.push(d.running + " running")
  if (d.cpuMhz) parts.push(ghz(d.cpuMhz))
  parts.push("load " + fixed(d.load[0]) + " on " + d.cores + " threads")
  return parts.join(" · ")
}

function gpuNote(d) {
  if (d.gpuAsleep) return "asleep · not woken to ask"
  var parts = []
  if (d.gpuName) parts.push(d.gpuName)
  if (d.gpuPower !== null) parts.push(Math.round(d.gpuPower) + " W" + (d.gpuPowerLimit ? " of " + Math.round(d.gpuPowerLimit) : ""))
  if (d.gpuThrottle === "power") parts.push("at its power limit")
  return parts.join(" · ")
}

function vramNote(d) {
  var lead = (d.top.vram || [])[0]
  if (lead) return lead.name + " holds " + bytes(lead.vram)
  return ""
}

function memNote(d) {
  var parts = []
  if (d.swapUsedBytes > 0) parts.push("swap " + bytes(d.swapUsedBytes) + " of " + bytes(d.swapTotalBytes))
  var full = num(d.psi.memFull) || 0
  if (full >= 0.5) parts.push("stalling " + full.toFixed(1) + "%")
  return parts.join(" · ")
}

function ioNote(d) {
  var s = "read " + rateText(d.diskRead) + " · write " + rateText(d.diskWrite)
  var full = num(d.psi.ioFull) || 0
  if (full >= 1) s += " · waiting " + full.toFixed(0) + "%"
  return s
}

function heatValue(d) {
  if (d.heatSource === "GPU" && d.gpuTemp !== null) return "GPU " + tempText(d.gpuTemp)
  return tempText(d.temp)
}

function heatNote(d) {
  var parts = []
  if (d.temp !== null) {
    // The row's own value is the CPU unless the GPU leads, so say "CPU"
    // only when it would otherwise be ambiguous.
    var cpu = d.heatSource === "GPU" ? "CPU " + tempText(d.temp) + ", " : ""
    if (d.flags.cpuThrottling) parts.push("CPU throttling now")
    else if (d.tempLimit) parts.push(cpu + "throttles at " + tempText(d.tempLimit))
    else if (cpu) parts.push("CPU " + tempText(d.temp))
    if (!d.flags.cpuThrottling && d.throttleKnown) {
      if (d.throttledAgo !== null) parts.push("last throttled " + agoText(d.throttledAgo))
      else parts.push(d.throttledBefore ? "throttled earlier" : "never throttled")
    }
  }
  if (d.gpu && d.gpuTemp !== null && d.heatSource !== "GPU") parts.push("GPU " + tempText(d.gpuTemp))
  if (d.tempNvme !== null) parts.push("NVMe " + tempText(d.tempNvme))
  return parts.join(" · ")
}

function hasHeat(d) {
  return d.temp !== null || (d.gpu && d.gpuTemp !== null)
}

// ---------------------------------------------------------------- tooltip

function tooltip(d) {
  if (!d.ok) return "System load · starting…"
  var lines = [moodFor(d) + " · " + d.driverLabel + " " + percent(d.strain)]
  if (d.why) lines.push(d.why.text)
  var row = "CPU " + percent(d.cpu)
  if (d.gpu && !d.gpuAsleep) row += "   GPU " + percent(d.gpuUtil)
  row += "   Mem " + percent(d.memUsed)
  if (d.temp !== null) row += "   " + tempText(d.temp)
  lines.push(row)
  lines.push("Net ↓ " + rateText(d.netRx) + "  ↑ " + rateText(d.netTx))
  var lead = (d.top.cpu || [])[0]
  if (lead && !d.why) lines.push("Busiest: " + lead.name + " " + cpuText(lead.cpu))
  return lines.map(function(l) { return plain(l, 200) }).join("\n")
}

// What a bar-only reader gets with the number turned on.
function barText(d) {
  return d.ok ? Math.round(d.strain * 100) + "%" : ""
}

// ---------------------------------------------------------------- alerts

var ALERT_COOLDOWN_MS = 15 * 60 * 1000

// Which alerts this sample raises. `streaks` counts consecutive samples per
// key so a one-tick blip never notifies; a throttle event is already an
// event and goes at once.
function alerts(d, streaks) {
  var out = []
  var f = d.flags || {}
  var lead
  function want(key, on, needed) {
    streaks[key] = on ? (streaks[key] || 0) + 1 : 0
    return on && streaks[key] === needed
  }
  if (want("cpuThrottle", f.cpuThrottling, 1)) {
    out.push({ key: "cpuThrottle", glyph: GLYPH.heat, urgency: "normal",
      title: "CPU is throttling",
      body: "It reached " + tempText(d.temp) + " and slowed down to cool off. Check the cooler and the fans." })
  }
  if (want("gpuThermal", f.gpuThermal, 2)) {
    out.push({ key: "gpuThermal", glyph: GLYPH.heat, urgency: "normal",
      title: "GPU is running hot",
      body: "It is at " + tempText(d.gpuTemp) + " and slowing itself down to stay cool." })
  }
  if (want("vram", f.vramFull, 2)) {
    lead = (d.top.vram || [])[0]
    out.push({ key: "vram", glyph: GLYPH.gpu, urgency: "normal",
      title: "Video memory is full",
      body: (lead ? lead.name + " holds " + bytes(lead.vram) + ". " : "")
        + "New windows and popups can fail to open until it frees up." })
  }
  if (want("memory", f.memStall, 2)) {
    lead = (d.top.mem || [])[0]
    out.push({ key: "memory", glyph: GLYPH.memory, urgency: "critical",
      title: "Memory is running out",
      body: (lead ? lead.name + " holds " + bytes(lead.rss) + ". " : "")
        + "Programs are stalling; closing something will help." })
  }
  return out
}

// ---------------------------------------------------------------- history

var HISTORY_MS = 180 * 1000

function pushHistory(list, d, nowMs) {
  var n = list.length, out = []
  var cutoff = nowMs - HISTORY_MS
  if (n > 0 && list[n - 1].t <= nowMs) {
    var lo = 0
    while (lo < n && list[lo].t < cutoff) lo++
    out = lo > 0 ? list.slice(lo) : list.slice(0)
  } else {
    for (var i = 0; i < n; i++) {
      var age = nowMs - list[i].t
      if (age >= 0 && age <= HISTORY_MS) out.push(list[i])
    }
  }
  if (d.ok) out.push({ t: nowMs, v: d.strain, stalled: d.stalled })
  return out
}

// ---------------------------------------------------------------- formatting

function fixed(v) {
  v = num(v) || 0
  return v >= 10 ? v.toFixed(1) : v.toFixed(2)
}

function bytes(n) {
  n = num(n) || 0
  if (n < 1024) return Math.round(n) + " B"
  var units = ["kB", "MB", "GB", "TB"]
  var i = -1
  do { n /= 1024; i++ } while (n >= 1024 && i < units.length - 1)
  return (n >= 100 ? n.toFixed(0) : n.toFixed(1)) + " " + units[i]
}

function rateText(n) {
  return bytes(n) + "/s"
}

function percent(v) {
  return Math.round(clamp01(v) * 100) + "%"
}

// Per-process CPU in "cores" past one core: 1477% means nothing at a
// glance, 14.8 cores does.
function cpuText(pct) {
  pct = num(pct) || 0
  if (pct >= 195) return (pct / 100).toFixed(1) + " cores"
  return Math.round(pct) + "%"
}

function ghz(mhz) {
  return (mhz / 1000).toFixed(1) + " GHz"
}

function tempText(c) {
  c = num(c)
  return c === null ? "–" : Math.round(c) + "°C"
}

function agoText(seconds) {
  seconds = Math.max(0, Math.floor(num(seconds) || 0))
  if (seconds < 60) return "just now"
  if (seconds < 3600) return Math.floor(seconds / 60) + " min ago"
  if (seconds < 86400) return Math.floor(seconds / 3600) + " h ago"
  return Math.floor(seconds / 86400) + " d ago"
}

// For the chart readout, where everything is under three minutes old.
function secondsAgo(seconds) {
  seconds = Math.max(0, Math.round(num(seconds) || 0))
  if (seconds < 5) return "now"
  if (seconds < 90) return seconds + " s ago"
  return Math.floor(seconds / 60) + " min " + (seconds % 60) + " s ago"
}

function uptimeText(seconds) {
  seconds = Math.max(0, Math.floor(num(seconds) || 0))
  var d = Math.floor(seconds / 86400)
  var h = Math.floor((seconds % 86400) / 3600)
  var m = Math.floor((seconds % 3600) / 60)
  if (d > 0) return d + "d " + h + "h"
  if (h > 0) return h + "h " + m + "m"
  return m + "m"
}

function procName(r) {
  return r.n > 1 ? r.name + " ×" + r.n : r.name
}
