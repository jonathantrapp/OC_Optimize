# Third-party software in the OC Optimize Windows distribution

OC Optimize itself is licensed under the Apache License 2.0 (`LICENSE`,
`NOTICE`). The portable distribution also contains the components below,
each under its own license. The full license texts are in this folder.

| Component | Where in the bundle | License | Text |
|---|---|---|---|
| CPython 3.12 runtime and standard library | `oc-optimize/_internal/` (`python312.dll`, `base_library.zip`, `*.pyd`) | PSF License Agreement (plus the notices for components bundled with CPython) | `Python-PSF.txt` |
| Qt 6 (QtCore, QtGui, QtWidgets and platform plugins) | `oc-optimize/_internal/PySide6/` (`Qt6*.dll`, `plugins/`) | GNU LGPL v3 | `LGPL-3.0.txt`, `GPL-3.0.txt` |
| PySide6 and Shiboken6 6.12 (Qt for Python) | `oc-optimize/_internal/PySide6/`, `oc-optimize/_internal/shiboken6/` | GNU LGPL v3 | `LGPL-3.0.txt`, `GPL-3.0.txt` |
| PyInstaller bootloader | the three `.exe` launchers in `oc-optimize/` | GPL v2 or later with the PyInstaller bootloader exception | `PyInstaller.txt` |
| NVOC tools (`nvoc-cli`, CUDA stressor), patched, and their Rust crates | `native/` | Apache License 2.0 | `native/NVOC-LICENSE.txt`, `native/NVOC-NOTICE.txt` |
| NVIDIA NVRTC runtime 12.9 (`nvrtc64_120_0.dll`, `nvrtc-builtins64_129.dll`) | `native/` | NVIDIA CUDA NVRTC license | `native/NVIDIA-CUDA-NVRTC-LICENSE.txt` |

## Qt and PySide6 (LGPL v3)

Qt and PySide6 are dynamically linked: they are shipped as separate,
unmodified DLLs and Python extension modules, so you can replace them with
your own build of the same version. The corresponding source code is
available from the Qt Project:

- Qt: https://download.qt.io/official_releases/qt/
- Qt for Python (PySide6, Shiboken6): https://download.qt.io/official_releases/QtForPython/
  and https://code.qt.io/cgit/pyside/pyside-setup.git/

OC Optimize does not modify Qt or PySide6.
