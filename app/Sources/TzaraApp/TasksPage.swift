import AppKit
import SwiftUI
import TzaraCore

/// The Tasks page: long jobs that run in the background (company lists, data rooms, follow-ups,
/// meeting notes, market reports). Each shows what it is doing; anything that would change something
/// waits here for a yes.
struct TasksPage: View {
    @ObservedObject var model: TasksModel
    @State private var starting: TaskKind?
    @State private var request = ""

    var body: some View {
        Page(title: "Tasks", subtitle: "Jobs Tzara does in the background. Nothing is sent or changed without your yes.") {
            EmptyView()
        } content: {
            if !model.overview.approvals.isEmpty { questions }
            kinds
            history
            if let message = model.message { Text(message).font(.caption).foregroundStyle(.secondary) }
        }
        .onAppear { model.startWatching() }
        .sheet(item: $starting) { kind in startSheet(kind) }
    }

    // MARK: - Questions

    private var questions: some View {
        Card(title: "Waiting for you") {
            ForEach(model.overview.approvals) { approval in
                VStack(alignment: .leading, spacing: 8) {
                    Text(approval.title).font(.headline)
                    ScrollView {
                        Text(approval.detail).font(.callout).foregroundStyle(.secondary)
                            .frame(maxWidth: .infinity, alignment: .leading).textSelection(.enabled)
                    }
                    .frame(maxHeight: 140)
                    HStack {
                        Button("Yes, do it") { model.answer(approval, allow: true) }.buttonStyle(.borderedProminent)
                        Button("No") { model.answer(approval, allow: false) }
                    }
                }
                .padding(14)
            }
        }
    }

    // MARK: - Starting one

    private var kinds: some View {
        Card(title: "Start a task") {
            ForEach(TaskKind.all) { kind in
                Line(title: kind.title, detail: kind.detail, divider: kind.id != TaskKind.all.last?.id) {
                    Button("Start\u{2026}") {
                        request = kind.example
                        starting = kind
                    }
                }
            }
        }
    }

    private func startSheet(_ kind: TaskKind) -> some View {
        VStack(alignment: .leading, spacing: 12) {
            Label(kind.title, systemImage: kind.symbol).font(.title3.bold())
            Text("Say what you want in your own words. Change the example, and add a folder or file path if it needs one.")
                .font(.callout).foregroundStyle(.secondary)
            TextEditor(text: $request)
                .font(.body)
                .frame(minHeight: 120)
                .overlay(RoundedRectangle(cornerRadius: 6).stroke(Color.primary.opacity(0.15)))
            HStack {
                Spacer()
                Button("Cancel") { starting = nil }.keyboardShortcut(.cancelAction)
                Button("Start") {
                    model.start(kind, request: request)
                    starting = nil
                }
                .keyboardShortcut(.defaultAction)
                .disabled(request.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty)
            }
        }
        .padding(20)
        .frame(width: 520)
    }

    // MARK: - The tasks

    @ViewBuilder private var history: some View {
        if model.overview.tasks.isEmpty {
            Text("No tasks yet.").foregroundStyle(.secondary)
        } else {
            Card(title: "Tasks") {
                ForEach(model.overview.tasks) { task in row(task) }
            }
        }
    }

    private func row(_ task: TaskInfo) -> some View {
        VStack(alignment: .leading, spacing: 8) {
            HStack(spacing: 8) {
                Text(TaskKind.title(of: task.kind)).font(.headline)
                statusChip(task)
                Spacer()
                if task.isRunning { Button("Stop") { model.stop(task) } }
            }
            Text(task.request).font(.callout).foregroundStyle(.secondary).lineLimit(2)
            if task.isRunning {
                if let progress = task.progress { ProgressView(value: progress) } else { ProgressView().controlSize(.small) }
                if !task.step.isEmpty { Text(task.step).font(.caption).foregroundStyle(.secondary) }
            }
            if !task.summary.isEmpty { Text(task.summary).font(.callout).textSelection(.enabled) }
            if !task.error.isEmpty { Text(task.error).font(.callout).foregroundStyle(.red).textSelection(.enabled) }
            ForEach(task.files, id: \.self) { path in
                Button {
                    NSWorkspace.shared.activateFileViewerSelecting([URL(fileURLWithPath: path)])
                } label: {
                    Label(URL(fileURLWithPath: path).lastPathComponent, systemImage: "doc")
                }
                .buttonStyle(.link)
            }
        }
        .padding(14)
        .frame(maxWidth: .infinity, alignment: .leading)
    }

    private func statusChip(_ task: TaskInfo) -> some View {
        switch task.status {
        case "running": Chip(text: "Running", color: .blue)
        case "queued": Chip(text: "Waiting for its turn", color: .secondary)
        case "interrupted": Chip(text: "Interrupted", color: .orange)
        case "done": Chip(text: "Done", color: .green)
        case "stopped": Chip(text: "Stopped", color: .secondary)
        default: Chip(text: "Failed", color: .red)
        }
    }
}
