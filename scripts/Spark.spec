# -*- mode: python ; coding: utf-8 -*-
from pathlib import Path
from PyInstaller.utils.hooks import collect_all

root = Path(SPECPATH).parent
assets = root / "assets"
data, binaries, hidden = collect_all("playwright")
a = Analysis(
    [str(root / "spark_standalone" / "desktop.py")],
    pathex=[str(root)],
    binaries=binaries,
    datas=[(str(assets / "spark.ico"), "assets"), *data],
    hiddenimports=["playwright.sync_api", *hidden],
    excludes=["PySide6.QtVirtualKeyboard", "PySide6.QtPdf", "PySide6.QtQml", "PySide6.QtQuick"],
)

# Qt's generic hooks also collect unrelated image, input and QML plugins.
qt_modules = {"qt6core.dll", "qt6gui.dll", "qt6widgets.dll", "qt6network.dll"}
qt_plugins = {
    "platforms/qwindows.dll", "platforms/qoffscreen.dll",
    "imageformats/qico.dll", "styles/qmodernwindowsstyle.dll",
}

def needed(entry):
    path = entry[0].replace(chr(92), "/").lower()
    if not path.startswith("pyside6/"):
        return True
    if path.startswith("pyside6/plugins/"):
        return path.removeprefix("pyside6/plugins/") in qt_plugins
    if path.startswith("pyside6/qt6") and path.endswith(".dll"):
        return path.split("/")[-1] in qt_modules
    return not path.startswith(("pyside6/translations/", "pyside6/qml/")) and not path.endswith("/opengl32sw.dll")

a.binaries = [entry for entry in a.binaries if needed(entry)]
a.datas = [entry for entry in a.datas if needed(entry)]
pyz = PYZ(a.pure)
exe = EXE(pyz, a.scripts, [], exclude_binaries=True, name="Spark",
          console=False, upx=False, icon=str(assets / "spark.ico"))
coll = COLLECT(exe, a.binaries, a.datas, strip=False, upx=False, name="Spark")
