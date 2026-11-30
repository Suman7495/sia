import AppKit
import SwiftUI
import SiaCore

@MainActor
final class AppDelegate: NSObject, NSApplicationDelegate {
    private let hotkey = HotkeyMonitor()
    private var bar: BarController?
    private var dashboard: DashboardController?
    private var statusItem: StatusItemController?
    private var recordingPill: RecordingPillController?
    private var autoUpdater: AutoUpdater?
    private let writePreferences = WritePreferences()

    func applicationDidFinishLaunching(_ notification: Notification) {
        MainMenu.install()
        let bar = BarController(client: ChatClient())
        let dashboard = DashboardController(model: bar.model, hotkeyIsActive: { [hotkey] in hotkey.isActive })
        self.bar = bar
        self.dashboard = dashboard
        statusItem = StatusItemController(hotkey: hotkey, bar: bar, dashboard: dashboard)
        recordingPill = RecordingPillController(meeting: bar.meeting)

        // Tapping or holding the key opens or closes the small bar, beside the pointer.
        hotkey.onWriteKey = { [writePreferences] gesture in
            guard writePreferences.enabled else { return }
            FileLog.shared.info("write key: \(gesture)")
            bar.toggle()
        }
        hotkey.writeKey = writePreferences.enabled ? writePreferences.key : nil
        NotificationCenter.default.addObserver(
            forName: .writeSettingsChanged, object: nil, queue: .main
        ) { [hotkey, writePreferences] _ in
            MainActor.assumeIsolated {
                hotkey.writeKey = writePreferences.enabled ? writePreferences.key : nil
            }
        }
        hotkey.start()
        FileLog.shared.info("started; log at \(FileLog.shared.path)")

        let version = AppVersion(Bundle.main.object(forInfoDictionaryKey: "CFBundleShortVersionString") as? String ?? "")
        // Only an installed copy updates itself: one run from the build folder is a developer's.
        let installed = InstalledCopy.isInstalled
        if let version, installed, !CommandLine.arguments.contains("--snapshot") {
            autoUpdater = AutoUpdater(currentVersion: version, isBusy: { bar.isOpen || bar.isWorking || dashboard.isOpen })
            autoUpdater?.start()
        }

        // The only thing a key opens is the small bar. The dashboard (conversation, settings, memory,
        // apps) opens from the menu-bar icon, or here for `--settings`; `--show` opens the bar, which
        // the demo and snapshot flags also need.
        let arguments = CommandLine.arguments
        // `--record-selftest SECONDS` records the microphone and the system audio for that long, prints
        // what was heard and where it was saved, then quits: to try the recorder without a meeting.
        if let flag = arguments.firstIndex(of: "--record-selftest") {
            let seconds = flag + 1 < arguments.count ? Double(arguments[flag + 1]) ?? 10 : 10
            Task { @MainActor in exit(await MeetingRecorderSelfTest.run(seconds: seconds)) }
            return
        }
        let inBackground = arguments.contains("--background")
        let showsDashboard = arguments.contains("--settings")
        let showsBar = ["--show", "--demo-screen", "--demo-meeting", "--bar-ask"].contains(where: arguments.contains)
            || (arguments.contains("--snapshot") && !showsDashboard)
        if !inBackground, showsDashboard {
            // `--page memory|apps|docs|general|context|about` opens that page, for a snapshot.
            let name = arguments.firstIndex(of: "--page").flatMap { $0 + 1 < arguments.count ? arguments[$0 + 1] : nil }
            let page: DashboardPage =
                switch name {
                case "tasks": .tasks
                case "company": .company
                case "memory": .memory
                case "apps": .apps
                case "docs": .docs
                default: name.flatMap(SettingsPage.init(rawValue:)).map { .settings($0) } ?? .chat
                }
            DispatchQueue.main.asyncAfter(deadline: .now() + 0.4) { dashboard.show(page) }
        }
        if !inBackground, showsBar {
            DispatchQueue.main.asyncAfter(deadline: .now() + 0.4) { bar.show() }
        }
        // `--demo-screen` shows a made-up screen context, to check how the chip and buttons look.
        if arguments.contains("--demo-screen") {
            DispatchQueue.main.asyncAfter(deadline: .now() + 1.0) { bar.attachDemoContext() }
        }
        // `--demo-meeting` shows the bar as if a Teams call were in front: the Record transcript button.
        if arguments.contains("--demo-meeting") {
            DispatchQueue.main.asyncAfter(deadline: .now() + 1.0) { bar.attachDemoMeeting() }
        }
        // `--probe-screen SECONDS` waits, then says in numbers (never the text) what Sia reads in
        // the app that is in front, and quits: switch to the app, select something, and look.
        if let flag = arguments.firstIndex(of: "--probe-screen") {
            let seconds = flag + 1 < arguments.count ? Double(arguments[flag + 1]) ?? 8 : 8
            DispatchQueue.main.asyncAfter(deadline: .now() + seconds) {
                print(ScreenReader().report(for: NSWorkspace.shared.frontmostApplication))
                NSApplication.shared.terminate(nil)
            }
        }
        // `--pill-snapshot FILE [writing|ready|failed]` draws the recording pill in that state into a PNG and quits.
        if let flag = arguments.firstIndex(of: "--pill-snapshot"), flag + 1 < arguments.count {
            let file = arguments[flag + 1]
            let kind = flag + 2 < arguments.count ? arguments[flag + 2] : "ready"
            let meeting = bar.meeting
            let notes: MeetingRecorderModel.Notes =
                switch kind {
                case "writing": .init(title: "Weekly sync", stage: .writing, detail: "Pulling out decisions and actions\u{2026}")
                case "failed": .init(title: "Weekly sync", stage: .failed, detail: "The notes could not be started: the server is not running.")
                default:
                    .init(
                        title: "Weekly sync", stage: .ready, detail: "Notes ready",
                        files: [URL(fileURLWithPath: "/tmp/Meeting - Weekly sync.md")],
                        todo: ["Send the deck \u{2014} Ana, Fri", "Book the demo room \u{2014} unassigned, no date"])
                }
            meeting.demo(notes)
            DispatchQueue.main.asyncAfter(deadline: .now() + 0.6) {
                let view = NSHostingView(rootView: RecordingPillView(meeting: meeting).padding(12))
                view.frame = NSRect(x: 0, y: 0, width: RecordingPillView.width + 24, height: RecordingPillView.height(for: meeting) + 24)
                view.layoutSubtreeIfNeeded()
                if let rep = view.bitmapImageRepForCachingDisplay(in: view.bounds) {
                    view.cacheDisplay(in: view.bounds, to: rep)
                    try? rep.representation(using: .png, properties: [:])?.write(to: URL(fileURLWithPath: file))
                }
                NSApplication.shared.terminate(nil)
            }
        }
        // `--probe-read NAME` prints what Sia reads from the running app called NAME as a conversation or an
        // email, the text included (it is your own screen), and quits. For checking the readers.
        if let flag = arguments.firstIndex(of: "--probe-read"), flag + 1 < arguments.count {
            let name = arguments[flag + 1]
            DispatchQueue.main.asyncAfter(deadline: .now() + 0.5) {
                let app = NSWorkspace.shared.runningApplications.first { $0.localizedName == name }
                let reader = ScreenReader()
                if let chat = reader.readChat(app: app) {
                    print("CHAT (target \(chat.target.rawValue)):\n" + chat.text())
                    print("composer found: \(reader.composer(app: app, thread: chat.target == .thread) != nil)")
                } else if let email = reader.readEmail(app: app) {
                    print("EMAIL:\n" + email.text(limit: 6000))
                } else {
                    print("nothing structured found in \(name)")
                }
                NSApplication.shared.terminate(nil)
            }
        }
        // `--ask "text"` sends a message from the dashboard's chat a moment after launch, to look at how
        // the reply is laid out (use with `--settings --snapshot FILE --snapshot-after SECONDS`).
        if let flag = arguments.firstIndex(of: "--ask"), flag + 1 < arguments.count {
            let text = arguments[flag + 1]
            DispatchQueue.main.asyncAfter(deadline: .now() + 2.5) { bar.model.ask(text) }
        }
        // `--bar-ask "text"` sends a message from the bar after it opens (use with `--show --snapshot ...`).
        if let flag = arguments.firstIndex(of: "--bar-ask"), flag + 1 < arguments.count {
            let text = arguments[flag + 1]
            DispatchQueue.main.asyncAfter(deadline: .now() + 2.5) { bar.ask(text) }
        }
        // `--bar-hide-after SECONDS` puts the bar away, as a click elsewhere does, to see it pop up with the answer.
        if let flag = arguments.firstIndex(of: "--bar-hide-after"), flag + 1 < arguments.count,
            let seconds = Double(arguments[flag + 1])
        {
            DispatchQueue.main.asyncAfter(deadline: .now() + seconds) { bar.hide() }
        }
        // `--snapshot FILE` draws the bar (or, with --settings, the dashboard) into a PNG after it has loaded, then quits. Add
        // `--snapshot-after SECONDS` to wait longer, for things that arrive late.
        if let flag = arguments.firstIndex(of: "--snapshot"), flag + 1 < arguments.count {
            let path = arguments[flag + 1]
            var wait = 3.5
            if let after = arguments.firstIndex(of: "--snapshot-after"), after + 1 < arguments.count,
                let seconds = Double(arguments[after + 1])
            {
                wait = seconds
            }
            DispatchQueue.main.asyncAfter(deadline: .now() + wait) {
                if showsDashboard { dashboard.snapshot(to: path) } else { bar.snapshot(to: path) }
                NSApplication.shared.terminate(nil)
            }
        }
    }

    /// Opening the app again while it runs (Finder, Spotlight, `open`) shows the dashboard.
    func applicationShouldHandleReopen(_ sender: NSApplication, hasVisibleWindows flag: Bool) -> Bool {
        dashboard?.show()
        return false
    }

    func applicationWillTerminate(_ notification: Notification) {
        bar?.meeting.flush()  // a meeting being recorded keeps what was heard so far
        hotkey.stop()
    }
}
