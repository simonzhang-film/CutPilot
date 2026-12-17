import AppKit
import SwiftUI

enum InterfaceLanguage: String {
    case simplified = "zh-Hans", traditional = "zh-Hant", english = "en"

    static var systemTag: String { Locale.preferredLanguages.first ?? "zh-Hans" }

    static func resolve(_ selection: String, system: String) -> Self {
        if let chosen = Self(rawValue: selection) { return chosen }
        let parts = system.lowercased().split(whereSeparator: { $0 == "-" || $0 == "_" })
        if parts.first == "en" { return .english }
        if parts.first == "zh", !parts.contains("hans"),
           parts.contains(where: { ["tw", "hk", "mo", "hant"].contains($0) }) { return .traditional }
        return .simplified
    }

    static func load(home: URL = FileManager.default.homeDirectoryForCurrentUser) -> Self {
        let url = home.appendingPathComponent(".cutpilot/interface.json")
        let settings = (try? Data(contentsOf: url)).flatMap { try? JSONDecoder().decode([String:String].self, from: $0) }
        return resolve(settings?["language"] ?? "system", system: systemTag)
    }

    func label(_ zh: String, _ en: String) -> String {
        switch self {
        case .english: return en
        case .simplified: return zh
        case .traditional:
            return (zh.applyingTransform(StringTransform("Hans-Hant"), reverse: false) ?? zh)
                .replacingOccurrences(of: "軟件", with: "軟體")
                .replacingOccurrences(of: "設置", with: "設定")
                .replacingOccurrences(of: "視頻", with: "影片")
                .replacingOccurrences(of: "導出", with: "匯出")
                .replacingOccurrences(of: "保存", with: "儲存")
                .replacingOccurrences(of: "當前", with: "目前")
                .replacingOccurrences(of: "項目", with: "專案")
                .replacingOccurrences(of: "退出", with: "結束")
                .replacingOccurrences(of: "默認", with: "預設")
                .replacingOccurrences(of: "啓", with: "啟")
        }
    }
}

@MainActor
final class UpdateCenter: NSObject, ObservableObject {
    enum Status {
        case idle, checking, empty, localError, failed(FeedError), release(PublishedUpdate)
    }
    @Published private(set) var status = Status.idle
    @Published private(set) var automatic: Bool
    @Published private(set) var lastAttempt: Date?
    @Published private(set) var skipped: String?
    let localNotes: String
    let installed: AppVersion?
    @Published private(set) var language = InterfaceLanguage.load()
    var english: Bool { language == .english }
    private var announced: AppVersion?
    private let preferences: UpdatePreferences
    private let fetch: () async throws -> PublishedUpdate?
    private var task: Task<Void, Never>?
    private var window: NSWindow?
    private var aboutPanel: NSWindow?
    private weak var checkItem: NSMenuItem?
    private weak var host: NSWindow?
    private var normalTitle = ""

    init(preferences: UpdatePreferences = UpdatePreferences(storage: .standard),
         installed: AppVersion? = .installed,
         fetch: @escaping () async throws -> PublishedUpdate? = UpdateFeed.fetch) {
        self.preferences = preferences
        self.installed = installed
        self.fetch = fetch
        localNotes = Bundle.main.url(forResource: "ReleaseNotes", withExtension: "txt")
            .flatMap { try? String(contentsOf: $0, encoding: .utf8) } ?? ""
        automatic = preferences.automatic
        lastAttempt = preferences.lastAttempt
        skipped = preferences.skipped
    }

    func text(_ zh: String, _ en: String) -> String { language.label(zh, en) }

    func changeLanguage(_ next: InterfaceLanguage) {
        language = next
        aboutPanel?.title = text("关于 CutPilot Pro", "About CutPilot Pro")
        window?.title = text("软件更新", "Software Update")
        announce(announced)
    }

