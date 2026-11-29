import Testing

@testable import SiaCore

@Suite struct QuotedTextTests {
    @Test func aReplyWindowThatHoldsOnlyTheOldEmailHasNoDraft() {
        let text = "\n\nFrom: Anna <anna@x.com>\nSent: Monday\nTo: me\nSubject: Quote\n\nCan you send the quote?"
        let parts = QuotedText.split(text)
        #expect(parts.draft.isEmpty)
        #expect(parts.quote.hasPrefix("From: Anna"))
    }

    @Test func whatWasTypedAboveTheQuoteIsTheDraft() {
        let text = "Thanks, will do.\n\nOn Mon, Nov 3, 2026 at 9:00 AM Anna wrote:\n> Can you send the quote?"
        let parts = QuotedText.split(text)
        #expect(parts.draft == "Thanks, will do.")
        #expect(parts.quote.hasPrefix("On Mon"))
    }

    @Test func germanAndOutlookSeparatorsAreUnderstood() {
        #expect(QuotedText.split("Gerne.\n\nVon: Max\nGesendet: Montag").draft == "Gerne.")
        #expect(QuotedText.split("Ok\n________________________________\nFrom: Max").draft == "Ok")
        #expect(QuotedText.split("Ok\n-----Original Message-----\nFrom: Max").draft == "Ok")
    }

    @Test func plainTextWithNoQuoteIsAllDraft() {
        let parts = QuotedText.split("Hello there,\nhow are you?")
        #expect(parts.draft == "Hello there,\nhow are you?" && parts.quote.isEmpty)
        #expect(QuotedText.split("").draft.isEmpty)
    }

    @Test func aWordFromInTheMiddleOfAnOrdinaryLineIsNotAQuote() {
        #expect(QuotedText.split("I heard from: nobody yet, sorry.").quote.isEmpty)
    }
}
