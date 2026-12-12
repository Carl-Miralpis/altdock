# -*- mode: python ; coding: utf-8 -*-
# One-folder release build. Run through packaging/build.ps1.
from pathlib import Path

root = Path(SPECPATH).parent
web = root / "src" / "altdock" / "web"

a = Analysis(
    [str(root / "src" / "altdock" / "__main__.py")],
    pathex=[str(root / "src")],
    # List files one by one: adding the whole folder also ships __pycache__.
    datas=[(str(web / n), "altdock/web") for n in ("index.html", "app.js", "style.css", "icon.png")],
    hiddenimports=["altdock.web"],
    excludes=["pytest", "tkinter"],
)
pyz = PYZ(a.pure)
exe = EXE(
    pyz, a.scripts, [],
    exclude_binaries=True,
    name="altdock",
    console=False,
    upx=False,
    icon=str(root / "assets" / "altdock.ico"),
    version=str(root / "build" / "version_info.txt"),
)
coll = COLLECT(exe, a.binaries, a.datas, name="altdock", upx=False)
