import Foundation

/// A small copy of one element of an app's accessibility tree: enough to read a conversation or an
/// email from, and to test the reading without any app open.
public struct AXNode: Sendable, Equatable {
    public var role: String
    public var subrole: String
    public var id: String
    public var title: String
    public var desc: String
    public var value: String
    public var children: [AXNode]

    public init(
        role: String, subrole: String = "", id: String = "", title: String = "", desc: String = "",
        value: String = "", children: [AXNode] = []
    ) {
        self.role = role
        self.subrole = subrole
        self.id = id
        self.title = title
        self.desc = desc
        self.value = value
        self.children = children
    }

    /// Every node under this one (and this one), depth first, which is reading order.
    public func walk(_ visit: (AXNode) -> Void) {
        visit(self)
        for child in children { child.walk(visit) }
    }

    /// The first node, in reading order, that `matches`.
    public func first(where matches: (AXNode) -> Bool) -> AXNode? {
        if matches(self) { return self }
        for child in children { if let found = child.first(where: matches) { return found } }
        return nil
    }

    /// Every node that `matches`, without looking inside a node that already matched.
    public func all(where matches: (AXNode) -> Bool) -> [AXNode] {
        if matches(self) { return [self] }
        return children.flatMap { $0.all(where: matches) }
    }
}

/// One message of a chat, as the app's own list shows it.
public struct ChatMessage: Equatable, Sendable {
    public var sender: String
    public var time: String
    public var text: String

    public init(sender: String, time: String, text: String) {
        self.sender = sender
        self.time = time
        self.text = text
    }
}

/// A conversation read from a chat app: its name, the latest messages in order, and a thread that is
/// open beside it. A reply written for the user answers the **newest message of the target**.
public struct ChatView: Equatable, Sendable {
    public enum Target: String, Sendable { case main, thread }

    public var app: String
    public var conversation: String
    public var messages: [ChatMessage]
    public var threadName: String
    public var thread: [ChatMessage]
    /// The user's own name in this app, when the app says it (Teams lists "Suman Pal (You)").
    public var userName = ""
    /// Where a reply goes: the thread when one is open, else the conversation.
    public var target: Target { thread.isEmpty ? .main : .thread }

    public init(
        app: String, conversation: String, messages: [ChatMessage], threadName: String = "",
        thread: [ChatMessage] = []
    ) {
        self.app = app
        self.conversation = conversation
        self.messages = messages
        self.threadName = threadName
        self.thread = thread
    }

    public var isEmpty: Bool { messages.isEmpty && thread.isEmpty }

    /// In a direct message, the other person: everything they did not write is the user's own.
    public var counterpart: String? {
        guard let range = conversation.range(of: " (direct message", options: .backwards) else { return nil }
        let name = String(conversation[..<range.lowerBound])
        return name.isEmpty ? nil : name
    }

    /// The conversation as text for the model: oldest first, newest last, the target named at the end.
    public func text(limit: Int = 3600) -> String {
        let other = counterpart
        func isOwn(_ sender: String) -> Bool {
            if !userName.isEmpty { return sender == userName }
            return other.map { $0 != sender } ?? false
        }
        func lines(_ list: [ChatMessage]) -> String {
            list.map { message in
                let stamp = message.time.isEmpty ? "" : " (\(message.time))"
                let own = isOwn(message.sender)
                return "\(message.sender)\(own ? " [the user]" : "")\(stamp): \(message.text)"
            }.joined(separator: "\n")
        }
        var parts = ["\(app) conversation: \(conversation)"]
        if !userName.isEmpty {
            parts[0] += "\nThe user is \(userName)."
        } else if let other {
            parts[0] += "\nA direct message: the user is whoever is not \(other)."
        }
        if !messages.isEmpty { parts.append("Messages, oldest first, the newest last:\n" + lines(messages)) }
        if !thread.isEmpty {
            parts.append("A thread is open beside it (\(threadName)):\n" + lines(thread))
        }
        let newest = (target == .thread ? thread : messages).last
        if let newest {
            let own = isOwn(newest.sender)
            parts.append(
                "A reply goes to the \(target == .thread ? "thread" : "conversation"). "
                    + "The newest message there is from \(newest.sender)\(own ? ", the user themselves" : "").")
        }
        var text = parts.joined(separator: "\n\n")
        // Keep the end (the newest messages and the target) when it is too long.
        if text.count > limit { text = "\u{2026}" + String(text.suffix(limit)) }
        return text
    }
}

