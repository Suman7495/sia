import Foundation
import SiaCore

/// What the Tasks page shows and does: the background tasks, the questions they ask, and starting
/// a new one. It looks at the server every few seconds while a task runs or a question is open.
@MainActor
final class TasksModel: ObservableObject {
    @Published private(set) var overview = TaskOverview()
    @Published private(set) var message: String?

    private let client: ChatClient
    private var watching: Task<Void, Never>?

    /// How often to look again while something is going on, and how long to wait when nothing is.
    private static let busySeconds: UInt64 = 2
    private static let idleSeconds: UInt64 = 10

    init(client: ChatClient) {
        self.client = client
    }

    /// Questions waiting for the user: the sidebar shows how many.
    var waiting: Int { overview.approvals.count }

    /// Starts looking, and goes on until ``stopWatching()``.
    func startWatching() {
        guard watching == nil else { return }
        watching = Task { [weak self] in
            while !Task.isCancelled {
                guard let self else { return }
                await self.refresh()
                let busy = self.overview.tasks.contains(where: \.isRunning) || !self.overview.approvals.isEmpty
                try? await Task.sleep(nanoseconds: (busy ? Self.busySeconds : Self.idleSeconds) * 1_000_000_000)
            }
        }
    }

    func stopWatching() {
        watching?.cancel()
        watching = nil
    }

    func refresh() async {
        do {
            overview = try await client.tasks()
            message = nil
        } catch {
            message = Self.describe(error)
        }
    }

    func start(_ kind: TaskKind, request: String) {
        let text = request.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !text.isEmpty else { return }
        Task {
            do {
                try await client.startTask(kind: kind.id, request: text)
                await refresh()
            } catch {
                message = Self.describe(error)
            }
        }
    }

    func stop(_ task: TaskInfo) {
        Task {
            try? await client.stopTask(task.id)
            await refresh()
        }
    }

    func answer(_ approval: TaskApproval, allow: Bool, choice: Int? = nil, text: String = "") {
        Task {
            do {
                try await client.answer(approval.id, allow: allow, choice: choice, text: text)
                message = nil
            } catch {
                message = "Could not send your answer: \(Self.describe(error))"
            }
            await refresh()
        }
    }

    private static func describe(_ error: Error) -> String {
        (error as? LocalizedError)?.errorDescription ?? error.localizedDescription
    }
}
