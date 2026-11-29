import AppKit
import SiaCore

/// Fetches an app's logo from Brandfetch once and keeps it on this Mac (`~/Library/Caches`), so the next
/// time nothing is asked. Never throws: no client ID, no network or no such brand all mean "no logo", and
/// the card draws its own tile.
actor LogoStore {
    static let shared = LogoStore()

    /// The client ID: set by the environment, the app's settings or its Info.plist (Brandfetch issues it free).
    nonisolated static var clientID: String {
        ProcessInfo.processInfo.environment["SIA_BRANDFETCH_CLIENT_ID"]
            ?? UserDefaults.standard.string(forKey: "brandfetchClientID")
            ?? (Bundle.main.object(forInfoDictionaryKey: "SiaBrandfetchClientID") as? String)
            ?? ""
    }

    private var memory: [String: Data] = [:]
    private var missing: Set<String> = []
    private let folder: URL = {
        let base = FileManager.default.urls(for: .cachesDirectory, in: .userDomainMask)[0]
        return base.appendingPathComponent("ai.telekinesis.sia/logos", isDirectory: true)
    }()

    func image(forApp id: String) async -> Data? {
        guard let domain = BrandLogos.domain(forApp: id), !missing.contains(domain) else { return nil }
        if let known = memory[domain] { return known }
        let file = folder.appendingPathComponent("\(domain).png")
        if let data = try? Data(contentsOf: file), NSImage(data: data) != nil {
            memory[domain] = data
            return data
        }
        guard let url = BrandLogos.url(domain: domain, clientID: Self.clientID) else { return nil }
        do {
            let (data, response) = try await URLSession.shared.data(from: url)
            guard (response as? HTTPURLResponse)?.statusCode == 200, NSImage(data: data) != nil else {
                missing.insert(domain)
                FileLog.shared.info("logo: none for \(domain)")
                return nil
            }
            try? FileManager.default.createDirectory(at: folder, withIntermediateDirectories: true)
            try? data.write(to: file)
            memory[domain] = data
            return data
        } catch {
            FileLog.shared.info("logo: could not fetch \(domain): \(error.localizedDescription)")
            return nil
        }
    }
}
