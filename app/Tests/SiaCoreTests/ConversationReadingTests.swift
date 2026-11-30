import Foundation
import Testing

@testable import SiaCore

@Suite("Reading a conversation and an email from an app's own structure")
struct ConversationReadingTests {
    private func text(_ value: String) -> AXNode { AXNode(role: "AXStaticText", value: value) }

    /// A Slack message the way the app lists it: a group titled "Sender: first words", a sender button, a
    /// time link, the text in pieces, and controls that are not words.
    private func slack(_ sender: String, _ time: String, _ pieces: [String], thread: Bool = false) -> AXNode {
        AXNode(
            role: "AXGroup", title: "\(sender): \(pieces.first ?? "")",
            children: [
                AXNode(role: "AXButton", title: sender),
                text("  "),
                AXNode(role: "AXLink", desc: time, children: [text("5:53 PM")]),
            ] + pieces.map(text) + [
                AXNode(role: "AXGroup", desc: "Reactions", children: [text("1")]),
                AXNode(role: "AXButton", title: "1 reply", children: [text("Unread"), text("6 days ago")]),
                AXNode(role: "AXGroup", desc: "Message actions", children: [text("noise")]),
            ])
    }

    private func date(_ label: String) -> AXNode {
        AXNode(role: "AXGroup", desc: "\(label) Press enter to select a date to jump to.")
    }

    private func window(main: [AXNode], thread: [AXNode] = []) -> AXNode {
        var kids = [
            AXNode(role: "AXOutline", desc: "Channels and direct messages", children: [text("Threads"), text("Huddles")]),
            AXNode(
                role: "AXList", subrole: "AXContentList", desc: "Anna Weber (direct message, active)", children: main),
            AXNode(role: "AXTextArea", desc: "Message to Anna Weber"),
        ]
        if !thread.isEmpty {
            kids.append(AXNode(role: "AXList", subrole: "AXContentList", desc: "Thread with anna (1 reply)", children: thread))
        }
        return AXNode(role: "AXWindow", children: [AXNode(role: "AXGroup", children: kids)])
    }

    @Test func readsTheConversationOldestFirstWithoutControlsOrSidebar() throws {
        let tree = window(main: [
            date("Monday, 23 November"),
            slack("Anna Weber", "23 Nov at 5:53:09 PM", ["Hi Suman,", "can you send the deck?"]),
            slack("Suman Pal", "23 Nov at 6:01:00 PM", ["Sure, ", "tonight."]),
            date("Wednesday, 25 November"),
            slack("Anna Weber", "25 Nov at 2:50:48 PM", ["Any news on the deck?"]),
        ])
        let chat = try #require(ChatParser.parse(tree, app: "Slack"))
        #expect(chat.conversation == "Anna Weber (direct message)")
        #expect(chat.messages.map(\.sender) == ["Anna Weber", "Suman Pal", "Anna Weber"])
        #expect(chat.messages[0].text == "Hi Suman, can you send the deck?")
        #expect(chat.messages[1].text == "Sure, tonight.")
        #expect(chat.messages[0].time == "23 Nov at 5:53:09 PM")
        let text = chat.text()
        #expect(text.contains("Any news on the deck?"))
        #expect(!text.contains("noise"))
        #expect(!text.contains("Huddles"))
        #expect(text.hasSuffix("The newest message there is from Anna Weber."))
        #expect(text.contains("Suman Pal [the user] (23 Nov at 6:01:00 PM): Sure, tonight."))
        #expect(chat.counterpart == "Anna Weber")
        #expect(chat.target == .main)
    }

    @Test func anOpenThreadIsTheTargetOfTheReply() throws {
        let tree = window(
            main: [slack("Anna Weber", "23 Nov at 5:53:09 PM", ["Main message"])],
            thread: [
                slack("Suman Pal", "25 Nov at 9:42:42 AM. Open in channel", ["Sent it"]),
                slack("Anna Weber", "25 Nov at 11:32:36 AM. Open in channel", ["Great, thanks!"]),
            ])
        let chat = try #require(ChatParser.parse(tree, app: "Slack"))
        #expect(chat.target == .thread)
        #expect(chat.thread.count == 2)
        #expect(chat.thread[1].time == "25 Nov at 11:32:36 AM")
        #expect(chat.text().contains("A reply goes to the thread."))
    }

