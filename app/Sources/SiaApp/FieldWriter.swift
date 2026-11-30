import AppKit
import Carbon.HIToolbox
import SiaCore

/// Writes for the user, in the text field of the app that was in front when the bar opened.
///
/// The field's text and the window's text are read (Accessibility), the server writes one piece of
/// text, and it is pasted into the field: a selection is replaced, a draft or instruction is
/// replaced, an empty field is filled. Return is never pressed: nothing is sent, the user reads it
/// and sends it themselves, and one Command+Z takes it back.
///
/// Pasting goes through the clipboard (restored afterwards) because it works in every app,
/// including the web and Electron ones (LinkedIn, Slack, Discord, Teams, Outlook), and because
/// pasting a line break inserts it where typing one would send the message. Before pasting it
/// checks that the same field still has the keyboard; if not, the text is left on the clipboard.
@MainActor
final class FieldWriter {
    /// What was read in the other app when a line was sent from the bar.
    struct Target: @unchecked Sendable {
        let field: ScreenReader.Field?
        let context: ScreenContext
        let visible: String
        /// In a mail app: the open email, read from the app's own labelled parts (see `ScreenReader.MailView`).
        var mail = ScreenReader.MailView()
    }

    enum Outcome { case wrote, copied, failed }

    private let client: ChatClient
    private let reader = ScreenReader()
    /// The address of what the last write made (a reply draft in the web mail), if it made one.
    private(set) var resultLink: URL?
    /// The last text field found in each app, and when: if the field is not recognised the next time
    /// (the user clicked a toolbar button, or the app describes its composer badly) but the same window
    /// still has the keyboard, writing goes on there.
    private var remembered: [pid_t: (field: ScreenReader.Field, at: Date)] = [:]
    private static let rememberSeconds: TimeInterval = 900

    init(client: ChatClient) { self.client = client }

    /// Reads the focused field and the window of `app`, off the main thread.
    func read(app: NSRunningApplication) async -> Target {
        let reader = self.reader
        let name = app.localizedName ?? ""
        let known = remembered[app.processIdentifier].flatMap {
            Date().timeIntervalSince($0.at) < Self.rememberSeconds ? $0.field : nil
        }
        let target = await Task.detached(priority: .userInitiated) { () -> (Target, String?) in
            var field = reader.focusedField(app: app)
            var note: String?
            if field == nil {
                note = reader.describeFocus(in: app)
                if let known, let again = reader.refreshed(known, in: app) {
                    field = again
                    note = (note ?? "") + "; the field written in a moment ago is still there: using it"
                }
            }
            let context = reader.inspect(app: app)?.context ?? ScreenContext(app: name)
            var visible = String(reader.readVisible(app: app).suffix(ScreenContext.maximumText))
            let situation = SituationDetector.detect(context)
            let mail = situation == .email ? reader.readMailView(app: app) : ScreenReader.MailView()
            if situation == .chat, var chat = reader.readChat(app: app) {
                // The user has the keyboard in the conversation's own box while a thread is open beside
                // it: the reply is for the conversation, not the thread.
                if let field, !chat.thread.isEmpty, let main = reader.composer(app: app, thread: false),
                    CFEqual(main.element, field.element)
                {
                    chat.thread = []
                    chat.threadName = ""
                }
                // The conversation as the app lists it, newest last, and the box a reply goes into: the
                // thread's when one is open. The user may have the keyboard elsewhere; this is the target.
                visible = chat.text(limit: ScreenContext.maximumText)
                if field == nil, let box = reader.composer(app: app, thread: chat.target == .thread) {
                    field = box
                    note = (note ?? "") + "; chat box found by its label (\(chat.target.rawValue)): using it"
                }
                FileLog.shared.info(
                    "chat read: \(name); \(chat.messages.count) messages, thread \(chat.thread.count), target \(chat.target.rawValue)")
            }
            if situation == .chat, visible.trimmingCharacters(in: .whitespacesAndNewlines).count < 80 {
                // An app that shows nothing of its messages (Teams): what the user selected or copied is
                // the message to answer.
                if !context.selection.isEmpty {
                    visible = "The message to answer (the user selected or copied it):\n" + context.selection
                }
            }
            return (Target(field: field, context: context, visible: visible, mail: mail), note)
        }.value
        if let note = target.1 { FileLog.shared.info("write: no text field recognised in \(name): \(note)") }
        if let field = target.0.field { remembered[app.processIdentifier] = (field, Date()) }
        return target.0
    }

