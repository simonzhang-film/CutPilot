import AppKit

/// Run in an interactive macOS session. Only the test window uses this preference suite.
@main
struct UpdateWindowTests {
    @MainActor static func main() async throws {
        let app = NSApplication.shared
        app.setActivationPolicy(.accessory)
        let suite = "test.cutpilot.ui.\(UUID().uuidString)"
        let storage = UserDefaults(suiteName: suite)!
        defer { storage.removePersistentDomain(forName: suite) }
        let prefs = UpdatePreferences(storage: storage)
        let center = UpdateCenter(preferences: prefs, installed: AppVersion("2.2.2+223")) {
            PublishedUpdate(version: AppVersion("2.3.0")!, page: UpdateFeed.releases,
                            notes: "## 简体中文\n测试说明\n## English\nTest notes", bytes: 1024)
        }
        let host = NSWindow(contentRect: NSRect(x:0, y:0, width:800, height:600),
                            styleMask: .titled, backing: .buffered, defer: false)
        host.title = "CutPilot Pro 2.2.2"
        let menu = NSMenu()
        center.addMenu(to: menu)
        precondition(menu.numberOfItems == 3 && menu.items[1].keyEquivalent == ",")
        center.start(in: host)
        for _ in 0..<100 {
            if case .release = center.status { break }
            try await Task.sleep(for: .milliseconds(10))
        }
        precondition(host.title.contains("2.3.0") && menu.items[0].title.contains("2.3.0"))
        precondition(!app.windows.contains(where: { $0.isVisible }))
        print("PASS background update shows only a menu and title reminder")
        menu.performActionForItem(at: 1)
        guard let panel = app.windows.first(where: { $0.isVisible }) else { fatalError("No settings window") }
        panel.contentView?.layoutSubtreeIfNeeded()
        print("Window:", panel.title, panel.contentView!.bounds)
        guard panel.contentView!.bounds.width >= 540, panel.contentView!.bounds.height >= 480 else { center.stop(); exit(2) }
        center.changeLanguage(.english)
        let englishMenu = NSMenu()
        center.addMenu(to: englishMenu)
        precondition(panel.title == "Software Update" && englishMenu.items[1].title == "Software Update Settings…")
        center.changeLanguage(.traditional)
        let traditionalMenu = NSMenu()
        center.addMenu(to: traditionalMenu)
        precondition(panel.title == "軟體更新" && traditionalMenu.items[1].title == "軟體更新設定…")
        precondition(host.title.contains("2.3.0"))
        center.changeLanguage(.simplified)
        precondition(panel.title == "软件更新")
        print("PASS live language changes in native update window and menus")
        center.hide()
        precondition(!panel.isVisible)
        menu.performActionForItem(at: 0)
        precondition(panel.isVisible)
        print("PASS native settings window, Later, and manual check reuse")
        let about = NSMenu()
        center.addAboutItem(to: about)
        about.performActionForItem(at: 0)
        guard let credits = app.windows.first(where: { $0.title == "关于 CutPilot Pro" && $0.isVisible }) else {
            fatalError("Missing About window")
        }
        center.changeLanguage(.english)
        precondition(credits.title == "About CutPilot Pro")
        center.changeLanguage(.traditional)
        precondition(credits.title == "關於 CutPilot Pro")
        credits.close()
        about.performActionForItem(at: 0)
        precondition(credits.isVisible)
        center.stop()
        precondition(!credits.isVisible)
        print("PASS About window, localization, reopen and shutdown")
        precondition(!panel.isVisible)
    }
}
