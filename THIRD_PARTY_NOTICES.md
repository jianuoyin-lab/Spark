# Third-party notices · Spark 1.0.7

Spark is derived from Mooner. Copyright (c) 2026 Mooner contributors. The original MIT license is included. Third-party code remains under its respective licenses.

## Qt libraries

Qt 6.11.1, PySide6 Essentials 6.11.1 and Shiboken6 6.11.1 are used under LGPL-3.0-only. Copyright (C) The Qt Company Ltd. and other contributors. Spark dynamically loads the unmodified libraries. See licenses/LGPL-3.0-only.txt and licenses/GPL-3.0-only.txt. Recipients may modify, replace or relink the libraries and reverse engineer the application to debug those changes. The libraries come without warranty.

The Windows package contains the Qt Core, GUI, Widgets and Network components from qtbase. The project does not require Qt Virtual Keyboard, Qt PDF, QML or Qt Quick. The files under _internal/PySide6 and _internal/shiboken6 can be replaced with compatible builds while Spark is closed. To rebuild the application with a compatible modified binding, install it in the build environment and rerun the PyInstaller spec. The project source and these two unmodified corresponding source archives are supplied separately alongside the Windows executable. Redistributors should keep those downloads available together.

- [Qt Base 6.11.1 source](https://download.qt.io/official_releases/qt/6.11/6.11.1/submodules/qtbase-everywhere-src-6.11.1.tar.xz) · SHA-256 d9594a31228aa23ad6b531719a29b45f0f3989fe6c136d45767ea179f233c1ac
- [Qt for Python 6.11.1 source, including Shiboken](https://download.qt.io/official_releases/QtForPython/pyside6/PySide6-6.11.1-src/pyside-setup-everywhere-src-6.11.1.tar.xz) · SHA-256 6ffd9835bb0dd2c56f061d62f1616bb1707cfc0202b80e3165d6be087f3965e2

## Other components

The installer includes the build inventory in licenses/versions.json, with license texts under licenses/. Playwright's driver and its own third-party notices remain in _internal/playwright/driver/.

| Component | Terms |
| --- | --- |
| CPython | Python Software Foundation license and associated notices |
| Playwright for Python and driver | Apache-2.0 and bundled notices, including the Node runtime |
| greenlet | MIT and PSF licenses |
| pyee | MIT |
| typing_extensions | PSF |
| PyInstaller bootloader | GPL with PyInstaller bootloader exception, see pyinstaller-COPYING.txt |
| SQLite | Public domain dedication, https://sqlite.org/copyright.html |
| OpenSSL 3 | Apache-2.0, Copyright The OpenSSL Project Authors |
| Microsoft runtime libraries | Microsoft redistributable terms |

Inno Setup builds the Windows installer. Pillow is used only when regenerating the application icon. Chrome is installed separately by the user. This application is independent and has no endorsement from Douyin or any referenced third party.
