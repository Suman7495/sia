import AppKit
import SiaCore

/// The menu-bar icon. A menu-bar app has no Dock icon or window, so this is how you open the
/// dashboard, the bar without the hotkey, quit it, and see whether the hotkey has the permission it needs.
@MainActor
final class StatusItemController: NSObject, NSMenuDelegate {
    private let statusItem = NSStatusBar.system.statusItem(withLength: NSStatusItem.squareLength)
    private let hotkey: HotkeyMonitor
    private let bar: BarController
    private let dashboard: DashboardController
    private let permissionItem = NSMenuItem()
    private let recordItem = NSMenuItem(title: "Record a meeting", action: #selector(toggleRecording), keyEquivalent: "")
    private let askItem = NSMenuItem(title: "Ask Sia", action: #selector(openBar), keyEquivalent: "")
    private let dashboardItem = NSMenuItem(title: "Open Dashboard\u{2026}", action: #selector(openDashboard), keyEquivalent: "")

    init(hotkey: HotkeyMonitor, bar: BarController, dashboard: DashboardController) {
        self.hotkey = hotkey
        self.bar = bar
        self.dashboard = dashboard
        super.init()

        show(.idle)
        bar.onIndicator = { [weak self] indicator in self?.show(indicator) }
        let menu = NSMenu()
        menu.delegate = self

        askItem.target = self
        dashboardItem.target = self
        menu.addItem(askItem)
        menu.addItem(dashboardItem)
        recordItem.target = self
        menu.addItem(recordItem)
        menu.addItem(.separator())
        permissionItem.isEnabled = false
        menu.addItem(permissionItem)
        let grant = menu.addItem(
            withTitle: "Open Input Monitoring Settings\u{2026}", action: #selector(openPrivacySettings), keyEquivalent: "")
        grant.target = self
        menu.addItem(.separator())
        menu.addItem(withTitle: "Quit Sia", action: #selector(NSApplication.terminate(_:)), keyEquivalent: "q")
        statusItem.menu = menu
    }

    /// Changes the icon: busy while a reply is written, marked when one is waiting to be read.
    private func show(_ indicator: BarController.Indicator) {
        let (symbol, description, title) =
            switch indicator {
            case .idle: ("bubble.left.and.bubble.right", "Sia", "Ask Sia")
            case .working: ("ellipsis.bubble", "Sia is working", "Ask Sia (working\u{2026})")
            case .ready: ("bubble.left.and.bubble.right.fill", "Sia has a reply", "Ask Sia \u{2013} reply ready")
            case .recording: ("record.circle.fill", "Sia is recording a meeting", "Sia \u{2013} recording a meeting")
            }
        statusItem.button?.image = NSImage(systemSymbolName: symbol, accessibilityDescription: description)
        askItem.title = title
    }

    func menuNeedsUpdate(_ menu: NSMenu) {
        let meeting = bar.meeting
        if meeting.isRecording {
            recordItem.title = "Stop recording & summarize (\(meeting.elapsedText))"
        } else if meeting.isBusy {
            recordItem.title = "Finishing the recording\u{2026}"
        } else {
            recordItem.title = "Record a meeting"
        }
        recordItem.isEnabled = !meeting.isBusy
        permissionItem.title = hotkey.isActive
            ? "Hotkey: tap \(WritePreferences().key.title)"
            : "Hotkey off \u{2013} needs Input Monitoring"
    }

    /// Starts recording whatever call is open (the microphone and the Mac's sound), or stops and summarises.
    @objc private func toggleRecording() {
        let meeting = bar.meeting
        Task {
            if meeting.isRecording { await meeting.stop() } else { await meeting.start(title: bar.frontMeetingTitle()) }
        }
    }

    @objc private func openBar() { bar.show() }

    @objc private func openDashboard() { dashboard.show() }

    @objc private func openPrivacySettings() { SystemSettings.openInputMonitoring() }
}