    /// What the focused field of `app` holds, in numbers, for the bar's suggestions.
    func fieldState(app: NSRunningApplication) async -> FieldState {
        let reader = self.reader
        let known = remembered[app.processIdentifier].flatMap {
            Date().timeIntervalSince($0.at) < Self.rememberSeconds ? $0.field : nil
        }
        return await Task.detached(priority: .utility) {
            let field = reader.focusedField(app: app) ?? known.flatMap { reader.refreshed($0, in: app) }
            guard let field else { return FieldState.none }
            return FieldState(
                hasField: true, hasDraft: !field.draft.isEmpty,
                hasSelection: !field.selection.isEmpty)
        }.value
    }

    /// Has `instruction` written and puts it in the field (or on the clipboard when there is no
    /// field, or the user moved on). `status` tells the bar what is going on; `beforePaste` hides the
    /// bar so the paste goes to the field and not to it.
    func write(
        _ instruction: String, to target: Target, in app: NSRunningApplication,
        status: (String) -> Void, beforePaste: () async -> Void
    ) async -> Outcome {
        let field = target.field
        let context = target.context
        resultLink = nil
        // "Draft a reply" in a mail app with no reply window open: the mailbox is asked, not the window.
        // The open email is found in it, answered, and saved as a reply draft (thread and quote intact).
        if field == nil, Self.answersFromMailbox(context) {
            let compose = MailIntent.isNewEmail(instruction)
            switch await replyInMailbox(instruction, target: target, status: status, compose: compose) {
            case .done: return .wrote
            case .failed(let message):
                status(message)
                return .failed
            case .unavailable: break  // no mailbox connected: write it here, to the clipboard
            }
        }
        // A reply to a conversation that cannot be read would be made up: say what to do instead.
        if SituationDetector.detect(context) == .chat,
            target.visible.trimmingCharacters(in: .whitespacesAndNewlines).count < 20,
            Self.asksForReply(instruction)
        {
            status("I cannot read \(context.app)'s messages. Select the message (or copy it with \u{2318}C) and ask again.")
            FileLog.shared.info("write: \(context.app) shows no messages and none was selected or copied; no reply invented")
            return .failed
        }
        let body = WriteBody(
            app: context.app, bundle: context.bundle, window: context.window, address: context.address,
            field: field?.draft ?? "", selection: field?.selection ?? "", visible: target.visible,
            instruction: instruction)
        FileLog.shared.info(
            "write: \(context.app); field \(field?.role ?? "none") \(field?.value.count ?? 0) chars, "
                + "selection \(field?.selection.count ?? 0), window text \(target.visible.count), "
                + "guidance \(instruction.count) chars")
        status("Writing\u{2026}")
        let started = Date()
        do {
            let written = try await client.write(body)
            if Task.isCancelled { return .failed }
            FileLog.shared.info(
                "write: got \(written.text.count) chars (\(written.mode), \(written.place)) in "
                    + String(format: "%.1f", Date().timeIntervalSince(started)) + " s")
            guard written.changed else {
                status(written.note.isEmpty ? "I could not apply that edit. Try saying it another way." : written.note)
                FileLog.shared.info("write: the edit changed nothing; the field is left as it was")
                return .failed
            }
            guard let field else {
                // Chat apps (Slack, Teams...) do not show their message box to Accessibility, but it is
                // where the keyboard is when the user asks for a reply. The user may have gone off to do
                // something else meanwhile: the app comes forward for the paste, then they are put back.
                if SituationDetector.detect(context) == .chat, !written.text.isEmpty {
                    return await pasteIntoChat(written.text, context: context, app: app, status: status, beforePaste: beforePaste)
                }
                Paster.copy(written.text)
                status("Reply copied. Open the reply, click in it and press \u{2318}V.")
                FileLog.shared.info("write: no field; text copied to the clipboard")
                return .copied
            }
            // The user may have clicked elsewhere while it was written. It still goes where it was asked
            // for: that window comes forward for the moment, and the user is put back where they were.
            var returnTo: NSRunningApplication?
            if !reader.isStillFocused(field, in: app) {
                let front = NSWorkspace.shared.frontmostApplication
                returnTo = front?.processIdentifier == app.processIdentifier ? nil : front
                guard await reader.bringBack(field, in: app) else {
                    Paster.copy(written.text)
                    status("Could not get back to the field: the text is on the clipboard.")
                    FileLog.shared.info("write: could not bring the field back; text left on the clipboard")
                    return .copied
                }
                FileLog.shared.info("write: the user had moved; the field was brought back for the paste")
            }
            // A reply window holds the email being answered below the user's own text. Never write over it:
            // a new reply goes above it, and an edited draft is put back in front of it.
            var text = written.text
            var replaceAll = written.replaces == "field"
            if !field.quote.isEmpty, !text.isEmpty {
                if field.draft.isEmpty {
                    replaceAll = false
                    _ = reader.moveCaretToStart(field)
                    text += "\n\n"
                } else if replaceAll {
                    text += "\n\n" + field.quote
                }
            }
            await beforePaste()
            await Paster.insert(text, replacingAll: replaceAll)
            if let returnTo, !returnTo.isTerminated {
                returnTo.activate(options: [.activateIgnoringOtherApps])  // back to what they were doing
            }
            let now = reader.currentValue(of: field)
            let sample = String(written.text.prefix(24))
            let verified = now.isEmpty ? "unreadable" : (now.contains(sample) ? "yes" : "no")
            FileLog.shared.info(
                "write: pasted \(written.text.count) chars, replaced \(written.replaces); field shows it: \(verified)")
            status(written.text.isEmpty ? "Done: deleted. \u{2318}Z undoes it." : "Done: written. \u{2318}Z undoes it.")
            return .wrote
        } catch {
            if Task.isCancelled { return .failed }
            FileLog.shared.info("write: failed: \(error.localizedDescription)")
            status(Self.short(error))
            return .failed
        }
    }

