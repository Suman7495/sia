import Foundation
import Testing

@testable import TzaraCore

@Suite("Meeting apps")
struct MeetingAppsTests {
    @Test func teamsInTheAppOffersTheWindowTitleWithoutTheAppName() {
        let context = ScreenContext(app: "Microsoft Teams", window: "Weekly sync | Microsoft Teams", bundle: "com.microsoft.teams2")
        #expect(MeetingApps.offer(for: context) == MeetingOffer(app: "Microsoft Teams", title: "Weekly sync"))
    }

    @Test func aWindowTitleThatIsOnlyTheAppNameGivesAGenericTitle() {
        let context = ScreenContext(app: "zoom.us", window: "Zoom Meeting", bundle: "us.zoom.xos")
        #expect(MeetingApps.offer(for: context) == MeetingOffer(app: "Zoom", title: "Zoom meeting"))
    }

    @Test func googleMeetIsKnownByItsAddress() {
        let context = ScreenContext(app: "Google Chrome", window: "Meet - abc-defg-hij", address: "https://meet.google.com/abc-defg-hij")
        #expect(MeetingApps.offer(for: context) == MeetingOffer(app: "Google Meet", title: "Google Meet meeting"))
        let named = ScreenContext(app: "Google Chrome", window: "Product review - Google Meet", address: "meet.google.com/xyz-abcd-efg")
        #expect(MeetingApps.offer(for: named)?.title == "Product review")
    }

    @Test func teamsOnTheWebAndZoomOnTheWeb() {
        let teams = ScreenContext(app: "Safari", window: "Standup | Microsoft Teams", address: "https://teams.microsoft.com/v2/")
        #expect(MeetingApps.offer(for: teams) == MeetingOffer(app: "Microsoft Teams", title: "Standup"))
        let zoom = ScreenContext(app: "Safari", window: "Zoom", address: "https://app.zoom.us/wc/123456/join")
        #expect(MeetingApps.offer(for: zoom)?.app == "Zoom")
        let zoomHome = ScreenContext(app: "Safari", window: "Zoom", address: "https://zoom.us/pricing")
        #expect(MeetingApps.offer(for: zoomHome) == nil)
    }

    @Test func aSlackHuddleIsAMeetingButSlackIsNot() {
        let huddle = ScreenContext(app: "Slack", window: "Huddle with Anna", bundle: "com.tinyspeck.slackmacgap")
        #expect(MeetingApps.offer(for: huddle)?.app == "Slack huddle")
        let plain = ScreenContext(app: "Slack", window: "general - Acme", bundle: "com.tinyspeck.slackmacgap")
        #expect(MeetingApps.offer(for: plain) == nil)
    }

    @Test func otherAppsAreNotMeetings() {
        #expect(MeetingApps.offer(for: ScreenContext(app: "Microsoft Outlook", window: "Inbox", bundle: "com.microsoft.Outlook")) == nil)
        #expect(MeetingApps.offer(for: ScreenContext(app: "Safari", window: "News", address: "https://example.com/zoom.us")) == nil)
        #expect(MeetingApps.offer(for: ScreenContext()) == nil)
        #expect(MeetingApps.offer(for: ScreenContext(app: "Notes", address: "/Users/me/doc.txt")) == nil)
    }

    @Test func permissionsHaveAPageEach() {
        for permission in MeetingPermission.allCases {
            #expect(permission.settingsURL.hasPrefix("x-apple.systempreferences:"))
            #expect(URL(string: permission.settingsURL) != nil)
        }
    }
}

@Suite("Transcript")
struct TranscriptAssemblerTests {
    private typealias Piece = TranscriptAssembler.Segment.Piece

    @Test func aLaterReportOfATaskReplacesTheEarlierOne() {
        var transcript = TranscriptAssembler()
        transcript.update(speaker: .others, task: 1, text: "so the budget", start: 5)
        transcript.update(speaker: .others, task: 1, text: "so the budget is approved", start: 5)
        #expect(transcript.lines.map(\.text) == ["so the budget is approved"])
    }

