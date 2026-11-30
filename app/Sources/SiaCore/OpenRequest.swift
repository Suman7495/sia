import Foundation

/// "open crunchyroll one piece", "go to github.com": a request to open something, read in code.
///
/// The model is not asked: it made up the address of a page it had never seen. A web address is
/// opened as it is, an app by name, and any other name is a search whose first result opens (the
/// search engine finds the page, nothing is guessed here).
public enum OpenRequest: Equatable, Sendable {
    /// A web address, opened in the default browser.
    case website(URL)
    /// A name: an installed app if there is one of that name, else the web page it names.
    case named(String)

    /// Words that start such a request.
    static let starts = ["open ", "go to ", "goto ", "launch ", "visit ", "start "]
    /// Words after the verb that mean the line is about something on the screen, not a thing to open.
    static let onScreen = ["this", "that", "it", "these", "those", "my ", "the email", "the mail", "the message", "the draft", "the file"]
    /// Filler dropped from the name ("open the YouTube website").
    static let filler = ["the ", "website ", "site ", "page ", "app ", "application "]
    static let trailing = [" website", " site", " page", " app", " application", " in my browser", " in the browser", " please"]

    /// What `line` asks to open, or `nil` if it asks for something else.
    public static func parse(_ line: String) -> OpenRequest? {
        var text = line.trimmingCharacters(in: .whitespacesAndNewlines).lowercased()
        while text.hasSuffix(".") || text.hasSuffix("!") { text.removeLast() }
        while let polite = ["please ", "can you ", "could you ", "hey "].first(where: text.hasPrefix) { text.removeFirst(polite.count) }
        guard let start = starts.first(where: text.hasPrefix) else { return nil }
        text.removeFirst(start.count)
        text = text.trimmingCharacters(in: .whitespaces)
        for word in onScreen where text == word.trimmingCharacters(in: .whitespaces) || text.hasPrefix(word) { return nil }
        var changed = true
        while changed {
            changed = false
            for word in filler where text.hasPrefix(word) { text.removeFirst(word.count); changed = true }
            for word in trailing where text.hasSuffix(word) { text.removeLast(word.count); changed = true }
        }
        text = text.trimmingCharacters(in: .whitespaces)
        guard !text.isEmpty, text.count < 80 else { return nil }
        if let url = address(text) { return .website(url) }
        return .named(text)
    }

    /// A web address written as one word with a dot ("github.com/x"), with or without the scheme.
    private static func address(_ text: String) -> URL? {
        guard !text.contains(" ") else { return nil }
        let full = text.hasPrefix("http://") || text.hasPrefix("https://") ? text : "https://" + text
        guard let url = URL(string: full), let host = url.host, host.contains("."),
            url.scheme == "https" || url.scheme == "http",
            host.split(separator: ".").last.map({ $0.count >= 2 && $0.allSatisfy(\.isLetter) }) == true
        else { return nil }
        return url
    }

    /// The address that opens the first result of a search for `name` (DuckDuckGo's "\" prefix).
    public static func firstResult(for name: String) -> URL? {
        var parts = URLComponents(string: "https://duckduckgo.com/")
        parts?.queryItems = [URLQueryItem(name: "q", value: "\\" + name)]
        return parts?.url
    }
}
