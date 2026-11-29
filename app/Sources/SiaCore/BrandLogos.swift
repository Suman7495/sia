import Foundation

/// Where an app's real logo comes from: Brandfetch's logo API, asked for by the app's domain.
///
/// Only a domain such as `notion.so` is sent, never anything about the user. Each logo is fetched once and
/// kept on this Mac, so after that no request is made. Without a client ID (Brandfetch gives one free) or
/// when the request fails, the app shows the drawn tile instead.
public enum BrandLogos {
    /// The domain whose logo stands for an app, by the app's id (a preset id, or the name of an added app).
    private static let domains: [(prefix: String, domain: String)] = [
        ("microsoft-365-outlook", "outlook.com"),
        ("microsoft-365-drafts", "outlook.com"),
        ("microsoft-365-files", "onedrive.com"),
        ("microsoft-365-teams", "teams.microsoft.com"),
        ("microsoft-365-excel", "microsoft.com"),
        ("microsoft-365", "microsoft.com"),
        ("notion", "notion.so"),
        ("hubspot", "hubspot.com"),
        ("slack", "slack.com"),
        ("github", "github.com"),
        ("linear", "linear.app"),
        ("gmail", "gmail.com"),
        ("google", "google.com"),
    ]

    public static func domain(forApp id: String) -> String? {
        let key = id.lowercased()
        return domains.first { key == $0.prefix || key.hasPrefix($0.prefix) }?.domain
    }

    /// The address of the icon for `domain`, or `nil` when there is no client ID or the domain looks wrong.
    public static func url(domain: String, clientID: String, pixels: Int = 128) -> URL? {
        let id = clientID.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !id.isEmpty, domain.range(of: #"^[a-z0-9]([a-z0-9.-]*[a-z0-9])?\.[a-z]{2,}$"#, options: .regularExpression) != nil,
            id.range(of: #"^[A-Za-z0-9_-]+$"#, options: .regularExpression) != nil
        else { return nil }
        return URL(string: "https://cdn.brandfetch.io/\(domain)/w/\(pixels)/h/\(pixels)/fallback/404/type/icon?c=\(id)")
    }
}
