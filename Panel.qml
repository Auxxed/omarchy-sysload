import QtQuick
import QtQuick.Controls
import Quickshell
import Quickshell.Io
import qs.Ui
import qs.Commons
import qs.Commons as Commons
import "Model.js" as Model

// System load in the bar: one dial that says how hard the machine is working,
// a tooltip that says why, and a panel with the numbers, the last three
// minutes and the programs behind it.
//
// The dial is one figure on purpose. Four numbers in the bar is a dashboard
// you stop reading after a week; one figure that fills and changes colour is
// something you notice from the corner of your eye. It goes urgent only when
// the machine is stuck (throttling, stalling, out of memory or video memory),
// never merely for being busy.
//
// The sampling lives in Service.qml, once for every monitor.
//
// A rebuild of System Load by Jon Spinks (MIT).
Panel {
  id: root
  moduleName: "auxxed.sysload"
  // One IPC handler for all bars, registered by the leader below.
  ipcTarget: ""
  manageIpc: false

  readonly property var service: (bar && bar.shell && typeof bar.shell.serviceFor === "function")
    ? bar.shell.serviceFor(moduleName) : null
  readonly property bool leader: service ? service.owner === root : false

  function claim() {
    if (service && !service.owner) service.owner = root
  }

  readonly property color fg: bar ? bar.foreground : Commons.Color.foreground
  readonly property color barFg: bar ? bar.barForeground : Commons.Color.foreground
  readonly property color urgent: bar ? bar.urgent : Commons.Color.urgent
  readonly property string fontFamily: bar ? bar.fontFamily : Style.font.family
  readonly property string version: service && service.manifest && service.manifest.version
    ? String(service.manifest.version) : "1.0.1"

  // -------------------------------------------------------------- settings

  readonly property string gaugeStyle: setting("style", "arc") === "bar" ? "bar" : "arc"
  readonly property bool showValue: setting("showValue", false) === true
  readonly property bool alertsOn: setting("alerts", true) !== false
  // PSI updates every 2 s; sampling faster buys nothing but wakeups.
  readonly property int openInterval: Math.round(Math.max(1, Math.min(10, Number(setting("interval", 2)) || 2)) * 1000)
  readonly property int idleInterval: Math.round(Math.max(2, Math.min(30, Number(setting("idleInterval", 4)) || 4)) * 1000)

  function persist(values) {
    var entry = { id: moduleName }
    var src = settings || {}
    for (var key in src) if (key !== "id") entry[key] = src[key]
    for (var name in values) entry[name] = values[name]
    settings = entry
    if (bar && bar.shell && typeof bar.shell.updateEntryInline === "function")
      bar.shell.updateEntryInline(moduleName, entry)
  }

  // The service runs on the leader's copy of the settings.
  function pushSettings() {
    if (!leader || !service) return
    service.openInterval = openInterval
    service.idleInterval = idleInterval
    service.alertsOn = alertsOn
  }

  onLeaderChanged: pushSettings()
  onOpenIntervalChanged: pushSettings()
  onIdleIntervalChanged: pushSettings()
  onAlertsOnChanged: pushSettings()

  // ----------------------------------------------------------------- state

  readonly property var d: service ? service.d : Model.empty()
  readonly property string mood: Model.moodFor(d)
  readonly property bool hasGpu: d.gpu && !d.gpuAsleep
  property string listKind: "cpu"
  readonly property var listRows: d.top[listKind] || []
  property bool settingsOpen: false
  property double tickNow: Date.now()

  readonly property var listKinds: {
    var out = [
      { value: "cpu", label: "CPU", tooltip: "Busiest right now (C)" },
      { value: "mem", label: "Memory", tooltip: "Holding the most memory (M)" }
    ]
    if (hasGpu && (d.top.vram || []).length > 0)
      out.push({ value: "vram", label: "Video memory", tooltip: "Holding the most video memory (V)" })
    return out
  }

  function setList(kind) {
    for (var i = 0; i < listKinds.length; i++) if (listKinds[i].value === kind) listKind = kind
  }

  function cycleList(step) {
    var i = 0
    for (var j = 0; j < listKinds.length; j++) if (listKinds[j].value === listKind) i = j
    listKind = listKinds[(i + step + listKinds.length) % listKinds.length].value
  }

  onListKindsChanged: {
    var ok = false
    for (var i = 0; i < listKinds.length; i++) if (listKinds[i].value === listKind) ok = true
    if (!ok) listKind = "cpu"
  }

  function rowAmount(r) {
    if (listKind === "mem") return Model.bytes(r.rss)
    if (listKind === "vram") return Model.bytes(r.vram)
    return Model.cpuText(r.cpu)
  }

  function rowNote(r) {
    if (listKind === "mem") return r.cpu >= 1 ? Model.cpuText(r.cpu) + " CPU" : ""
    if (listKind === "vram") return Model.bytes(r.rss) + " RAM"
    // Kernel threads hold no memory of their own; "0 B" is just noise.
    return r.rss > 0 ? Model.bytes(r.rss) : ""
  }

  // The faint bar behind a row is its share of the whole machine, not of
  // the top row: 6% of the CPU should look like 6%.
  function rowShare(r) {
    if (listKind === "mem") return d.memTotalBytes > 0 ? r.rss / d.memTotalBytes : 0
    if (listKind === "vram") return d.vramTotal > 0 ? r.vram / d.vramTotal : 0
    return r.cpu / (d.cores * 100)
  }

  function openBtop() {
    // btop for the whole picture; this panel is the summary.
    Quickshell.execDetached(["/usr/bin/omarchy-launch-or-focus-tui", "btop"])
  }

  function refresh() {
    if (service) service.request()
  }

  // ------------------------------------------------------ shell plumbing

  // The shell's own summon/hide/toggle pick the focused monitor's copy.
  function viaShell(action) {
    var sh = bar ? bar.shell : null
    if (!sh || typeof sh[action] !== "function") return false
    if (action === "hide") sh.hide(moduleName)
    else sh[action](moduleName, "{}")
    return true
  }

  onServiceChanged: {
    claim()
    pushSettings()
  }
  onOpenedChanged: {
    if (service) service.setWatching(root, opened)
    if (opened) {
      settingsOpen = false
      tickNow = Date.now()
      if (panelFlick) panelFlick.contentY = 0
      Qt.callLater(function() { if (root && root.opened && keyCatcher) keyCatcher.forceActiveFocus() })
    }
  }
  Component.onCompleted: {
    claim()
    pushSettings()
  }
  Component.onDestruction: {
    if (service) {
      service.setWatching(root, false)
      if (service.owner === root) service.owner = null
    }
  }

  Connections {
    target: root.service
    ignoreUnknownSignals: true
    // Deferred so a leader leaving during shell teardown never builds a new
    // IpcHandler mid-destruction.
    function onOwnerChanged() { Qt.callLater(function() { if (root) root.claim() }) }
    function onSampledAtChanged() { if (root && root.opened && root.service) root.tickNow = root.service.sampledAt }
  }

  Loader {
    active: root.leader
    sourceComponent: IpcHandler {
      target: "sysload"

      function open(): void { if (!root.viaShell("summon")) root.open() }
      function close(): void { if (!root.viaShell("hide")) root.close() }
      function toggle(): void { if (!root.viaShell("toggle")) root.toggle() }
      function refresh(): void { root.refresh() }
      // Read-only: what the dial is showing, for scripts and status bars.
      function status(): string {
        var d = root.d
        return JSON.stringify({
          ok: d.ok,
          mood: root.mood,
          strain: Math.round(d.strain * 100),
          driver: d.driver,
          stalled: d.stalled,
          why: d.why ? d.why.text : "",
          cpu: Math.round(d.cpu * 100),
          gpu: root.hasGpu ? Math.round(d.gpuUtil * 100) : null,
          vram: root.hasGpu && d.vramTotal > 0 ? Math.round(d.vramFrac * 100) : null,
          memory: Math.round(d.memUsed * 100),
          cpuTemp: d.temp,
          gpuTemp: d.gpuTemp,
          throttling: d.flags.cpuThrottling === true,
          // Programs are only looked up while a panel is open or the machine
          // is flat out; without that an empty list is "not measured".
          busiestMeasured: d.topReady === true,
          busiest: (d.top.cpu || []).slice(0, 3).map(function(r) { return { name: r.name, cpu: Math.round(r.cpu) } })
        })
      }
    }
  }

  // ------------------------------------------------------------- bar button

  readonly property bool numberShown: showValue && !(bar && bar.vertical) && d.ok

  implicitWidth: button.implicitWidth
  implicitHeight: bar ? bar.barSize : 26

  WidgetButton {
    id: button
    anchors.fill: parent
    bar: root.bar
    labelVisible: false
    hasVisualContent: true
    fixedWidth: root.bar && root.bar.vertical ? -1
      : (root.numberShown ? barRow.implicitWidth + Style.space(14) : Style.bar.iconSlot)
    fixedHeight: root.bar && root.bar.vertical ? Style.bar.iconSlot : -1
    tooltipText: Model.tooltip(root.d)
    onPressed: function(b) {
      // The panel is a summary; btop is one right-click away.
      if (b === Qt.RightButton) root.openBtop()
      else root.toggle()
    }

    Row {
      id: barRow
      anchors.centerIn: parent
      spacing: Style.space(5)

      StrainGauge {
        anchors.verticalCenter: parent.verticalCenter
        iconSize: Style.bar.iconCanvas
        style: root.gaugeStyle
        vertical: root.bar ? root.bar.vertical : false
        value: root.d.strain
        stalled: root.d.stalled
        calmColor: root.barFg
        busyColor: Commons.Color.accent
        hotColor: root.urgent
      }

      Text {
        visible: root.numberShown
        anchors.verticalCenter: parent.verticalCenter
        text: Model.barText(root.d)
        textFormat: Text.PlainText
        color: root.d.stalled ? root.urgent : root.barFg
        font.family: root.fontFamily
        font.pixelSize: Style.font.body
      }
    }
  }

  // ------------------------------------------------------------------ panel

  KeyboardPanel {
    id: panel
    anchorItem: button
    owner: root
    bar: root.bar
    open: root.opened
    focusTarget: keyCatcher
    contentWidth: panel.fittedContentWidth(Style.space(390))
    contentHeight: panel.fittedContentHeight(column.implicitHeight, Style.space(760))

    PanelKeyCatcher {
      id: keyCatcher
      anchors.fill: parent
      onMoveRequested: function(dx, dy) {
        if (dx !== 0) root.cycleList(dx > 0 ? 1 : -1)
        else if (panelFlick.interactive)
          panelFlick.contentY = Math.max(0, Math.min(panelFlick.contentHeight - panelFlick.height, panelFlick.contentY + dy * Style.space(60)))
      }
      onCloseRequested: root.close()
      onTabRequested: function(direction) { root.switchPanel(direction) }
      onTextKey: function(t) {
        var k = t.toLowerCase()
        if (k === "r") root.refresh()
        else if (k === "b") { root.openBtop(); root.close() }
        else if (k === "s") root.settingsOpen = !root.settingsOpen
        else if (k === "c") root.setList("cpu")
        else if (k === "m") root.setList("mem")
        else if (k === "v") root.setList("vram")
      }

      Flickable {
        id: panelFlick
        anchors.fill: parent
        contentWidth: width
        contentHeight: column.implicitHeight
        clip: true
        boundsBehavior: Flickable.StopAtBounds
        flickableDirection: Flickable.VerticalFlick
        interactive: contentHeight > height
        ScrollBar.vertical: ScrollBar { policy: ScrollBar.AsNeeded }

        Column {
          id: column
          width: panelFlick.width
          spacing: Style.space(10)

          PanelHero {
            width: parent.width
            foreground: root.fg
            fontFamily: root.fontFamily
            title: root.mood
            meta: Model.plain(Model.metaLine(root.d), 80)
            iconComponent: Component {
              StrainGauge {
                iconSize: Style.font.display
                style: "arc"
                value: root.d.strain
                stalled: root.d.stalled
                calmColor: root.fg
                busyColor: Commons.Color.accent
                hotColor: root.urgent
              }
            }
          }

          // The one sentence that answers "is this bad?".
          Text {
            visible: !!root.d.why
            width: parent.width
            text: root.d.why ? root.d.why.text : ""
            textFormat: Text.PlainText
            wrapMode: Text.WordWrap
            maximumLineCount: 3
            elide: Text.ElideRight
            color: root.d.why && root.d.why.warn ? root.urgent : root.fg
            opacity: root.d.why && root.d.why.warn ? 1 : 0.8
            font.family: root.fontFamily
            font.pixelSize: Style.font.bodySmall
          }

          HistoryChart {
            width: parent.width
            points: root.service ? root.service.history : []
            now: root.tickNow
            foreground: root.fg
            lineColor: Commons.Color.accent
            hotColor: root.urgent
            fontFamily: root.fontFamily
          }

          PanelSeparator { width: parent.width }

          // What the dial is made of, in the order they most often bite.
          Column {
            width: parent.width
            spacing: Style.space(8)

            Meter {
              label: "CPU"
              resource: "cpu"
              value: root.d.cpu
              valueText: Model.percent(root.d.cpu)
              note: Model.cpuNote(root.d)
            }

            Meter {
              visible: root.d.gpu
              label: "GPU"
              resource: "gpu"
              value: root.d.gpuUtil
              valueText: root.d.gpuAsleep ? "asleep" : Model.percent(root.d.gpuUtil)
              note: Model.gpuNote(root.d)
            }

            Meter {
              visible: root.hasGpu && root.d.vramTotal > 0
              label: "Video memory"
              resource: "vram"
              value: root.d.vramFrac
              valueText: Model.bytes(root.d.vramUsed) + " / " + Model.bytes(root.d.vramTotal)
              note: Model.vramNote(root.d)
            }

            Meter {
              label: "Memory"
              resource: "memory"
              value: root.d.scores.memory || 0
              valueText: Model.bytes(root.d.memUsedBytes) + " / " + Model.bytes(root.d.memTotalBytes)
              note: Model.memNote(root.d)
            }

            Meter {
              label: "Disk"
              resource: "io"
              value: root.d.scores.io || 0
              valueText: Model.rateText(root.d.diskRead + root.d.diskWrite)
              note: Model.ioNote(root.d)
            }

            Meter {
              visible: Model.hasHeat(root.d)
              label: "Heat"
              resource: "heat"
              value: root.d.scores.heat || 0
              valueText: Model.heatValue(root.d)
              note: Model.heatNote(root.d)
            }
          }

          PanelSeparator { width: parent.width }

          Grid {
            width: parent.width
            columns: 2
            columnSpacing: Style.space(14)
            rowSpacing: Style.space(5)

            InfoLabel { text: "Network" }
            InfoValue { text: "↓ " + Model.rateText(root.d.netRx) + "   ↑ " + Model.rateText(root.d.netTx) }
            InfoLabel { text: "Load" }
            InfoValue { text: root.d.load.map(Model.fixed).join("  ") + "   (" + root.d.cores + " threads)" }
            InfoLabel { text: "Uptime" }
            InfoValue { text: Model.uptimeText(root.d.uptime) }
          }

          PanelSeparator { width: parent.width }

          // ------------------------------------------------ programs
          Item {
            width: parent.width
            implicitHeight: Math.max(listTitle.implicitHeight, listPicker.implicitHeight)

            PanelSectionHeader {
              id: listTitle
              anchors.left: parent.left
              anchors.verticalCenter: parent.verticalCenter
              text: "Programs"
              foreground: root.fg
              fontFamily: root.fontFamily
            }

            ButtonGroup {
              id: listPicker
              anchors.right: parent.right
              anchors.verticalCenter: parent.verticalCenter
              options: root.listKinds
              value: root.listKind
              foreground: root.fg
              fontFamily: root.fontFamily
              fontSize: Style.font.caption
              focusable: false
              onChanged: function(value) { root.setList(value) }
            }
          }

          Column {
            width: parent.width
            spacing: Style.space(2)

            Repeater {
              model: root.listRows
              delegate: ProcRow {
                required property var modelData
                width: parent ? parent.width : 0
                procName: modelData.name
                count: modelData.n
                procPid: modelData.pid
                amount: root.rowAmount(modelData)
                amountNote: root.rowNote(modelData)
                share: root.rowShare(modelData)
                foreground: root.fg
                barColor: Commons.Color.accent
                fontFamily: root.fontFamily
              }
            }

            Text {
              visible: root.listRows.length === 0
              width: parent.width
              text: root.d.ok ? "Measuring…" : "Starting the sampler…"
              textFormat: Text.PlainText
              color: root.fg
              opacity: 0.5
              font.family: root.fontFamily
              font.pixelSize: Style.font.bodySmall
            }
          }

          // ------------------------------------------------ settings
          PanelSeparator { width: parent.width; visible: root.settingsOpen }

          Column {
            visible: root.settingsOpen
            width: parent.width
            spacing: Style.space(8)

            PanelSectionHeader {
              text: "Settings"
              foreground: root.fg
              fontFamily: root.fontFamily
            }

            Item {
              width: parent.width
              implicitHeight: styleLabel.implicitHeight + Style.space(4) + stylePicker.implicitHeight

              Text {
                id: styleLabel
                text: "Gauge in the bar"
                textFormat: Text.PlainText
                color: root.fg
                font.family: root.fontFamily
                font.pixelSize: Style.font.body
              }

              ButtonGroup {
                id: stylePicker
                anchors.top: styleLabel.bottom
                anchors.topMargin: Style.space(4)
                options: [
                  { value: "arc", label: "Dial", tooltip: "A 270° dial" },
                  { value: "bar", label: "Bar", tooltip: "A flat fill" }
                ]
                value: root.gaugeStyle
                foreground: root.fg
                fontFamily: root.fontFamily
                fontSize: Style.font.bodySmall
                focusable: false
                onChanged: function(value) { root.persist({ style: value }) }
              }
            }

            OptionToggle {
              label: "Show the number"
              description: "The strain as a percentage next to the gauge"
              checked: root.showValue
              onClicked: root.persist({ showValue: !root.showValue })
            }

            OptionToggle {
              label: "Alerts"
              description: "A notification when the CPU throttles, the GPU overheats, or memory or video memory runs out"
              checked: root.alertsOn
              onClicked: root.persist({ alerts: !root.alertsOn })
            }
          }

          Text {
            width: parent.width
            text: "System Load " + root.version + " · ← → lists · R refresh · B btop · S settings"
            textFormat: Text.PlainText
            elide: Text.ElideRight
            opacity: 0.45
            color: root.fg
            font.family: root.fontFamily
            font.pixelSize: Style.font.caption
          }
        }
      }
    }
  }

  // ------------------------------------------------------------- components

  component Meter: MeterRow {
    property string resource: ""
    width: parent ? parent.width : implicitWidth
    leading: root.d.driver === resource
    stalled: Model.rowStalled(root.d, resource) === true
    foreground: root.fg
    busyColor: Commons.Color.accent
    hotColor: root.urgent
    fontFamily: root.fontFamily
  }

  component OptionToggle: Toggle {
    width: parent ? parent.width : implicitWidth
    foreground: root.fg
    accent: Commons.Color.accent
    fontFamily: root.fontFamily
    titleSize: Style.font.body
  }

  component InfoLabel: Text {
    textFormat: Text.PlainText
    color: root.fg
    opacity: 0.6
    font.family: root.fontFamily
    font.pixelSize: Style.font.bodySmall
  }

  component InfoValue: Text {
    textFormat: Text.PlainText
    elide: Text.ElideRight
    color: root.fg
    font.family: root.fontFamily
    font.pixelSize: Style.font.bodySmall
  }
}
