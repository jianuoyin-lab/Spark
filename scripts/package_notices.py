"""Collect the license texts belonging to the exact build environment."""
import json
from importlib.metadata import distribution
from pathlib import Path
import shutil
import sys

root = Path(__file__).resolve().parents[1]
app = Path(sys.argv[1]).resolve()
if not (app / "Spark.exe").is_file():
    raise RuntimeError("Expected a freshly built Spark directory")
shutil.copyfile(root / "LICENSE", app / "LICENSE.txt")
shutil.copyfile(root / "THIRD_PARTY_NOTICES.md", app / "THIRD_PARTY_NOTICES.md")
shutil.copyfile(root / "PRIVACY.md", app / "PRIVACY.md")
out = app / "licenses"
shutil.copytree(root / "licenses", out)
shutil.copyfile(Path(sys.base_prefix) / "LICENSE.txt", out / "Python-LICENSE.txt")
versions = {"Python": sys.version.split()[0]}
for name in ["playwright", "greenlet", "pyee", "typing_extensions", "pyinstaller",
             "PySide6-Essentials", "shiboken6"]:
    dist = distribution(name)
    versions[name] = dist.version
    if name in ("PySide6-Essentials", "shiboken6"):
        if dist.version != "6.11.1":
            raise RuntimeError("Update the corresponding sources and license inventory before upgrading Qt")
        continue
    texts = [f for f in dist.files if ".dist-info/licenses/" in str(f)]
    if not texts:
        raise RuntimeError(f"Missing license for {name}")
    for file in texts:
        shutil.copyfile(dist.locate_file(file), out / (name + "-" + file.name))
(out / "versions.json").write_text(json.dumps(versions, indent=2) + "\n", encoding="utf-8")
for f in app.rglob("*"):
    n = f.name.lower()
    if f.is_symlink() or n in ("chrome-profile", "cookies", "local state", "login data", "user data") or (
        n.endswith((".sqlite", ".sqlite3", ".db", ".log", ".jsonl", ".env", ".pem", ".key")) or
        "virtualkeyboard" in n or n in ("qt6pdf.dll", "qpdf.dll") or n.startswith("qt6qml")
    ):
        raise RuntimeError(f"Unexpected file in bundle: {f}")
for name in ("GPL-3.0-only.txt", "LGPL-3.0-only.txt"):
    if not (out / name).is_file():
        raise RuntimeError(f"Missing license text: {name}")
