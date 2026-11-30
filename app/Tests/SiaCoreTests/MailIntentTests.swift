import Testing

@testable import SiaCore

@Suite struct MailIntentTests {
    @Test(arguments: [
        "Write a new email to Anna about the demo",
        "draft an email to lee@x.org: we move to Friday",
        "compose a mail for the team",
        "email Anna that the visit is on Tuesday",
        "please write me a short email to Bo",
        "new email to Carl",
        "Create another email to the investors",
    ])
    func newEmails(_ line: String) { #expect(MailIntent.isNewEmail(line)) }

    @Test(arguments: [
        "Write a reply",
        "reply to this email and say yes",
        "say yes to Tuesday",
        "decline politely",
        "Summarize this email",
        "respond to Anna's email",
        "draft a reply to the email",
        "",
    ])
    func notNewEmails(_ line: String) { #expect(!MailIntent.isNewEmail(line)) }
}
