import AVFoundation
import AppKit
import CoreGraphics
import CoreMedia
import Foundation
import ScreenCaptureKit
import Speech
import SiaCore

// What this file does, and what was NOT verified when it was written:
//
// It records a meeting like Granola does: the microphone is "Me", the sound the Mac plays (the other
// people) is "Others", each goes to its own on-device speech recogniser, and the two are merged into one
// transcript (`TranscriptAssembler`, unit-tested). It compiles and the logic around it is tested, but it
// was written without being able to answer the permission prompts or join a real call, so the following
// are UNVERIFIED on a real Mac: the three permission prompts, ScreenCaptureKit delivering audio, that
// `SFSpeechRecognizer` accepts the buffers as they come, recognition quality for a given language, and
// restarting recognition across a long meeting. `MeetingRecorderSelfTest` is there to try exactly that.

/// What the permissions are right now, and how to ask for each.
@MainActor
enum MeetingPermissions {
    static func isGranted(_ permission: MeetingPermission) -> Bool {
        switch permission {
        case .microphone: AVCaptureDevice.authorizationStatus(for: .audio) == .authorized
        case .speech: SFSpeechRecognizer.authorizationStatus() == .authorized
        case .screenRecording: CGPreflightScreenCaptureAccess()
        }
    }

    /// Asks macOS for a permission (this shows its prompt the first time) and says whether it was given.
    /// Screen recording cannot be answered at once: the prompt is shown and it is `false` until the user
    /// has allowed it in System Settings.
    static func request(_ permission: MeetingPermission) async -> Bool {
        switch permission {
        case .microphone:
            return await AVCaptureDevice.requestAccess(for: .audio)
        case .speech:
            return await withCheckedContinuation { continuation in
                SFSpeechRecognizer.requestAuthorization { continuation.resume(returning: $0 == .authorized) }
            }
        case .screenRecording:
            return CGPreflightScreenCaptureAccess() || CGRequestScreenCaptureAccess()
        }
    }

    static func openSettings(_ permission: MeetingPermission) {
        if let url = URL(string: permission.settingsURL) { NSWorkspace.shared.open(url) }
    }
}

/// The finished recording.
struct RecordedMeeting: Equatable {
    let title: String
    /// The transcript as text, with the user's first name for "Me".
    let transcript: String
    /// The saved transcript file; `nil` when nothing was recognised (no file is made for silence).
    let file: URL?
    let duration: TimeInterval

    var isEmpty: Bool { transcript.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty }
}

/// The transcript as it is being built, written to from the recognisers' threads and read from the main one.
final class TranscriptStore: @unchecked Sendable {
    private let lock = NSLock()
    private var assembler = TranscriptAssembler()

    func update(_ speaker: Speaker, task: Int, pieces: [TranscriptAssembler.Segment.Piece]) {
        lock.lock()
        assembler.update(speaker: speaker, task: task, pieces: pieces)
        lock.unlock()
    }

    func snapshot() -> TranscriptAssembler {
        lock.lock()
        defer { lock.unlock() }
        return assembler
    }
}

/// Records a meeting. One recording at a time.
@MainActor
final class MeetingRecorder: ObservableObject {
    enum State: Equatable {
        case idle
        case starting
        /// `level` is the microphone's loudness from 0 to 1, for a small meter; `lastLines` the latest
        /// lines of the transcript.
        case recording(since: Date, level: Float, lastLines: [String])
        case finishing
        case failed(String)
    }

    enum StartResult: Equatable {
        case started
        /// Something has to be allowed first; the system's prompt (or System Settings) is the next step.
        case needs(MeetingPermission)
        case failed(String)
    }

    @Published private(set) var state = State.idle
    /// A note for the user about how this recording is being made, such as "only your microphone".
    @Published private(set) var note: String?
    /// Called once when the longest allowed duration is reached: the owner should call `stop()`.
    var onLimit: (() -> Void)?
    /// Called when speech recognition cannot work (with the reason): the owner should stop and say so.
    var onBroken: ((String) -> Void)?