    /// Whether the line asks for an answer to something said ("Write a reply", "say yes", "decline").
    private static func asksForReply(_ instruction: String) -> Bool {
        let line = instruction.lowercased()
        return ["reply", "respond", "answer", "say ", "decline", "accept", "thank"].contains { line.contains($0) }
    }

    /// Mail apps whose open email is answered through the mailbox.
    private static func answersFromMailbox(_ context: ScreenContext) -> Bool {
        if ["com.microsoft.Outlook", "com.apple.mail"].contains(context.bundle) { return true }
        // Outlook on the web is the same mailbox.
        let host = URL(string: context.address)?.host?.lowercased() ?? ""
        return ["outlook.office.com", "outlook.office365.com", "outlook.live.com"].contains { host.hasSuffix($0) }
    }

    private enum MailboxResult { case done, failed(String), unavailable }

    /// Starts a `reply` task on the server and follows it: it finds the open email in the mailbox, writes the
    /// answer and saves it as a reply draft. The user may carry on elsewhere meanwhile.
    private func replyInMailbox(
        _ instruction: String, target: Target, status: (String) -> Void, compose: Bool = false
    ) async -> MailboxResult {
        struct Request: Encodable {
            let instruction: String, subject: String, from: String, date: String, body: String, earlier: String
        }
        let kind = compose ? "compose" : "reply"
        let email = target.mail.email ?? EmailView()
        FileLog.shared.info(
            "write: open email: subject \(email.subject.count) chars, from \(email.from.count) chars, text \(email.body.count) chars")
        if !compose, email.subject.isEmpty {
            return .failed("I could not read which email is open. Click the email in the list so it shows in the reading pane, then ask again.")
        }
        guard let data = try? JSONEncoder().encode(
            Request(
                instruction: instruction, subject: email.subject, from: email.from, date: email.date,
                body: String(email.body.prefix(ScreenContext.maximumText)), earlier: String(email.earlier.prefix(1500)))),
            let text = String(data: data, encoding: .utf8)
        else { return .unavailable }
        status(compose ? "Writing the email\u{2026}" : "Finding the email in your mailbox\u{2026}")
        do {
            let id = try await client.startTaskReturningID(kind: kind, request: text)
            FileLog.shared.info("write: \(kind) task \(id) started for \(target.context.app)")
            let started = Date()
            while Date().timeIntervalSince(started) < 240 {
                try await Task.sleep(nanoseconds: 1_000_000_000)
                if Task.isCancelled { return .failed("Stopped.") }
                guard let task = try await client.task(id) else { continue }
                if task.isRunning {
                    if !task.step.isEmpty { status(task.step) }
                    continue
                }
                FileLog.shared.info("write: \(kind) task \(id) \(task.status) in \(Int(Date().timeIntervalSince(started))) s")
                if task.status == "done" {
                    var parts = task.summary.components(separatedBy: "\n\n")
                    if let last = parts.last, last.hasPrefix("Open: "), parts.count > 1 {
                        resultLink = URL(string: String(last.dropFirst("Open: ".count)).trimmingCharacters(in: .whitespacesAndNewlines))
                        parts.removeLast()
                    }
                    if parts.count > 1 { Paster.copy(parts.dropFirst().joined(separator: "\n\n")) }
                    status(parts.first ?? "Done: the draft is saved in Drafts.")
                    return .done
                }
                // Not connected to a mailbox: the old way (write it, put it on the clipboard) still helps.
                if task.error.contains("in Apps") { return .unavailable }
                return .failed(task.error.isEmpty ? "Could not save the reply." : task.error)
            }
            return .failed("That took too long. Check Drafts in your mail app.")
        } catch {
            FileLog.shared.info("write: reply task failed to start or follow: \(error.localizedDescription)")
            return .unavailable
        }
    }

