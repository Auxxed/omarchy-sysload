import QtQuick
import qs.Commons
import qs.Commons as Commons

// One program in the process list: what it is on the left, what it costs on
// the right. A program running as many processes (a browser, Steam's web
// helpers) is one row with a count, because that is how you think of it.
Item {
  id: root

  property string procName: ""
  property int count: 1
  property int procPid: 0
  property string amount: ""
  property string amountNote: ""
  property real share: 0           // 0..1 of the list's largest, a faint bar
  property color foreground: Commons.Color.foreground
  property color barColor: Commons.Color.accent
  property string fontFamily: Style.font.family

  implicitHeight: nameText.implicitHeight + Style.space(4)

  // A quiet bar behind the row: the list reads as a ranking at a glance.
  Rectangle {
    anchors.left: parent.left
    anchors.verticalCenter: parent.verticalCenter
    height: parent.height
    width: parent.width * Math.max(0, Math.min(1, root.share))
    radius: Math.max(2, Style.cornerRadius / 2)
    color: Qt.rgba(root.barColor.r, root.barColor.g, root.barColor.b, 0.10)
  }

  Text {
    id: nameText
    anchors.left: parent.left
    anchors.leftMargin: Style.space(4)
    anchors.right: amountText.left
    anchors.rightMargin: Style.space(10)
    anchors.verticalCenter: parent.verticalCenter
    text: root.procName
    textFormat: Text.PlainText
    elide: Text.ElideRight
    color: root.foreground
    font.family: root.fontFamily
    font.pixelSize: Style.font.bodySmall

    // The count or the pid trails the name dimly: you need it only once you
    // have decided to do something about the program.
    Text {
      anchors.left: parent.left
      anchors.leftMargin: parent.contentWidth + Style.space(6)
      anchors.baseline: parent.baseline
      visible: text !== "" && parent.contentWidth + Style.space(6) + implicitWidth <= parent.width
      text: root.count > 1 ? "×" + root.count : (root.procPid > 0 ? String(root.procPid) : "")
      textFormat: Text.PlainText
      color: root.foreground
      opacity: 0.4
      font.family: root.fontFamily
      font.pixelSize: Style.font.caption
    }
  }

  Text {
    id: amountText
    anchors.right: parent.right
    anchors.rightMargin: Style.space(4)
    anchors.verticalCenter: parent.verticalCenter
    width: Math.max(Style.space(104), Math.min(implicitWidth, root.width * 0.5))
    horizontalAlignment: Text.AlignRight
    text: root.amountNote !== "" ? root.amount + "  ·  " + root.amountNote : root.amount
    textFormat: Text.PlainText
    elide: Text.ElideRight
    opacity: 0.8
    color: root.foreground
    font.family: root.fontFamily
    font.pixelSize: Style.font.bodySmall
  }
}