/// An email read from the reading pane of a mail app.
public struct EmailView: Equatable, Sendable {
    public var subject = ""
    public var from = ""
    public var to = ""
    public var date = ""
    /// The open message's own text, without the older messages quoted under it.
    public var body = ""
    /// The older messages of the thread, quoted under the open one (for background, never translated).
    public var earlier = ""

    public init(
        subject: String = "", from: String = "", to: String = "", date: String = "", body: String = "",
        earlier: String = ""
    ) {
        self.subject = subject
        self.from = from
        self.to = to
        self.date = date
        self.body = body
        self.earlier = earlier
    }

    /// Whether `selection` is text of this email (whitespace aside): the user highlighted part of it.
    public static func contains(_ email: EmailView, selection: String) -> Bool {
        func squeeze(_ text: String) -> String { text.split(whereSeparator: \.isWhitespace).joined(separator: " ") }
        let wanted = squeeze(selection)
        guard !wanted.isEmpty else { return false }
        let haystack = squeeze([email.subject, email.from, email.body, email.earlier].joined(separator: " "))
        return haystack.contains(wanted)
    }

    /// Splits what a reading pane shows into the open message and the thread quoted below it.
    ///
    /// Outlook repeats the message's own header ("From:", "Date:", "To:", "Subject:") at the top of the pane and
    /// writes the same kind of block above every quoted message, so the first block belongs to the open message
    /// and the second one starts the thread. "On ... wrote:" and "Am ... schrieb:" lines start it as well.
    public static func splitThread(_ text: String) -> (latest: String, earlier: String) {
        let lines = text.components(separatedBy: "\n")
        let labels = ["from", "von"]
        let companions = ["date", "sent", "to", "datum", "gesendet", "an", "subject", "betreff"]
        func label(_ line: String) -> String {
            let trimmed = line.trimmingCharacters(in: .whitespaces).lowercased()
            guard let colon = trimmed.firstIndex(of: ":") else { return "" }
            return String(trimmed[..<colon])
        }
        var starts: [Int] = []
        for (index, line) in lines.enumerated() where labels.contains(label(line)) {
            let nearby = lines[(index + 1)..<min(lines.count, index + 9)].map(label)
            if nearby.contains(where: companions.contains) { starts.append(index) }
        }
        var bodyStart = 0
        if let first = starts.first, first < 2 {
            // Own header repeated at the top: the text starts after its Subject value.
            let afterHeader = lines[first...]
            if let subject = afterHeader.firstIndex(where: { ["subject", "betreff"].contains(label($0)) }) {
                let value = lines[subject].contains(": ") && !lines[subject].hasSuffix(":") ? subject : subject + 1
                bodyStart = min(lines.count, value + 1)
            }
            starts.removeFirst()
        }
        var cut = starts.first { $0 >= bodyStart } ?? lines.count
        let quoteLine = lines[bodyStart...].firstIndex { line in
            let lower = line.trimmingCharacters(in: .whitespaces).lowercased()
            return (lower.hasPrefix("on ") && lower.hasSuffix(" wrote:")) || (lower.hasPrefix("am ") && lower.hasSuffix(" schrieb:"))
        }
        if let quoteLine, quoteLine < cut { cut = quoteLine }
        let latest = lines[bodyStart..<cut].joined(separator: "\n").trimmingCharacters(in: .whitespacesAndNewlines)
        let rest = lines[cut...].joined(separator: "\n").trimmingCharacters(in: .whitespacesAndNewlines)
        return (latest, rest)
    }

