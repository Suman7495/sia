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
        #expect(offered.map(\.label) == ["Summarize", "Translate", "Draft a reply", "New email"])
        #expect(offered[2].writes == true)
        #expect(offered.last?.action == .prefill)
        #expect(offered[1].message == "Translate this email into German.")
    }

    @Test func aMailboxListOffersTheReplyAndANewEmail() {
        #expect(Suggestions.forSituation(.email, readsEmail: false).map(\.label) == ["Draft a reply", "New email"])
    }

    @Test func aChatOffersAReplyThatIsWritten() {
        let offered = Suggestions.forSituation(.chat, readsEmail: false)
        #expect(offered.first?.label == "Write a reply" && offered.first?.writes == true)
        #expect(Suggestions.forSituation(.other, readsEmail: true).isEmpty)
    }
}

@Suite struct InstructionInAMailOrChatAppTests {
    @Test func anInstructionIsAWriteWhereAConversationIsOpenButNoFieldWasFound() {
        for line in ["say yes to Tuesday", "decline politely", "tell him I will call tomorrow"] {
            #expect(BarIntent.decide(line, hasField: false, hasSelection: false, hasDraft: false, inConversation: true) == .write)
            #expect(BarIntent.decide(line, hasField: false, hasSelection: false, hasDraft: false) == .chat)
        }
    }

    @Test func aQuestionIsStillAQuestionThere() {
        #expect(BarIntent.decide("what is this about?", hasField: false, hasSelection: false, hasDraft: false, inConversation: true) == .chat)
        #expect(BarIntent.decide("summarize this email", hasField: false, hasSelection: false, hasDraft: false, inConversation: true) == .chat)
    }
}

@Suite struct ReadingEmailTests {
    @Test func aMailAppIsAssumedToShowAnEmailWhateverTheFolderTitle() {
        let outlook = ScreenContext(app: "Outlook", window: "Inbox \u{2022} All Accounts", bundle: "com.microsoft.Outlook")
        #expect(SituationDetector.readsEmail(outlook))
    }

    @Test func aWebMailNeedsASubjectInTheTitle() {
        let list = ScreenContext(app: "Chrome", window: "Inbox (3) - me@x.com - Gmail", address: "https://mail.google.com/mail/u/0/", bundle: "com.google.Chrome")
        let open = ScreenContext(app: "Chrome", window: "Invoice 4711 - me@x.com - Gmail", address: "https://mail.google.com/mail/u/0/", bundle: "com.google.Chrome")
        #expect(!SituationDetector.readsEmail(list))
        #expect(SituationDetector.readsEmail(open))
    }
}
