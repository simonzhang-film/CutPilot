import Foundation

/// Production tags: v2.3.0 or v2.3.0+231 (a rebuild of the same marketing version).
struct AppVersion: Equatable {
    let numbers: [Int]
    let build: Int?

    init?(_ tag: String) {
        var version = tag[...]
        if version.first == "v" { version = version.dropFirst() }
        let parts = version.split(separator: "+", omittingEmptySubsequences: false)
        guard parts.count == 1 || parts.count == 2 else { return nil }
        let fields = parts[0].split(separator: ".", omittingEmptySubsequences: false)
        func number(_ s: Substring) -> Int? {
            guard let n = Int(s), n >= 0, String(n) == s else { return nil }
            return n
        }
        let parsed = fields.compactMap(number)
        guard fields.count == 3, parsed.count == 3 else { return nil }
        numbers = parsed
        build = parts.count == 2 ? number(parts[1]) : nil
        if parts.count == 2 && (build ?? 0) == 0 { return nil }
    }

    var name: String { numbers.map(String.init).joined(separator: ".") }
    var id: String { name + (build.map { "+\($0)" } ?? "") }
    var display: String { name + (build.map { " (\($0))" } ?? "") }

    func newer(than local: Self) -> Bool {
        if numbers != local.numbers { return local.numbers.lexicographicallyPrecedes(numbers) }
        guard let remoteBuild = build, let localBuild = local.build else { return false }
        return remoteBuild > localBuild
    }

    static var installed: Self? {
        let info = Bundle.main.infoDictionary
        guard let name = info?["CFBundleShortVersionString"] as? String,
              let build = info?["CFBundleVersion"] as? String else { return nil }
        return Self("\(name)+\(build)")
    }
}

struct PublishedUpdate {
    let version: AppVersion
    let page: URL
    let notes: String
    let bytes: Int64?

    func notes(english: Bool) -> String {
        Self.localized(notes, english: english)
    }

    static func localized(_ notes: String, english: Bool) -> String {
        // Plain text only. Keep unstructured release notes readable as written.
        let lines = notes.components(separatedBy: .newlines)
        let titles = ["## 简体中文", "## English"]
        guard let begin = lines.firstIndex(of: titles[english ? 1 : 0]) else { return notes }
        let selected = lines.dropFirst(begin + 1).prefix { !titles.contains($0) }
            .joined(separator: "\n").trimmingCharacters(in: .whitespacesAndNewlines)
        return selected.isEmpty ? notes : selected
    }
}

enum FeedError: Error, Equatable {
    case unavailable, limited, invalid, connection
}

private final class NoRedirect: NSObject, URLSessionTaskDelegate {
    func urlSession(_ session: URLSession, task: URLSessionTask,
                    willPerformHTTPRedirection response: HTTPURLResponse, newRequest request: URLRequest,
                    completionHandler: @escaping (URLRequest?) -> Void) {
        completionHandler(nil)
    }
}

enum UpdateFeed {
    static let repository = "simonzhang-film/CutPilot"
    static let releases = URL(string: "https://github.com/\(repository)/releases")!
    static let endpoint = URL(string: "https://api.github.com/repos/\(repository)/releases/latest")!

    private struct Release: Decodable {
        let tag_name: String
        let draft, prerelease: Bool
        let body: String?
        struct Asset: Decodable {
            let name, state: String
            let size: Int64
        }
        let assets: [Asset]
    }

    static func decode(_ data: Data, status: Int) throws -> PublishedUpdate? {
        switch status {
        case 404: return nil // GitHub has no visible latest release.
        case 403, 429: throw FeedError.limited
        case 200: break
        default: throw FeedError.unavailable
        }
        guard data.count <= 1_048_576,
              let record = try? JSONDecoder().decode(Release.self, from: data),
              !record.draft, !record.prerelease,
              let version = AppVersion(record.tag_name) else { throw FeedError.invalid }
        // Never navigate to a URL supplied by release notes or an asset.
        let page = releases.appendingPathComponent("tag").appendingPathComponent(record.tag_name)
        let installers = record.assets.filter {
            $0.state == "uploaded" && $0.name.lowercased().hasSuffix(".dmg") && $0.size > 0
        }
        return PublishedUpdate(version: version, page: page,
            notes: String((record.body ?? "").prefix(32_768)).trimmingCharacters(in: .whitespacesAndNewlines),
            bytes: installers.count == 1 ? installers[0].size : nil)
    }

    static func fetch() async throws -> PublishedUpdate? {
        let config = URLSessionConfiguration.ephemeral
        config.timeoutIntervalForResource = 16
        config.urlCache = nil
        config.httpCookieStorage = nil
        config.urlCredentialStorage = nil
        let session = URLSession(configuration: config, delegate: NoRedirect(), delegateQueue: nil)
        defer { session.invalidateAndCancel() }
        var request = URLRequest(url: endpoint, timeoutInterval: 10)
        request.setValue("application/vnd.github+json", forHTTPHeaderField: "Accept")
        request.setValue("CutPilot-Pro", forHTTPHeaderField: "User-Agent")
        let (data, response) = try await session.data(for: request)
        guard let http = response as? HTTPURLResponse, response.url == endpoint else {
            throw FeedError.invalid
        }
        return try decode(data, status: http.statusCode)
    }
}

struct UpdatePreferences {
    let storage: UserDefaults
    private enum Key {
        static let automatic = "updates.automatic"
        static let last = "updates.attempt"
        static let skipped = "updates.skipped"
    }
    var automatic: Bool {
        get { storage.object(forKey: Key.automatic) as? Bool ?? true }
        nonmutating set { storage.set(newValue, forKey: Key.automatic) }
    }
    var lastAttempt: Date? {
        get { storage.object(forKey: Key.last) as? Date }
        nonmutating set { storage.set(newValue, forKey: Key.last) }
    }
    var skipped: String? {
        get { storage.string(forKey: Key.skipped) }
        nonmutating set { storage.set(newValue, forKey: Key.skipped) }
    }
    func due(at now: Date) -> Bool {
        guard automatic else { return false }
        guard let previous = lastAttempt else { return true }
        return previous > now || now.timeIntervalSince(previous) >= 86400
    }
    func shouldNotify(_ update: AppVersion, installed: AppVersion) -> Bool {
        automatic && update.newer(than: installed) && update.id != skipped
    }
}