    @Test func endedTasksStayAndLinesAreInTimeOrder() {
        var transcript = TranscriptAssembler()
        transcript.update(speaker: .me, task: 2, text: "Second thing", start: 70)
        transcript.update(speaker: .others, task: 1, text: "First thing", start: 10)
        transcript.update(speaker: .others, task: 2, text: "Third thing", start: 140)
        #expect(transcript.lines.map(\.text) == ["First thing", "Second thing", "Third thing"])
        #expect(transcript.lines.map(\.speaker) == [.others, .me, .others])
    }

    @Test func theSameWordsFromBothSourcesWithinTwoSecondsAreKeptOnceAsMe() {
        var transcript = TranscriptAssembler()
        transcript.update(speaker: .me, task: 1, text: "Let's move the launch to Friday.", start: 30.0)
        transcript.update(speaker: .others, task: 1, text: "let's move the launch to friday", start: 31.2)
        #expect(transcript.lines.count == 1)
        #expect(transcript.lines.first?.speaker == .me)
    }

    @Test func theSameWordsMuchLaterAreNotAnEcho() {
        var transcript = TranscriptAssembler()
        transcript.update(speaker: .me, task: 1, text: "Yes", start: 30)
        transcript.update(speaker: .others, task: 1, text: "yes", start: 90)
        #expect(transcript.lines.count == 2)
    }

    @Test func differentWordsAtTheSameTimeAreBothKept() {
        var transcript = TranscriptAssembler()
        transcript.update(speaker: .me, task: 1, text: "I agree with that", start: 30)
        transcript.update(speaker: .others, task: 1, text: "what about the price", start: 30.5)
        #expect(transcript.lines.count == 2)
    }

    @Test func neighbouringPiecesOfOneSpeakerAreJoinedAcrossASmallGapOnly() {
        var transcript = TranscriptAssembler()
        transcript.update(
            speaker: .others, task: 1,
            pieces: [Piece(start: 0, end: 3, text: "We shipped it."), Piece(start: 5, end: 8, text: "It went well."), Piece(start: 20, end: 22, text: "Next topic.")])
        #expect(transcript.lines.map(\.text) == ["We shipped it. It went well.", "Next topic."])
        #expect(transcript.lines.first?.end == 8)
    }

    @Test func aDifferentSpeakerBreaksAParagraph() {
        var transcript = TranscriptAssembler()
        transcript.update(speaker: .others, task: 1, pieces: [Piece(start: 0, end: 2, text: "Question?"), Piece(start: 4, end: 6, text: "More.")])
        transcript.update(speaker: .me, task: 1, text: "Answer.", start: 3)
        #expect(transcript.lines.map(\.speaker) == [.others, .me, .others])
    }

    @Test func rendersTimesAndNames() {
        var transcript = TranscriptAssembler()
        transcript.update(speaker: .others, task: 1, text: "Hello everyone", start: 5)
        transcript.update(speaker: .me, task: 1, text: "Hi", start: 3725)
        #expect(transcript.plainText() == "[00:05] Others: Hello everyone\n[1:02:05] Me: Hi")
        #expect(transcript.plainText(userName: "Suman Pal").hasSuffix("[1:02:05] Suman: Hi"))
        #expect(transcript.plainText(userName: "  ").hasSuffix("Me: Hi"))
    }

    @Test func theLivePreviewIsTheLastLines() {
        var transcript = TranscriptAssembler()
        for number in 0..<6 { transcript.update(speaker: .others, task: number, text: "line \(number)", start: Double(number) * 60) }
        #expect(transcript.livePreview(lastLines: 2).count == 2)
        #expect(transcript.livePreview(lastLines: 2).last?.hasSuffix("line 5") == true)
        #expect(transcript.livePreview(lastLines: 0).isEmpty)
    }

