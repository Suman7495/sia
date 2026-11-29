import Testing

@testable import SiaCore

@Suite struct BrandLogosTests {
    @Test func knownAppsHaveTheirDomain() {
        #expect(BrandLogos.domain(forApp: "notion") == "notion.so")
        #expect(BrandLogos.domain(forApp: "microsoft-365-outlook-drafts") == "outlook.com")
        #expect(BrandLogos.domain(forApp: "microsoft-365-teams") == "teams.microsoft.com")
        #expect(BrandLogos.domain(forApp: "my-own-thing") == nil)
    }

    @Test func theAddressNeedsAClientIDAndAPlainDomain() {
        #expect(BrandLogos.url(domain: "notion.so", clientID: "") == nil)
        #expect(BrandLogos.url(domain: "notion.so/../x", clientID: "abc") == nil)
        #expect(BrandLogos.url(domain: "notion.so", clientID: "ab c") == nil)
        let url = BrandLogos.url(domain: "notion.so", clientID: "abc123")
        #expect(url?.host == "cdn.brandfetch.io" && url?.absoluteString.contains("notion.so") == true)
    }
}