    func addAboutItem(to menu: NSMenu) {
        menu.addItem(withTitle: text("关于 CutPilot Pro", "About CutPilot Pro"),
                     action: #selector(showAbout), keyEquivalent: "").target = self
        menu.addItem(.separator())
    }

    @objc private func showAbout() {
        if aboutPanel == nil {
            let controller = NSHostingController(rootView: AboutCutPilot(center: self))
            let panel = NSWindow(contentViewController: controller)
            panel.styleMask = [.titled, .closable, .miniaturizable]
            panel.setContentSize(controller.view.fittingSize)
            panel.title = text("关于 CutPilot Pro", "About CutPilot Pro")
            panel.isReleasedWhenClosed = false
            panel.center()
            aboutPanel = panel
        }
        aboutPanel?.makeKeyAndOrderFront(nil)
    }

    func addMenu(to menu: NSMenu) {
        let item = menu.addItem(withTitle: text("检查更新…", "Check for Updates…"),
                                action: #selector(manual), keyEquivalent: "")
        item.target = self
        checkItem = item
        announce(announced)
        menu.addItem(withTitle: text("软件更新设置…", "Software Update Settings…"),
                     action: #selector(show), keyEquivalent: ",").target = self
        menu.addItem(.separator())
    }

    func start(in host: NSWindow) {
        self.host = host
        normalTitle = host.title
        check(manual: false)
    }

    @objc fileprivate func manual() {
        show()
        check(manual: true)
    }

    @objc private func show() {
        if window == nil {
            let controller = NSHostingController(rootView: UpdateView(center: self))
            let panel = NSWindow(contentViewController: controller)
            panel.setContentSize(controller.view.fittingSize)
            panel.title = text("软件更新", "Software Update")
            panel.styleMask = [.titled, .closable, .miniaturizable]
            panel.isReleasedWhenClosed = false
            panel.center()
            window = panel
        }
        window?.makeKeyAndOrderFront(nil)
    }

    func setAutomatic(_ enabled: Bool) {
        preferences.automatic = enabled
        automatic = enabled
        if !enabled { announce(nil) }
    }

    func skip(_ release: PublishedUpdate?) {
        skipped = release?.version.id
        preferences.skipped = skipped
        announce(nil)
    }

    private func announce(_ version: AppVersion?) {
        announced = version
        let suffix = version.map { text("有新版本 ", "Update available: ") + $0.display }
        checkItem?.title = suffix ?? text("检查更新…", "Check for Updates…")
        host?.title = normalTitle + (suffix.map { "   ·   " + $0 } ?? "")
    }

    func check(manual: Bool, now: Date = Date()) {
        guard task == nil, manual || preferences.due(at: now) else { return }
        guard let installed else { status = .localError; return }
        preferences.lastAttempt = now
        lastAttempt = now
        status = .checking
        task = Task { [weak self, fetch] in
            let next: Status
            do {
                if let update = try await fetch() {
                    next = .release(update)
                } else {
                    next = .empty
                }
            } catch {
                next = .failed(error as? FeedError ?? .connection)
            }
            guard let self, !Task.isCancelled else { return }
            self.task = nil
            self.status = next
            if case let .release(update) = next,
               self.preferences.shouldNotify(update.version, installed: installed) {
                self.announce(update.version)
            } else {
                self.announce(nil)
            }
        }
    }

    func hide() { window?.orderOut(nil) }

    func stop() {
        task?.cancel()
        task = nil
        window?.orderOut(nil)
        window = nil
        aboutPanel?.orderOut(nil)
        aboutPanel = nil
    }
}

private struct UpdateView: View {
    @ObservedObject var center: UpdateCenter
    @State private var linkFailed = false

    private func t(_ zh: String, _ en: String) -> String { center.text(zh, en) }
    private var release: PublishedUpdate? {
        if case let .release(value) = center.status { return value }
        return nil
    }
    private var isNew: Bool {
        guard let release, let installed = center.installed else { return false }
        return release.version.newer(than: installed)
    }
    private var busy: Bool {
        if case .checking = center.status { return true }
        return false
    }
    private var headline: String {
        switch center.status {
        case .idle: return t("检查正式版更新", "Check for stable releases")
        case .checking: return t("正在检查更新…", "Checking for updates…")
        case .empty: return t("暂未找到公开正式版", "No public stable release found")
        case .localError: return t("无法读取当前版本", "Cannot read the installed version")
        case .failed(.limited): return t("GitHub 暂时限制访问，请稍后重试", "GitHub access is limited. Try again later.")
        case .failed(.invalid): return t("无法验证版本信息", "Unrecognized release information")
        case .failed: return t("无法连接更新服务，可继续离线工作", "Update service unavailable. You can keep working offline.")
        case let .release(info):
            return isNew ? t("发现新版本 ", "Update available: ") + info.version.display
                         : t("没有更新的正式版", "No newer stable release")
        }
    }
    var body: some View {
        VStack(alignment: .leading, spacing: 16) {
            HStack(spacing: 14) {
                Image(nsImage: NSApplication.shared.applicationIconImage).resizable().frame(width: 62, height: 62)
                VStack(alignment: .leading, spacing: 5) {
                    Text("CutPilot Pro").font(.title2.bold())
                    Text(t("当前版本 ", "Installed version ") + (center.installed?.display ?? "—"))
                        .foregroundStyle(.secondary)
                }
                Spacer()
                if busy { ProgressView().controlSize(.small) }
            }
            Divider()
            Text(headline).font(.headline).fixedSize(horizontal: false, vertical: true)
            if let release {
                HStack {
                    Text(t("发布说明 · ", "Release notes · ") + release.version.display)
                    Spacer()
                    if let size = release.bytes {
                        Text("DMG · " + ByteCountFormatter.string(fromByteCount: size, countStyle: .file))
                    }
                }.foregroundStyle(.secondary)
            } else {
                Text(t("本版改动", "What’s new in this build")).foregroundStyle(.secondary)
            }
            ScrollView {
                let notes = release?.notes(english: center.english)
                    ?? PublishedUpdate.localized(center.localNotes, english: center.english)
                Text(verbatim: !notes.isEmpty ? t(notes, notes) : t(
                    "从 GitHub 查看版本说明并手动下载安装包。更新前，请先保存工程并等待转写和导出完成。",
                    "View releases and download installers on GitHub. Save your project and finish transcription and exports before installing."))
                    .textSelection(.enabled).lineSpacing(4).frame(maxWidth: .infinity, alignment: .leading)
            }.padding(12).background(.background, in: RoundedRectangle(cornerRadius: 9))
            Toggle(t("启动时自动检查更新（每 24 小时最多一次）", "Check at launch at most once every 24 hours"),
                   isOn: Binding(get: { center.automatic }, set: center.setAutomatic))
            Text(t("仅查询 GitHub 版本信息，不上传素材，不自动安装或重启。", "Checks GitHub for releases only. No media uploads, automatic installs or restarts."))
                .font(.callout).foregroundStyle(.secondary).fixedSize(horizontal: false, vertical: true)
            if let date = center.lastAttempt {
                Text(t("上次尝试检查  ", "Last attempt  ") + date.formatted(Date.FormatStyle(date: .abbreviated, time: .shortened).locale(Locale(identifier: center.language.rawValue))))
                    .font(.caption).foregroundStyle(.secondary)
            }
            if linkFailed { Text(t("无法打开浏览器，请检查默认浏览器设置。", "Could not open your default browser.")).foregroundStyle(.red) }
            HStack {
                Button(t("立即检查", "Check Now")) { center.check(manual: true) }.disabled(busy)
                if let release, isNew, center.skipped != release.version.id {
                    Button(t("跳过此版本", "Skip Version")) { center.skip(release) }
                } else if center.skipped != nil {
                    Button(t("恢复提醒", "Restore Alerts")) { center.skip(nil) }
                }
                Spacer()
                Button(t("稍后", "Later")) { center.hide() }.keyboardShortcut(.cancelAction)
                Button(isNew ? t("前往 GitHub 下载", "Download on GitHub") : t("查看 GitHub 发布页", "GitHub Releases")) {
                    linkFailed = !NSWorkspace.shared.open(isNew ? (release?.page ?? UpdateFeed.releases) : UpdateFeed.releases)
                }.buttonStyle(.borderedProminent).disabled(busy)
            }
        }.padding(24).frame(width: 604, height: 500)
    }
}

private struct AboutCutPilot: View {
    @ObservedObject var center: UpdateCenter
    @State private var expanded = false
    private func t(_ zh: String, _ en: String) -> String { center.text(zh, en) }

    var body: some View {
        VStack(spacing: 16) {
            Image(nsImage: NSApplication.shared.applicationIconImage)
                .resizable().frame(width: 88, height: 88)
            VStack(spacing: 5) {
                Text("CutPilot Pro").font(.system(size: 26, weight: .bold))
                Text(t("版本 ", "Version ") + (center.installed?.display ?? "—"))
                    .foregroundStyle(.secondary).monospacedDigit()
            }
            Text(t("创作者与主要开发者", "Creator & Lead Developer") + "  ·  Simon Zhang")
                .font(.headline)
            VStack(spacing: 9) {
                Text(t("AI 辅助开发", "AI-assisted development")).foregroundStyle(.secondary)
                HStack(spacing: 14) {
                    Link("OpenAI Codex", destination: URL(string: "https://openai.com/codex/")!)
                    Link("Google Antigravity", destination: URL(string: "https://antigravity.google/")!)
                }
                Divider()
                if expanded {
                    Text(t("Qwen · 语音转写与字幕对齐", "Qwen · Transcription and alignment"))
                    Text(t("PyTorch · 本地推理", "PyTorch · On-device inference"))
                    Text(t("FFmpeg · 音视频处理", "FFmpeg · Audio and video processing"))
                    Text(t("Swift 与 Streamlit · 应用界面", "Swift and Streamlit · User interface"))
                } else {
                    Text("Qwen   ·   PyTorch   ·   FFmpeg").foregroundStyle(.secondary)
                }
            }.padding(14).frame(maxWidth: .infinity).background(.background, in: RoundedRectangle(cornerRadius: 12))
            HStack {
                Link("GitHub", destination: UpdateFeed.releases.deletingLastPathComponent())
                Spacer()
                Button(expanded ? t("收起致谢", "Hide Credits") : t("致谢", "Credits")) { expanded.toggle() }
                Button(t("检查更新…", "Check for Updates…")) { center.manual() }
                    .buttonStyle(.borderedProminent)
            }
            Text("© 2026 Simon Zhang").font(.caption).foregroundStyle(.secondary)
        }.padding(24).frame(width: 434).fixedSize(horizontal: false, vertical: true)
    }
}
