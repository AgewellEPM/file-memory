import AppKit
import Foundation

/// Distribution-specific paths and policy. The existing checkout build keeps
/// its developer behavior; the Xcode target sets LISTAppStoreBuild in Info.plist
/// and gets a self-contained, sandbox-aware configuration.
enum ListDistribution {
    static let appGroupIdentifier = "group.com.agewellepm.list"
    private static let appStoreFlag = "LISTAppStoreBuild"
    private static let onboardingKey = "list.store.onboarding.completed.v1"
    private static let activityOptInKey = "list.store.activity.enabled.v1"

    static var isAppStore: Bool {
        (Bundle.main.object(forInfoDictionaryKey: appStoreFlag) as? Bool) == true
    }

    static var hasCompletedOnboarding: Bool {
        get { UserDefaults.standard.bool(forKey: onboardingKey) }
        set { UserDefaults.standard.set(newValue, forKey: onboardingKey) }
    }

    static var activityCollectorEnabled: Bool {
        get { !isAppStore || UserDefaults.standard.bool(forKey: activityOptInKey) }
        set { UserDefaults.standard.set(newValue, forKey: activityOptInKey) }
    }

    static var developerProjectDirectory: URL {
        URL(fileURLWithPath: Bundle.main.bundlePath)
            .deletingLastPathComponent()
            .deletingLastPathComponent()
    }

    static var baseDirectory: URL {
        if isAppStore,
           let group = FileManager.default.containerURL(
               forSecurityApplicationGroupIdentifier: appGroupIdentifier
           ) {
            return group.appendingPathComponent("Library/Application Support/List",
                                                isDirectory: true)
        }
        if isAppStore {
            let support = FileManager.default.urls(
                for: .applicationSupportDirectory, in: .userDomainMask
            ).first ?? FileManager.default.homeDirectoryForCurrentUser
            return support.appendingPathComponent("List", isDirectory: true)
        }
        if let explicit = ProcessInfo.processInfo.environment["FILE_MEMORY_BASE_DIR"],
           !explicit.isEmpty {
            return URL(fileURLWithPath: NSString(string: explicit).expandingTildeInPath,
                       isDirectory: true)
        }
        return FileManager.default.homeDirectoryForCurrentUser
            .appendingPathComponent(".file_memory", isDirectory: true)
    }

    static var backendExecutable: URL? {
        guard isAppStore else { return nil }
        return Bundle.main.bundleURL
            .appendingPathComponent("Contents/Helpers/ListBackend.app/Contents/MacOS/ListBackend")
    }

    static var backendScript: URL {
        developerProjectDirectory.appendingPathComponent("file_memory.py")
    }

    static var privacyDocument: URL? {
        if isAppStore {
            return Bundle.main.url(forResource: "app-store-privacy", withExtension: "html")
        }
        return developerProjectDirectory.appendingPathComponent("docs/PRIVACY.md")
    }

    static var menuBarIcon: URL? {
        if isAppStore {
            return Bundle.main.url(forResource: "menubar-icon", withExtension: "png")
        }
        return developerProjectDirectory.appendingPathComponent("bar/assets/menubar-icon.png")
    }

    static func prepareDataDirectory() throws {
        try FileManager.default.createDirectory(
            at: baseDirectory, withIntermediateDirectories: true
        )
    }

    static func configure(_ process: Process) {
        var environment = ProcessInfo.processInfo.environment
        environment["FILE_MEMORY_BASE_DIR"] = baseDirectory.path
        if isAppStore {
            environment["LIST_APP_STORE"] = "1"
            // Finder-launched applications should never discover a cloud
            // provider merely because a developer shell exported a key.
            for key in [
                "ANTHROPIC_API_KEY", "GEMINI_API_KEY", "GOOGLE_API_KEY",
                "OPENAI_API_KEY", "XAI_API_KEY", "DEEPSEEK_API_KEY",
                "DASHSCOPE_API_KEY", "MOONSHOT_API_KEY", "ZHIPU_API_KEY",
                "FILE_MEMORY_CUSTOM_URL", "FILE_MEMORY_CUSTOM_KEY",
                "FILE_MEMORY_CUSTOM_MODEL",
            ] {
                environment.removeValue(forKey: key)
            }
            environment["NO_PROXY"] = "localhost,127.0.0.1,::1"
            environment["no_proxy"] = "localhost,127.0.0.1,::1"
        }
        process.environment = environment
    }
}

