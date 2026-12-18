import Foundation

@main
struct UpdateTests {
    static func fixture(_ tag: String, draft: Bool = false, beta: Bool = false) throws -> Data {
        try JSONSerialization.data(withJSONObject: [
            "tag_name": tag, "draft": draft, "prerelease": beta,
            "html_url": "https://example.org/ignore",
            "body": "## 简体中文\n更新字幕预览\n## English\nSubtitle preview",
            "assets": [["name":"CutPilot.dmg","state":"uploaded","size":1234]]
        ])
    }

    @MainActor static func main() async throws {
        if CommandLine.arguments.contains("--live") {
            let release = try await UpdateFeed.fetch()
            print("Live GitHub release:", release?.version.display ?? "no public stable release (404)")
            return
        }
        precondition(InterfaceLanguage.resolve("system", system: "zh-Hant-TW") == .traditional)
        precondition(InterfaceLanguage.resolve("system", system: "zh_HK") == .traditional)
        precondition(InterfaceLanguage.resolve("system", system: "en-GB") == .english)
        precondition(InterfaceLanguage.resolve("zh-Hans", system: "en-GB") == .simplified)
        let home = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
        let settings = home.appendingPathComponent(".cutpilot/interface.json")
        try FileManager.default.createDirectory(at: settings.deletingLastPathComponent(), withIntermediateDirectories: true)
        defer { try? FileManager.default.removeItem(at: home) }
        for language in [InterfaceLanguage.traditional, .english, .simplified] {
            try JSONEncoder().encode(["language":language.rawValue]).write(to: settings, options: .atomic)
            precondition(InterfaceLanguage.load(home: home) == language)
        }
        print("PASS native language resolution and saved preferences")
        let current = AppVersion("2.2.2+223")!
        let newer = AppVersion("v2.10.0")!
        precondition(newer.newer(than: current))
        precondition(AppVersion("2.2.2+224")!.newer(than: current))
        for tag in ["2.2.1+999", "2.2.2", "v2.2.2+223", "2.2.2+222"] {
            precondition(!AppVersion(tag)!.newer(than: current))
        }
        print("PASS version and rebuild ordering")
        for bad in ["v2.3", "2.3.0-beta", "v2.3.0/../evil", "3.0.0+0", "2.0.0+", "2.0.0+1+1", "02.3.0", "3.0.-1", "2.3.0?url=x"] {
            precondition(AppVersion(bad) == nil)
        }
        print("PASS invalid and ambiguous tags")
        precondition(UpdateFeed.endpoint.absoluteString == "https://api.github.com/repos/simonzhang-film/CutPilot/releases/latest")
        let valid = try UpdateFeed.decode(fixture("v2.10.0"), status: 200)!
        precondition(valid.bytes == 1234 && valid.notes(english: true) == "Subtitle preview")
        precondition(valid.notes(english: false) == "更新字幕预览")
        precondition(valid.page.absoluteString == "https://github.com/simonzhang-film/CutPilot/releases/tag/v2.10.0")
        print("PASS bilingual notes, size and fixed release URL")
        for data in try [fixture("v3.0.0", draft: true), fixture("v3.0.0", beta: true),
                         fixture("v3.0.0-beta"), Data("{}".utf8), Data(count: 1_048_577)] {
            do { _ = try UpdateFeed.decode(data, status: 200); fatalError("invalid response accepted") }
            catch FeedError.invalid {}
        }
        print("PASS invalid, oversized, draft and beta releases")
        let empty = try UpdateFeed.decode(Data(), status: 404)
        precondition(empty == nil)
        for (code, expected) in [(429, FeedError.limited), (403, .limited), (503, .unavailable), (301, .unavailable), (302, .unavailable)] {
            do { _ = try UpdateFeed.decode(Data(), status: code); fatalError("bad HTTP status accepted") }
            catch { precondition(error as? FeedError == expected) }
        }
        print("PASS no public release, access limits, service outage and redirect")
        let suite = "test.cutpilot.\(UUID().uuidString)"
        let store = UserDefaults(suiteName: suite)!
        defer { store.removePersistentDomain(forName: suite) }
        let prefs = UpdatePreferences(storage: store)
        let now = Date(timeIntervalSince1970: 1000000)
        precondition(prefs.due(at: now))
        prefs.lastAttempt = now
        precondition(!prefs.due(at: now.addingTimeInterval(86399)))
        precondition(prefs.due(at: now.addingTimeInterval(86400)))
        precondition(prefs.due(at: now.addingTimeInterval(-1)))
        print("PASS 24-hour throttle and clock rollback")
        prefs.skipped = newer.id
        let reopened = UpdatePreferences(storage: UserDefaults(suiteName: suite)!)
        precondition(!reopened.shouldNotify(newer, installed: current))
        precondition(reopened.shouldNotify(AppVersion("v2.11.0")!, installed: current))
        prefs.automatic = false
        precondition(!reopened.due(at: now.addingTimeInterval(90000)))
        print("PASS skipped version, newer release and disabled automatic checks")
        var calls = 0
        let center = UpdateCenter(preferences: reopened, installed: current) {
            calls += 1
            return valid
        }
        center.check(manual: false)
        guard case .idle = center.status else { fatalError("unexpected automatic check") }
        center.check(manual: true)
        center.check(manual: true)
        for _ in 0..<100 {
            if case .release = center.status { break }
            try await Task.sleep(for: .milliseconds(5))
        }
        guard case .release(let result) = center.status else { fatalError("missing result") }
        precondition(calls == 1 && result.version == newer)
        center.skip(nil)
        center.setAutomatic(true)
        precondition(prefs.skipped == nil && prefs.automatic)
        print("PASS manual override, duplicate clicks and restore alerts")
        let offline = UpdateCenter(preferences: reopened, installed: current) { throw URLError(.notConnectedToInternet) }
        offline.check(manual: true)
        for _ in 0..<100 {
            if case .failed = offline.status { break }
            try await Task.sleep(for: .milliseconds(5))
        }
        guard case .failed(.connection) = offline.status else { fatalError("offline reported as current") }
        print("PASS offline status")
        let cancel = UpdateCenter(preferences: prefs, installed: current) {
            try await Task.sleep(for: .seconds(1))
            return valid
        }
        cancel.check(manual: true)
        cancel.stop()
        try await Task.sleep(for: .milliseconds(20))
        if case .release = cancel.status { fatalError("updated after shutdown") }
        print("PASS shutdown while checking")
    }
}