    public var isEmpty: Bool { body.isEmpty && subject.isEmpty }

    public func text(limit: Int) -> String {
        var lines: [String] = []
        if !from.isEmpty { lines.append("From: \(from)") }
        if !to.isEmpty { lines.append("To: \(to)") }
        if !date.isEmpty { lines.append("Date: \(date)") }
        if !subject.isEmpty { lines.append("Subject: \(subject)") }
        lines.append("")
        lines.append(body)
        if !earlier.isEmpty {
            lines.append("")
            lines.append("[Older messages of this thread, quoted below the open one; background only]")
            lines.append(String(earlier.prefix(1500)))
        }
        return String(lines.joined(separator: "\n").prefix(limit))
    }
}

/// Reads a conversation out of an accessibility tree. Written for Slack, whose message list is a
/// `AXContentList` of groups titled "Sender: text"; other apps that look the same read the same way.
public enum ChatParser {
    /// Parts of a message that are controls, not words.
    private static let controlGroups = ["message actions", "reactions"]

    public static func parse(_ root: AXNode, app: String) -> ChatView? {
        let lists = root.all { $0.role == "AXList" && $0.subrole == "AXContentList" }
        guard !lists.isEmpty else { return parseTeams(root, app: app) }
        var main: AXNode?
        var thread: AXNode?
        for list in lists {
            if list.desc.lowercased().hasPrefix("thread") {
                if thread == nil { thread = list }
            } else if main == nil, !messages(in: list).isEmpty {
                main = list
            }
        }
        let mainMessages = main.map(messages(in:)) ?? []
        let threadMessages = thread.map(messages(in:)) ?? []
        guard !mainMessages.isEmpty || !threadMessages.isEmpty else { return parseTeams(root, app: app) }
        let name = main.map { cleanName($0.desc) } ?? ""
        return ChatView(
            app: app, conversation: name.isEmpty ? app : name, messages: Array(mainMessages.suffix(10)),
            threadName: thread.map { $0.desc } ?? "", thread: Array(threadMessages.suffix(10)))
    }

    // MARK: Teams

    /// Teams: a "Message List" group holds, for each message, a heading ("first words by Sender"), a time
    /// group and an application group with the text (and a "More message options" button).
    static func parseTeams(_ root: AXNode, app: String) -> ChatView? {
        guard let list = root.first(where: { $0.desc == "Message List" || $0.title == "Message List" })
        else { return nil }
        var sender = ""
        var time = ""
        var messages: [ChatMessage] = []
        func visit(_ node: AXNode) {
            if node.role == "AXHeading", let range = node.title.range(of: " by ", options: .backwards) {
                sender = String(node.title[range.upperBound...]).trimmingCharacters(in: .whitespaces)
                time = ""
                return
            }
            if node.role == "AXGroup", node.subrole == "AXTimeGroup", time.isEmpty {
                time = node.desc.trimmingCharacters(in: CharacterSet(charactersIn: ". "))
                return
            }
            if node.role == "AXGroup", node.subrole == "AXApplicationGroup",
                node.children.contains(where: { $0.role == "AXButton" && $0.title == "More message options" })
            {
                let text = teamsText(node)
                if !text.isEmpty, !sender.isEmpty {
                    messages.append(ChatMessage(sender: sender, time: time, text: text))
                }
                return
            }
            for child in node.children { visit(child) }
        }
        visit(list)
        guard !messages.isEmpty else { return nil }
        var name = root.title
        let parts = root.title.components(separatedBy: " | ").map { $0.trimmingCharacters(in: .whitespaces) }
        if parts.count >= 2 { name = parts[1] }
        var view = ChatView(app: app, conversation: name.isEmpty ? app : name, messages: Array(messages.suffix(10)))
        if let you = root.first(where: { $0.role == "AXRow" && $0.title.hasSuffix(" (You)") }) {
            var title = you.title
            title.removeLast(" (You)".count)
            for prefix in ["Chat ", "Group chat "] where title.hasPrefix(prefix) { title.removeFirst(prefix.count) }
            view.userName = title.trimmingCharacters(in: .whitespaces)
        }
        return view
    }

