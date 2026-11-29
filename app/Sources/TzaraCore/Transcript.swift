import Foundation

// MARK: - Which app is a meeting

/// What the bar offers when a meeting is in front: which app, and a title to file the notes under.
public struct MeetingOffer: Equatable, Sendable {
    public let app: String
    public let title: String

    public init(app: String, title: String) {
        self.app = app
        self.title = title
    }
}

/// Tells whether the app in front is a meeting (a Teams call, a Zoom room, a Meet tab...), from what the
/// Mac app already reads: the app, its identifier, the window title and the page address. Rules only:
/// no model, no guessing from the text on the screen.
public enum MeetingApps {
    private struct Native {
        let name: String
        let bundles: [String]
        /// Words of the app's name that are not part of a meeting's own title.
        let noise: [String]
        /// The window title must contain one of these (a huddle is a window of Slack, not all of Slack).
        let titleMust: [String]
    }

    private static let natives: [Native] = [
        Native(name: "Microsoft Teams", bundles: ["com.microsoft.teams2", "com.microsoft.teams"], noise: ["microsoft teams", "teams"], titleMust: []),
        Native(name: "Zoom", bundles: ["us.zoom.xos"], noise: ["zoom meeting", "zoom workplace", "zoom"], titleMust: []),
        Native(name: "Webex", bundles: ["com.cisco.webexmeetingsapp", "Cisco-Systems.Spark", "com.webex.meetingmanager"], noise: ["webex"], titleMust: []),
        Native(name: "FaceTime", bundles: ["com.apple.FaceTime"], noise: ["facetime"], titleMust: []),
        Native(name: "Slack huddle", bundles: ["com.tinyspeck.slackmacgap"], noise: ["slack", "huddle"], titleMust: ["huddle"]),
        Native(name: "Discord call", bundles: ["com.hnc.Discord"], noise: ["discord"], titleMust: ["voice connected", "call"]),
    ]

    private struct Web {
        let name: String
        let hosts: [String]
        /// When set, the address path must start with one of these.
        let paths: [String]
        let noise: [String]
    }

    private static let webs: [Web] = [
        Web(name: "Google Meet", hosts: ["meet.google.com"], paths: [], noise: ["google meet", "meet"]),
        Web(name: "Microsoft Teams", hosts: ["teams.microsoft.com", "teams.live.com"], paths: [], noise: ["microsoft teams", "teams"]),
        Web(name: "Zoom", hosts: ["zoom.us", "app.zoom.us"], paths: ["/wc", "/j/"], noise: ["zoom"]),
        Web(name: "Whereby", hosts: ["whereby.com"], paths: [], noise: ["whereby"]),
        Web(name: "Webex", hosts: ["webex.com"], paths: [], noise: ["webex"]),
        Web(name: "Slack huddle", hosts: ["app.slack.com"], paths: [], noise: ["slack", "huddle"]),
    ]

    /// The offer for what is in front, or `nil` when it is not a meeting.
    public static func offer(for context: ScreenContext) -> MeetingOffer? {
        let window = context.window.trimmingCharacters(in: .whitespacesAndNewlines)
        let lowerWindow = window.lowercased()
        if let native = natives.first(where: { $0.bundles.contains(context.bundle) || $0.name.lowercased() == context.app.lowercased() }) {
            guard native.titleMust.isEmpty || native.titleMust.contains(where: lowerWindow.contains) else { return nil }
            return MeetingOffer(app: native.name, title: title(from: window, noise: native.noise, fallback: native.name))
        }
        let (host, path) = hostAndPath(context.address)
        guard !host.isEmpty else { return nil }
        for web in webs where web.hosts.contains(where: { host == $0 || host.hasSuffix("." + $0) }) {
            if !web.paths.isEmpty, !web.paths.contains(where: path.hasPrefix) { continue }
            if web.name == "Slack huddle", !lowerWindow.contains("huddle") { continue }
            return MeetingOffer(app: web.name, title: title(from: window, noise: web.noise, fallback: web.name))
        }
        return nil
    }

