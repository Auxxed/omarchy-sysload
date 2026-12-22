import QtQuick
import Quickshell
import Quickshell.Io
import "Model.js" as Model

// One per shell, shared by the bar widget on every monitor. It runs the
// sampler, keeps the last few minutes of history and sends the alerts, so
// three monitors cost what one does.
//
// The sampler is one long-lived process: each line written to its stdin asks
// for one sample and gets one JSON line back. Nothing is forked per tick and
// nothing is written to disk.
Item {
  id: root

  property var shell: null
  property var manifest: null

  // The bar widget that answers IPC and hands over the settings below.
  property var owner: null
  property int openInterval: 2000
  property int idleInterval: 4000
  property bool alertsOn: true

  // Which widgets have their panel open. Any open panel switches the
  // sampler to its detailed mode (process tables, reason line).
  property var watchers: ({})
  readonly property bool watching: Object.keys(watchers).length > 0

  function setWatching(widget, on) {
    var key = String(widget)
    var next = {}
    for (var k in watchers) if (k !== key) next[k] = true
    if (on) next[key] = true
    watchers = next
    if (on) {
      // Per-process CPU needs two readings: one now, one a moment later,
      // so the program list fills in without waiting a whole interval.
      Qt.callLater(function() { if (root && !root.stopping) root.request() })
      primeTimer.restart()
    }
  }

  Timer {
    id: primeTimer
    interval: 700
    onTriggered: if (root && !root.stopping) root.request()
  }

  property var d: Model.empty()
  property var lastDetail: null
  property var history: []
  property var streaks: ({})
  property var alertSent: ({})
  property double sampledAt: 0
  property int ticks: 0

  readonly property string samplerPath: {
    var url = String(Qt.resolvedUrl("bin/sampler.py"))
    return url.indexOf("file://") === 0 ? url.slice(7) : url
  }

  // ---------------------------------------------------------------- sampler

  property bool stopping: false
  property string buf: ""
  property bool waiting: false
  property bool restarting: false
  property double askedAt: 0
  property int failures: 0
  readonly property int maxLine: 512 * 1024
  readonly property int stallTimeoutMs: 10000
  readonly property int killGraceMs: 2000

  Process {
    id: sampler
    command: ["/usr/bin/python3", "-I", "-S", root.samplerPath]
    stdinEnabled: true
    stdout: SplitParser {
      splitMarker: ""
      onRead: function(chunk) {
        if (!root || root.stopping || root.restarting) return
        // Our own helper, but still bounded: one sample is a few kB.
        if (root.buf.length + chunk.length > root.maxLine) {
          root.buf = ""
          root.cancelStalled()
          return
        }
        root.buf += chunk
        var nl = root.buf.indexOf("\n")
        while (nl >= 0) {
          var line = root.buf.slice(0, nl)
          root.buf = root.buf.slice(nl + 1)
          root.receive(line)
          if (root.stopping || root.restarting) return
          nl = root.buf.indexOf("\n")
        }
      }
    }
    onRunningChanged: {
      if (!root) return
      if (running) {
        root.restarting = false
        root.buf = ""
        root.waiting = false
        root.askedAt = 0
        killTimer.stop()
        stallTimer.stop()
        if (!root.stopping) firstTimer.restart()
        return
      }
      killTimer.stop()
      stallTimer.stop()
      primeTimer.stop()
      firstTimer.stop()
      root.buf = ""
      root.waiting = false
      root.askedAt = 0
      root.restarting = false
      if (root.stopping) return
      root.failures++
      // 2 s, 4 s, 8 s ... up to a minute; a healthy minute resets it.
      restartTimer.interval = Math.min(60000, 2000 * Math.pow(2, Math.min(5, root.failures - 1)))
      restartTimer.restart()
    }
  }

  Timer {
    id: restartTimer
    onTriggered: if (root && !root.stopping) sampler.running = true
  }

  Timer {
    id: healthyTimer
    interval: 60000
    running: !!root && sampler.running && !root.restarting
    onTriggered: if (root && !root.restarting) root.failures = 0
  }

  Timer {
    id: stallTimer
    interval: root.stallTimeoutMs
    onTriggered: if (root && !root.stopping && root.waiting) root.cancelStalled()
  }

  Timer {
    id: killTimer
    interval: root.killGraceMs
    onTriggered: if (root && !root.stopping && root.restarting && sampler.running) sampler.signal(9)
  }

  function cancelStalled() {
    if (stopping || restarting || !sampler.running) return
    restarting = true
    waiting = false
    askedAt = 0
    buf = ""
    stallTimer.stop()
    primeTimer.stop()
    firstTimer.stop()
    healthyTimer.stop()
    killTimer.restart()
    sampler.signal(15)
  }

  function request() {
    if (stopping || !sampler.running || restarting) return
    var now = Date.now()
    // One request in flight; if a sample exceeds the stall threshold, cancel
    // and restart the sampler rather than writing stale requests into stdin.
    if (waiting) {
      if (now - askedAt >= stallTimeoutMs) cancelStalled()
      return
    }
    ticks++
    // Detail while a panel is open, and every other tick while the machine
    // is busy so the tooltip and the alerts can say who.
    var detail = watching || ((d.strain >= 0.75 || d.stalled) && ticks % 2 === 0)
    waiting = true
    askedAt = now
    stallTimer.restart()
    sampler.write(detail ? "sample detail\n" : "sample\n")
  }

  function receive(line) {
    if (stopping || restarting) return
    waiting = false
    askedAt = 0
    stallTimer.stop()
    var s
    try {
      s = JSON.parse(line)
    } catch (e) {
      return
    }
    if (!s || typeof s !== "object" || s.ok !== true) return
    var now = Date.now()
    var next = Model.derive(s)
    if (next.detail) lastDetail = { at: now, detail: true, top: next.top, topReady: next.topReady, why: next.why }
    d = Model.merge(next, lastDetail, now)
    sampledAt = now
    history = Model.pushHistory(history, d, now)
    checkAlerts(now)
  }

  Timer {
    id: pollTimer
    interval: root.watching ? root.openInterval : root.idleInterval
    running: !!root && sampler.running && !root.restarting
    repeat: true
    onTriggered: if (root && !root.stopping) root.request()
  }

  // ---------------------------------------------------------------- alerts

  function checkAlerts(now) {
    var raised = Model.alerts(d, streaks)
    if (!alertsOn) return
    for (var i = 0; i < raised.length; i++) {
      var a = raised[i]
      if (alertSent[a.key] && now - alertSent[a.key] < Model.ALERT_COOLDOWN_MS) continue
      var sent = {}
      for (var k in alertSent) sent[k] = alertSent[k]
      sent[a.key] = now
      alertSent = sent
      Quickshell.execDetached([
        "/usr/bin/omarchy-notification-send",
        "-g", a.glyph,
        "-u", a.urgency,
        Model.plain(a.title, 80),
        Model.plain(a.body, 240)
      ])
    }
  }

  Component.onCompleted: {
    // onRunningChanged arms firstTimer once the sampler starts (and after restarts).
    sampler.running = true
  }

  Timer {
    id: firstTimer
    interval: 1200
    onTriggered: if (root && !root.stopping) root.request()
  }

  Component.onDestruction: {
    stopping = true
    primeTimer.stop()
    restartTimer.stop()
    healthyTimer.stop()
    pollTimer.stop()
    firstTimer.stop()
    stallTimer.stop()
    killTimer.stop()
    if (sampler.running) sampler.signal(15)
  }
}
