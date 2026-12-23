import WebKit

@MainActor enum TabAudio {
    static func update(_ web: WKWebView, muted: Bool) {
        // WebKit enforces suspension across frames, including new media and Web Audio.
        web.setAllMediaPlaybackSuspended(muted, completionHandler: nil)
    }
}
