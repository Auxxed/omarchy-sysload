import QtQuick
import qs.Commons
import qs.Commons as Commons

// One resource, one bar, one number, and a line underneath that says why.
// The rows are what the gauge is made of, so the panel answers "why is it at
// 80%" without another click.
//
// Based on the meter rows in System Load by Jon Spinks (MIT).
Item {
  id: root

  property string label: ""
  property real value: 0            // 0..1, drives the bar
  property string valueText: ""
  property string note: ""
  property bool leading: false      // this resource is setting the strain
  property bool stalled: false      // and it is stuck, not just busy
  property color foreground: Commons.Color.foreground
  property color busyColor: Commons.Color.accent
  property color hotColor: Commons.Color.urgent
  property string fontFamily: Style.font.family
  property real valueWidth: Style.space(118)

  implicitHeight: labelText.implicitHeight + (note !== "" ? noteText.implicitHeight + Style.space(2) : 0)

  function mix(a, b, t) {
    t = t < 0 ? 0 : (t > 1 ? 1 : t)
    return Qt.rgba(a.r + (b.r - a.r) * t, a.g + (b.g - a.g) * t,
                   a.b + (b.b - a.b) * t, a.a + (b.a - a.a) * t)
  }

  readonly property color barColor: stalled ? hotColor : mix(foreground, busyColor, (value - 0.25) / 0.5)

  Text {
    id: labelText
    anchors.left: parent.left
    anchors.top: parent.top
    width: Style.space(84)
    text: root.label
    textFormat: Text.PlainText
    elide: Text.ElideRight
    color: root.stalled ? root.hotColor : root.foreground
    // The leading resource answers the question the gauge raises, so it is
    // the only emphasis in the block.
    opacity: root.leading || root.stalled ? 1.0 : 0.6
    font.family: root.fontFamily
    font.pixelSize: Style.font.bodySmall
    font.bold: root.leading
  }

  Rectangle {
    id: track
    anchors.left: labelText.right
    anchors.leftMargin: Style.space(8)
    anchors.right: valueLabel.left
    anchors.rightMargin: Style.space(10)
    anchors.verticalCenter: labelText.verticalCenter
    height: Math.max(3, Style.space(4))
    radius: height / 2
    color: Qt.rgba(root.foreground.r, root.foreground.g, root.foreground.b, 0.14)

    Rectangle {
      width: Math.max(parent.height, parent.width * Math.max(0, Math.min(1, root.value)))
      height: parent.height
      radius: parent.radius
      color: root.barColor
      Behavior on width { NumberAnimation { duration: Style.duration(260); easing.type: Easing.OutCubic } }
    }
  }

  Text {
    id: valueLabel
    anchors.right: parent.right
    anchors.verticalCenter: labelText.verticalCenter
    // One width for every row so the bars line up; it fits "12.4 GB / 31.2 GB".
    width: Math.max(Style.space(62), Math.min(Math.max(implicitWidth, root.valueWidth), root.width * 0.45))
    horizontalAlignment: Text.AlignRight
    text: root.valueText
    textFormat: Text.PlainText
    elide: Text.ElideRight
    color: root.foreground
    opacity: root.leading ? 1.0 : 0.75
    font.family: root.fontFamily
    font.pixelSize: Style.font.bodySmall
  }

  Text {
    id: noteText
    visible: root.note !== ""
    anchors.left: labelText.left
    anchors.right: parent.right
    anchors.top: labelText.bottom
    anchors.topMargin: Style.space(2)
    text: root.note
    textFormat: Text.PlainText
    wrapMode: Text.WordWrap
    maximumLineCount: 2
    elide: Text.ElideRight
    color: root.stalled ? root.hotColor : root.foreground
    opacity: root.stalled ? 0.9 : 0.5
    font.family: root.fontFamily
    font.pixelSize: Style.font.caption
  }
}
