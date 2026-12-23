#!/usr/bin/env python3
"""Copy the old myBro data to an isolated Gecko profile without plaintext password files."""
import argparse
import csv
import json
import os
import stat
from pathlib import Path
import plistlib
import subprocess
import sys
import time
from urllib.parse import urlsplit
sys.path.insert(0,str(Path(__file__).resolve().parent/'tests'))
from runtime import Firefox, ROOT, read_child

DEFAULT=Path.home()/'Library/Application Support/myBro Firefox/Profiles/Default'


def read_legacy():
    result=subprocess.run(['defaults','export','org.openstvor.browser','-'],capture_output=True,check=True)
    preferences=plistlib.loads(result.stdout)
    state=preferences.pop('browser-state',None)
    if not isinstance(state,bytes):raise ValueError('The old myBro profile has no session')
    downloads=preferences.pop('download-history',b'[]')
    data={'browser':json.loads(state),'downloads':json.loads(downloads),'preferences':{k:v for k,v in preferences.items() if isinstance(v,(str,bool,int,float))}}
    return data


def read_passwords():
    bridge=ROOT/'.build/firefox/keychain-bridge'
    source=ROOT/'Firefox/Keychain.swift'
    if not bridge.exists() or bridge.stat().st_mtime<source.stat().st_mtime:
        subprocess.run(['swiftc','-module-cache-path',str(ROOT/'.build/modules'),str(source),'-o',str(bridge)],check=True,capture_output=True)
    result=subprocess.run([str(bridge),'--transfer'],capture_output=True)
    if result.returncode:raise RuntimeError('Keychain unavailable. Wake and unlock the Mac, then retry with --passwords-only. The source was not modified.')
    return json.loads(result.stdout)


def read_password_csv(path):
    entries, skipped = [], 0
    with path.open(encoding='utf-8-sig', newline='') as stream:
        rows = csv.DictReader(stream)
        if not {'url', 'username', 'password'} <= set(rows.fieldnames or []):
            raise ValueError('Password CSV must contain url, username and password columns')
        for index, row in enumerate(rows, 1):
            if index > 100000:
                raise ValueError('Password CSV is too large')
            url = urlsplit(row.get('url') or '')
            if url.scheme not in ('http', 'https'):
                skipped += 1
                continue
            if not url.hostname or url.username or url.password or row.get('username') is None or not row.get('password') or len(row['password']) > 4096:
                raise ValueError(f'Invalid password CSV row {index}')
            _ = url.port
            entries.append({'origin': row['url'], 'username': row['username'], 'password': row['password']})
    return entries, skipped


def prepare_destination(profile):
    profile = Path(profile).absolute()
    if not profile.name or profile.is_symlink() or ".." in profile.parts:
        raise ValueError("Choose a real profile directory")
    profile = profile.parent.resolve() / profile.name
    for parent in profile.parents:
        if not parent.exists():
            continue
        info = parent.stat()
        if info.st_uid not in (0, os.getuid()) or (info.st_mode & 0o022 and not info.st_mode & stat.S_ISVTX):
            raise ValueError("Unsafe profile parent")
    profile.mkdir(mode=0o700, parents=True, exist_ok=True)
    info = profile.lstat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or stat.S_IMODE(info.st_mode) != 0o700:
        raise ValueError("Destination must be a private directory owned by this user (0700)")
    def fail(error):
        raise error
    for root, dirs, files in os.walk(profile, onerror=fail):
        for name in dirs + files:
            child = (Path(root) / name).lstat()
            regular = stat.S_ISREG(child.st_mode) and child.st_nlink == 1
            if (not (regular or stat.S_ISDIR(child.st_mode)) or
                    child.st_uid != os.getuid() or child.st_mode & 0o022):
                raise ValueError("Unsafe file in destination profile")
    if any(profile.iterdir()):
        if not (profile/'prefs.js').exists() or (profile/'user.js').exists() or (profile/'MarionetteActivePort').exists():
            raise ValueError("Choose an empty directory or a closed migrated profile")
        directory = os.open(profile, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            prefs = read_child(directory, "prefs.js", 16 * 1024 * 1024)
        finally:
            os.close(directory)
        if b'user_pref("mybro.legacyImported", true);' not in prefs.splitlines():
            raise ValueError("Destination already has a profile; choose a new empty destination")
    return profile


def migrate(data,profile,passwords=False,passwords_only=False):
    profile = prepare_destination(profile)
    with Firefox(profile=profile) as browser:
        browser.wait('window.myBro?.ready')
        browser.js("const service=Cc['@mozilla.org/toolkit/profile-service;1'].getService(Ci.nsIToolkitProfileService),root=Services.dirsvc.get('ProfD',Ci.nsIFile);let profile=[...service.profiles].find(p=>p.rootDir.equals(root));if(!profile)profile=service.createProfile(root,'myBro Firefox','mybro-migration');service.defaultProfile=profile;service.flush();return true;")
        browser.socket.settimeout(180)
        browser.command('WebDriver:SetTimeouts',{'script':180000})
        if not passwords_only and browser.js('return Services.prefs.getBoolPref("mybro.legacyImported",false);'):
            print('Already migrated; no data changed.');return
        if passwords or (passwords_only and 'passwords' not in data):
            data['passwords']=read_passwords()
        if passwords_only:
            result=browser.async_js("const rows=arguments[0],done=arguments[arguments.length-1];ChromeUtils.importESModule('chrome://browser/content/mybro/library.sys.mjs').importPasswords(rows).then(count=>done({ok:true,passwords:count}),()=>done({ok:false}));",[data['passwords']])
            if not result.get('ok'):raise RuntimeError('Password import failed; source unchanged')
            print(json.dumps({'passwords':result['passwords']}));return
        result=browser.async_js("const data=arguments[0],done=arguments[arguments.length-1];ChromeUtils.importESModule('chrome://browser/content/mybro/library.sys.mjs').importLegacy(data,window,{replaceSession:true}).then(value=>{Services.prefs.setBoolPref('mybro.legacyImported',true);Services.prefs.savePrefFile(null);done({ok:true,value});},()=>done({ok:false,error:'Migration failed; the source remains intact. Inspect the destination before retrying.'}));",[data])
        if not result.get('ok'):raise RuntimeError(result.get('error'))
        browser.wait('gBrowser.tabs.length>0')
        time.sleep(2)
        print(json.dumps(result['value'],ensure_ascii=False))


def main():
    parser=argparse.ArgumentParser();parser.add_argument('--profile',type=Path,default=DEFAULT);parser.add_argument('--passwords',action='store_true');parser.add_argument('--passwords-only',action='store_true');parser.add_argument('--passwords-csv',type=Path);parser.add_argument('--fixture',type=Path);parser.add_argument('--inspect',action='store_true');args=parser.parse_args()
    if args.passwords_csv:
        if args.passwords or args.fixture:parser.error('--passwords-csv cannot be combined with --passwords or --fixture')
        entries,skipped=read_password_csv(args.passwords_csv)
        data={'passwords':entries};args.passwords_only=True
        print(json.dumps({'csvWebLogins':len(entries),'skippedNonWebLogins':skipped}))
        if args.inspect:return
    else:data=json.loads(args.fixture.read_text()) if args.fixture else read_legacy()
    if args.inspect:
        state=data['browser'];print(json.dumps({k:len(state.get(k,[])) for k in ['tabs','groups','history','bookmarks','bookmarkFolders','closed']}));return
    migrate(data,args.profile,args.passwords,args.passwords_only)


if __name__=='__main__':main()
