import QtQuick
import org.kde.plasma.plasma5support as Plasma5Support

Plasma5Support.DataSource {
    id: launcher
    engine: "executable"
    connectedSources: []
    property string pending: ""
    property string address: ""
    property int serial: 0

    function open(url) {
        if (pending) return;
        const path = decodeURIComponent(Qt.resolvedUrl("../code/open_dashboard.py").toString().replace(/^file:\/\//, ""));
        const quote = value => "'" + value.replace(/'/g, "'\\''") + "'";
        address = url;
        pending = "/usr/bin/python3 " + quote(path) + " " + quote(url) + " " + (++serial);
        watchdog.restart();
        connectSource(pending);
    }

    property Timer watchdog: Timer {
        interval: 30000
        onTriggered: {
            launcher.disconnectSource(launcher.pending);
            launcher.pending = "";
        }
    }

    onNewData: function(source, data) {
        if (source !== pending) return;
        disconnectSource(source);
        watchdog.stop();
        pending = "";
        if (data["exit status"] === 0 && data["exit code"] === 10)
            Qt.openUrlExternally(address);
        else if (data["exit status"] !== 0 || data["exit code"] !== 0)
            console.warn("Router personal: dashboard window failed", data["stderr"]);
    }
}
