import AppKit
import Darwin
import WebKit

struct SpawnError: Error {
    let code: Int32
}

func spawnWorker(_ arguments: [String], log: String, overrides: [String: String] = [:]) throws -> pid_t {
    var actions: posix_spawn_file_actions_t?
    var attributes: posix_spawnattr_t?
    let initActions = posix_spawn_file_actions_init(&actions)
    guard initActions == 0 else { throw SpawnError(code: initActions) }
    defer { posix_spawn_file_actions_destroy(&actions) }
    let initAttributes = posix_spawnattr_init(&attributes)
    guard initAttributes == 0 else { throw SpawnError(code: initAttributes) }
    defer { posix_spawnattr_destroy(&attributes) }

    for result in [
        posix_spawn_file_actions_addopen(&actions, STDOUT_FILENO, log,
                                        O_WRONLY | O_CREAT | O_APPEND, 0o600),
        posix_spawn_file_actions_adddup2(&actions, STDOUT_FILENO, STDERR_FILENO),
        posix_spawnattr_setpgroup(&attributes, 0),
        posix_spawnattr_setflags(&attributes, Int16(POSIX_SPAWN_SETPGROUP))
    ] {
        guard result == 0 else { throw SpawnError(code: result) }
    }
    var argv = arguments.map { strdup($0) }
    defer { argv.forEach { free($0) } }
    argv.append(nil)
    var environment = ProcessInfo.processInfo.environment
    environment.merge(overrides) { _, override in override }
    var envp = environment.map { strdup("\($0.key)=\($0.value)") }
    defer { envp.forEach { free($0) } }
    envp.append(nil)
    var pid: pid_t = 0
    let status = posix_spawn(&pid, arguments[0], &actions, &attributes, &argv, &envp)
    guard status == 0 else { throw SpawnError(code: status) }
    return pid
}

func makeWorkerScratch() throws -> URL {
    let folder = FileManager.default.temporaryDirectory
        .appendingPathComponent("CutPilot-\(UUID().uuidString)", isDirectory: true)
    try FileManager.default.createDirectory(at: folder, withIntermediateDirectories: false,
                                            attributes: [.posixPermissions: 0o700])
    return folder
}

func stopWorker(_ pid: pid_t) {
    _ = kill(-pid, SIGTERM)
    for _ in 0..<40 {
        if kill(-pid, 0) != 0 && errno == ESRCH { break }
        // Keep the leader unreaped until the group has been signaled, so its PID cannot be reused.
        var child = siginfo_t()
        if waitid(P_PID, id_t(pid), &child, WEXITED | WNOHANG | WNOWAIT) == 0,
           child.si_pid == pid {
            break
        }
        usleep(25_000)
    }
    _ = kill(-pid, SIGKILL)
    var status: Int32 = 0
    while waitpid(pid, &status, 0) == -1 && errno == EINTR {}
}

func choosePort() -> UInt16? {
    let fd = socket(AF_INET, SOCK_STREAM, 0)
    guard fd >= 0 else { return nil }
    defer { close(fd) }
    var address = sockaddr_in()
    address.sin_len = UInt8(MemoryLayout<sockaddr_in>.size)
    address.sin_family = sa_family_t(AF_INET)
    address.sin_addr = in_addr(s_addr: inet_addr("127.0.0.1"))
    let length = socklen_t(MemoryLayout<sockaddr_in>.size)
    return withUnsafeMutablePointer(to: &address) { pointer in
        pointer.withMemoryRebound(to: sockaddr.self, capacity: 1) { socketAddress in
            guard bind(fd, socketAddress, length) == 0 else { return nil }
            var size = length
            guard getsockname(fd, socketAddress, &size) == 0 else { return nil }
            return UInt16(bigEndian: pointer.pointee.sin_port)
        }
    }
}

