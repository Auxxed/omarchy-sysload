import QtQuick
import qs.Commons
import qs.Commons as Commons

// The always-visible mark: one figure, drawn rather than written.
//
// Two forms, picked with the `style` setting. "arc" is a 270-degree dial with
// the gap at the bottom, which reads as a gauge at 16px where a needle would
// be three pixels of mush. "bar" is a flat fill for a quieter bar.
//
// Colour says busy or stuck, not just how full: it ramps from the bar's own
// foreground to the accent as the machine gets busy, and only goes urgent
// when something is actually stalling (`stalled`). A game holding the GPU at
// 95% is a machine doing its job, and a dial that sits red all evening is
// one you stop looking at.
//
// Based on the gauge in System Load by Jon Spinks (MIT).
Item {
  id: root

  property real value: 0          // 0..1 strain
  property bool stalled: false
  property string style: "arc"
  property bool vertical: false
  property real iconSize: Style.bar.iconCanvas
  property color calmColor: Commons.Color.foreground
  property color busyColor: Commons.Color.accent
  property color hotColor: Commons.Color.urgent
  property real trackOpacity: 0.18

  // The gauge moves toward a new reading rather than snapping to it:
  // sampling is discrete but load is not, and an unsmoothed gauge reads as
  // noise.
  property real displayValue: 0
  Behavior on displayValue {
    NumberAnimation { duration: Style.duration(280); easing.type: Easing.OutCubic }
  }
  onValueChanged: displayValue = value
  Component.onCompleted: displayValue = value

  width: iconSize
  height: iconSize
  implicitWidth: iconSize
  implicitHeight: iconSize

  function mix(a, b, t) {
    t = t < 0 ? 0 : (t > 1 ? 1 : t)
    return Qt.rgba(a.r + (b.r - a.r) * t,
                   a.g + (b.g - a.g) * t,
                   a.b + (b.b - a.b) * t,
                   a.a + (b.a - a.a) * t)
  }

  readonly property color activeColor: stalled ? hotColor
    : mix(calmColor, busyColor, (displayValue - 0.25) / 0.5)

  onDisplayValueChanged: canvas.requestPaint()
  onActiveColorChanged: canvas.requestPaint()
  onStyleChanged: canvas.requestPaint()
  onVerticalChanged: canvas.requestPaint()

  Canvas {
    id: canvas
    anchors.fill: parent
    antialiasing: true

    onPaint: {
      var ctx = getContext("2d")
      ctx.reset()
      if (root.style === "bar") paintBar(ctx)
      else paintArc(ctx)
    }

    function paintArc(ctx) {
      var s = Math.min(width, height)
      var lw = Math.max(1.6, s * 0.16)
      var r = (s - lw) / 2 - s * 0.04
      var cx = width / 2
      var cy = height / 2

      // Canvas angles run clockwise from 3 o'clock with y down, so 0.75pi
      // is 7:30. Sweeping 1.5pi from there leaves the gap at the bottom.
      var start = Math.PI * 0.75
      var sweep = Math.PI * 1.5

      ctx.lineCap = "round"
      ctx.lineWidth = lw

      ctx.beginPath()
      ctx.strokeStyle = Qt.rgba(root.calmColor.r, root.calmColor.g, root.calmColor.b, root.trackOpacity)
      ctx.arc(cx, cy, r, start, start + sweep, false)
      ctx.stroke()

      // A floor so an idle machine still shows "nearly nothing" rather than
      // a stray round cap.
      var filled = sweep * Math.max(root.displayValue, 0.012)
      ctx.beginPath()
      ctx.strokeStyle = root.activeColor
      ctx.arc(cx, cy, r, start, start + filled, false)
      ctx.stroke()
    }

    function paintBar(ctx) {
      var thickness = Math.max(2.5, Math.min(width, height) * 0.30)
      var along = root.vertical ? height : width
      var pad = Math.max(1, along * 0.08)
      var len = along - pad * 2
      var r = thickness / 2

      function pill(x, y, w, h, fill) {
        ctx.beginPath()
        ctx.fillStyle = fill
        var rr = Math.min(r, w / 2, h / 2)
        ctx.moveTo(x + rr, y)
        ctx.lineTo(x + w - rr, y)
        ctx.arcTo(x + w, y, x + w, y + rr, rr)
        ctx.lineTo(x + w, y + h - rr)
        ctx.arcTo(x + w, y + h, x + w - rr, y + h, rr)
        ctx.lineTo(x + rr, y + h)
        ctx.arcTo(x, y + h, x, y + h - rr, rr)
        ctx.lineTo(x, y + rr)
        ctx.arcTo(x, y, x + rr, y, rr)
        ctx.fill()
      }

      var dim = Qt.rgba(root.calmColor.r, root.calmColor.g, root.calmColor.b, root.trackOpacity)
      var filledLen = Math.max(thickness, len * root.displayValue)

      if (root.vertical) {
        var bx = (width - thickness) / 2
        pill(bx, pad, thickness, len, dim)
        // Fills upward, like every other meter on the screen.
        pill(bx, pad + len - filledLen, thickness, filledLen, root.activeColor)
      } else {
        var by = (height - thickness) / 2
        pill(pad, by, len, thickness, dim)
        pill(pad, by, filledLen, thickness, root.activeColor)
      }
    }
  }
}
