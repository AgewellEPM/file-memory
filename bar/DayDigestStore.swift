import Foundation

/// Memory + disk cache for per-day journal digests (raw backend JSON).
///
/// Past days are immutable in LIST's model: once the backend has computed a
/// day summary, reopening that day must paint the saved result instantly
/// instead of respawning the backend. Today is painted from the saved copy
/// first, then refreshed by the caller. Mutation paths call `invalidate`
/// before refetching so a stale copy can never mask an edit.
final class DayDigestStore {
    static let shared = DayDigestStore()

    private let queue = DispatchQueue(label: "list.day-digest-store")
    private var memory: [String: Data] = [:]
    private let directory: URL

    private init() {
        let caches = FileManager.default.urls(for: .cachesDirectory,
                                              in: .userDomainMask).first
            ?? FileManager.default.temporaryDirectory
        directory = caches.appendingPathComponent("List/day-digests",
                                                  isDirectory: true)
        try? FileManager.default.createDirectory(at: directory,
                                                 withIntermediateDirectories: true)
    }

    /// Keys are backend-provided dates; refuse anything that isn't a plain
    /// yyyy-MM-dd so a malformed key can never traverse out of the cache dir.
    private func fileURL(_ iso: String) -> URL? {
        guard iso.range(of: #"^\d{4}-\d{2}-\d{2}$"#,
                        options: .regularExpression) != nil else { return nil }
        return directory.appendingPathComponent("\(iso).json")
    }

    /// Saved digest JSON for the day — memory first, then disk.
    func data(for iso: String) -> Data? {
        if let hit = queue.sync(execute: { memory[iso] }) { return hit }
        guard let url = fileURL(iso),
              let disk = try? Data(contentsOf: url) else { return nil }
        queue.sync { memory[iso] = disk }
        return disk
    }

    func store(_ data: Data, for iso: String) {
        queue.sync { memory[iso] = data }
        guard let url = fileURL(iso) else { return }
        try? data.write(to: url, options: .atomic)
    }

    // MARK: days index (the sidebar day list)

    private var indexMemory: Data?
    private var indexURL: URL { directory.appendingPathComponent("days-index.json") }

    /// Last saved `days` listing, so launch paints the rail instantly.
    func indexData() -> Data? {
        if let hit = queue.sync(execute: { indexMemory }) { return hit }
        guard let disk = try? Data(contentsOf: indexURL) else { return nil }
        queue.sync { indexMemory = disk }
        return disk
    }

    /// Returns true when the listing actually changed since the saved copy,
    /// so callers can skip a redundant re-render.
    @discardableResult
    func storeIndex(_ data: Data) -> Bool {
        let changed = indexData() != data
        queue.sync { indexMemory = data }
        if changed { try? data.write(to: indexURL, options: .atomic) }
        return changed
    }

    func invalidate(_ iso: String) {
        _ = queue.sync { memory.removeValue(forKey: iso) }
        if let url = fileURL(iso) {
            try? FileManager.default.removeItem(at: url)
        }
    }

    /// Nuclear option, deliberately unused by normal flows: past days must
    /// NEVER lose their saved copy (constant past-day refetching is what
    /// made Days unusable). Kept only for a future explicit
    /// "rebuild everything" affordance.
    func invalidateAll() {
        queue.sync {
            memory.removeAll()
            indexMemory = nil
        }
        try? FileManager.default.removeItem(at: directory)
        try? FileManager.default.createDirectory(at: directory,
                                                 withIntermediateDirectories: true)
    }
}
