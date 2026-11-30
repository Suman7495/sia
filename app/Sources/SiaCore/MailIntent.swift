import Foundation

/// Reads what a line typed in a mail app asks for: a **new** email, or an answer to the one that is open.
public enum MailIntent {
    /// Words that make a line an answer to the open email, whatever else it says.
    private static let answers = ["reply", "respond", "answer", "get back to", "decline", "accept"]

    /// "write a new email to Anna ...", "draft an email to ...", "email Anna that ...", "compose a mail for ...".
    private static let newEmail = try! NSRegularExpression(  // swiftlint:disable:this force_try
        pattern: #"""
        ^\s*(?:please\s+|can you\s+|could you\s+)?(?:
            (?:write|draft|compose|create|prepare|start|make|send)\s+(?:me\s+)?(?:a\s+|an\s+|another\s+|the\s+)?(?:new\s+|fresh\s+|short\s+|quick\s+)*(?:e-?mail|mail|message)\b
          | (?:new|another)\s+(?:e-?mail|mail)\b
          | e-?mail\s+\S+
          )
        """#, options: [.allowCommentsAndWhitespace, .caseInsensitive])

    /// Whether `line` asks for a new email (and not for an answer to the one that is open).
    public static func isNewEmail(_ line: String) -> Bool {
        let text = line.trimmingCharacters(in: .whitespacesAndNewlines)
        let lower = text.lowercased()
        guard !text.isEmpty, !answers.contains(where: { lower.contains($0) }) else { return false }
        let range = NSRange(text.startIndex..., in: text)
        return newEmail.firstMatch(in: text, range: range) != nil
    }
}
