import Foundation
import SiaCore

/// What the bar shows and does about recording a meeting: the "Record transcript" offer while a meeting
/// is in front, the recording itself, and the hand-over to the server (a `meeting` task that writes the
/// notes, decisions and next steps) when it stops.
@MainActor
final class MeetingRecorderModel: ObservableObject {
    /// Set while the app in front is a meeting and nothing is being recorded: the bar offers the button.
    @Published private(set) var offer: MeetingOffer?
    /// What is going on, for the button and the live view.
    @Published private(set) var state = MeetingRecorder.State.idle
    /// Something to tell the user: what to allow, why it failed, how it is recorded ("only your microphone").
    @Published private(set) var message: String?
    /// Set when a recording ended and its notes task was started on the server.
    @Published private(set) var lastTaskStarted: Date?
    /// The saved transcript of the last recording.
    @Published private(set) var lastTranscript: URL?
    /// The permission the user has to give next, with a button to open its page of System Settings.
    @Published private(set) var needs: MeetingPermission?
    /// What became of the last recording: the notes being written, then ready (or failed). Shown by the
    /// recording pill until the user dismisses it.
    @Published private(set) var notes: Notes?

    /// How far the notes of a recording are.
    struct Notes: Equatable {
        enum Stage: Equatable { case starting, writing, ready, failed }
        var title: String
        var stage: Stage
        /// What the server is doing now, or what went wrong.
        var detail: String
        var taskID: Int?
        /// The notes file (and the transcript), when they exist.
        var files: [URL] = []
        var todo: [String] = []
    }

    private let recorder: MeetingRecorder
    private let client: ChatClient
    private var observing: Task<Void, Never>?
    private var following: Task<Void, Never>?
    private var recordingTitle = ""

    init(client: ChatClient, recorder: MeetingRecorder? = nil) {
        let recorder = recorder ?? MeetingRecorder()
        self.client = client
        self.recorder = recorder
        recorder.onLimit = { [weak self] in
            Task { @MainActor in
                self?.message = "The longest recording time was reached; stopping."
                await self?.stop()
            }
        }
        recorder.onBroken = { [weak self] reason in
            Task { @MainActor in
                guard let self, self.isRecording, !self.isBusy else { return }
                _ = await self.recorder.stop()
                self.message = reason
                self.notes = Notes(title: self.recordingTitle, stage: .failed, detail: reason)
            }
        }
        observing = Task { [weak self] in
            // Mirror the recorder's state: SwiftUI watches this object, not the one inside it.
            guard let recorder = self?.recorder else { return }
            for await value in recorder.$state.values {
                self?.state = value
                if let note = recorder.note, self?.message == nil { self?.message = note }
            }
        }
    }

    deinit {
        observing?.cancel()
        following?.cancel()
    }

    // MARK: - What the bar reads

    var isRecording: Bool { recorder.isRecording }

    var isBusy: Bool {
        switch state {
        case .starting, .finishing: true
        default: false
        }
    }

    /// `12:03` while recording.
    var elapsedText: String {
        guard case let .recording(since, _, _) = state else { return "00:00" }
        return RecordingClock.format(Date().timeIntervalSince(since))
    }

    /// The loudness of the microphone, 0 to 1, for a small meter.
    var level: Float {
        if case let .recording(_, level, _) = state { return level }
        return 0
    }

    /// The last lines heard, for a live peek.
    var lastLines: [String] {
        if case let .recording(_, _, lines) = state { return lines }
        return []
    }

    // MARK: - The offer

    /// Called whenever the bar reads what is in front: offers recording if it is a meeting. Does nothing
    /// to an offer that is already showing, and nothing at all while recording.
    func suggestRecording(context: ScreenContext?) {
        guard !isRecording, !isBusy else {
            if offer != nil { offer = nil }
            return
        }
        let found = context.flatMap(MeetingApps.offer(for:))
        if found != offer { offer = found }
    }

    // MARK: - Start and stop

    /// Starts recording the meeting in the offer (or one called `title`).
    func start(title: String? = nil) async {
        guard !isRecording, !isBusy else { return }
        recordingTitle = title ?? offer?.title ?? "Meeting"
        message = nil
        needs = nil
        lastTaskStarted = nil
        notes = nil
        following?.cancel()
        FileLog.shared.info("recording: starting (\(recordingTitle))")
        switch await recorder.start(title: recordingTitle) {
        case .started:
            FileLog.shared.info("recording: started" + (recorder.note.map { "; \($0)" } ?? ""))
            message = recorder.note
            offer = nil
        case let .needs(permission):
            needs = permission
            FileLog.shared.info("recording: needs \(permission.title)")
            message = "Allow \(permission.title) for Sia \(permission.reason), then press Record again."
            MeetingPermissions.openSettings(permission)
        case let .failed(reason):
            FileLog.shared.info("recording: could not start: \(reason)")
            message = reason
        }
    }

    /// Stops, and starts the notes: the transcript goes to the server as a `meeting` task.
    func stop() async {
        let title = recordingTitle
        notes = Notes(title: title, stage: .starting, detail: "Finishing the transcript\u{2026}")
        guard let meeting = await recorder.stop() else {
            notes = nil
            return
        }
        lastTranscript = meeting.file
        FileLog.shared.info(
            "recording: stopped after \(Int(meeting.duration)) s; transcript \(meeting.transcript.count) chars"
                + (meeting.file.map { "; saved \($0.lastPathComponent)" } ?? ""))
        if meeting.isEmpty {
            message = "No speech was recognised, so there is nothing to summarise."
            notes = Notes(
                title: title, stage: .failed,
                detail: "No speech was recognised, so there are no notes. Check that Sia may use the microphone and Speech Recognition.")
            return
        }
        await send(meeting)
    }

