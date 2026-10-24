import QtQuick
import qs.Commons
import qs.Commons as Commons
import "Model.js" as Model

// The last three minutes of strain: one line on a fixed 0-100% scale, so a
// spike reads as a spike and a plateau as a plateau. Stretches where the
// machine was stuck (not just busy) are drawn in the urgent colour, the same
// rule as the dial. Hover for the value at a point in time.
Item {
  id: root

  property var points: []          // [{ t, v, stalled }]
  property double now: Date.now()
  property color foreground: Commons.Color.foreground
  property color lineColor: Commons.Color.accent
  property color hotColor: Commons.Color.urgent
  property string fontFamily: Style.font.family

  implicitHeight: caption.implicitHeight + Style.space(4) + plot.height

  readonly property real span: Model.HISTORY_MS

  // Hover: the nearest sample to the pointer.
  property int hoverIndex: -1
  readonly property var hovered: hoverIndex >= 0 && hoverIndex < points.length ? points[hoverIndex] : null

  onPointsChanged: canvas.requestPaint()
  onHoverIndexChanged: canvas.requestPaint()
  onWidthChanged: canvas.requestPaint()

  function xFor(t) {
    return plot.width * (1 - (now - t) / span)
  }

  Text {
    id: caption
    anchors.left: parent.left
    anchors.right: parent.right
    text: root.hovered
      ? Math.round(root.hovered.v * 100) + "% · " + Model.secondsAgo((root.now - root.hovered.t) / 1000)
        + (root.hovered.stalled ? " · stuck" : "")
      : "Last 3 minutes"
    textFormat: Text.PlainText
    elide: Text.ElideRight
    color: root.foreground
    opacity: root.hovered ? 0.85 : 0.5
    font.family: root.fontFamily
    font.pixelSize: Style.font.caption
  }

  Item {
    id: plot
    anchors.top: caption.bottom
    anchors.topMargin: Style.space(4)
    anchors.left: parent.left
    anchors.right: parent.right
    height: Style.space(44)

    Canvas {
      id: canvas
      anchors.fill: parent
      antialiasing: true

      onPaint: {
        var ctx = getContext("2d")
        ctx.reset()
        var w = width, h = height
        var fg = root.foreground
        var pts = root.points
        var lw = 2
        var top = lw, bottom = h - lw

        // Recessive guides: the floor and the 75% "flat out" line.
        ctx.strokeStyle = Qt.rgba(fg.r, fg.g, fg.b, 0.12)
        ctx.lineWidth = 1
        ctx.beginPath()
        ctx.moveTo(0, bottom + 0.5)
        ctx.lineTo(w, bottom + 0.5)
        ctx.stroke()
        ctx.setLineDash([2, 3])
        ctx.strokeStyle = Qt.rgba(fg.r, fg.g, fg.b, 0.10)
        var y75 = bottom - (bottom - top) * 0.75
        ctx.beginPath()
        ctx.moveTo(0, Math.round(y75) + 0.5)
        ctx.lineTo(w, Math.round(y75) + 0.5)
        ctx.stroke()
        ctx.setLineDash([])

        if (pts.length < 2) return

        function px(p) { return root.xFor(p.t) }
        function py(p) { return bottom - (bottom - top) * Math.max(0, Math.min(1, p.v)) }

        // The area under the line, faint.
        var lc = root.lineColor
        ctx.beginPath()
        ctx.moveTo(px(pts[0]), bottom)
        for (var i = 0; i < pts.length; i++) ctx.lineTo(px(pts[i]), py(pts[i]))
        ctx.lineTo(px(pts[pts.length - 1]), bottom)
        ctx.closePath()
        ctx.fillStyle = Qt.rgba(lc.r, lc.g, lc.b, 0.12)
        ctx.fill()

        // The line, segment by segment so stuck stretches can turn urgent.
        ctx.lineWidth = lw
        ctx.lineCap = "round"
        ctx.lineJoin = "round"
        for (var j = 1; j < pts.length; j++) {
          ctx.beginPath()
          ctx.strokeStyle = pts[j].stalled ? root.hotColor : root.lineColor
          ctx.moveTo(px(pts[j - 1]), py(pts[j - 1]))
          ctx.lineTo(px(pts[j]), py(pts[j]))
          ctx.stroke()
        }

        if (root.hovered) {
          var hx = px(root.hovered), hy = py(root.hovered)
          ctx.strokeStyle = Qt.rgba(fg.r, fg.g, fg.b, 0.35)
          ctx.lineWidth = 1
          ctx.beginPath()
          ctx.moveTo(Math.round(hx) + 0.5, 0)
          ctx.lineTo(Math.round(hx) + 0.5, h)
          ctx.stroke()
          // A ringed marker so it stays visible on top of the line.
          ctx.beginPath()
          ctx.fillStyle = root.hovered.stalled ? root.hotColor : root.lineColor
          ctx.strokeStyle = Commons.Color.popups.background
          ctx.lineWidth = 2
          ctx.arc(hx, hy, 4, 0, Math.PI * 2)
          ctx.fill()
          ctx.stroke()
        }
      }
    }

    MouseArea {
      anchors.fill: parent
      hoverEnabled: true
      acceptedButtons: Qt.NoButton
      onExited: root.hoverIndex = -1
      onPositionChanged: function(mouse) {
        var pts = root.points
        var best = -1, bestDx = 1e9
        for (var i = 0; i < pts.length; i++) {
          var dx = Math.abs(root.xFor(pts[i].t) - mouse.x)
          if (dx < bestDx) { bestDx = dx; best = i }
        }
        root.hoverIndex = bestDx <= Style.space(16) ? best : -1
      }
    }
  }
}
