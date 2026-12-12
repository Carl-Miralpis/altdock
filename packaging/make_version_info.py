"""Write build/version_info.txt (the exe's Properties > Details) from altdock.__version__."""

import re
from pathlib import Path

root = Path(__file__).resolve().parent.parent
init = (root / "src" / "altdock" / "__init__.py").read_text(encoding="utf-8")
version = re.search(r'__version__ = "(\d+\.\d+\.\d+)"', init).group(1)
numbers = (*map(int, version.split(".")), 0)
fields = {
    "CompanyName": "Carl Von Alexi B. Miralpis",
    "FileDescription": "AltDock",
    "FileVersion": version,
    "InternalName": "altdock",
    "LegalCopyright": "MIT License",
    "OriginalFilename": "altdock.exe",
    "ProductName": "AltDock",
    "ProductVersion": version,
}
strings = ", ".join(f"StringStruct({k!r}, {v!r})" for k, v in fields.items())
out = root / "build" / "version_info.txt"
out.parent.mkdir(exist_ok=True)
out.write_text(
    f"VSVersionInfo(ffi=FixedFileInfo(filevers={numbers}, prodvers={numbers}), kids=["
    f"StringFileInfo([StringTable('040904B0', [{strings}])]), "
    "VarFileInfo([VarStruct('Translation', [1033, 1200])])])\n",
    encoding="utf-8",
)
print(version)
