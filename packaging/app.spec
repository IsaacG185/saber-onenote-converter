# Build with:  pyinstaller packaging/app.spec
import sys
from pathlib import Path

root = Path(SPECPATH).parent
sys.path.insert(0, str(root))
from saber2onenote import __version__

name = "saber-onenote-converter" if sys.platform.startswith("linux") else "Saber OneNote Converter"
extra = []
if sys.platform == "win32":  # the helper that talks to OneNote
    from saber2onenote.desktop import compile_helper

    helper = root / "build" / "OneNoteBridge.exe"
    helper.parent.mkdir(exist_ok=True)
    compile_helper(helper)
    extra = [(str(helper), "saber2onenote")]
analysis = Analysis(
    [str(root / "packaging" / "launch.py")],
    pathex=[str(root)],
    datas=[(str(root / "saber2onenote" / "icon.png"), "saber2onenote"),
           (str(root / "LICENSE"), "."), *extra],
    hiddenimports=["resvg_py", "pypdfium2", "msal", "PIL.ImageCms"],
    excludes=["tkinter", "numpy", "PySide6.QtNetwork", "PySide6.QtQml", "PySide6.QtQuick"],
)
archive = PYZ(analysis.pure)

if sys.platform.startswith("linux"):  # a single file
    EXE(archive, analysis.scripts, analysis.binaries, analysis.datas, name=name, console=False)
else:  # a folder, which starts faster; the installer or .app hides it from users
    program = EXE(archive, analysis.scripts, exclude_binaries=True, name=name, console=False,
                  icon=str(root / "packaging" / "icon.ico") if sys.platform == "win32" else None)
    files = COLLECT(program, analysis.binaries, analysis.datas, name=name)
    if sys.platform == "darwin":
        BUNDLE(files, name=f"{name}.app", icon=str(root / "packaging" / "icon.icns"),
               bundle_identifier="io.github.saber2onenote", version=__version__)