    var policy: RecordingPolicy
    private let userName: String?
    private let store = TranscriptStore()
    private var started: Date?
    private var title = "Meeting"
    private var file: URL?
    private var engine: AVAudioEngine?
    private var system: SystemAudioCapture?
    private var streams: [Speaker: SpeechStream] = [:]
    private var ticker: Timer?
    private var lastSave = Date()
    private let levels = LevelMeter()

    init(policy: RecordingPolicy = RecordingPolicy(), userName: String? = NSFullUserName()) {
        self.policy = policy
        self.userName = userName
    }

    var isRecording: Bool {
        if case .recording = state { return true }
        return false
    }

    // MARK: - Start

    /// Asks for what is needed and begins recording. Never records without every permission for the
    /// microphone and speech; the other people's sound is optional (then it says so in ``note``).
    func start(title: String) async -> StartResult {
        guard state == .idle || isFailed else { return .failed("A recording is already running.") }
        state = .starting
        note = nil
        for permission in [MeetingPermission.speech, .microphone] where !(await MeetingPermissions.request(permission)) {
            state = .idle
            return .needs(permission)
        }
        guard let locale = Self.firstSupportedLocale(policy.effectiveLocales) else {
            let message = "This Mac cannot recognise speech without the internet in "
                + "\(policy.effectiveLocales.joined(separator: ", ")). Download the language in System Settings "
                + "\u{2192} Keyboard \u{2192} Dictation, then try again."
            state = .failed(message)
            return .failed(message)
        }

        self.title = title
        let begin = Date()
        started = begin
        file = nil
        let clock: @Sendable () -> TimeInterval = { Date().timeIntervalSince(begin) }
        let folder = policy.keepAudio ? Self.audioFolder(policy, title: title, date: begin) : nil
        let makeStream: (Speaker) -> SpeechStream = { speaker in
            SpeechStream(
                speaker: speaker, locale: locale, store: self.store, clock: clock,
                restartAfter: self.policy.restartAfter, audioFile: folder.map { $0.appendingPathComponent(speaker == .me ? "me.caf" : "others.caf") })
        }
        let giveUp: @Sendable (String) -> Void = { [weak self] reason in
            Task { @MainActor in
                let why = reason.contains("disabled")
                    ? "Dictation is turned off. Turn it on in System Settings \u{2192} Keyboard \u{2192} Dictation, then record again."
                    : "Speech recognition stopped: \(reason)."
                self?.note = why
                self?.onBroken?(why)
            }
        }
        let me = makeStream(.me)
        me.onGiveUp = giveUp
        streams = [.me: me]

        // The microphone.
        let engine = AVAudioEngine()
        let meter = levels
        engine.inputNode.installTap(onBus: 0, bufferSize: 4096, format: nil) { buffer, _ in
            meter.record(buffer)
            me.append(buffer)
        }
        do {
            engine.prepare()
            try engine.start()
        } catch {
            engine.inputNode.removeTap(onBus: 0)
            streams = [:]
            let message = "The microphone could not be started: \(error.localizedDescription)"
            state = .failed(message)
            return .failed(message)
        }
        self.engine = engine
        me.start()

        // The other people: the Mac's own sound. Without the permission it is the microphone only.
        if await MeetingPermissions.request(.screenRecording) {
            let others = makeStream(.others)
            others.onGiveUp = giveUp
            do {
                let capture = SystemAudioCapture { buffer in others.append(buffer) } onStop: { [weak self] reason in
                    Task { @MainActor in self?.note = "The sound of the others stopped: \(reason)" }
                }
                try await capture.start()
                system = capture
                streams[.others] = others
                others.start()
            } catch {
                note = "Only your microphone: the others' sound could not be captured (\(error.localizedDescription))."
            }
        } else {
            note = "Only your microphone: allow Screen & System Audio Recording to capture the others."
        }

        file = policy.folder.appendingPathComponent(policy.fileName(title: title, date: begin))
        lastSave = begin
        state = .recording(since: begin, level: 0, lastLines: [])
        ticker = Timer.scheduledTimer(withTimeInterval: 0.5, repeats: true) { [weak self] _ in
            Task { @MainActor in self?.tick() }
        }
        return .started
    }