    /// The words of one Teams message: its paragraphs, a quoted message shown as `> sender: text`, without
    /// the buttons and reactions.
    private static func teamsText(_ message: AXNode) -> String {
        var lines: [String] = []
        func pieces(_ node: AXNode) -> [String] {
            var found: [String] = []
            node.walk { if $0.role == "AXStaticText", !$0.value.trimmingCharacters(in: .whitespaces).isEmpty { found.append($0.value) } }
            return found
        }
        func body(_ node: AXNode) {
            for child in node.children {
                switch child.role {
                case "AXButton", "AXImage", "AXToolbar", "AXPopUpButton", "AXCheckBox": continue
                case "AXStaticText":
                    if !child.value.trimmingCharacters(in: .whitespaces).isEmpty { lines.append(child.value) }
                default:
                    if child.subrole == "AXApplicationGroup", child.title.hasPrefix("Begin quote") {
                        let quoted = pieces(child)
                        if quoted.count >= 3 {
                            lines.append("> \(quoted[0]) (\(quoted[1])): " + TextPieces.join(Array(quoted.dropFirst(2))))
                        } else {
                            lines.append("> " + TextPieces.join(quoted))
                        }
                    } else if child.children.allSatisfy({ $0.role == "AXStaticText" }), !child.children.isEmpty {
                        lines.append(TextPieces.join(child.children.map(\.value)))
                    } else {
                        body(child)
                    }
                }
            }
        }
        body(message)
        var text = lines.joined(separator: "\n").trimmingCharacters(in: .whitespacesAndNewlines)
        if text.count > 700 { text = String(text.prefix(700)) + "\u{2026}" }
        return text
    }

    /// "Bastian (direct message, active)" -> "Bastian (direct message)".
    static func cleanName(_ description: String) -> String {
        var name = description
        for suffix in [", active", ", away"] { name = name.replacingOccurrences(of: suffix, with: "") }
        return name
    }

    static func messages(in list: AXNode) -> [ChatMessage] {
        var result: [ChatMessage] = []
        for group in list.children where group.role == "AXGroup" {
            if group.desc.contains("Press enter to select a date") { continue }
            guard let message = message(from: group) else { continue }
            result.append(message)
        }
        return result
    }

    static func message(from group: AXNode) -> ChatMessage? {
        let title = group.title.trimmingCharacters(in: .whitespacesAndNewlines)
        guard let separator = title.range(of: ": ") else { return nil }
        let sender = String(title[..<separator.lowerBound])
        guard !sender.isEmpty, sender.count <= 80 else { return nil }
        var pieces: [String] = []
        var time = ""
        collect(group, into: &pieces, time: &time)
        var text = TextPieces.join(pieces).trimmingCharacters(in: .whitespacesAndNewlines)
        if text.isEmpty { text = String(title[separator.upperBound...]) }  // the list's own, shortened, line
        if text.count > 700 { text = String(text.prefix(700)) + "\u{2026}" }
        return ChatMessage(sender: sender, time: time, text: text)
    }

    private static func collect(_ node: AXNode, into pieces: inout [String], time: inout String) {
        for child in node.children {
            switch child.role {
            case "AXButton", "AXImage", "AXCheckBox", "AXPopUpButton": continue
            case "AXGroup" where controlGroups.contains(child.desc.lowercased()): continue
            case "AXLink" where isTimeLink(child):
                if time.isEmpty { time = clean(child.desc) }
                continue
            case "AXStaticText":
                let value = child.value
                if value.trimmingCharacters(in: .whitespaces).isEmpty { continue }
                pieces.append(value)
            default:
                collect(child, into: &pieces, time: &time)
            }
        }
    }