@MainActor final class CutPilotApp: NSObject, NSApplicationDelegate, NSWindowDelegate {
    private let updates = UpdateCenter()
    private var worker: pid_t?
    private var workerScratch: URL?
    private var memoryMonitor: DispatchSourceMemoryPressure?
    private var observer: DispatchSourceProcess?
    private var window: NSWindow?
    private var webView: WKWebView?
    private var quitTimer: Timer?
    private var isStopping = false
    private var failureShown = false
    private let log = FileManager.default.homeDirectoryForCurrentUser
        .appendingPathComponent("Library/Logs/CutPilot.log")

    private func installMenu() {
        let t = updates.text
        let menu = NSMenu()
        let appItem = NSMenuItem()
        menu.addItem(appItem)
        let appMenu = NSMenu()
        updates.addAboutItem(to: appMenu)
        updates.addMenu(to: appMenu)
        appMenu.addItem(withTitle: t("退出 CutPilot Pro", "Quit CutPilot Pro"),
                        action: #selector(NSApplication.terminate(_:)), keyEquivalent: "q")
        appItem.submenu = appMenu
        let editItem = NSMenuItem(title: t("编辑", "Edit"), action: nil, keyEquivalent: "")
        menu.addItem(editItem)
        let edit = NSMenu(title: t("编辑", "Edit"))
        for (title, action, key) in [(t("撤销", "Undo"), "undo:", "z"), (t("重做", "Redo"), "redo:", "Z"),
                                     (t("剪切", "Cut"), "cut:", "x"), (t("拷贝", "Copy"), "copy:", "c"),
                                     (t("粘贴", "Paste"), "paste:", "v"), (t("全选", "Select All"), "selectAll:", "a")] {
            edit.addItem(withTitle: title, action: NSSelectorFromString(action), keyEquivalent: key)
        }
        editItem.submenu = edit
        NSApp.mainMenu = menu
    }

    func applicationDidFinishLaunching(_ notification: Notification) {
        installMenu()

        let host = NSWindow(contentRect: NSRect(x: 0, y: 0, width: 1280, height: 850),
                            styleMask: [.titled, .closable, .miniaturizable, .resizable],
                            backing: .buffered, defer: false)
        host.title = "CutPilot Pro " + (updates.installed?.name ?? "")
        host.delegate = self
        host.minSize = NSSize(width: 640, height: 460)
        host.center()
        let configuration = WKWebViewConfiguration()
        configuration.websiteDataStore = .nonPersistent()
        let view = WKWebView(frame: .zero, configuration: configuration)
        // Let the local HTTP session use an isolated browser store.
        host.contentView = view
        let starting = updates.text("正在启动 CutPilot Pro…", "Starting CutPilot Pro…")
        view.loadHTMLString("<meta charset=utf-8><body style='background:#202327;color:#eef2f8;font:16px -apple-system;padding:30px'>\(starting)</body>", baseURL: nil)
        window = host
        webView = view
        host.makeKeyAndOrderFront(nil)
        NSApp.activate(ignoringOtherApps: true)
        start()
    }

    private func start() {
        let fm = FileManager.default
        do {
            let work = fm.homeDirectoryForCurrentUser
                .appendingPathComponent("Library/Application Support/CutPilot/runtime")
            try fm.createDirectory(at: work, withIntermediateDirectories: true)
            try fm.createDirectory(at: log.deletingLastPathComponent(), withIntermediateDirectories: true)
            guard let resources = Bundle.main.resourceURL,
                  fm.changeCurrentDirectoryPath(work.path), let port = choosePort() else {
                fail()
                return
            }
            let scratch = try makeWorkerScratch()
            workerScratch = scratch
            let pressureFile = scratch.appendingPathComponent("memory-pressure")
            let monitor = DispatchSource.makeMemoryPressureSource(eventMask: [.normal, .warning, .critical],
                                                                   queue: .main)
            monitor.setEventHandler { [weak self] in
                guard let events = self?.memoryMonitor?.data else { return }
                let severity = events.contains(.critical) ? "critical"
                    : (events.contains(.warning) ? "warning" : "normal")
                try? severity.write(to: pressureFile, atomically: true, encoding: .utf8)
            }
            memoryMonitor = monitor
            monitor.resume()
            let pid = try spawnWorker([
                resources.appendingPathComponent("runtime/bin/python3").path,
                "-m", "streamlit", "run", resources.appendingPathComponent("app_latest.py").path,
                "--server.address", "127.0.0.1", "--server.port", String(port),
                "--server.headless", "true", "--server.enableCORS", "true",
                "--server.enableXsrfProtection", "true", "--server.fileWatcherType", "none",
                "--browser.gatherUsageStats", "false"
            ], log: log.path, overrides: [
                "PATH": resources.appendingPathComponent("bin").path + ":/usr/bin:/bin:/usr/sbin:/sbin",
                "PYTHONDONTWRITEBYTECODE": "1",
                "PYTHONNOUSERSITE": "1", "PYTHONPATH": "", "PYTHONHOME": resources.appendingPathComponent("runtime").path,
                "TMPDIR": scratch.path,
                "NUMBA_CACHE_DIR": scratch.path,
                "CUTPILOT_EXPORT_CONTROL": scratch.path,
                "CUTPILOT_SYSTEM_LANGUAGE": InterfaceLanguage.systemTag,
                "CUTPILOT_MEMORY_PRESSURE": pressureFile.path
            ])
            worker = pid
            let request = scratch.appendingPathComponent("request-quit")
            let languageChange = scratch.appendingPathComponent("language-changed")
            quitTimer = Timer.scheduledTimer(withTimeInterval: 0.3, repeats: true) { [weak self] _ in
                if FileManager.default.fileExists(atPath: languageChange.path) {
                    try? FileManager.default.removeItem(at: languageChange)
                    Task { @MainActor in
                        self?.updates.changeLanguage(.load())
                        self?.installMenu()
                    }
                }
                if FileManager.default.fileExists(atPath: request.path) {
                    try? FileManager.default.removeItem(at: request)
                    NSApp.terminate(nil)
                }
            }
            let source = DispatchSource.makeProcessSource(identifier: pid, eventMask: .exit, queue: .main)
            observer = source
            source.setEventHandler { [weak self] in
                guard let self, !self.isStopping else { return }
                var child = siginfo_t()
                _ = waitid(P_PID, id_t(pid), &child, WEXITED | WNOHANG | WNOWAIT)
                if child.si_status == 0 { NSApp.terminate(nil) }
                else { self.fail() }
            }
            source.resume()
            if let url = URL(string: "http://127.0.0.1:\(port)") { waitForServer(url, attempts: 80) }
        } catch {
            fail()
        }
    }

    private func waitForServer(_ url: URL, attempts: Int) {
        guard !isStopping, !failureShown else { return }
        guard attempts > 0 else { fail(); return }
        let health = url.appendingPathComponent("_stcore/health")
        URLSession.shared.dataTask(with: URLRequest(url: health, timeoutInterval: 0.5)) { [weak self] _, response, _ in
            DispatchQueue.main.async {
                guard let self, !self.isStopping else { return }
                if (response as? HTTPURLResponse)?.statusCode == 200 {
                    self.webView?.load(URLRequest(url: url, cachePolicy: .reloadIgnoringLocalCacheData))
                    if let host = self.window { self.updates.start(in: host) }
                } else {
                    DispatchQueue.main.asyncAfter(deadline: .now() + 0.25) {
                        self.waitForServer(url, attempts: attempts - 1)
                    }
                }
            }
        }.resume()
    }

    private func fail() {
        guard !isStopping, !failureShown else { return }
        failureShown = true
        // Terminate via the same path as the window close button.
        observer?.cancel()
        let alert = NSAlert()
        alert.messageText = updates.text("CutPilot Pro 无法启动或后台服务已退出", "CutPilot Pro could not start or its background service stopped.")
        alert.informativeText = updates.text("启动日志位于 ~/Library/Logs/CutPilot.log。", "See ~/Library/Logs/CutPilot.log for details.")
        alert.runModal()
        NSApp.terminate(nil)
    }

    private nonisolated static func hasExport(_ scratch: URL) -> Bool {
        let files = try? FileManager.default.contentsOfDirectory(atPath: scratch.path)
        return files?.contains(where: { $0.hasPrefix("export-") }) == true
    }

    func windowShouldClose(_ sender: NSWindow) -> Bool {
        NSApp.terminate(nil)
        return false
    }

    func applicationShouldTerminate(_ sender: NSApplication) -> NSApplication.TerminateReply {
        guard !isStopping else { return .terminateLater }
        if !failureShown, let scratch = workerScratch, Self.hasExport(scratch) {
            let alert = NSAlert()
            alert.messageText = updates.text("视频正在导出", "Export in progress")
            alert.informativeText = updates.text("继续导出可保留当前进度。取消后将清理临时字幕与未完成的视频。", "Continue exporting to keep your progress. Cancelling removes the partial video and temporary subtitles.")
            alert.addButton(withTitle: updates.text("继续导出", "Continue Export"))
            alert.addButton(withTitle: updates.text("取消导出并退出", "Cancel Export and Quit"))
            if alert.runModal() == .alertFirstButtonReturn { return .terminateCancel }
        }
        isStopping = true
        updates.stop()
        quitTimer?.invalidate()
        observer?.cancel()
        observer = nil
        webView?.stopLoading()
        memoryMonitor?.cancel()
        memoryMonitor = nil
        let scratch = workerScratch
        workerScratch = nil
        guard let pid = worker else {
            if let scratch { try? FileManager.default.removeItem(at: scratch) }
            return .terminateNow
        }
        worker = nil
        DispatchQueue.global(qos: .userInitiated).async {
            if let scratch {
                FileManager.default.createFile(atPath: scratch.appendingPathComponent("cancel-exports").path, contents: nil)
                for _ in 0..<100 {
                    if !Self.hasExport(scratch) { break }
                    usleep(50_000)
                }
            }
            stopWorker(pid)
            if let scratch { try? FileManager.default.removeItem(at: scratch) }
            DispatchQueue.main.async { sender.reply(toApplicationShouldTerminate: true) }
        }
        return .terminateLater
    }
}

@main
struct CutPilotMain {
    @MainActor static func main() throws {
        if CommandLine.arguments.dropFirst().first == "--test-worker-exit" {
            let log = CommandLine.arguments[2]
            let scratch = try makeWorkerScratch()
            let marker = scratch.appendingPathComponent("marker")
            let pid = try spawnWorker(["/bin/sh", "-c", "touch \"$TMPDIR/marker\"; sleep 60"],
                                       log: log, overrides: ["TMPDIR": scratch.path])
            guard getpgid(pid) == pid else { exit(2) }
            for _ in 0..<40 {
                if FileManager.default.fileExists(atPath: marker.path) { break }
                usleep(25_000)
            }
            let wroteTempFile = FileManager.default.fileExists(atPath: marker.path)
            stopWorker(pid)
            try FileManager.default.removeItem(at: scratch)
            for _ in 0..<40 {
                if kill(-pid, 0) == -1 && errno == ESRCH { break }
                usleep(25_000)
            }
            guard wroteTempFile, !FileManager.default.fileExists(atPath: scratch.path),
                  kill(-pid, 0) == -1 && errno == ESRCH else { exit(3) }
            print("PASS: isolated backend process group reaped and temporary workspace removed")
        } else {
            let app = NSApplication.shared
            let delegate = CutPilotApp()
            app.delegate = delegate
            app.setActivationPolicy(.regular)
            withExtendedLifetime(delegate) { app.run() }
        }
    }
}
