import AppKit
import Foundation
import Combine
import WebKit

@main
struct SiteIconTests {
    @MainActor static func main() {
        _ = NSApplication.shared
        let base = URL(string: CommandLine.arguments[1])!
        var finished = false
        Task { @MainActor in
            do {
                try await check(base)
                finished = true
            } catch {
                fatalError("Icon tests failed: \(error)")
            }
        }
        while !finished { RunLoop.main.run(until: Date().addingTimeInterval(0.01)) }
    }

    @MainActor private static func check(_ base: URL) async throws {
        let legacy = try JSONDecoder().decode(Page.self, from: Data("{\"title\":\"Legacy\",\"url\":\"https://example.org/path\"}".utf8))
        assert(legacy.iconURL == nil)
        for value in ["http://127.0.0.1/icon", "http://[::1]/icon", "https://192.168.1.1/icon",
                      "https://example.org:8443/icon", "https://other.invalid/icon"] {
            let icon = URL(string: value)!
            let external = Page(title: "External", url: legacy.url, iconURL: icon)
            assert(!SiteIcons.sources(for: external).contains(icon))
        }
        assert(SiteIcons.sources(for: legacy) == [URL(string: "https://example.org/favicon.ico")!])
        assert(SiteIcons.sources(for: Page(title: "File", url: URL(fileURLWithPath: "/tmp/icon"))).isEmpty)
        assert(SiteIcons.decode(Data("invalid".utf8)) == nil)

        let page = Page(title: "Restored tab", url: base.appending(path: "unopened-page"))
        let suite = "myBro.icons.tests.\(UUID().uuidString)"
        let defaults = UserDefaults(suiteName: suite)!
        defer { defaults.removePersistentDomain(forName: suite) }
        var state = BrowserData()
        state.tabs = [SavedTab(), SavedTab(page: page),
                      SavedTab(page: Page(title: "Known icon", url: base.appending(path: "known"),
                                          iconURL: base.appending(path: "site-icon.png")))]
        state.selected = 0
        defaults.set(try JSONEncoder().encode(state), forKey: "browser-state")
        let browser = Browser(defaults: defaults)
        let inactive = browser.tabs[1]
        assert(inactive.view == nil)
        assert(browser.siteIcons.candidates(for: page).first == base.appending(path: "site-icon.png"))
        let web = browser.prepare(browser.active!)
        let window = NSWindow(contentRect: NSRect(x: 0, y: 0, width: 700, height: 420),
                              styleMask: .borderless, backing: .buffered, defer: false)
        window.contentView = web
        web.load(URLRequest(url: base))
        let deadline = Date().addingTimeInterval(8)
        while browser.active?.saved.page?.iconURL == nil && Date() < deadline {
            try await Task.sleep(for: .milliseconds(20))
        }
        assert(browser.active?.saved.page?.iconURL == base.appending(path: "site-icon.png"))
        let icons = browser.siteIcons
        let sources = icons.candidates(for: page)
        while icons.cached(sources) == nil && Date() < deadline {
            try await Task.sleep(for: .milliseconds(20))
        }
        assert(icons.cached(sources) != nil)
        assert(inactive.view == nil)
        for path in ["large", "invalid", "redirect"] {
            let probe = Page(title: path, url: base, iconURL: base.appending(path: path))
            await icons.load(for: probe, in: web)
            assert(icons.cached([probe.iconURL!]) == nil)
        }
        assert(icons.cached([base.appending(path: "favicon.ico")]) != nil)
        let (bytes, _) = try await URLSession.shared.data(from: base.appending(path: "counts"))
        let counts = try JSONSerialization.jsonObject(with: bytes) as! [String: Any]
        let requests = counts["requests"] as! [String: Int]
        assert(requests["/redirect"] == 1 && requests["/blocked"] == nil)
        assert(requests["/unopened-page"] == nil)
        assert(counts["cookies"] as? Bool == false)
        window.contentView = nil
        print("WebKit icon discovery, cache, fallback, size, origin and redirect checks passed.")
    }
}