    private var isFailed: Bool {
        if case .failed = state { return true }
        return false
    }

    // MARK: - While recording

    private func tick() {
        guard case let .recording(since, _, _) = state else { return }
        let snapshot = store.snapshot()
        state = .recording(since: since, level: levels.level, lastLines: snapshot.livePreview(lastLines: 3, userName: userName))
        if Date().timeIntervalSince(lastSave) >= policy.saveEvery {
            lastSave = Date()
            _ = save()  // so a crash or a quit loses at most a minute
        }
        if Date().timeIntervalSince(since) >= policy.maxDuration {
            onLimit?()
        }
    }

    // MARK: - Stop

    /// Ends the recording, lets the recognisers finish what they were hearing, saves the transcript.
    @discardableResult
    func stop() async -> RecordedMeeting? {
        guard let begin = started, isRecording || state == .starting else { return nil }
        state = .finishing
        ticker?.invalidate()
        ticker = nil
        engine?.inputNode.removeTap(onBus: 0)
        engine?.stop()
        engine = nil
        await system?.stop()
        system = nil
        for stream in streams.values { stream.finish() }
        try? await Task.sleep(nanoseconds: 1_500_000_000)  // the last words arrive after the audio ends
        for stream in streams.values { stream.cancel() }
        streams = [:]
        started = nil
        let url = save()
        let transcript = store.snapshot().plainText(userName: userName)
        let meeting = RecordedMeeting(title: title, transcript: transcript, file: url, duration: Date().timeIntervalSince(begin))
        state = .idle
        return meeting
    }

    /// For when the app is quitting: saves the transcript so far at once, without waiting for the
    /// recognisers. The words still being heard are lost; everything before them is kept.
    @discardableResult
    func flush() -> URL? { save() }

    // MARK: - Saving

    /// Writes the transcript so far (over the same file each time). Returns `nil` when there is nothing.
    private func save() -> URL? {
        guard let file else { return nil }
        let text = store.snapshot().plainText(userName: userName)
        guard !text.isEmpty else { return nil }
        do {
            try FileManager.default.createDirectory(
                at: policy.folder, withIntermediateDirectories: true, attributes: [.posixPermissions: 0o755])
            try text.write(to: file, atomically: true, encoding: .utf8)
            return file
        } catch {
            FileLog.shared.info("recording: could not save the transcript: \(error.localizedDescription)")
            return nil
        }
    }

    private static func audioFolder(_ policy: RecordingPolicy, title: String, date: Date) -> URL? {
        let name = policy.fileName(title: title, date: date).replacingOccurrences(of: ".txt", with: " (audio)")
        let url = policy.folder.appendingPathComponent(name, isDirectory: true)
        try? FileManager.default.createDirectory(at: url, withIntermediateDirectories: true)
        return url
    }

    /// The first of `identifiers` the Mac can recognise without the internet.
    static func firstSupportedLocale(_ identifiers: [String]) -> Locale? {
        for identifier in identifiers {
            let locale = Locale(identifier: identifier)
            if let recogniser = SFSpeechRecognizer(locale: locale), recogniser.isAvailable, recogniser.supportsOnDeviceRecognition {
                return locale
            }
        }
        return nil
    }
}

// MARK: - The microphone's loudness

/// A tiny level meter, written from the audio thread and read from the main one.
final class LevelMeter: @unchecked Sendable {
    private let lock = NSLock()
    private var value: Float = 0

    var level: Float {
        lock.lock()
        defer { lock.unlock() }
        return value
    }

    func record(_ buffer: AVAudioPCMBuffer) {
        guard let data = buffer.floatChannelData?[0], buffer.frameLength > 0 else { return }
        var sum: Float = 0
        for index in 0..<Int(buffer.frameLength) { sum += data[index] * data[index] }
        let rms = (sum / Float(buffer.frameLength)).squareRoot()
        lock.lock()
        value = min(1, rms * 8)  // speech is quiet next to full scale
        lock.unlock()
    }
}

// MARK: - Speech recognition of one source

