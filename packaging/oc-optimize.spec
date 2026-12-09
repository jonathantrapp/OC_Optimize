# PyInstaller spec for the portable Windows x64 distribution.
#
#   pyinstaller --noconfirm --clean --distpath dist/bundle packaging/oc-optimize.spec
#
# One folder, dist/bundle/oc-optimize/, holds three programs sharing one
# _internal runtime (Python, Qt, the backend):
#
#   OC Optimize.exe        the desktop app (windowed)
#   oc-optimize-host.exe   console job host the app starts, hidden, for backend
#                          commands and the emulator's tools
#   oc-optimize.exe        the command-line backend (unchanged behaviour)
#
# The native NVOC bundle stays beside it in dist/bundle/native/ (built by
# scripts/build-native.ps1); oc_optimize.native finds it as ../native.

import re
from pathlib import Path

ROOT = Path(SPECPATH).parent
VERSION = re.search(r'__version__ = "([^"]+)"', (ROOT / "oc_optimize" / "__init__.py").read_text()).group(1)
ICON = str(ROOT / "oc_optimize_gui" / "data" / "icons" / "oc-optimize.ico")


def version_file(name, description):
    """A VERSIONINFO resource (file properties in Explorer)."""
    nums = [int(n) for n in re.findall(r"\d+", VERSION)[:4]]
    nums += [0] * (4 - len(nums))
    path = Path(workpath) / f"{name}-version.txt"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(f"""VSVersionInfo(
  ffi=FixedFileInfo(filevers={tuple(nums)}, prodvers={tuple(nums)}, mask=0x3f, flags=0x0,
                    OS=0x40004, fileType=0x1, subtype=0x0, date=(0, 0)),
  kids=[
    StringFileInfo([StringTable('040904B0', [
      StringStruct('CompanyName', 'OC Optimize project'),
      StringStruct('FileDescription', '{description}'),
      StringStruct('FileVersion', '{VERSION}'),
      StringStruct('InternalName', '{name}'),
      StringStruct('LegalCopyright', 'Apache-2.0; see LICENSE and NOTICE'),
      StringStruct('OriginalFilename', '{name}.exe'),
      StringStruct('ProductName', 'OC Optimize'),
      StringStruct('ProductVersion', '{VERSION}')])]),
    VarFileInfo([VarStruct('Translation', [1033, 1200])])
  ]
)
""", encoding="utf-8")
    return str(path)


EXCLUDES = ["tkinter", "unittest", "pydoc", "test", "lib2to3"]
QT_UNUSED = [f"PySide6.{m}" for m in (
    "QtNetwork", "QtQml", "QtQuick", "QtQuickWidgets", "QtSvg", "QtSvgWidgets", "QtPdf", "QtPdfWidgets",
    "QtWebEngineCore", "QtWebEngineWidgets", "QtMultimedia", "QtOpenGL", "QtOpenGLWidgets", "QtSql",
    "QtTest", "QtXml", "QtDBus", "QtCharts", "QtDataVisualization", "Qt3DCore")]

gui = Analysis(
    [str(ROOT / "packaging" / "oc_optimize_gui_entry.py")],
    pathex=[str(ROOT)],
    datas=[
        (str(ROOT / "oc_optimize" / "static"), "oc_optimize/static"),
        (str(ROOT / "oc_optimize_gui" / "data"), "oc_optimize_gui/data"),
        # The emulator's tools run as scripts (``--emulator-tool``) and import gpu.py by path.
        *[(str(p), "oc_optimize/emulator") for p in (ROOT / "oc_optimize" / "emulator").glob("*.py")],
    ],
    excludes=EXCLUDES + QT_UNUSED,
    noarchive=False,
)
cli = Analysis(
    [str(ROOT / "packaging" / "oc_optimize_entry.py")],
    pathex=[str(ROOT)],
    datas=[(str(ROOT / "oc_optimize" / "static"), "oc_optimize/static")],
    excludes=EXCLUDES + ["PySide6", "shiboken6"],
)

# Qt pieces the app never loads: software OpenGL (widgets render with the raster
# engine), Qt's own translations (the UI is English), SVG and network (no SVG
# assets, no networking), and image/platform plugins beyond ICO, Windows and the
# offscreen platform used by ``--render``.
DROP = re.compile(r"""(?ix)
    PySide6[\\/](opengl32sw\.dll|Qt6Network\.dll|Qt6Svg\.dll|translations[\\/].*)
  | PySide6[\\/]plugins[\\/](iconengines|generic)[\\/].*
  | PySide6[\\/]plugins[\\/]imageformats[\\/](?!qico\.dll).*
  | PySide6[\\/]plugins[\\/]platforms[\\/](qdirect2d|qminimal)\.dll
""")
gui.binaries = [b for b in gui.binaries if not DROP.match(b[0])]
gui.datas = [d for d in gui.datas if not DROP.match(d[0])]

gui_pyz = PYZ(gui.pure)
cli_pyz = PYZ(cli.pure)

app_exe = EXE(gui_pyz, gui.scripts, [], exclude_binaries=True, name="OC Optimize", console=False,
              icon=ICON, version=version_file("OC Optimize", "OC Optimize desktop app"), upx=False)
host_exe = EXE(gui_pyz, gui.scripts, [], exclude_binaries=True, name="oc-optimize-host", console=True,
               icon=ICON, version=version_file("oc-optimize-host", "OC Optimize job host"), upx=False)
cli_exe = EXE(cli_pyz, cli.scripts, [], exclude_binaries=True, name="oc-optimize", console=True,
              icon=ICON, version=version_file("oc-optimize", "OC Optimize command line"), upx=False)

COLLECT(app_exe, host_exe, cli_exe, gui.binaries, gui.datas, cli.binaries, cli.datas,
        name="oc-optimize", upx=False)
