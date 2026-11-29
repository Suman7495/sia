// swift-tools-version:5.9
import PackageDescription

let package = Package(
    name: "SiaApp",
    platforms: [.macOS(.v13)],
    products: [
        .executable(name: "SiaApp", targets: ["SiaApp"]),
        .executable(name: "SiaChatProbe", targets: ["SiaChatProbe"]),
    ],
    targets: [
        // Everything that does not need a screen: easy to unit-test.
        .target(name: "SiaCore"),
        // The menu-bar app: hotkey, floating chat box, settings.
        .executableTarget(name: "SiaApp", dependencies: ["SiaCore"]),
        // Streams one reply to the terminal, to check the client against a real server.
        .executableTarget(name: "SiaChatProbe", dependencies: ["SiaCore"]),
        .testTarget(name: "SiaCoreTests", dependencies: ["SiaCore"]),
    ]
)
