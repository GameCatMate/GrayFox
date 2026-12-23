"""Real Gecko I/O on an isolated Mac profile, with non-local connections disabled."""
import json
import os
from pathlib import Path
import tempfile
from unittest.mock import patch

import runtime
from test_runtime import task


def main():
    with tempfile.TemporaryDirectory() as td, patch.dict(os.environ, HOME=td, CFFIXED_USER_HOME=td,
            TMPDIR=td, MOZ_HEADLESS="1", MOZ_DISABLE_NONLOCAL_CONNECTIONS="1"):
        root = Path(td)
        # macOS adds deny-delete ACLs if it has to create these standard home directories.
        for name in ("Library", "Library/Application Support", "Downloads"):
            (root / name).mkdir(mode=0o700)
        profile = root / "test"
        profile.mkdir(mode=0o700)
        (profile / "grayfox-sync-config.json").write_text('{"enabled":false}')
        prefs = {
            "network.captive-portal-service.enabled": False, "network.connectivity-service.enabled": False,
            "network.trr.mode": 5, "network.dns.forceResolve": "127.0.0.1",
            "network.proxy.type": 1, "network.proxy.http": "127.0.0.1", "network.proxy.http_port": 1,
            "network.proxy.ssl": "127.0.0.1", "network.proxy.ssl_port": 1,
            "services.settings.server": "http://127.0.0.1:1/v1",
            "browser.startup.page": 0, "browser.startup.homepage": "about:blank",
        }
        (profile / "prefs.js").write_text("".join(
            f'user_pref("{k}", {json.dumps(v)});\n' for k, v in prefs.items()))
        target = root / "existing"
        target.write_bytes(b"untouched")
        link = root / "link"
        link.symlink_to(target)
        new = root / "new"
        with runtime.Firefox(profile) as browser:
            browser.wait("window.myBro?.ready")
            chrome = (Path(__file__).resolve().parents[1] / "chrome").as_uri() + "/"
            outcome = task(browser, """
                const protocol = Services.io.getProtocolHandler("resource").QueryInterface(Ci.nsIResProtocolHandler);
                protocol.setSubstitution("grayfox-fixture", Services.io.newURI(arguments[0]));
                const lib = ChromeUtils.importESModule("resource://grayfox-fixture/library.sys.mjs");
                const results = [];
                for (const path of arguments[1]) {
                  try {
                    await lib.saveArchive(path, new Uint8Array([5,6,7]));
                    results.push(true);
                  } catch(e) {
                    if (e.result !== Cr.NS_ERROR_FILE_ALREADY_EXISTS) throw e;
                    results.push(false);
                  }
                }
                const list = await lib.downloads.getList(lib.downloads.PUBLIC);
                const before = (await list.getAll()).length;
                const downloads = [{failed:{}}, {complete:{}}].map((state,startedAt)=>({
                    state, startedAt, sourceURL:"https://example.invalid/item?private",
                    destination:arguments[2]
                }));
                await lib.importProfile({browser:{tabs:[],groups:[]}, downloads},window);
                const rows = await lib.importedDownloads();
                if (rows.length!==2 || rows.some(d=>d.url!=="https://example.invalid/item" || "target" in d)
                    || (await list.getAll()).length!==before) throw Error("unexpected download state");
                await lib.clearImportedDownloads();
                if ((await lib.importedDownloads()).length) throw Error("history not cleared");
                return results;
            """, [chrome, [str(link), str(target), str(new)], target.as_uri()])
            assert outcome == [False, False, True], outcome
            assert link.is_symlink() and target.read_bytes() == b"untouched"
            assert new.read_bytes() == bytes([5, 6, 7]) and new.stat().st_mode & 0o777 == 0o600
        assert not (profile / "user.js").exists() and not (profile / "process.log").exists()
    print("PASS isolated connection, exclusive file creation and display-only download history")


if __name__ == "__main__":
    main()