    /// Pastes a reply into the message box of a chat app that does not show it to Accessibility: into what
    /// has the keyboard in the app. If the user has left for another app, it comes forward for the paste and
    /// they are put back. The text also stays on the clipboard, so Command+V works if the paste missed.
    private func pasteIntoChat(
        _ text: String, context: ScreenContext, app: NSRunningApplication,
        status: (String) -> Void, beforePaste: () async -> Void
    ) async -> Outcome {
        let front = NSWorkspace.shared.frontmostApplication
        var returnTo: NSRunningApplication?
        if front?.processIdentifier != app.processIdentifier {
            returnTo = front
            for _ in 0..<8 {
                app.activate(options: [.activateIgnoringOtherApps])
                try? await Task.sleep(nanoseconds: 150_000_000)
                if NSWorkspace.shared.frontmostApplication?.processIdentifier == app.processIdentifier { break }
            }
            try? await Task.sleep(nanoseconds: 300_000_000)  // the window gives its box the keyboard again
            guard NSWorkspace.shared.frontmostApplication?.processIdentifier == app.processIdentifier else {
                Paster.copy(text)
                status("Reply copied: \(context.app) would not come forward. Press \u{2318}V there.")
                FileLog.shared.info("write: could not bring \(context.app) forward; text left on the clipboard")
                return .copied
            }
        }
        await beforePaste()
        await Paster.insert(text, replacingAll: false)
        Paster.copy(text)
        if let returnTo, !returnTo.isTerminated { returnTo.activate(options: [.activateIgnoringOtherApps]) }
        status("Done: reply pasted into \(context.app). If it did not land, press \u{2318}V.")
        FileLog.shared.info(
            "write: no field found in a chat app; pasted into what has the keyboard\(returnTo == nil ? "" : " (brought forward, user put back)"); text kept on the clipboard")
        return .wrote
    }

