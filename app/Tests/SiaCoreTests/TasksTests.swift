import Foundation
import Testing

@testable import SiaCore

@Suite("Tasks")
struct TasksTests {
    @Test func readsTasksKindsAndQuestions() throws {
        let json = """
            {"tasks": [{"id": 3, "kind": "leads", "request": "find", "status": "running", "step": "Searching",
                        "steps": ["Searching"], "progress": 0.4, "summary": "", "files": [], "error": "",
                        "started": 1.0, "finished": null}],
             "kinds": ["leads", "meeting"],
             "approvals": [{"id": 7, "job": 3, "title": "Save 2 drafts?", "detail": "- a\\n- b", "state": "pending"}]}
            """
        let overview = try JSONDecoder().decode(TaskOverview.self, from: Data(json.utf8))
        #expect(overview.tasks.first?.isRunning == true)
        #expect(overview.tasks.first?.progress == 0.4)
        #expect(overview.approvals.first?.title == "Save 2 drafts?")
        #expect(overview.kinds == ["leads", "meeting"])
    }

    @Test func aTaskWithNoKnownProgressDecodes() throws {
        let json = """
            {"id": 1, "kind": "meeting", "request": "x", "status": "failed", "step": "", "steps": [],
             "progress": null, "summary": "", "files": [], "error": "no", "started": 1.0, "finished": 2.0}
            """
        let task = try JSONDecoder().decode(TaskInfo.self, from: Data(json.utf8))
        #expect(task.progress == nil && !task.isRunning && task.error == "no")
    }

    @Test func aQueuedTaskIsStillGoingAndAnInterruptedOneIsNot() throws {
        func task(_ status: String) throws -> TaskInfo {
            let json = """
                {"id": 1, "kind": "leads", "request": "x", "status": "\(status)", "step": "", "steps": [],
                 "progress": null, "summary": "", "files": [], "error": "", "started": 1.0, "finished": null}
                """
            return try JSONDecoder().decode(TaskInfo.self, from: Data(json.utf8))
        }
        #expect(try task("queued").isRunning)
        #expect(try !task("interrupted").isRunning)
    }

    @Test func everyKindTheServerRunsHasAName() {
        for kind in ["leads", "market", "dataroom", "followups", "meeting"] {
            #expect(TaskKind.all.contains { $0.id == kind })
        }
        #expect(TaskKind.title(of: "leads") == "Lead list")
        #expect(TaskKind.title(of: "other") == "Other")
    }
}

@Suite("Task sections")
struct TaskSectionTests {
    @Test func everyKindIsInOneSectionAndSalesHoldsTheLeadList() {
        #expect(TaskSection.sales.kinds.map(\.id) == ["leads", "connect", "market"])
        #expect(TaskSection.admin.kinds.map(\.id).sorted() == ["dataroom", "followups", "meeting"])
        #expect(TaskSection.hiring.kinds.isEmpty)
        let listed = TaskSection.allCases.flatMap(\.kinds).count
        #expect(listed == TaskKind.all.count)
    }

    @Test func aKindTheAppDoesNotKnowGoesToAdmin() {
        #expect(TaskSection.of(kind: "leads") == .sales)
        #expect(TaskSection.of(kind: "something-new") == .admin)
    }
}