/// One on-device recogniser for one source of sound. A recognition task is ended and a new one begun
/// every `restartAfter` seconds (and when one ends by itself or fails), with no gap in the audio: the new
/// request takes the buffers before the old one is told the audio is over.
final class SpeechStream: @unchecked Sendable {
    private let speaker: Speaker
    private let recogniser: SFSpeechRecognizer?
    private let store: TranscriptStore
    private let clock: @Sendable () -> TimeInterval
    private let restartAfter: TimeInterval
    private let queue: DispatchQueue
    private let audioFile: URL?
    private var request: SFSpeechAudioBufferRecognitionRequest?
    private var task: SFSpeechRecognitionTask?
    private var taskNumber = 0
    private var taskStart: TimeInterval = 0
    private var timer: DispatchSourceTimer?
    private var stopped = false
    private var failures: [Date] = []
    private var file: AVAudioFile?
    private var lastError: String?
    /// Called once when the recogniser keeps failing and is left alone, with the last error.
    var onGiveUp: (@Sendable (String) -> Void)?

    init(
        speaker: Speaker, locale: Locale, store: TranscriptStore, clock: @escaping @Sendable () -> TimeInterval,
        restartAfter: TimeInterval, audioFile: URL?
    ) {
        self.speaker = speaker
        recogniser = SFSpeechRecognizer(locale: locale)
        self.store = store
        self.clock = clock
        self.restartAfter = restartAfter
        self.audioFile = audioFile
        queue = DispatchQueue(label: "sia.speech.\(speaker.rawValue)")
    }

    func start() {
        queue.async { [self] in
            beginTask()
            let timer = DispatchSource.makeTimerSource(queue: queue)
            timer.schedule(deadline: .now() + restartAfter, repeating: restartAfter)
            timer.setEventHandler { [weak self] in self?.rotate() }
            timer.resume()
            self.timer = timer
        }
    }

    /// Hands a buffer of sound to the recogniser (any thread).
    func append(_ buffer: AVAudioPCMBuffer) {
        queue.async { [self] in
            guard !stopped else { return }
            request?.append(buffer)
            if let audioFile {
                if file == nil { file = try? AVAudioFile(forWriting: audioFile, settings: buffer.format.settings) }
                try? file?.write(from: buffer)
            }
        }
    }

    /// The audio is over: let the recogniser report what it still has.
    func finish() {
        queue.async { [self] in
            stopped = true
            timer?.cancel()
            request?.endAudio()
        }
    }

    func cancel() {
        queue.async { [self] in
            stopped = true
            timer?.cancel()
            task?.cancel()
            task = nil
            request = nil
            file = nil
        }
    }

    // MARK: - On the queue

    private func beginTask() {
        guard !stopped, let recogniser else { return }
        taskNumber += 1
        let number = taskNumber
        taskStart = clock()
        let offset = taskStart
        let newRequest = SFSpeechAudioBufferRecognitionRequest()
        newRequest.shouldReportPartialResults = true
        newRequest.requiresOnDeviceRecognition = true
        newRequest.taskHint = .dictation
        newRequest.addsPunctuation = true
        request = newRequest
        task = recogniser.recognitionTask(with: newRequest) { [weak self] result, error in
            self?.queue.async { self?.handle(result, error, number: number, offset: offset) }
        }
    }

    /// Starts a new task and only then ends the old request, so no sound falls between them.
    private func rotate() {
        guard !stopped else { return }
        let old = request
        beginTask()
        old?.endAudio()
    }