/// Persists explicit file access grants made through NSOpenPanel. Keeping the
/// resolved URLs open for the application lifetime also lets the bundled
/// backend inherit those sandbox extensions when it is spawned.
final class AuthorizedFolderStore {
    static let shared = AuthorizedFolderStore()
    private let defaultsKey = "list.store.authorized-folders.v1"
    private(set) var activeURLs: [URL] = []

    private var defaults: UserDefaults {
        if ListDistribution.isAppStore,
           let shared = UserDefaults(suiteName: ListDistribution.appGroupIdentifier) {
            return shared
        }
        return .standard
    }

    private init() {}

    func restoreAccess() {
        guard ListDistribution.isAppStore else { return }
        stopAccess()
        let bookmarks = defaults.array(forKey: defaultsKey) as? [Data] ?? []
        var restored: [URL] = []
        var refreshed: [Data] = []
        for bookmark in bookmarks {
            var stale = false
            guard let url = try? URL(
                resolvingBookmarkData: bookmark,
                options: [.withSecurityScope],
                relativeTo: nil,
                bookmarkDataIsStale: &stale
            ), url.startAccessingSecurityScopedResource() else { continue }
            restored.append(url)
            if stale,
               let replacement = try? url.bookmarkData(
                   options: [.withSecurityScope],
                   includingResourceValuesForKeys: nil,
                   relativeTo: nil
               ) {
                refreshed.append(replacement)
            } else {
                refreshed.append(bookmark)
            }
        }
        activeURLs = unique(restored)
        if refreshed.count != bookmarks.count || !refreshed.elementsEqual(bookmarks) {
            defaults.set(refreshed, forKey: defaultsKey)
        }
    }

    @discardableResult
    func chooseFolders(replacingExisting: Bool = false) -> [URL] {
        let panel = NSOpenPanel()
        panel.title = "Choose folders for List"
        panel.message = "List indexes only folders you explicitly choose. You can change this later in Settings."
        panel.prompt = "Allow Access"
        panel.canChooseDirectories = true
        panel.canChooseFiles = false
        panel.allowsMultipleSelection = true
        panel.canCreateDirectories = false
        guard panel.runModal() == .OK else { return activeURLs }

        let selected = unique(panel.urls)
        let combined = replacingExisting ? selected : unique(activeURLs + selected)
        persist(combined)
        return activeURLs
    }

    func removeAll() {
        stopAccess()
        defaults.removeObject(forKey: defaultsKey)
    }

    private func persist(_ urls: [URL]) {
        stopAccess()
        var bookmarks: [Data] = []
        var opened: [URL] = []
        for url in unique(urls) {
            guard let data = try? url.bookmarkData(
                options: [.withSecurityScope],
                includingResourceValuesForKeys: nil,
                relativeTo: nil
            ) else { continue }
            bookmarks.append(data)
            if url.startAccessingSecurityScopedResource() { opened.append(url) }
        }
        activeURLs = opened
        defaults.set(bookmarks, forKey: defaultsKey)
    }

    private func stopAccess() {
        activeURLs.forEach { $0.stopAccessingSecurityScopedResource() }
        activeURLs.removeAll()
    }

    private func unique(_ urls: [URL]) -> [URL] {
        var seen = Set<String>()
        return urls.filter { seen.insert($0.standardizedFileURL.path).inserted }
    }
}

final class StoreOnboardingViewController: NSViewController {
    var onFinish: ((Bool) -> Void)?
    private let folderLabel = NSTextField(wrappingLabelWithString: "No folders selected")
    private let activityButton = NSButton(
        checkboxWithTitle: "Enable optional activity journal",
        target: nil,
        action: nil
    )
    private let continueButton = NSButton(title: "Start Using List", target: nil, action: nil)

