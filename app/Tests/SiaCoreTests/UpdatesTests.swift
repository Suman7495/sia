import Foundation
import Testing

@testable import SiaCore

private func response(_ status: Int) -> URLResponse {
    HTTPURLResponse(url: URL(string: "https://api.github.com")!, statusCode: status, httpVersion: nil, headerFields: nil)!
}

private func checker(status: Int = 200, body: String = #"{"tag_name": "v0.2.0"}"#) -> UpdateChecker {
    UpdateChecker { _ in (Data(body.utf8), response(status)) }
}

@Suite("AppVersion")
struct AppVersionTests {
    @Test(arguments: [("0.1.1", "0.1.1"), ("v0.1.1", "0.1.1"), (" v2.0 \n", "2.0"), ("10", "10")])
    func readsVersions(text: String, shown: String) throws {
        #expect(try #require(AppVersion(text)).description == shown)
    }

    @Test(arguments: ["", "main", "v", "1.x", "1..2", "-1.0", "1.0-beta", "latest"])
    func rejectsWhatIsNotAVersion(text: String) {
        #expect(AppVersion(text) == nil)
    }

    @Test func numbersCompareAsNumbersNotText() throws {
        #expect(try #require(AppVersion("0.9.0")) < #require(AppVersion("0.10.0")))
        #expect(try #require(AppVersion("0.1.1")) < #require(AppVersion("0.1.2")))
        #expect(try #require(AppVersion("0.1.9")) < #require(AppVersion("1.0.0")))
    }

    @Test func missingPartsCountAsZero() throws {
        #expect(try #require(AppVersion("1.0")) == #require(AppVersion("1.0.0")))
        #expect(try #require(AppVersion("1")) < #require(AppVersion("1.0.1")))
    }

    @Test func theTagHasAV() throws {
        #expect(try #require(AppVersion("0.1.1")).tag == "v0.1.1")
    }
}

@Suite("UpdateChecker")
struct UpdateCheckerTests {
    private let current = AppVersion("0.1.1")!

    @Test func aNewerReleaseIsAvailable() async throws {
        #expect(try await checker().check(current: current) == .available(AppVersion("0.2.0")!))
    }

