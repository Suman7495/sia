import Foundation

/// A reply window holds more than what the user wrote: below their text sits the email they answer.
/// Counting that quote as the user's draft made Sia "edit" it, and replace the whole reply with a rewrite
/// of the old email. This splits a field's text into what the user wrote and the quote under it.
public enum QuotedText {
    /// Lines that start the quoted email (English and German, as Outlook, Gmail and Mail write them).
    private static let markers: [String] = [
        #"^-{2,}\s*(original message|urspr\u{fc}ngliche nachricht|forwarded message)"#,
        #"^_{5,}\s*$"#,
        #"^(from|von|de|da|desde)\s*:\s*\S"#,
        #"^(sent|gesendet|date|datum|envoy\u{e9}|enviado)\s*:\s*\S"#,
        #"^on .{5,200} wrote:\s*$"#,
        #"^am .{5,200} schrieb .{0,100}:\s*$"#,
        #"^le .{5,200} a \u{e9}crit\s*:\s*$"#,
        #"^>"#,
    ]

    /// What the user wrote (before the first quote line, trimmed) and the quote with everything after it.
    ///
    /// A signature the mail app inserted counts as the user's text; only a line that starts the quote ends it.
    public static func split(_ text: String) -> (draft: String, quote: String) {
        let lines = text.components(separatedBy: .newlines)
        var offset = 0
        for line in lines {
            let trimmed = line.trimmingCharacters(in: .whitespaces)
            if markers.contains(where: { trimmed.range(of: $0, options: [.regularExpression, .caseInsensitive]) != nil }) {
                let start = text.index(text.startIndex, offsetBy: offset)
                return (String(text[..<start]).trimmingCharacters(in: .whitespacesAndNewlines), String(text[start...]))
            }
            offset += line.count + 1
        }
        return (text.trimmingCharacters(in: .whitespacesAndNewlines), "")
    }
}