    override func loadView() {
        let icon = NSImageView()
        icon.image = NSImage(named: NSImage.applicationIconName)
        icon.imageScaling = .scaleProportionallyUpOrDown
        icon.translatesAutoresizingMaskIntoConstraints = false
        icon.widthAnchor.constraint(equalToConstant: 96).isActive = true
        icon.heightAnchor.constraint(equalToConstant: 96).isActive = true

        let title = NSTextField(labelWithString: "Welcome to List")
        title.font = .systemFont(ofSize: 28, weight: .bold)

        let intro = NSTextField(wrappingLabelWithString:
            "List builds a private, searchable memory of files you choose. " +
            "The catalog stays in List’s sandbox on this Mac.")
        intro.font = .systemFont(ofSize: 14)
        intro.textColor = .secondaryLabelColor

        let folderTitle = NSTextField(labelWithString: "1. Choose what List may index")
        folderTitle.font = .systemFont(ofSize: 15, weight: .semibold)
        folderLabel.textColor = .secondaryLabelColor
        folderLabel.maximumNumberOfLines = 3
        let chooseButton = NSButton(title: "Choose Folders…", target: self,
                                    action: #selector(chooseFolders))
        chooseButton.bezelStyle = .rounded

        let activityTitle = NSTextField(labelWithString: "2. Optional activity context")
        activityTitle.font = .systemFont(ofSize: 15, weight: .semibold)
        activityButton.target = self
        activityButton.action = #selector(activityChanged)
        activityButton.state = .off
        let activityDetail = NSTextField(wrappingLabelWithString:
            "If enabled, List records app names, focused window/document titles, " +
            "idle time, and interaction type (click, key, or scroll) locally. " +
            "It never stores typed keys or pointer coordinates. macOS will ask " +
            "separately for Accessibility and Input Monitoring permission.")
        activityDetail.font = .systemFont(ofSize: 12)
        activityDetail.textColor = .secondaryLabelColor

        let privacyButton = NSButton(title: "Read Privacy Policy", target: self,
                                     action: #selector(openPrivacy))
        privacyButton.isBordered = false
        privacyButton.contentTintColor = .linkColor
        continueButton.target = self
        continueButton.action = #selector(finish)
        continueButton.bezelStyle = .rounded

        let buttons = NSStackView(views: [privacyButton, NSView(), continueButton])
        buttons.orientation = .horizontal
        buttons.alignment = .centerY

        let stack = NSStackView(views: [
            icon, title, intro,
            folderTitle, folderLabel, chooseButton,
            activityTitle, activityButton, activityDetail,
            buttons,
        ])
        stack.orientation = .vertical
        stack.alignment = .leading
        stack.spacing = 12
        stack.edgeInsets = NSEdgeInsets(top: 28, left: 32, bottom: 24, right: 32)
        stack.translatesAutoresizingMaskIntoConstraints = false

        let container = NSView()
        container.addSubview(stack)
        NSLayoutConstraint.activate([
            stack.topAnchor.constraint(equalTo: container.topAnchor),
            stack.bottomAnchor.constraint(equalTo: container.bottomAnchor),
            stack.leadingAnchor.constraint(equalTo: container.leadingAnchor),
            stack.trailingAnchor.constraint(equalTo: container.trailingAnchor),
            container.widthAnchor.constraint(equalToConstant: 620),
            intro.widthAnchor.constraint(equalToConstant: 556),
            folderLabel.widthAnchor.constraint(equalToConstant: 556),
            activityDetail.widthAnchor.constraint(equalToConstant: 556),
            buttons.widthAnchor.constraint(equalToConstant: 556),
        ])
        view = container
        refreshFolders()
    }

    @objc private func chooseFolders() {
        AuthorizedFolderStore.shared.chooseFolders()
        refreshFolders()
    }

    @objc private func activityChanged() {}

    @objc private func openPrivacy() {
        if let url = ListDistribution.privacyDocument { NSWorkspace.shared.open(url) }
    }

    @objc private func finish() {
        guard !AuthorizedFolderStore.shared.activeURLs.isEmpty else {
            NSSound.beep()
            return
        }
        onFinish?(activityButton.state == .on)
    }

    private func refreshFolders() {
        let urls = AuthorizedFolderStore.shared.activeURLs
        folderLabel.stringValue = urls.isEmpty
            ? "No folders selected"
            : urls.map(\.path).joined(separator: "\n")
        continueButton.isEnabled = !urls.isEmpty
    }
}
