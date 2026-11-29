import Foundation
import TzaraCore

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

    private let recorder: MeetingRecorder
    private let client: ChatClient
    private var observing: Task<Void, Never>?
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
        observing = Task { [weak self] in
            // Mirror the recorder's state: SwiftUI watches this object, not the one inside it.
            guard let recorder = self?.recorder else { return }
            for await value in recorder.$state.values {
                self?.state = value
                if let note = recorder.note, self?.message == nil { self?.message = note }
            }
        }
    }

    deinit { observing?.cancel() }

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
        switch await recorder.start(title: recordingTitle) {
        case .started:
            message = recorder.note
            offer = nil
        case let .needs(permission):
            needs = permission
            message = "Allow \(permission.title) for Tzara \(permission.reason), then press Record again."
            MeetingPermissions.openSettings(permission)
        case let .failed(reason):
            message = reason
        }
    }

    /// Stops, and starts the notes: the transcript goes to the server as a `meeting` task.
    func stop() async {
        guard let meeting = await recorder.stop() else { return }
        lastTranscript = meeting.file
        if meeting.isEmpty {
            message = "No speech was recognised, so there is nothing to summarise."
            return
        }
        await send(meeting)
    }

    /// Sends a saved recording to the server again, if starting its task failed the first time.
    func retrySend(_ meeting: RecordedMeeting) async { await send(meeting) }

    private func send(_ meeting: RecordedMeeting) async {
        do {
            try await client.startTask(
                kind: "meeting", request: MeetingRequest.text(title: meeting.title, transcript: meeting.transcript))
            lastTaskStarted = Date()
            message = "Writing the notes: see Tasks. The transcript is saved"
                + (meeting.file.map { " in \($0.lastPathComponent)." } ?? ".")
        } catch {
            message = "The transcript is saved"
                + (meeting.file.map { " (\($0.lastPathComponent))" } ?? "")
                + ", but the notes could not be started: \((error as? LocalizedError)?.errorDescription ?? error.localizedDescription)"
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