    /// The link that holds a message's time ("25 Nov at 9:42:42 AM").
    private static func isTimeLink(_ node: AXNode) -> Bool {
        node.desc.contains(" at ") && node.desc.contains(":") && node.desc.count < 60
    }

    private static func clean(_ time: String) -> String {
        time.replacingOccurrences(of: ". Open in channel", with: "")
    }
}

/// Reads the open email out of Outlook's window: the header (subject, sender, time, recipients) and the
/// reading pane, without the folder tree, the list of messages or the notice about images.
public enum MailParser {
    public static func parse(_ root: AXNode) -> EmailView? {
        guard let header = root.first(where: { $0.id == "HeaderMainContainer" }) else { return nil }
        var view = EmailView()
        view.subject = header.first(where: { $0.role == "AXStaticText" })?.value ?? ""
        view.from = header.first(where: { $0.id == "messageHeaderFromContent" })
            .map { strip($0.value, prefix: "From:") } ?? ""
        view.date = header.first(where: { $0.id == "messageHeaderTimeStampContent" })?.value ?? ""
        view.to = header.first(where: { $0.id == "messageHeaderRecipientsContent" })
            .map { strip(strip($0.value, prefix: "Recipients:"), prefix: "To:") } ?? ""
        if let pane = root.first(where: { $0.role == "AXWebArea" && $0.desc.lowercased().contains("reading pane") }) {
            var lines: [String] = []
            body(pane, into: &lines)
            let pane = TextPieces.join(lines).trimmingCharacters(in: .whitespacesAndNewlines)
            (view.body, view.earlier) = EmailView.splitThread(pane)
        }
        return view.isEmpty ? nil : view
    }

    /// "Anthropic, a@b.com, Presence Unknown" -> "Anthropic, a@b.com".
    private static func strip(_ value: String, prefix: String) -> String {
        var text = value.trimmingCharacters(in: .whitespaces)
        if text.hasPrefix(prefix) { text.removeFirst(prefix.count) }
        for status in [", Presence Unknown", ", Available", ", Busy", ", Away", ", Offline", ", Do not disturb"] {
            text = text.replacingOccurrences(of: status, with: "")
        }
        return text.trimmingCharacters(in: .whitespaces)
    }

    private static func body(_ node: AXNode, into lines: inout [String]) {
        for child in node.children {
            switch child.role {
            case "AXStaticText":
                let value = child.value.trimmingCharacters(in: .whitespaces)
                guard !value.isEmpty else { continue }
                // A short fragment next to a link or an emphasis continues the line.
                lines.append(value)
            case "AXImage", "AXButton": continue
            case "AXLink":
                // Link text is read through its own static text; a bare address adds only noise.
                body(child, into: &lines)
            default:
                body(child, into: &lines)
            }
        }
    }
}

/// Puts the separate texts of an accessibility tree back into paragraphs.
public enum TextPieces {
    /// Pieces of one sentence run together (a link in the middle of a line breaks it into three); separate
    /// ones go on new lines.
    public static func join(_ pieces: [String]) -> String {
        var text = ""
        for piece in pieces {
            guard let first = piece.first else { continue }
            if text.isEmpty { text = piece; continue }
            let ended = text.last.map { ".!?:\u{201d}\"".contains($0) } ?? true
            let continues = text.hasSuffix(" ") || first == " " || ",.;:!?)".contains(first)
                || (first.isLowercase && !ended)
            text += continues ? (text.hasSuffix(" ") || first == " " || ",.;:!?)".contains(first) ? "" : " ") + piece : "\n" + piece
        }
        return text
    }
}
