import Testing

@testable import TzaraCore

@Suite("Suggestions in a text field")
struct FieldSuggestionTests {
    @Test func aDraftOffersTranslationsAndEdits() {
        let offered = Suggestions.forField(FieldState(hasField: true, hasDraft: true, hasSelection: false), language: "German")
        #expect(offered.map(\.label) == ["Translate to German", "Translate to English", "Shorter", "More formal", "Fix grammar"])
        #expect(offered.allSatisfy { $0.writes })
    }

    @Test func englishIsNotOfferedTwice() {
        let offered = Suggestions.forField(FieldState(hasField: true, hasDraft: false, hasSelection: true), language: "English")
        #expect(offered.map(\.label) == ["Translate to English", "Shorter", "More formal", "Fix grammar"])
    }

    @Test func anEmptyFieldOffersAReply() {
        let offered = Suggestions.forField(FieldState(hasField: true, hasDraft: false, hasSelection: false))
        #expect(offered.map(\.label) == ["Write a reply"] && offered[0].writes)
    }

    @Test func noFieldOffersNothingHere() {
        #expect(Suggestions.forField(.none).isEmpty)
    }

    @Test func everyOfferedMessageIsAWriteForTheBar() {
        // The message of each is what BarIntent sees: in a field it must be decided as a write.
        let state = FieldState(hasField: true, hasDraft: true, hasSelection: false)
        for item in Suggestions.forField(state, language: "German") {
            #expect(BarIntent.decide(item.message, hasField: true, hasSelection: false, hasDraft: true) == .write, "\(item.label)")
        }
        let empty = Suggestions.forField(FieldState(hasField: true, hasDraft: false, hasSelection: false))
        #expect(BarIntent.decide(empty[0].message, hasField: true, hasSelection: false, hasDraft: false) == .write)
    }
}
