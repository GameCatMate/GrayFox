import AppKit
import ImageIO
import SwiftUI
import WebKit

@MainActor
final class SiteIcons: ObservableObject {
    @Published private var knownIcons: [WebsiteOrigin: URL] = [:]
    private let images = NSCache<NSURL, NSImage>()
    private static let maximumBytes = 512 * 1024

    init() {
        images.countLimit = 256
        images.totalCostLimit = 1024 * 1024
    }

    static func sources(for page: Page) -> [URL] {
        guard let origin = WebsiteOrigin(page.url), var root = URLComponents(url: page.url, resolvingAgainstBaseURL: false) else { return [] }
        root.path = "/favicon.ico"
        root.query = nil
        root.fragment = nil
        let candidates = [page.iconURL, root.url].compactMap { $0 }.filter { WebsiteOrigin($0) == origin }
        var seen: Set<URL> = []
        return candidates.filter { seen.insert($0).inserted }
    }

    func remember(_ iconURL: URL, for pageURL: URL) {
        guard let origin = WebsiteOrigin(pageURL), WebsiteOrigin(iconURL) == origin,
              knownIcons[origin] != iconURL else { return }
        knownIcons[origin] = iconURL
    }

    func candidates(for page: Page) -> [URL] {
        guard let origin = WebsiteOrigin(page.url) else { return [] }
        var shared = page
        shared.iconURL = knownIcons[origin]
        let explicit = [page.iconURL].compactMap { $0 }.filter { WebsiteOrigin($0) == origin }
        var seen: Set<URL> = []
        return (explicit + Self.sources(for: shared)).filter { seen.insert($0).inserted }
    }

    func cached(_ sources: [URL]) -> NSImage? {
        sources.lazy.compactMap { self.images.object(forKey: $0 as NSURL) }.first
    }

    // Only the live document may request an icon. Restored tabs use the cache.
    func load(for page: Page, in web: WKWebView) async {
        for url in Self.sources(for: page) {
            guard web.url == page.url, !Task.isCancelled else { return }
            if images.object(forKey: url as NSURL) != nil { return }
            let result = try? await web.callAsyncJavaScript("""
                const icon = new URL(address);
                if (icon.origin !== location.origin) return null;
                const response = await fetch(icon, {
                    mode: 'same-origin', credentials: 'omit', redirect: 'error',
                    referrerPolicy: 'no-referrer', signal: AbortSignal.timeout(8000)
                });
                if (!response.ok || !response.body) return null;
                const reader = response.body.getReader();
                let binary = '';
                try {
                    while (true) {
                        const {value, done} = await reader.read();
                        if (done) return btoa(binary);
                        if (binary.length + value.length > limit) return null;
                        for (let i = 0; i < value.length; i += 8192)
                            binary += String.fromCharCode(...value.subarray(i, i + 8192));
                    }
                } finally { await reader.cancel(); }
                """, arguments: ["address": url.absoluteString, "limit": Self.maximumBytes],
                in: nil, contentWorld: .defaultClient)
            guard web.url == page.url, let encoded = result as? String,
                  let data = Data(base64Encoded: encoded), let image = Self.decode(data) else { continue }
            images.setObject(image, forKey: url as NSURL, cost: 32 * 32 * 4)
            objectWillChange.send()
            return
        }
    }

    static func decode(_ data: Data) -> NSImage? {
        guard data.count <= maximumBytes, let source = CGImageSourceCreateWithData(data as CFData, nil),
              let image = CGImageSourceCreateThumbnailAtIndex(source, 0, [
                kCGImageSourceCreateThumbnailFromImageAlways: true,
                kCGImageSourceThumbnailMaxPixelSize: 32,
                kCGImageSourceShouldCacheImmediately: true
              ] as CFDictionary) else { return nil }
        return NSImage(cgImage: image, size: NSSize(width: 16, height: 16))
    }
}

struct SiteIcon: View {
    let page: Page
    @ObservedObject var icons: SiteIcons

    var body: some View {
        let sources = icons.candidates(for: page)
        return Group {
            if let image = icons.cached(sources) {
                Image(nsImage: image).resizable().scaledToFit()
            } else {
                Image(systemName: "globe").foregroundStyle(.secondary)
            }
        }
        .frame(width: 16, height: 16)
        .accessibilityHidden(true)
    }
}
