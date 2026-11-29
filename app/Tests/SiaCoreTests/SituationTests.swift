import Testing

@testable import SiaCore

@Suite struct SituationTests {
    private func context(bundle: String = "", address: String = "", window: String = "") -> ScreenContext {
        ScreenContext(app: "App", window: window, address: address, bundle: bundle)
    }

    @Test func mailAppsAndWebmailAreEmail() {
        #expect(SituationDetector.detect(context(bundle: "com.microsoft.Outlook")) == .email)
        #expect(SituationDetector.detect(context(bundle: "com.apple.mail")) == .email)
        #expect(SituationDetector.detect(context(bundle: "com.google.Chrome", address: "https://mail.google.com/mail/u/0/")) == .email)
        #expect(SituationDetector.detect(context(address: "https://outlook.office.com/mail/inbox")) == .email)
    }

    @Test func chatAppsAndChatPagesAreChat() {
        #expect(SituationDetector.detect(context(bundle: "com.tinyspeck.slackmacgap")) == .chat)
        #expect(SituationDetector.detect(context(bundle: "com.microsoft.teams2")) == .chat)
        #expect(SituationDetector.detect(context(address: "https://app.slack.com/client/T1/C2")) == .chat)
        #expect(SituationDetector.detect(context(address: "https://www.linkedin.com/messaging/thread/1/")) == .chat)
    }

    @Test func otherPagesOfASiteAreNotChat() {
        #expect(SituationDetector.detect(context(address: "https://www.linkedin.com/feed/")) == .other)
        #expect(SituationDetector.detect(context(bundle: "com.apple.Safari", address: "https://example.com")) == .other)
    }

    @Test func aSubjectAsTheTitleMeansOneEmailIsOpen() {
        #expect(SituationDetector.showsOneEmail(context(window: "Invoice 4711 - me@x.com - Gmail")))
        #expect(!SituationDetector.showsOneEmail(context(window: "Inbox (3) - me@x.com - Gmail")))
        #expect(!SituationDetector.showsOneEmail(context(window: "Posteingang - Outlook")))
        #expect(!SituationDetector.showsOneEmail(context()))
    }

    @Test func anOpenEmailOffersSummaryTranslationAndAReply() {
        let offered = Suggestions.forSituation(.email, readsEmail: true, language: "German")
        #expect(offered.map(\.label) == ["Summarize", "Translate", "Draft a reply"])
        #expect(offered.last?.writes == true)
        #expect(offered[1].message == "Translate this email into German.")
    }

    @Test func aMailboxListOffersOnlyTheReply() {
        #expect(Suggestions.forSituation(.email, readsEmail: false).map(\.label) == ["Draft a reply"])
    }

    @Test func aChatOffersAReplyThatIsWritten() {
        let offered = Suggestions.forSituation(.chat, readsEmail: false)
        #expect(offered.first?.label == "Write a reply" && offered.first?.writes == true)
        #expect(Suggestions.forSituation(.other, readsEmail: true).isEmpty)
    }
}