    /// A meeting title out of a window title such as "Weekly sync | Microsoft Teams": the parts that are
    /// only the app's name (or a bare meeting code) go; nothing left gives "<App> meeting".
    public static func title(from window: String, noise: [String], fallback: String) -> String {
        let separators = CharacterSet(charactersIn: "|\u{2013}\u{2014}")
        var parts = window.components(separatedBy: separators).flatMap { $0.components(separatedBy: " - ") }
        parts = parts.map { $0.trimmingCharacters(in: .whitespacesAndNewlines) }.filter { !$0.isEmpty }
        let kept = parts.filter { part in
            let lower = part.lowercased()
            return !noise.contains(lower) && !looksLikeCode(lower) && lower != "meeting" && lower != "call"
        }
        let title = kept.joined(separator: " \u{2013} ")
        return title.isEmpty ? "\(fallback) meeting" : title
    }

    /// "abc-defg-hij" (a Meet code) is not a title.
    private static func looksLikeCode(_ text: String) -> Bool {
        let pieces = text.split(separator: "-")
        return pieces.count == 3 && pieces.allSatisfy { $0.count >= 3 && $0.allSatisfy(\.isLetter) && !$0.contains(" ") }
            && !text.contains(" ")
    }

    private static func hostAndPath(_ address: String) -> (String, String) {
        let trimmed = address.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !trimmed.isEmpty, !trimmed.hasPrefix("/") else { return ("", "") }
        let text = trimmed.contains("://") ? trimmed : "https://" + trimmed
        guard let parts = URLComponents(string: text), let host = parts.host else { return ("", "") }
        return (host.lowercased().replacingOccurrences(of: "www.", with: "", options: .anchored), parts.path)
    }
}

// MARK: - Permissions

/// What recording needs the user to allow. Each has the page of System Settings that holds it.
public enum MeetingPermission: String, CaseIterable, Equatable, Sendable {
    case microphone, speech, screenRecording

    public var title: String {
        switch self {
        case .microphone: "Microphone"
        case .speech: "Speech Recognition"
        case .screenRecording: "Screen & System Audio Recording"
        }
    }

    /// Why Tzara asks, in a sentence for the user.
    public var reason: String {
        switch self {
        case .microphone: "to hear you"
        case .speech: "to turn speech into text on this Mac"
        case .screenRecording: "to hear the other people in the meeting (only the sound is used, never the screen)"
        }
    }

    public var settingsURL: String {
        switch self {
        case .microphone: "x-apple.systempreferences:com.apple.preference.security?Privacy_Microphone"
        case .speech: "x-apple.systempreferences:com.apple.preference.security?Privacy_SpeechRecognition"
        case .screenRecording: "x-apple.systempreferences:com.apple.preference.security?Privacy_ScreenCapture"
        }
    }
}

// MARK: - Segmenting recognition results

/// One recognised word, as the speech recogniser reports it.
public struct SpokenWord: Equatable, Sendable {
    public let text: String
    /// Seconds from the start of the recognition task.
    public let timestamp: TimeInterval
    public let duration: TimeInterval

    public init(text: String, timestamp: TimeInterval, duration: TimeInterval) {
        self.text = text
        self.timestamp = timestamp
        self.duration = duration
    }
}

/// Cuts a long recognition result into pieces at the pauses, so a minute of speech becomes lines with
/// their own times instead of one block.
public enum TranscriptSegmenter {
    public static func split(
        _ words: [SpokenWord], offset: TimeInterval = 0, pause: TimeInterval = 1.5
    ) -> [TranscriptAssembler.Segment.Piece] {
        var pieces: [TranscriptAssembler.Segment.Piece] = []
        var current: [SpokenWord] = []
        func close() {
            guard let first = current.first, let last = current.last else { return }
            let text = current.map(\.text).joined(separator: " ")
            pieces.append(.init(start: offset + first.timestamp, end: offset + last.timestamp + last.duration, text: text))
            current = []
        }
        for word in words {
            if let last = current.last, word.timestamp - (last.timestamp + last.duration) >= pause { close() }
            current.append(word)
        }
        close()
        return pieces
    }
}

// MARK: - The transcript

/// Who spoke: the person at this Mac (microphone) or everyone else (the sound the Mac plays).
public enum Speaker: String, Equatable, Sendable {
    case me, others
}

/// One line of the finished transcript.
public struct TranscriptLine: Equatable, Sendable {
    public let speaker: Speaker
    public let start: TimeInterval
    public let end: TimeInterval
    public let text: String
}