    @Test func emptyTextIsIgnored() {
        var transcript = TranscriptAssembler()
        transcript.update(speaker: .me, task: 1, text: " ... ", start: 1)
        #expect(transcript.isEmpty && transcript.plainText() == "")
    }

    @Test func normalisingIgnoresCasePunctuationAndSpacing() {
        #expect(TranscriptAssembler.normalised("  Let's,  GO! ") == "let s go")
    }
}

@Suite("Segmenting speech")
struct SegmenterTests {
    @Test func aPauseStartsANewPiece() {
        let words = [
            SpokenWord(text: "hello", timestamp: 0, duration: 0.4),
            SpokenWord(text: "there", timestamp: 0.5, duration: 0.4),
            SpokenWord(text: "next", timestamp: 4, duration: 0.3),
            SpokenWord(text: "part", timestamp: 4.4, duration: 0.3),
        ]
        let pieces = TranscriptSegmenter.split(words, offset: 100)
        #expect(pieces.map(\.text) == ["hello there", "next part"])
        #expect(pieces[1].start == 104 && abs(pieces[1].end - 104.7) < 0.001)
    }

    @Test func noWordsNoPieces() {
        #expect(TranscriptSegmenter.split([]).isEmpty)
    }
}

@Suite("Recording policy")
struct RecordingPolicyTests {
    @Test func theFileNameHasTheTitleAndTheMinute() {
        let policy = RecordingPolicy()
        let date = Date(timeIntervalSince1970: 1_795_000_000)
        let name = policy.fileName(title: "Weekly sync", date: date, timeZone: TimeZone(identifier: "UTC")!)
        #expect(name.hasPrefix("Transcript - Weekly sync - 2026-"))
        #expect(name.hasSuffix(".txt") && name.contains(" - 2026-11-"))
    }

    @Test func aTitleCannotEscapeTheFolderOrBeEmpty() {
        let policy = RecordingPolicy()
        let tricky = policy.fileName(title: "../../etc/passwd: a/b", date: Date())
        #expect(!tricky.dropFirst().contains("/") && !tricky.contains(":"))
        #expect(policy.fileName(title: " . ", date: Date()).hasPrefix("Transcript - Meeting - "))
        #expect(policy.fileName(title: String(repeating: "x", count: 500), date: Date()).count < 130)
    }

    @Test func defaultsAreFourHoursNoAudioAndTheDocumentsFolder() {
        let policy = RecordingPolicy()
        #expect(policy.maxDuration == 4 * 3600 && !policy.keepAudio)
        #expect(policy.folder.path.hasSuffix("Documents/Tzara/Transcripts"))
    }

    @Test func localesFallBackToTheMacsOwnAndEnglish() {
        var policy = RecordingPolicy()
        #expect(!policy.effectiveLocales.isEmpty)
        policy.locales = ["de-DE", "en-US"]
        #expect(policy.effectiveLocales == ["de-DE", "en-US"])
    }

    @Test func theClockShowsMinutesAndHours() {
        #expect(RecordingClock.format(0) == "00:00")
        #expect(RecordingClock.format(723) == "12:03")
        #expect(RecordingClock.format(3600) == "1:00:00")
        #expect(RecordingClock.format(-5) == "00:00")
    }
}

@Suite("Meeting request")
struct MeetingRequestTests {
    @Test func aShortTranscriptIsSentWhole() {
        #expect(MeetingRequest.text(title: "Sync", transcript: "[00:01] Me: hi") == "Meeting: Sync\n[00:01] Me: hi")
    }

    @Test func aVeryLongOneKeepsItsStartAndEndAndStaysUnderTheLimit() {
        let lines = (0..<20_000).map { "[\($0)] Others: line number \($0) of the meeting" }
        let text = MeetingRequest.text(title: "Long", transcript: lines.joined(separator: "\n"))
        #expect(text.count <= MeetingRequest.maximumCharacters)
        #expect(text.contains("line number 0 of") && text.contains("line number 19999 of"))
        #expect(text.contains("lines of a very long meeting left out"))
    }
}