    /// For `--demo-pill`: shows the pill as if the notes were in this state.
    func demo(_ notes: Notes) { self.notes = notes }

    /// Hides the pill after a recording: the notes stay in Tasks and in the Sia folder.
    func dismissNotes() {
        following?.cancel()
        notes = nil
        message = nil
    }

    /// Sends a saved recording to the server again, if starting its task failed the first time.
    func retrySend(_ meeting: RecordedMeeting) async { await send(meeting) }

    private func send(_ meeting: RecordedMeeting) async {
        let transcriptFiles = meeting.file.map { [$0] } ?? []
        do {
            let id = try await client.startTaskReturningID(
                kind: "meeting", request: MeetingRequest.text(title: meeting.title, transcript: meeting.transcript))
            lastTaskStarted = Date()
            FileLog.shared.info("recording: notes task \(id) started")
            message = nil
            notes = Notes(
                title: meeting.title, stage: .writing, detail: "Writing the notes\u{2026}", taskID: id,
                files: transcriptFiles)
            follow(task: id, title: meeting.title, transcript: transcriptFiles)
        } catch {
            FileLog.shared.info("recording: the notes could not be started: \(error)")
            notes = Notes(
                title: meeting.title, stage: .failed,
                detail: "The transcript is saved"
                    + (meeting.file.map { " (\($0.lastPathComponent))" } ?? "")
                    + ", but the notes could not be started: "
                    + ((error as? LocalizedError)?.errorDescription ?? error.localizedDescription),
                files: transcriptFiles)
        }
    }

    /// Looks at the notes task every two seconds until it ends, and keeps `notes` up to date.
    private func follow(task id: Int, title: String, transcript: [URL]) {
        following?.cancel()
        following = Task { [weak self] in
            var misses = 0
            while !Task.isCancelled {
                try? await Task.sleep(nanoseconds: 2_000_000_000)
                guard let self else { return }
                guard let info = try? await self.client.task(id) else {
                    misses += 1
                    if misses > 30 { return }
                    continue
                }
                misses = 0
                let files = info.files.map { URL(fileURLWithPath: $0) }
                let notesFile = files.first { !$0.lastPathComponent.lowercased().contains("transcript") }
                if info.status == "done" || info.status == "failed" || info.status == "stopped" {
                    let failed = info.status != "done" && notesFile == nil
                    self.notes = Notes(
                        title: title, stage: failed ? .failed : .ready,
                        detail: failed ? (info.error.isEmpty ? "The notes could not be written." : info.error) : "Notes ready",
                        taskID: id, files: files.isEmpty ? transcript : files, todo: Self.todo(in: info.summary))
                    FileLog.shared.info("recording: notes task \(id) \(info.status); \(files.count) files")
                    return
                }
                // The notes file exists while the task still asks about Notion or a mail draft.
                if notesFile != nil {
                    self.notes = Notes(
                        title: title, stage: .ready, detail: "Notes ready \u{2013} Sia has a question in Tasks",
                        taskID: id, files: files, todo: Self.todo(in: info.summary))
                } else {
                    self.notes = Notes(
                        title: title, stage: .writing, detail: info.step.isEmpty ? "Writing the notes\u{2026}" : info.step,
                        taskID: id, files: transcript)
                }
            }
        }
    }

    /// The to-do lines out of a task's summary ("To-do:\n- [ ] ...").
    static func todo(in summary: String) -> [String] {
        summary.components(separatedBy: "\n").compactMap { line in
            let line = line.trimmingCharacters(in: .whitespaces)
            guard line.hasPrefix("- [ ]") else { return nil }
            return String(line.dropFirst(5)).trimmingCharacters(in: .whitespaces)
        }
    }

    /// For the app quitting: saves the transcript so far. The notes are not started; the file is the
    /// user's, and "Meeting notes" in Tasks can be started from it.
    func flush() { recorder.flush() }
}

// MARK: - Trying it without the bar

/// `--record-selftest SECONDS` (to be wired in AppDelegate): records for that long, printing what is
/// heard, then prints the transcript and the file. Run it with a video or a call playing and say
/// something, from an app that has been allowed Microphone, Speech Recognition and Screen & System
/// Audio Recording.
@MainActor
enum MeetingRecorderSelfTest {
    static func run(seconds: Double) async -> Int32 {
        let recorder = MeetingRecorder()
        print("recording for \(Int(seconds)) s ...")
        switch await recorder.start(title: "Self test") {
        case .started: break
        case let .needs(permission):
            print("needs: \(permission.title) \u{2014} \(permission.reason). Allow it in System Settings and run again.")
            return 2
        case let .failed(reason):
            print("failed: \(reason)")
            return 1
        }
        if let note = recorder.note { print("note: \(note)") }
        let end = Date().addingTimeInterval(seconds)
        var shown = 0
        while Date() < end {
            try? await Task.sleep(nanoseconds: 1_000_000_000)
            if case let .recording(_, level, lines) = recorder.state {
                if lines.count != shown || lines.last != nil { print(String(format: "level %.2f | ", level) + (lines.last ?? "")) }
                shown = lines.count
            }
        }
        guard let meeting = await recorder.stop() else { return 1 }
        print("--- transcript (\(Int(meeting.duration)) s) ---")
        print(meeting.transcript.isEmpty ? "(nothing recognised)" : meeting.transcript)
        if let file = meeting.file { print("saved: \(file.path)") }
        return meeting.isEmpty ? 3 : 0
    }
}
