import Foundation

/// What `KeyWatch` needs from the system: the permission, and a keyboard listener it can make and drop.
public protocol KeyWatchPlatform: AnyObject {
    /// Whether the user has granted Input Monitoring.
    var hasPermission: Bool { get }
    /// Makes the keyboard listener. `false` when macOS refuses to make one.
    func makeTap() -> Bool
    /// Drops the keyboard listener.
    func removeTap()
    /// Asks macOS for the permission (it shows its prompt and lists the app).
    func requestPermission()
}

/// When to make, replace and wait for the keyboard listener.
///
/// This is the part that broke more than once, so it lives here where tests can reach it. The rule
/// that matters: a listener made **before** Input Monitoring was granted is accepted by macOS but never
/// receives modifier keys, even after the grant. It has to be made again as soon as the permission shows.
public final class KeyWatch {
    private weak var platform: KeyWatchPlatform?
    private(set) public var tapExists = false
    private(set) public var tapHadPermission = false
    private(set) public var asked = false

    public init(platform: KeyWatchPlatform) {
        self.platform = platform
    }

    /// Whether the keyboard is really being watched: a listener made with the permission in place.
    public var isActive: Bool { tapExists && tapHadPermission && (platform?.hasPermission ?? false) }

    /// Whether the caller should call `poll()` every couple of seconds.
    public var needsPolling: Bool { !(tapExists && tapHadPermission) }

    /// Makes the listener, and asks for the permission once if it is not there yet.
    public func start() {
        guard !tapExists, let platform else { return }
        make(platform)
        if needsPolling, !asked {
            asked = true
            platform.requestPermission()
        }
    }

    /// Checks again: replaces a listener made without the permission once it is granted.
    public func poll() {
        guard let platform else { return }
        if tapExists, !tapHadPermission {
            guard platform.hasPermission else { return }
            platform.removeTap()
            tapExists = false
        }
        if !tapExists { make(platform) }
    }

    /// Drops the listener.
    public func stop() {
        platform?.removeTap()
        tapExists = false
        tapHadPermission = false
    }

    private func make(_ platform: KeyWatchPlatform) {
        guard platform.makeTap() else { return }
        tapExists = true
        tapHadPermission = platform.hasPermission
    }
}
