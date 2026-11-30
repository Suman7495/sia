import Foundation

/// A button offered under an answer, or above the input when something is selected: one tap sends
/// its message. Made in code, from what is there: no model request, so no seconds of waiting.
public struct Suggestion: Equatable, Sendable, Identifiable {
    public var id: String { label }
    public let label: String
    public let message: String
    /// Pressing it writes into the text field the user is in (a translation, a shorter draft), instead
    /// of answering in the bar.
    public let writes: Bool
    /// Not a message but something the bar does itself: take the user to an app, or open a result.
    public let action: Action?

    public enum Action: Equatable, Sendable {
        case goToApp, openLink
        /// Puts its text in the input line for the user to finish, instead of sending it.
        case prefill
    }

    public init(label: String, message: String, writes: Bool = false, action: Action? = nil) {
        self.label = label
        self.message = message
        self.writes = writes
        self.action = action
    }
}

/// What the bar found in the text field the user is in, in numbers only.
public struct FieldState: Equatable, Sendable {
    public let hasField: Bool
    public let hasDraft: Bool
    public let hasSelection: Bool

    public static let none = FieldState(hasField: false, hasDraft: false, hasSelection: false)

    public init(hasField: Bool, hasDraft: Bool, hasSelection: Bool) {
        self.hasField = hasField
        self.hasDraft = hasDraft
        self.hasSelection = hasSelection
    }
}

public enum Suggestions {
    /// What to offer.
    ///
    /// - Parameters:
    ///   - hasScreenText: The user has text selected or a page open: offer to explain, summarise or
    ///     translate it.
    ///   - lastAnswer: Sia's last answer, if there is one to follow up: shorten it, make it simpler,
    ///     go on, translate it.
    ///   - language: The language "Translate" translates into: the Mac's own.
    public static func make(hasScreenText: Bool, lastAnswer: String?, language: String = systemLanguage) -> [Suggestion] {
        if let answer = lastAnswer?.trimmingCharacters(in: .whitespacesAndNewlines), !answer.isEmpty {
            var offered = [Suggestion(label: "Tell me more", message: "Tell me more.")]
            if answer.count > 280 { offered.append(Suggestion(label: "Shorter", message: "Make that shorter.")) }
            offered.append(Suggestion(label: "Simpler", message: "Explain that in simpler terms."))
            offered.append(Suggestion(label: "Translate", message: "Translate that into \(language)."))
            return offered
        }
        guard hasScreenText else { return [] }
        return [
            Suggestion(label: "Explain", message: "Explain this."),
            Suggestion(label: "Summarize", message: "Summarize this."),
            Suggestion(label: "Translate", message: "Translate this into \(language)."),
        ]
    }

    /// What to offer for an email or a chat in front of the user: handle what they are reading, or answer
    /// it. The reply is written into the field when there is one (else put on the clipboard).
    ///
    /// - Parameters:
    ///   - situation: Where the bar opened.
    ///   - readsEmail: The window shows one email, not a folder listing.
    ///   - language: The Mac's language, which "Translate" goes into.
    public static func forSituation(_ situation: Situation, readsEmail: Bool, language: String = systemLanguage) -> [Suggestion] {
        switch situation {
        case .email:
            var offered: [Suggestion] = []
            if readsEmail {
                offered.append(Suggestion(label: "Summarize", message: "Summarize this email."))
                offered.append(Suggestion(label: "Translate", message: "Translate this email into \(language)."))
            }
            offered.append(Suggestion(label: "Draft a reply", message: "Write a reply.", writes: true))
            offered.append(Suggestion(label: "New email", message: "Write a new email to ", action: .prefill))
            return offered
        case .chat:
            return [
                Suggestion(label: "Write a reply", message: "Write a reply.", writes: true),
                Suggestion(label: "Summarize", message: "Summarize this conversation."),
                Suggestion(label: "Translate", message: "Translate this conversation into \(language)."),
            ]
        case .other:
            return []
        }
    }

    /// What to offer in a text field: translate it, shorten it, fix it: each is written into the field,
    /// where the user is already (an email, a message). An empty field offers a reply.
    ///
    /// - Parameters:
    ///   - field: What was found in the field.
    ///   - language: The Mac's language, which "Translate" goes into; English is offered too.
    public static func forField(_ field: FieldState, language: String = systemLanguage) -> [Suggestion] {
        guard field.hasField else { return [] }
        guard field.hasDraft || field.hasSelection else {
            return [Suggestion(label: "Write a reply", message: "Write a reply.", writes: true)]
        }
        var offered = [Suggestion(label: "Translate to \(language)", message: "Translate this into \(language).", writes: true)]
        if language != "English" {
            offered.append(Suggestion(label: "Translate to English", message: "Translate this into English.", writes: true))
        }
        offered.append(Suggestion(label: "Shorter", message: "Make it shorter.", writes: true))
        offered.append(Suggestion(label: "More formal", message: "Make it more formal.", writes: true))
        offered.append(Suggestion(label: "Fix grammar", message: "Fix the grammar and spelling.", writes: true))
        return offered
    }

    /// The Mac's language by its English name, such as "German".
    public static var systemLanguage: String {
        let code = Locale.current.language.languageCode?.identifier ?? "en"
        return Locale(identifier: "en").localizedString(forLanguageCode: code) ?? "English"
    }
}