    private func handle(_ result: SFSpeechRecognitionResult?, _ error: Error?, number: Int, offset: TimeInterval) {
        if let result {
            let words = result.bestTranscription.segments.map {
                SpokenWord(text: $0.substring, timestamp: $0.timestamp, duration: $0.duration)
            }
            store.update(speaker, task: number, pieces: TranscriptSegmenter.split(words, offset: offset))
        }
        // A task that ended on its own (a long silence, a limit, an error) is replaced, unless it is
        // one already replaced by `rotate()`. A recogniser that keeps failing is left alone.
        guard !stopped, number == taskNumber, result?.isFinal == true || error != nil else { return }
        let now = Date()
        failures = failures.filter { now.timeIntervalSince($0) < 10 } + (error != nil ? [now] : [])
        if let error = error as NSError? {
            lastError = "\(error.domain) \(error.code): \(error.localizedDescription)"
            FileLog.shared.info("recording: the \(speaker.rawValue) recogniser failed: \(lastError ?? "")")
        }
        if failures.count > 5 {
            FileLog.shared.info("recording: the \(speaker.rawValue) recogniser keeps failing; it is stopped")
            onGiveUp?(lastError ?? "unknown error")
            return
        }
        queue.asyncAfter(deadline: .now() + (error != nil ? 0.5 : 0)) { [weak self] in
            guard let self, !self.stopped, number == self.taskNumber else { return }
            self.rotate()
        }
    }
}

// MARK: - The sound the Mac plays

/// Captures the system's audio with ScreenCaptureKit. A stream needs a display and delivers video too;
/// the video is asked to be as small and as rare as possible and is thrown away.
final class SystemAudioCapture: NSObject, SCStreamOutput, SCStreamDelegate, @unchecked Sendable {
    private let onBuffer: @Sendable (AVAudioPCMBuffer) -> Void
    private let onStop: @Sendable (String) -> Void
    private var stream: SCStream?
    private let queue = DispatchQueue(label: "sia.system-audio")

    init(onBuffer: @escaping @Sendable (AVAudioPCMBuffer) -> Void, onStop: @escaping @Sendable (String) -> Void) {
        self.onBuffer = onBuffer
        self.onStop = onStop
    }

    func start() async throws {
        let content = try await SCShareableContent.excludingDesktopWindows(false, onScreenWindowsOnly: true)
        guard let display = content.displays.first else { throw CaptureError.noDisplay }
        let filter = SCContentFilter(display: display, excludingApplications: [], exceptingWindows: [])
        let configuration = SCStreamConfiguration()
        configuration.capturesAudio = true
        configuration.excludesCurrentProcessAudio = true
        configuration.sampleRate = 48_000
        configuration.channelCount = 2
        configuration.width = 2
        configuration.height = 2
        configuration.minimumFrameInterval = CMTime(value: 1, timescale: 1)
        let stream = SCStream(filter: filter, configuration: configuration, delegate: self)
        try stream.addStreamOutput(self, type: .audio, sampleHandlerQueue: queue)
        try stream.addStreamOutput(self, type: .screen, sampleHandlerQueue: queue)  // dropped; stops warnings
        try await stream.startCapture()
        self.stream = stream
    }

    func stop() async {
        try? await stream?.stopCapture()
        stream = nil
    }

    enum CaptureError: LocalizedError {
        case noDisplay
        var errorDescription: String? { "no display to capture the sound from" }
    }

    // MARK: SCStreamOutput

    func stream(_ stream: SCStream, didOutputSampleBuffer sampleBuffer: CMSampleBuffer, of type: SCStreamOutputType) {
        guard type == .audio, sampleBuffer.isValid, let buffer = Self.pcm(from: sampleBuffer) else { return }
        onBuffer(buffer)
    }

    func stream(_ stream: SCStream, didStopWithError error: Error) {
        onStop(error.localizedDescription)
    }

    /// A ScreenCaptureKit audio sample as the buffer the recogniser takes.
    static func pcm(from sample: CMSampleBuffer) -> AVAudioPCMBuffer? {
        guard let description = CMSampleBufferGetFormatDescription(sample),
            var basic = CMAudioFormatDescriptionGetStreamBasicDescription(description)?.pointee,
            let format = AVAudioFormat(streamDescription: &basic)
        else { return nil }
        let frames = AVAudioFrameCount(CMSampleBufferGetNumSamples(sample))
        guard frames > 0, let buffer = AVAudioPCMBuffer(pcmFormat: format, frameCapacity: frames) else { return nil }
        buffer.frameLength = frames
        let status = CMSampleBufferCopyPCMDataIntoAudioBufferList(
            sample, at: 0, frameCount: Int32(frames), into: buffer.mutableAudioBufferList)
        return status == noErr ? buffer : nil
    }
}