    @Test func theSameReleaseIsUpToDate() async throws {
        let same = checker(body: #"{"tag_name": "v0.1.1"}"#)
        #expect(try await same.check(current: current) == .upToDate(current))
    }

    @Test func anOlderReleaseIsUpToDateToo() async throws {
        let older = checker(body: #"{"tag_name": "v0.1.0"}"#)
        #expect(try await older.check(current: current) == .upToDate(current))
    }

    @Test func asksGitHubForTheLatestReleaseOfTheRepository() async throws {
        let seen = Box<URLRequest>()
        let checker = UpdateChecker(settings: UpdateSettings(repository: "me/thing")) { request in
            seen.value = request
            return (Data(#"{"tag_name": "v1.0.0"}"#.utf8), response(200))
        }
        _ = try await checker.latest()
        #expect(seen.value?.url?.absoluteString == "https://api.github.com/repos/me/thing/releases/latest")
        #expect(seen.value?.value(forHTTPHeaderField: "Accept") == "application/vnd.github+json")
    }

    @Test(arguments: [
        (404, UpdateError.noReleases), (403, .rateLimited), (429, .rateLimited), (500, .unexpectedStatus(500)),
    ])
    func statusCodesBecomeErrors(status: Int, expected: UpdateError) async {
        await #expect(throws: expected) { try await checker(status: status).latest() }
    }

    @Test(arguments: ["not json", "[]", "{}", #"{"tag_name": 3}"#, #"{"tag_name": "nightly"}"#])
    func anUnreadableAnswerIsReported(body: String) async {
        await #expect(throws: UpdateError.unreadable) { try await checker(body: body).latest() }
    }

    @Test func aNetworkFailureSaysWhy() async {
        let offline = UpdateChecker { _ in throw URLError(.notConnectedToInternet) }
        await #expect(throws: (any Error).self) { try await offline.latest() }
        do { _ = try await offline.latest() } catch let error as UpdateError {
            guard case .network = error else { Issue.record("expected .network, got \(error)"); return }
            #expect(error.errorDescription?.hasPrefix("Could not reach GitHub") == true)
        } catch { Issue.record("unexpected \(error)") }
    }
}

@Suite("UpdateInstaller")
struct UpdateInstallerTests {
    private let settings = UpdateSettings(
        siaCommand: "/tmp/sia bin/sia", uvCommand: "/tmp/sia bin/uv",
        logFile: URL(fileURLWithPath: "/tmp/sia logs/update.log"))

    @Test func runsTheInstalledCommandDetached() throws {
        let launched = Box<(String, [String])>()
        try UpdateInstaller(settings: settings) { launched.value = ($0, $1) }.start()

        let (executable, arguments) = try #require(launched.value)
        #expect(executable == "/usr/bin/nohup")
        #expect(arguments.prefix(2) == ["/bin/sh", "-c"])
        #expect(arguments[2].contains("('/tmp/sia bin/sia' update)"))
        #expect(arguments[2].hasSuffix("&"))
    }

    @Test func nothingIsDownloadedAndRunFromTheApp() throws {
        // The release is authenticated by the command (a signed manifest), never piped into a shell here.
        let update = UpdateInstaller(settings: settings) { _, _ in }.script()
        let remove = UpdateInstaller(settings: settings) { _, _ in }.uninstallScript()
        for script in [update, remove] {
            #expect(!script.contains("curl"))
            #expect(!script.contains("http"))
            #expect(!script.contains("| sh"))
        }
    }

    @Test func uninstallingRunsTheCommandsOwnCleanupThenRemovesIt() throws {
        let launched = Box<(String, [String])>()
        try UpdateInstaller(settings: settings) { launched.value = ($0, $1) }.uninstall()

        let (executable, arguments) = try #require(launched.value)
        #expect(executable == "/usr/bin/nohup")
        #expect(arguments[2].contains("'/tmp/sia bin/sia' uninstall; '/tmp/sia bin/uv' tool uninstall sia"))
        #expect(arguments[2].hasSuffix("&"))
    }

    @Test func theOutputGoesToAQuotedLogFile() {
        let script = UpdateInstaller(settings: settings) { _, _ in }.script()
        #expect(script.contains("> '/tmp/sia logs/update.log' 2>&1"))
        #expect(script.contains("mkdir -p '/tmp/sia logs'"))
    }

    @Test func quotesAreEscapedSoTheyCannotEndTheQuoting() {
        #expect(UpdateInstaller.quoted("it's") == #"'it'\''s'"#)
    }

    @Test func aLaunchFailureIsReported() {
        struct Boom: Error {}
        #expect(throws: UpdateError.self) {
            try UpdateInstaller(settings: settings) { _, _ in throw Boom() }.start()
        }
    }

    @Test func theScriptReallyRunsTheCommandWithUpdateInAPathWithASpace() throws {
        let root = FileManager.default.temporaryDirectory.appendingPathComponent("sia update \(UUID().uuidString)")
        try FileManager.default.createDirectory(at: root, withIntermediateDirectories: true)
        let marker = root.appendingPathComponent("ran.txt")
        let command = root.appendingPathComponent("sia")
        try "#!/bin/sh\necho \"args=$*\" > '\(marker.path)'\n".write(to: command, atomically: true, encoding: .utf8)
        try FileManager.default.setAttributes([.posixPermissions: 0o755], ofItemAtPath: command.path)
        let real = UpdateSettings(siaCommand: command.path, logFile: root.appendingPathComponent("logs/update.log"))

        try UpdateInstaller(settings: real).start()

        for _ in 0..<100 where ((try? String(contentsOf: marker, encoding: .utf8)) ?? "").isEmpty {
            Thread.sleep(forTimeInterval: 0.05)
        }
        let got = (try? String(contentsOf: marker, encoding: .utf8)) ?? "nil"
        #expect(got == "args=update\n", "got: \(got)")
        try? FileManager.default.removeItem(at: root)
    }

    @Test func theRealLauncherStartsAProcess() throws {
        let marker = FileManager.default.temporaryDirectory.appendingPathComponent("sia-launch-\(UUID().uuidString)")
        try UpdateInstaller.launchProcess("/usr/bin/touch", [marker.path])
        for _ in 0..<50 where !FileManager.default.fileExists(atPath: marker.path) { Thread.sleep(forTimeInterval: 0.05) }
        #expect(FileManager.default.fileExists(atPath: marker.path))
        try? FileManager.default.removeItem(at: marker)
    }
}

/// Lets a test closure hand a value back.
private final class Box<Value>: @unchecked Sendable {
    var value: Value?
}
