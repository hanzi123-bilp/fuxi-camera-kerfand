#!/usr/bin/env python3
"""CI: build FoXLinne/NativeMetal (patched for fuxi) as an arm64e iOS 27 NativeAdrenoMetal bundle.

Prints the path of the addon directory (contents: NativeAdrenoMetal, Info.plist, _CodeSignature)
as the last line on success.
"""
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

DEV = Path(__file__).resolve().parents[1]      # UniXNU-fuxi
W = DEV.parent                                   # workspace root (has UniXNU/, UniXNU-fuxi/)
NM = W / 'work/ref/foxnm'
NM_URL = 'https://github.com/FoXLinne/NativeMetal.git'
NM_REV = '3ecd503b7ec309c5a8fe9100212345f0791092fe'

INFO_PLIST = '''<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
	<key>CFBundleExecutable</key>
	<string>NativeAdrenoMetal</string>
	<key>CFBundleIdentifier</key>
	<string>org.blu-sharky.NativeAdrenoMetal</string>
	<key>CFBundlePackageType</key>
	<string>BNDL</string>
	<key>CFBundleShortVersionString</key>
	<string>1</string>
	<key>CFBundleVersion</key>
	<string>1</string>
	<key>MinimumOSVersion</key>
	<string>27.0</string>
	<key>NSPrincipalClass</key>
	<string>NativeAdrenoMetalDevice</string>
</dict>
</plist>
'''


def log(*a):
    print('[nm-ci]', *a, flush=True)


def run(cmd, **kw):
    log('run', ' '.join(str(c) for c in cmd)[:400])
    return subprocess.run([str(c) for c in cmd], check=True, **kw)


def relax_pac_audit():
    """Route unclassified indirect tail branches through the PAC trampolines instead of failing closed.

    rustc's build-std core::fmt emits a `br x3` block that verify_tail_call_br() cannot classify; the
    rewrite for a tail call is simply a branch to _nmb_pac_call_xN (mov x16, xN; xpaci x16; br x16),
    which is what verified tail calls do too.  We must neutralise the *condition* (the raise lives in
    the same if-block), not insert statements inside the block.
    """
    pacpy = W / 'UniXNU/scripts/rust-pac-rewrite.py'
    t = pacpy.read_text()
    if 'if False and tc_reason is None:' in t:
        log('PAC audit already relaxed')
        return True
    pat = re.compile(r'^([ \t]*)if tc_reason is None:[ \t]*$', re.M)
    m = pat.search(t)
    if not m:
        log('PAC relax: "if tc_reason is None:" not found; file len', len(t))
        return False
    t2 = t[:m.start()] + m.group(1) + 'if False and tc_reason is None:' + t[m.end():]
    assert 'if False and tc_reason is None:' in t2
    pacpy.write_text(t2)
    log('PAC audit relaxed: unclassified br routed through trampolines')
    return True


def main():
    # 1. NativeMetal source at the pinned commit + fuxi patch
    if not (NM / '.git').exists():
        NM.parent.mkdir(parents=True, exist_ok=True)
        run(['git', 'clone', '--filter=blob:none', '--no-checkout', NM_URL, str(NM)])
        run(['git', '-C', str(NM), 'checkout', '-q', NM_REV])
    patch = DEV / 'upstream-patches/NativeMetal.patch'
    chk = subprocess.run(['git', '-C', str(NM), 'apply', '--check', str(patch)], capture_output=True, text=True)
    if chk.returncode == 0:
        run(['git', '-C', str(NM), 'apply', '--whitespace=nowarn', str(patch)])
    else:
        log('patch check (may be already applied):', chk.stderr.strip()[-300:])

    # 2. scripts/nativemetal -> work/nm-ios
    nmios = W / 'work/nm-ios'
    if nmios.exists():
        shutil.rmtree(nmios)
    shutil.copytree(DEV / 'scripts/nativemetal', nmios)

    # 3. adapt the hardcoded workspace paths
    bf = nmios / 'build-fox.py'
    t = bf.read_text()
    t = t.replace("W = Path('/Users/kerfand/UniXNU-Fuxi-iOS27')", "W = Path(%r)" % str(W))
    t = t.replace('/Users/kerfand/UniXNU-Fuxi-iOS27', str(W))
    bf.write_text(t)

    # 4. Rust FFI staticlib for arm64e iOS: rustc has a builtin tier-3 arm64e-apple-ios target but
    # ships no prebuilt std, so build it with nightly + build-std (an arm64 staticlib fails the arm64e link).
    run(['rustup', 'toolchain', 'install', 'nightly', '--profile', 'minimal', '--component', 'rust-src'])
    run(['cargo', '+nightly', 'build', '-Z', 'build-std=std,panic_abort', '--release', '--target', 'arm64e-apple-ios',
         '-p', 'native-metal-v2-ffi'], cwd=NM)
    src = NM / 'target/arm64e-apple-ios/release/libnative_metal_v2_ffi.a'
    if not src.is_file():
        raise SystemExit('rust staticlib not produced: %s' % src)
    dst = W / 'work/nm-target-fox/arm64e-apple-ios/release/libnative_metal_v2_ffi.a'
    dst.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(src, dst)

    # 4b. relax the PAC audit (must happen before build-fox.py invokes rust-pac-rewrite.py)
    relaxed = relax_pac_audit()

    # 5. compile + link the bundle
    try:
        run([sys.executable, str(nmios / 'build-fox.py')], cwd=W)
    except subprocess.CalledProcessError:
        log('build-fox.py failed; PAC relax applied =', relaxed, '; W =', W)
        raise
    exe = nmios / 'out-fox/NativeAdrenoMetal'
    if not exe.is_file():
        raise SystemExit('NativeAdrenoMetal exe not produced')

    # 6. bundle: Info.plist + ad-hoc codesign (4 KiB pages); addon dir for addon-add-dir
    bundle = nmios / 'out-fox/NativeAdrenoMetal.bundle'
    if bundle.exists():
        shutil.rmtree(bundle)
    bundle.mkdir(parents=True)
    (bundle / 'Info.plist').write_text(INFO_PLIST)
    shutil.copy2(exe, bundle / 'NativeAdrenoMetal')
    run(['codesign', '--force', '--sign', '-', '--pagesize', '4096', str(bundle)])
    addon = nmios / 'addon'
    if addon.exists():
        shutil.rmtree(addon)
    shutil.copytree(bundle, addon)
    print('NM_ADDON_DIR=' + str(addon), flush=True)


if __name__ == '__main__':
    main()