    private static func short(_ error: Error) -> String {
        switch error as? ChatClientError {
        case .busy: return "Sia is answering a message; try again."
        case .notReady: return "The model is still loading."
        case .serverNotRunning: return "Sia's server is not running."
        default: return "Could not write that. Try again."
        }
    }
}

/// Puts text into the field that has the keyboard: through the clipboard, which is put back.
enum Paster {
    /// Puts text on the clipboard, for when it cannot be put in a field.
    @MainActor
    static func copy(_ text: String) {
        NSPasteboard.general.clearContents()
        NSPasteboard.general.setString(text, forType: .string)
    }

    private static let concealed = NSPasteboard.PasteboardType("org.nspasteboard.ConcealedType")

    @MainActor
    static func insert(_ text: String, replacingAll: Bool) async {
        let board = NSPasteboard.general
        let saved = board.pasteboardItems?.map { item in
            Dictionary(uniqueKeysWithValues: item.types.compactMap { type in item.data(forType: type).map { (type, $0) } })
        } ?? []
        board.clearContents()
        board.setString(text, forType: .string)
        board.setData(Data(), forType: concealed)  // clipboard managers skip what is marked so
        let ours = board.changeCount

        if replacingAll {
            press("a")
            try? await Task.sleep(nanoseconds: 60_000_000)
        }
        // Nothing to paste (a deletion): the selection, or everything, is removed with Delete.
        if text.isEmpty { pressKey(51) } else { press("v") }
        try? await Task.sleep(nanoseconds: 350_000_000)

        guard board.changeCount == ours else { return }  // the user copied something meanwhile: leave it
        board.clearContents()
        for item in saved {
            let restored = NSPasteboardItem()
            for (type, data) in item { restored.setData(data, forType: type) }
            board.writeObjects([restored])
        }
    }

    /// Command plus a letter, to the app in front. The key is found in the current layout, so it
    /// is right on QWERTY, Dvorak and AZERTY alike.
    static func pressCommand(_ letter: Character) { press(letter) }

    private static func press(_ letter: Character) {
        let code = keyCode(for: letter) ?? (letter == "v" ? 9 : 0)
        let source = CGEventSource(stateID: .hidSystemState)
        for down in [true, false] {
            let event = CGEvent(keyboardEventSource: source, virtualKey: code, keyDown: down)
            event?.flags = .maskCommand
            event?.post(tap: .cghidEventTap)
        }
    }

    private static func pressKey(_ code: CGKeyCode) {
        let source = CGEventSource(stateID: .hidSystemState)
        for down in [true, false] {
            CGEvent(keyboardEventSource: source, virtualKey: code, keyDown: down)?.post(tap: .cghidEventTap)
        }
    }

    private static func keyCode(for letter: Character) -> CGKeyCode? {
        guard let source = TISCopyCurrentASCIICapableKeyboardLayoutInputSource()?.takeRetainedValue(),
            let raw = TISGetInputSourceProperty(source, kTISPropertyUnicodeKeyLayoutData)
        else { return nil }
        let data = unsafeBitCast(raw, to: CFData.self)
        guard let bytes = CFDataGetBytePtr(data) else { return nil }
        return bytes.withMemoryRebound(to: UCKeyboardLayout.self, capacity: 1) { layout in
            for code in 0..<128 {
                var dead: UInt32 = 0
                var length = 0
                var characters = [UniChar](repeating: 0, count: 4)
                let status = UCKeyTranslate(
                    layout, UInt16(code), UInt16(kUCKeyActionDown), 0, UInt32(LMGetKbdType()),
                    OptionBits(kUCKeyTranslateNoDeadKeysBit), &dead, 4, &length, &characters)
                if status == noErr, length > 0,
                    String(utf16CodeUnits: characters, count: length).lowercased() == String(letter)
                {
                    return CGKeyCode(code)
                }
            }
            return nil
        }
    }
}
