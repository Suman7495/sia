import AppKit
import SwiftUI
import SiaCore

/// The Tasks page: long jobs that run in the background (company lists, data rooms, follow-ups,
/// meeting notes, market reports). Each shows what it is doing; anything that would change something
/// waits here for a yes.
struct TasksPage: View {
    @ObservedObject var model: TasksModel
    @State private var starting: TaskKind?
    @State private var typed: [Int: String] = [:]
    @State private var request = ""
    @State private var section: TaskSection = .sales

    var body: some View {
        Page(title: "Tasks", subtitle: "Jobs Sia does in the background. Nothing is sent or changed without your yes.") {
            EmptyView()
        } content: {
            if !model.overview.approvals.isEmpty { questions }
            Picker("Section", selection: $section) {
                ForEach(TaskSection.allCases) { Text($0.title).tag($0) }
            }
            .pickerStyle(.segmented)
            .labelsHidden()
            Text(section.detail).font(.callout).foregroundStyle(.secondary)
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
                    if approval.options.isEmpty {
                        HStack {
                            Button("Yes, do it") { model.answer(approval, allow: true) }.buttonStyle(.borderedProminent)
                            Button("No") { model.answer(approval, allow: false) }
                        }
                    } else {
                        choices(approval)
                    }
                }
                .padding(14)
            }
        }
    }

    /// A question with places to choose from: a button for each, a field to type another, and No.
    @ViewBuilder private func choices(_ approval: TaskApproval) -> some View {
        VStack(alignment: .leading, spacing: 6) {
            ForEach(Array(approval.options.enumerated()), id: \.offset) { position, option in
                Button { model.answer(approval, allow: true, choice: position) } label: {
                    HStack {
                        Image(systemName: position == 0 ? "house" : "doc.text")
                        Text(option).lineLimit(1)
                        Spacer(minLength: 0)
                    }
                    .padding(.vertical, 4)
                    .frame(maxWidth: .infinity, alignment: .leading)
                }
                .buttonStyle(.bordered)
            }
            if approval.allowText {
                HStack {
                    TextField("Or type the name of a page", text: typedAnswer(approval))
                        .textFieldStyle(.roundedBorder)
                        .onSubmit { sendTyped(approval) }
                    Button("Search") { sendTyped(approval) }
                        .disabled(typedAnswer(approval).wrappedValue.trimmingCharacters(in: .whitespaces).isEmpty)
                }
            }
            Button("No, skip this") { model.answer(approval, allow: false) }
        }
    }

    private func typedAnswer(_ approval: TaskApproval) -> Binding<String> {
        Binding(get: { typed[approval.id] ?? "" }, set: { typed[approval.id] = $0 })
    }

    private func sendTyped(_ approval: TaskApproval) {
        let text = (typed[approval.id] ?? "").trimmingCharacters(in: .whitespaces)
        guard !text.isEmpty else { return }
        typed[approval.id] = ""
        model.answer(approval, allow: true, text: text)
    }

    // MARK: - Starting one

    private var kinds: some View {
        Card(title: "Start a task") {
            if section.kinds.isEmpty {
                Text("Nothing here yet.").foregroundStyle(.secondary).padding(14)
            }
            ForEach(section.kinds) { kind in
                Line(title: kind.title, detail: kind.detail, divider: kind.id != section.kinds.last?.id) {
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
        let tasks = model.overview.tasks.filter { TaskSection.of(kind: $0.kind) == section }
        if tasks.isEmpty {
            Text("No \(section.title.lowercased()) tasks yet.").foregroundStyle(.secondary)
        } else {
            Card(title: "\(section.title) tasks") {
                ForEach(tasks) { task in row(task) }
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
