import Testing
@testable import SiaCore

private final class FakeSystem: KeyWatchPlatform {
    var hasPermission = false
    var refuseTaps = false
    var made = 0
    var removed = 0
    var requests = 0
    func makeTap() -> Bool {
        if refuseTaps { return false }
        made += 1
        return true
    }
    func removeTap() { removed += 1 }
    func requestPermission() { requests += 1 }
}

@Suite("KeyWatch")
struct KeyWatchTests {
    @Test func withThePermissionItWatchesAtOnceAndNeverAsks() {
        let system = FakeSystem()
        system.hasPermission = true
        let watch = KeyWatch(platform: system)
        watch.start()
        #expect(watch.isActive)
        #expect(!watch.needsPolling)
        #expect(system.requests == 0)
    }

    @Test func aListenerMadeBeforeTheGrantIsNotActiveAndAsksOnce() {
        let system = FakeSystem()
        let watch = KeyWatch(platform: system)
        watch.start()
        watch.start()
        #expect(!watch.isActive)
        #expect(watch.needsPolling)
        #expect(system.requests == 1)
    }

    @Test func itIsMadeAgainWhenThePermissionAppears() {
        let system = FakeSystem()
        let watch = KeyWatch(platform: system)
        watch.start()
        watch.poll()
        watch.poll()
        #expect(system.made == 1, "no new listener while the permission is missing")
        system.hasPermission = true
        watch.poll()
        #expect(system.removed == 1, "the dead listener is dropped")
        #expect(system.made == 2)
        #expect(watch.isActive)
        #expect(!watch.needsPolling)
    }

    @Test func afterwardsPollingChangesNothing() {
        let system = FakeSystem()
        let watch = KeyWatch(platform: system)
        watch.start()
        system.hasPermission = true
        watch.poll()
        watch.poll()
        watch.poll()
        #expect(system.made == 2)
        #expect(system.removed == 1)
    }

    @Test func whenMacOSRefusesTheListenerItKeepsTrying() {
        let system = FakeSystem()
        system.refuseTaps = true
        let watch = KeyWatch(platform: system)
        watch.start()
        #expect(!watch.tapExists)
        #expect(watch.needsPolling)
        #expect(system.requests == 1)
        system.refuseTaps = false
        system.hasPermission = true
        watch.poll()
        #expect(watch.isActive)
    }

    @Test func aTakenBackPermissionIsNotActive() {
        let system = FakeSystem()
        system.hasPermission = true
        let watch = KeyWatch(platform: system)
        watch.start()
        system.hasPermission = false
        #expect(!watch.isActive)
    }

    @Test func stopDropsTheListenerAndStartMakesOneAgain() {
        let system = FakeSystem()
        system.hasPermission = true
        let watch = KeyWatch(platform: system)
        watch.start()
        watch.stop()
        #expect(!watch.tapExists)
        watch.start()
        #expect(system.made == 2)
        #expect(watch.isActive)
    }
}
