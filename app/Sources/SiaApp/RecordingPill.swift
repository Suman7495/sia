import AppKit
import Combine
import SiaCore
import SwiftUI

/// The recording's own small window: it stays on screen, on every desktop, from the first second of a
/// recording until the notes are ready and the user has seen them. It does not go away when you click
/// another window (the bar does), so there is always one clear place that says "recording" and stops it.
@MainActor
final class RecordingPillController {
    private let meeting: MeetingRecorderModel
    private let panel: NSPanel
    private var observers = Set<AnyCancellable>()

    init(meeting: MeetingRecorderModel) {
        self.meeting = meeting
        panel = NSPanel(
            contentRect: NSRect(x: 0, y: 0, width: RecordingPillView.width, height: RecordingPillView.height),
            styleMask: [.borderless, .nonactivatingPanel], backing: .buffered, defer: false)
        panel.isFloatingPanel = true
        panel.level = .statusBar
        panel.collectionBehavior = [.canJoinAllSpaces, .fullScreenAuxiliary, .ignoresCycle]
        panel.isOpaque = false
        panel.backgroundColor = .clear
        panel.hasShadow = true
        panel.hidesOnDeactivate = false
        panel.isMovableByWindowBackground = true
        panel.isReleasedWhenClosed = false
        let host = NSHostingView(rootView: RecordingPillView(meeting: meeting))
        host.sizingOptions = []
        panel.contentView = host

        // `objectWillChange` speaks just before the change lands: look after it has.
        meeting.objectWillChange
            .receive(on: DispatchQueue.main)
            .sink { [weak self] in self?.update() }
            .store(in: &observers)
        update()
    }

    private var visible: Bool { meeting.isRecording || meeting.isBusy || meeting.notes != nil }

    private func update() {
        guard visible else {
            if panel.isVisible { panel.orderOut(nil) }
            return
        }
        let size = CGSize(width: RecordingPillView.width, height: RecordingPillView.height(for: meeting))
        if !panel.isVisible, let screen = NSScreen.main {
            let frame = screen.visibleFrame
            let origin = CGPoint(x: frame.midX - size.width / 2, y: frame.maxY - size.height - 10)
            panel.setFrame(NSRect(origin: origin, size: size), display: true)
        } else {
            // Keep the top edge where it is when the height changes.
            var frame = panel.frame
            frame.origin.y += frame.height - size.height
            frame.size = size
            panel.setFrame(frame, display: true)
        }
        panel.orderFrontRegardless()
    }
}

struct RecordingPillView: View {
    @ObservedObject var meeting: MeetingRecorderModel

    static let width: CGFloat = 400
    static let height: CGFloat = 58

    /// Taller when the notes are ready and the to-do list is shown under the buttons.
    static func height(for meeting: MeetingRecorderModel) -> CGFloat {
        guard let notes = meeting.notes, notes.stage == .ready else { return height }
        return height + CGFloat(min(notes.todo.count, 5)) * 20 + (notes.todo.isEmpty ? 0 : 14)
    }

    var body: some View {
        VStack(alignment: .leading, spacing: 8) {
            content
        }
        .padding(.horizontal, 14)
        .padding(.vertical, 10)
        .frame(width: Self.width, height: Self.height(for: meeting), alignment: .topLeading)
        .background(
            RoundedRectangle(cornerRadius: 18, style: .continuous)
                .fill(.ultraThinMaterial)
                .overlay(
                    RoundedRectangle(cornerRadius: 18, style: .continuous)
                        .strokeBorder(.white.opacity(0.25), lineWidth: 1)))
    }

    @ViewBuilder private var content: some View {
        if meeting.isRecording {
            HStack(spacing: 10) {
                Circle().fill(Color.red).frame(width: 10, height: 10)
                VStack(alignment: .leading, spacing: 1) {
                    TimelineView(.periodic(from: .now, by: 1)) { _ in
                        Text("Recording \(meeting.elapsedText)").font(.callout.weight(.semibold).monospacedDigit())
                    }
                    Text(meeting.lastLines.last ?? "Listening\u{2026}")
                        .font(.caption).foregroundStyle(.secondary).lineLimit(1).truncationMode(.head)
                }
                Spacer(minLength: 0)
                Button("Stop & summarize") { Task { await meeting.stop() } }
                    .buttonStyle(.borderedProminent).tint(.red).controlSize(.regular)
            }
            .frame(height: Self.height - 20)
        } else if meeting.isBusy || meeting.notes?.stage == .starting || meeting.notes?.stage == .writing {
            HStack(spacing: 10) {
                ProgressView().controlSize(.small)
                VStack(alignment: .leading, spacing: 1) {
                    Text(meeting.notes?.stage == .writing ? "Writing the notes" : "Finishing the recording")
                        .font(.callout.weight(.semibold))
                    Text(meeting.notes?.detail ?? meeting.message ?? "One moment\u{2026}")
                        .font(.caption).foregroundStyle(.secondary).lineLimit(1)
                }
                Spacer(minLength: 0)
                Button("Hide") { meeting.dismissNotes() }.controlSize(.small)
            }
            .frame(height: Self.height - 20)
        } else if let notes = meeting.notes {
            finished(notes)
        }
    }

    @ViewBuilder private func finished(_ notes: MeetingRecorderModel.Notes) -> some View {
        let ready = notes.stage == .ready
        HStack(spacing: 10) {
            Image(systemName: ready ? "checkmark.circle.fill" : "exclamationmark.triangle.fill")
                .foregroundStyle(ready ? Color.green : Color.orange)
            VStack(alignment: .leading, spacing: 1) {
                Text(ready ? "Notes ready" : "Something went wrong").font(.callout.weight(.semibold))
                Text(ready ? notes.title : notes.detail)
                    .font(.caption).foregroundStyle(.secondary).lineLimit(ready ? 1 : 2)
            }
            Spacer(minLength: 0)
            if let file = notes.files.first(where: { !$0.lastPathComponent.lowercased().contains("transcript") }) ?? notes.files.first {
                Button(ready ? "Open notes" : "Open transcript") { NSWorkspace.shared.open(file) }
                    .buttonStyle(.borderedProminent).controlSize(.small)
            }
            Button {
                meeting.dismissNotes()
            } label: {
                Image(systemName: "xmark")
            }
            .buttonStyle(.plain).foregroundStyle(.secondary).help("Dismiss")
        }
        .frame(height: Self.height - 20)
        if ready, !notes.todo.isEmpty {
            VStack(alignment: .leading, spacing: 3) {
                Text("To-do").font(.caption.weight(.semibold)).foregroundStyle(.secondary)
                ForEach(Array(notes.todo.prefix(5).enumerated()), id: \.offset) { _, item in
                    HStack(alignment: .top, spacing: 6) {
                        Image(systemName: "circle").font(.system(size: 8)).padding(.top, 4)
                        Text(item).font(.caption).lineLimit(1)
                    }
                }
            }
        }
    }
}