/// Puts what two speech recognisers hear into one transcript.
///
/// Each recogniser reports its whole task again and again (partial results), so a task's pieces are
/// *replaced* by every report, never added. A task ends and a new one begins every minute or so: the
/// pieces of ended tasks stay. Lines are then ordered by time, the same words heard by both
/// microphone and speakers within a moment are kept once (the microphone's), and one person's
/// neighbouring pieces are joined into a paragraph.
public struct TranscriptAssembler: Equatable, Sendable {
    public struct Segment: Equatable, Sendable {
        public struct Piece: Equatable, Sendable {
            public let start: TimeInterval
            public let end: TimeInterval
            public let text: String

            public init(start: TimeInterval, end: TimeInterval, text: String) {
                self.start = start
                self.end = end
                self.text = text
            }
        }
        public let speaker: Speaker
        public let task: Int
        public let pieces: [Piece]
    }

    /// The pieces of each recognition task, by speaker and task number.
    private var tasks: [Speaker: [Int: [Segment.Piece]]] = [:]

    /// Same words from both sources closer than this are one utterance.
    public var echoWindow: TimeInterval = 2
    /// Pieces of one speaker closer than this are joined.
    public var joinGap: TimeInterval = 4

    public init() {}

    /// Takes the latest report of one recognition task: it replaces what that task reported before.
    public mutating func update(speaker: Speaker, task: Int, pieces: [Segment.Piece]) {
        tasks[speaker, default: [:]][task] = pieces.filter { !Self.normalised($0.text).isEmpty }
    }

    /// The same, for a single piece of text: a partial result of `task` that began at `start`.
    public mutating func update(speaker: Speaker, task: Int, text: String, start: TimeInterval, end: TimeInterval? = nil) {
        update(speaker: speaker, task: task, pieces: [.init(start: start, end: end ?? start, text: text)])
    }

    public var isEmpty: Bool { lines.isEmpty }

    /// The ordered lines, without echo, with neighbouring pieces of one speaker joined.
    public var lines: [TranscriptLine] {
        var pieces: [(Speaker, Segment.Piece)] = []
        for (speaker, byTask) in tasks {
            for (_, list) in byTask { for piece in list { pieces.append((speaker, piece)) } }
        }
        pieces.sort { left, right in
            left.1.start != right.1.start ? left.1.start < right.1.start : left.0 == .me && right.0 == .others
        }
        let mine = pieces.filter { $0.0 == .me }.map { ($0.1.start, Self.normalised($0.1.text)) }
        let heard = pieces.filter { piece in
            guard piece.0 == .others else { return true }
            let text = Self.normalised(piece.1.text)
            return !mine.contains { abs($0.0 - piece.1.start) <= echoWindow && Self.sameWords($0.1, text) }
        }
        var joined: [TranscriptLine] = []
        for (speaker, piece) in heard {
            if let last = joined.last, last.speaker == speaker, piece.start - last.end <= joinGap {
                joined[joined.count - 1] = TranscriptLine(
                    speaker: speaker, start: last.start, end: max(last.end, piece.end),
                    text: last.text + " " + piece.text.trimmingCharacters(in: .whitespaces))
            } else {
                joined.append(TranscriptLine(speaker: speaker, start: piece.start, end: piece.end, text: piece.text.trimmingCharacters(in: .whitespaces)))
            }
        }
        return joined
    }

    /// The transcript as text, `[mm:ss] Me: ...`. `userName` (a full or first name) replaces "Me".
    public func plainText(userName: String? = nil) -> String {
        let name = userName?.split(separator: " ").first.map(String.init).flatMap { $0.isEmpty ? nil : $0 } ?? "Me"
        return lines.map { Self.render($0, name: name) }.joined(separator: "\n")
    }

    /// The last few lines, for a small live view while recording.
    public func livePreview(lastLines count: Int = 3, userName: String? = nil) -> [String] {
        let name = userName?.split(separator: " ").first.map(String.init) ?? "Me"
        return lines.suffix(max(count, 0)).map { Self.render($0, name: name) }
    }

    static func render(_ line: TranscriptLine, name: String) -> String {
        "[\(RecordingClock.format(line.start))] \(line.speaker == .me ? name : "Others"): \(line.text)"
    }

    /// Lower case, letters and digits only, single spaces: what two hearings of one sentence share.
    public static func normalised(_ text: String) -> String {
        let kept = text.lowercased().map { $0.isLetter || $0.isNumber ? $0 : " " }
        return String(kept).split(separator: " ").joined(separator: " ")
    }