    @Test func nothingIsReadFromAWindowWithoutMessages() {
        #expect(ChatParser.parse(AXNode(role: "AXWindow", children: [text("hello")]), app: "Teams") == nil)
        #expect(ChatParser.parse(window(main: []), app: "Slack") == nil)
    }

    @Test func aLongConversationKeepsTheNewestEnd() throws {
        let many = (1...30).map { slack("Anna Weber", "t", ["Message number \($0) " + String(repeating: "x", count: 100)]) }
        let chat = try #require(ChatParser.parse(window(main: many), app: "Slack"))
        let text = chat.text(limit: 800)
        #expect(text.count <= 801)
        #expect(text.contains("Message number 30"))
        #expect(!text.contains("Message number 5 "))
    }

    // MARK: - Email

    private func outlook(body: [AXNode]) -> AXNode {
        AXNode(
            role: "AXWindow",
            children: [
                AXNode(role: "AXTable", desc: "Message List", children: [AXNode(role: "AXCell", desc: "Unread, Someone else, Other subject")]),
                AXNode(
                    role: "AXGroup", id: "HeaderMainContainer",
                    children: [
                        AXNode(role: "AXStaticText", value: "Invitation to the pitch"),
                        AXNode(role: "AXButton", id: "messageHeaderContextualControlsReplyButton", title: "Reply"),
                        AXNode(
                            role: "AXGroup", id: "messageHeaderFromContent",
                            value: "From: Baptiste G, b@bpifrance.fr, Presence Unknown"),
                        AXNode(role: "AXUnknown", id: "messageHeaderTimeStampContent", value: "Today at 11:43"),
                        AXNode(
                            role: "AXGroup", id: "messageHeaderRecipientsContent",
                            value: "Recipients: To: Suman Pal, s@x.ai, Available"),
                    ]),
                AXNode(
                    role: "AXScrollArea", id: "InfoBarContainer",
                    children: [text("To protect your privacy, some external images were not downloaded.")]),
                AXNode(role: "AXWebArea", desc: "Reading Pane", children: body),
            ])
    }

    @Test func readsTheOpenEmailCleanly() throws {
        let tree = outlook(body: [
            text("Dear Suman,"),
            text("EuroQuity is organizing"),
            AXNode(role: "AXLink", title: "x", children: [text("a robotics pitch session")]),
            text(", live online."),
            AXNode(role: "AXLink", desc: "https://tracking.example/click?x=1"),
            text("Best regards"),
        ])
        let email = try #require(MailParser.parse(tree))
        #expect(email.subject == "Invitation to the pitch")
        #expect(email.from == "Baptiste G, b@bpifrance.fr")
        #expect(email.to == "Suman Pal, s@x.ai")
        #expect(email.date == "Today at 11:43")
        #expect(email.body == "Dear Suman,\nEuroQuity is organizing a robotics pitch session, live online.\nBest regards")
        let text = email.text(limit: 5000)
        #expect(!text.contains("external images"))
        #expect(!text.contains("tracking.example"))
        #expect(!text.contains("Other subject"))
    }

    @Test func noHeaderNoEmail() {
        #expect(MailParser.parse(AXNode(role: "AXWindow", children: [text("Inbox")])) == nil)
    }

    // MARK: - Teams

    private func teamsMessage(_ sender: String, _ time: String, _ words: [AXNode], quote: Bool = false) -> [AXNode] {
        let body = AXNode(
            role: "AXGroup", subrole: "AXApplicationGroup", title: "x",
            children: [
                AXNode(role: "AXButton", title: "More message options"),
                AXNode(role: "AXGroup", children: words),
                AXNode(role: "AXToolbar", title: "Reaction summary", children: [text("1 Like")]),
            ])
        return [
            AXNode(role: "AXHeading", title: "first words... by \(sender)", children: [text("first words... by \(sender)")]),
            AXNode(
                role: "AXGroup",
                children: [AXNode(role: "AXGroup", subrole: "AXTimeGroup", desc: "\(time)."), body]),
        ]
    }

