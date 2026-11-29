import Foundation

/// What the user is doing where the bar opened, worked out in code from the app, the page address and
/// the window title: no model request, so the right buttons are there the moment the bar opens.
public enum Situation: Equatable, Sendable {
    /// In a mail app or webmail: probably reading or answering an email.
    case email
    /// In a chat or messaging app (Slack, Teams, WhatsApp...).
    case chat
    case other
}

public enum SituationDetector {
    private static let mailBundles: Set<String> = [
        "com.microsoft.Outlook", "com.apple.mail", "com.readdle.smartemail-Mac", "com.superhuman.electron",
        "com.freron.MailMate", "com.airmailapp.airmail2", "it.bloop.airmail2", "com.google.Gmail",
        "ch.protonmail.desktop", "com.tutanota.desktop",
    ]
    private static let mailHosts: [String] = [
        "mail.google.com", "outlook.office.com", "outlook.office365.com", "outlook.live.com",
        "mail.yahoo.com", "mail.proton.me", "app.hey.com", "mail.superhuman.com", "mail.zoho.com",
    ]
    private static let chatBundles: Set<String> = [
        "com.tinyspeck.slackmacgap", "com.microsoft.teams2", "com.microsoft.teams", "com.hnc.Discord",
        "net.whatsapp.WhatsApp", "desktop.WhatsApp", "ru.keepcoder.Telegram", "org.telegram.desktop",
        "com.apple.MobileSMS", "org.whispersystems.signal-desktop", "com.facebook.archon", "com.skype.skype",
    ]
    private static let chatHosts: [String] = [
        "app.slack.com", "teams.microsoft.com", "teams.live.com", "web.whatsapp.com", "discord.com",
        "web.telegram.org", "messenger.com", "chat.google.com", "mail.google.com/chat",
    ]
    /// Pages of a site that are chats, not the site itself (LinkedIn messaging, X direct messages).
    private static let chatPaths: [(host: String, path: String)] = [
        ("linkedin.com", "/messaging"), ("x.com", "/messages"), ("twitter.com", "/messages"),
        ("instagram.com", "/direct"), ("facebook.com", "/messages"),
    ]
    /// Window titles of a mailbox listing rather than of one email (the user has not opened one).
    private static let listTitles: [String] = [
        "inbox", "posteingang", "sent", "gesendet", "drafts", "entw\u{fc}rfe", "starred", "spam", "trash", "archive",
        "search", "suche",
    ]

    public static func detect(_ context: ScreenContext) -> Situation {
        let host = host(of: context.address)
        let path = context.address.lowercased()
        if chatBundles.contains(context.bundle) { return .chat }
        if mailBundles.contains(context.bundle) { return .email }
        if chatHosts.contains(where: { host.hasSuffix($0) }) { return .chat }
        if chatPaths.contains(where: { host.hasSuffix($0.host) && path.contains($0.path) }) { return .chat }
        if mailHosts.contains(where: { host.hasSuffix($0) }) { return .email }
        return .other
    }

    /// Whether an email is probably open. A mail app shows the open message beside the list, under a window
    /// title that names the folder, so there it is assumed; in a web mail, where the title names the
    /// subject only for an open message, the title decides.
    public static func readsEmail(_ context: ScreenContext) -> Bool {
        if mailBundles.contains(context.bundle) { return true }
        let host = host(of: context.address)
        if ["outlook.office.com", "outlook.office365.com", "outlook.live.com"].contains(where: { host.hasSuffix($0) }) {
            return true
        }
        return showsOneEmail(context) || !context.selection.isEmpty
    }

    /// Whether the window shows one email (its subject as the title) and not just a folder.
    public static func showsOneEmail(_ context: ScreenContext) -> Bool {
        let title = context.window.lowercased().trimmingCharacters(in: .whitespaces)
        guard !title.isEmpty else { return false }
        return !listTitles.contains { title.hasPrefix($0) }
    }

    private static func host(of address: String) -> String {
        if let host = URL(string: address)?.host?.lowercased() { return host }
        return ""
    }
}
