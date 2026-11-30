import Foundation
import Testing

@testable import SiaCore

@Suite struct OpenRequestTests {
    @Test func aWebAddressIsOpenedAsWritten() {
        #expect(OpenRequest.parse("open github.com/anthropics") == .website(URL(string: "https://github.com/anthropics")!))
        #expect(OpenRequest.parse("go to https://example.org") == .website(URL(string: "https://example.org")!))
    }

    @Test func aNameIsLookedUpNotGuessed() {
        #expect(OpenRequest.parse("open crunchyroll one piece") == .named("crunchyroll one piece"))
        #expect(OpenRequest.parse("Please open the YouTube website.") == .named("youtube"))
        #expect(OpenRequest.parse("launch Spotify") == .named("spotify"))
    }

    @Test func somethingOnTheScreenIsNotOpenedByName() {
        for line in ["open this email", "open it", "open my calendar", "open the draft", "write a reply"] {
            #expect(OpenRequest.parse(line) == nil)
        }
    }

    @Test func theSearchOpensTheFirstResult() {
        #expect(OpenRequest.firstResult(for: "one piece")?.absoluteString == "https://duckduckgo.com/?q=%5Cone%20piece")
    }
}