    @Test func readsATeamsChatWithTheUsersOwnNameFromTheSidebar() throws {
        var messages: [AXNode] = []
        messages += teamsMessage("Wendi Li", "22. November 2026 16:13", [text("Can you send the deck?")])
        messages += teamsMessage("Suman Pal", "22. November 2026 16:20", [text("Yes, tonight.")])
        messages += teamsMessage("Wendi Li", "22. November 2026 16:30", [text("Great, "), text("thanks!")])
        let tree = AXNode(
            role: "AXWindow", title: "Chat | Wendi Li | Telekinesis GmbH | me@x.ai",
            children: [
                AXNode(role: "AXOutline", children: [AXNode(role: "AXRow", title: "Chat Suman Pal (You)")]),
                AXNode(role: "AXGroup", desc: "Message List", children: [AXNode(role: "AXGroup", children: messages)]),
            ])
        let chat = try #require(ChatParser.parse(tree, app: "Microsoft Teams"))
        #expect(chat.conversation == "Wendi Li")
        #expect(chat.userName == "Suman Pal")
        #expect(chat.messages.map(\.sender) == ["Wendi Li", "Suman Pal", "Wendi Li"])
        #expect(chat.messages[2].text == "Great, thanks!")
        #expect(chat.messages[0].time == "22. November 2026 16:13")
        let text = chat.text()
        #expect(text.contains("Suman Pal [the user]"))
        #expect(!text.contains("1 Like"))
        #expect(text.hasSuffix("The newest message there is from Wendi Li."))
    }

    @Test func aQuotedTeamsMessageIsShownAsAQuote() throws {
        let quote = AXNode(
            role: "AXGroup", subrole: "AXApplicationGroup", title: "Begin quote, A",
            children: [text("Arjun"), text("22.11.26 15:56"), text("lol ya will fix")])
        let tree = AXNode(
            role: "AXWindow", title: "Chat | Arjun | x",
            children: [
                AXNode(
                    role: "AXGroup", desc: "Message List",
                    children: teamsMessage("Suman Pal", "22. November 2026 16:53", [quote, text("Did you see the colours?")]))
            ])
        let chat = try #require(ChatParser.parse(tree, app: "Microsoft Teams"))
        #expect(chat.messages[0].text == "> Arjun (22.11.26 15:56): lol ya will fix\nDid you see the colours?")
    }
}

@Suite struct EmailThreadTests {
    private let pane = """
        From:
        Wendi Li < wendi.li@telekinesis.ai
        >
        Date:
        Tuesday, November 24, 2026 at 10:45 AM
        To:
        Anne-Sophie < a@start2.group
        >
        Subject:
        Re: Accepted
        Hi Anne-Sophie,
        Thank you, we would be delighted.
        Best,
        Wendi
        From:
        Anne-Sophie < a@start2.group
        >
        Date:
        Monday, November 23, 2026
        To:
        Wendi Li < wendi.li@telekinesis.ai
        >
        Subject:
        Accepted
        Congratulations, you are in.
        """

    @Test func theOpenMessageIsSeparatedFromTheQuotedThread() {
        let (latest, earlier) = EmailView.splitThread(pane)
        #expect(latest == "Hi Anne-Sophie,\nThank you, we would be delighted.\nBest,\nWendi")
        #expect(earlier.hasPrefix("From:\nAnne-Sophie"))
        #expect(earlier.contains("Congratulations"))
    }

    @Test func anEmailWithoutAThreadIsAllLatest() {
        let (latest, earlier) = EmailView.splitThread("Hello,\nsee you at nine.")
        #expect(latest == "Hello,\nsee you at nine." && earlier.isEmpty)
    }

    @Test func aSelectionCountsOnlyInsideTheEmail() {
        let email = EmailView(subject: "Re: Accepted", from: "Wendi", body: "Hi Anne-Sophie,\nThank you, we would be delighted.")
        #expect(EmailView.contains(email, selection: "Thank you,   we would"))
        #expect(!EmailView.contains(email, selection: "Mariya Denysenko, HIS 2026 | Debrief call"))
    }
}
