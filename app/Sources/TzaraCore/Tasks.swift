import Foundation

/// A background task, as the server reports it.
public struct TaskInfo: Decodable, Equatable, Identifiable, Sendable {
    public let id: Int
    public let kind: String
    /// What the user asked, in their words.
    public let request: String
    /// `running`, `done`, `failed` or `stopped`.
    public let status: String
    /// What it is doing now.
    public let step: String
    /// What it has done so far.
    public let steps: [String]
    /// How far it is, from 0 to 1, when that is known.
    public let progress: Double?
    public let summary: String
    /// Full paths of the files it made.
    public let files: [String]
    public let error: String

    /// Still going, or waiting for its turn: it can be stopped, and the page keeps looking.
    public var isRunning: Bool { status == "running" || status == "queued" }
}

/// A question a task asks the user before it changes anything.
public struct TaskApproval: Decodable, Equatable, Identifiable, Sendable {
    public let id: Int
    /// The task that asks.
    public let job: Int
    public let title: String
    /// What exactly would be done.
    public let detail: String
}

/// Every task, the kinds there are, and the questions waiting for an answer.
public struct TaskOverview: Decodable, Equatable, Sendable {
    public let tasks: [TaskInfo]
    public let kinds: [String]
    public let approvals: [TaskApproval]

    public init(tasks: [TaskInfo] = [], kinds: [String] = [], approvals: [TaskApproval] = []) {
        self.tasks = tasks
        self.kinds = kinds
        self.approvals = approvals
    }
}

/// How the app presents each kind of task: its name, an icon, and a sentence to start from.
public struct TaskKind: Hashable, Identifiable, Sendable {
    public let id: String
    public let title: String
    public let detail: String
    public let symbol: String
    /// What the request box holds at first, for the user to change.
    public let example: String

    /// The kinds the server can run, in the order they are offered.
    public static let all: [TaskKind] = [
        TaskKind(
            id: "leads", title: "Company list", detail: "Find companies of a kind, and the right person at each, as a spreadsheet.",
            symbol: "tablecells",
            example: "Find 100 German manufacturing companies that could benefit from our robotics OS and their head of automation."),
        TaskKind(
            id: "dataroom", title: "Data room", detail: "Sort your documents into an investor data room and list what is missing.",
            symbol: "folder.badge.gearshape",
            example: "Create an investor data room from the documents in /Users/me/Documents/Company and show what is missing."),
        TaskKind(
            id: "followups", title: "Follow-ups", detail: "Draft follow-ups to everyone who has not answered your mail.",
            symbol: "arrowshape.turn.up.left.2",
            example: "Find all investors I wrote to in the last six weeks who have not answered and draft personal follow-ups."),
        TaskKind(
            id: "meeting", title: "Meeting notes", detail: "Notes, decisions and a follow-up email from a transcript or recording.",
            symbol: "note.text",
            example: "Take notes of the meeting in /Users/me/Documents/meeting.txt, capture the decisions and prepare a follow-up email."),
        TaskKind(
            id: "market", title: "Market report", detail: "Compare the competitors of a market and write a strategy report.",
            symbol: "chart.bar.doc.horizontal",
            example: "Research the industrial robotics software market, compare the top 20 competitors and write a strategy report."),
    ]

    /// The name to show for a kind the server reports, even one this app does not know.
    public static func title(of kind: String) -> String {
        all.first { $0.id == kind }?.title ?? kind.capitalized
    }
}