    /// The same words, allowing one to be the start or the end of the other (the recognisers cut at
    /// different places).
    static func sameWords(_ left: String, _ right: String) -> Bool {
        guard !left.isEmpty, !right.isEmpty else { return false }
        return left == right || (min(left.count, right.count) >= 12 && (left.contains(right) || right.contains(left)))
    }
}

/// Time as shown in a transcript and on the button: `mm:ss`, with hours when there are some.
public enum RecordingClock {
    public static func format(_ seconds: TimeInterval) -> String {
        let total = max(0, Int(seconds))
        let hours = total / 3600, minutes = (total % 3600) / 60, rest = total % 60
        return hours > 0
            ? String(format: "%d:%02d:%02d", hours, minutes, rest)
            : String(format: "%02d:%02d", minutes, rest)
    }
}

// MARK: - Policy and the request to the server

/// How a recording is made and kept.
public struct RecordingPolicy: Equatable, Sendable {
    /// Recording stops by itself after this long.
    public var maxDuration: TimeInterval = 4 * 3600
    /// Languages to recognise, in order of preference; the first one this Mac can recognise without
    /// the internet is used. Empty: the Mac's own language.
    public var locales: [String] = []
    /// Keep the sound too (one file for the microphone and one for the other people). Off by default:
    /// the transcript is kept, the recording is not.
    public var keepAudio = false
    /// A recognition task is started again after this long, so a long meeting never hits the limit
    /// Apple puts on one request.
    public var restartAfter: TimeInterval = 50
    /// How often the transcript so far is saved, so nothing is lost if the app stops.
    public var saveEvery: TimeInterval = 60
    /// Where transcripts go.
    public var folder: URL = RecordingPolicy.defaultFolder

    public init() {}

    public static var defaultFolder: URL {
        FileManager.default.homeDirectoryForCurrentUser
            .appendingPathComponent("Documents/Tzara/Transcripts", isDirectory: true)
    }

    /// The Mac's language and, if different, English: used when `locales` is empty.
    public var effectiveLocales: [String] {
        if !locales.isEmpty { return locales }
        let own = Locale.current.identifier.replacingOccurrences(of: "_", with: "-")
        return own.hasPrefix("en") ? [own] : [own, "en-US"]
    }

    /// `Transcript - <title> - yyyy-MM-dd HH.mm.txt`, with nothing in the title a file name cannot hold.
    public func fileName(title: String, date: Date, timeZone: TimeZone = .current) -> String {
        let format = DateFormatter()
        format.locale = Locale(identifier: "en_US_POSIX")
        format.timeZone = timeZone
        format.dateFormat = "yyyy-MM-dd HH.mm"
        let forbidden = CharacterSet(charactersIn: "/\\:*?\"<>|").union(.controlCharacters)
        var clean = title.components(separatedBy: forbidden).joined(separator: " ")
        clean = clean.split(separator: " ").joined(separator: " ").trimmingCharacters(in: CharacterSet(charactersIn: ". "))
        if clean.isEmpty { clean = "Meeting" }
        return "Transcript - \(String(clean.prefix(80))) - \(format.string(from: date)).txt"
    }
}

/// What is sent to the server when a recording ends: a `meeting` task whose request is the transcript.
public enum MeetingRequest {
    /// The server takes at most this many characters of a request.
    public static let maximumCharacters = 190_000

    /// `Meeting: <title>` and then the transcript. A transcript past the limit keeps its start and its
    /// end (decisions and next steps tend to come last) and says what it left out.
    public static func text(title: String, transcript: String) -> String {
        let head = "Meeting: \(title)\n"
        let room = maximumCharacters - head.count
        guard transcript.count > room else { return head + transcript }
        let lines = transcript.split(separator: "\n", omittingEmptySubsequences: false)
        var start: [Substring] = [], end: [Substring] = []
        var used = 0
        let budgetStart = room * 55 / 100, budgetEnd = room * 40 / 100
        for line in lines { if used + line.count > budgetStart { break }; start.append(line); used += line.count + 1 }
        used = 0
        for line in lines.reversed() { if used + line.count > budgetEnd { break }; end.append(line); used += line.count + 1 }
        let omitted = max(0, lines.count - start.count - end.count)
        return head + start.joined(separator: "\n") + "\n[... \(omitted) lines of a very long meeting left out ...]\n"
            + end.reversed().joined(separator: "\n")
    }
}
