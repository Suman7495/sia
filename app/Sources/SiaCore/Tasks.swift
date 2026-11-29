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
    /// Places to choose from, for a question that is more than yes or no (empty otherwise).
    public let options: [String]
    /// Whether the user may type an answer of their own.
    public let allowText: Bool

    private enum CodingKeys: String, CodingKey { case id, job, title, detail, options, allowText = "allow_text" }

    public init(id: Int, job: Int, title: String, detail: String, options: [String] = [], allowText: Bool = false) {
        self.id = id
        self.job = job
        self.title = title
        self.detail = detail
        self.options = options
        self.allowText = allowText
    }

    public init(from decoder: Decoder) throws {
        let values = try decoder.container(keyedBy: CodingKeys.self)
        id = try values.decode(Int.self, forKey: .id)
        job = try values.decode(Int.self, forKey: .job)
        title = try values.decode(String.self, forKey: .title)
        detail = try values.decode(String.self, forKey: .detail)
        options = try values.decodeIfPresent([String].self, forKey: .options) ?? []
        allowText = try values.decodeIfPresent(Bool.self, forKey: .allowText) ?? false
    }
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

/// A group of tasks on the Tasks page. More will be added.
public enum TaskSection: String, CaseIterable, Identifiable, Sendable {
    case sales, admin, hiring

    public var id: String { rawValue }

    public var title: String {
        switch self {
        case .sales: return "Sales"
        case .admin: return "Admin"
        case .hiring: return "Hiring"
        }
    }

    /// What the section is for, shown above its tasks.
    public var detail: String {
        switch self {
        case .sales: return "Find customers and the people to talk to; research the market."
        case .admin: return "Meetings, e-mail follow-ups and investor documents."
        case .hiring: return "Finding and approaching candidates. Coming soon."
        }
    }

    /// The section a kind of task is listed in; one this app does not know goes to Admin.
    public static func of(kind: String) -> TaskSection {
        TaskKind.all.first { $0.id == kind }?.section ?? .admin
    }

    /// The kinds of task in this section, in the order they are offered.
    public var kinds: [TaskKind] { TaskKind.all.filter { $0.section == self } }
}

/// How the app presents each kind of task: its name, an icon, and a sentence to start from.
public struct TaskKind: Hashable, Identifiable, Sendable {
    public let id: String
    public let title: String
    public let detail: String
    public let symbol: String
    /// The section it is listed under.
    public let section: TaskSection
    /// What the request box holds at first, for the user to change.
    public let example: String

    public init(id: String, title: String, detail: String, symbol: String, section: TaskSection, example: String) {
        self.id = id
        self.title = title
        self.detail = detail
        self.symbol = symbol
        self.section = section
        self.example = example
    }

    /// The kinds the server can run, in the order they are offered.
    public static let all: [TaskKind] = [
        TaskKind(
            id: "leads", title: "Lead list", detail: "Find companies of a kind and the right people at each: e-mail, phone, LinkedIn, as a spreadsheet.",
            symbol: "tablecells", section: .sales,
            example: "Find 100 German manufacturing companies that could benefit from our robotics OS and their head of automation."),
        TaskKind(
            id: "connect", title: "LinkedIn requests",
            detail: "Send connection requests to the people in your newest lead sheet, slowly, from your own Chrome.",
            symbol: "person.badge.plus", section: .sales,
            example: "Connect with the people in my latest lead sheet. I would like to talk to them about our robotics OS."),
        TaskKind(
            id: "dataroom", title: "Data room", detail: "Sort your documents into an investor data room and list what is missing.",
            symbol: "folder.badge.gearshape", section: .admin,
            example: "Create an investor data room from the documents in /Users/me/Documents/Company and show what is missing."),
        TaskKind(
            id: "followups", title: "Follow-ups", detail: "Draft follow-ups to everyone who has not answered your mail.",
            symbol: "arrowshape.turn.up.left.2", section: .admin,
            example: "Find all investors I wrote to in the last six weeks who have not answered and draft personal follow-ups."),
        TaskKind(
            id: "meeting", title: "Meeting notes", detail: "Notes, decisions and a follow-up email from a transcript or recording.",
            symbol: "note.text", section: .admin,
            example: "Take notes of the meeting in /Users/me/Documents/meeting.txt, capture the decisions and prepare a follow-up email."),
        TaskKind(
            id: "market", title: "Market report", detail: "Compare the competitors of a market and write a strategy report.",
            symbol: "chart.bar.doc.horizontal", section: .sales,
            example: "Research the industrial robotics software market, compare the top 20 competitors and write a strategy report."),
    ]

    /// The name to show for a kind the server reports, even one this app does not know.
    public static func title(of kind: String) -> String {
        all.first { $0.id == kind }?.title ?? kind.capitalized
    }
}
