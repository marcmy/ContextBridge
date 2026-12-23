"""Build the per-user Windows installer with Python 3.12 x64."""
import os
import struct
import sys
import tomllib
from pathlib import Path

from importlib.metadata import distributions

from cx_Freeze import Executable, bdist_msi, setup
from cx_Freeze.command._pydialog import PyDialog
from PySide6.QtCore import QBuffer, QIODevice
from PySide6.QtGui import QImage, QPainter
from PySide6.QtSvg import QSvgRenderer

ROOT = Path(__file__).resolve().parents[2]
SRC = ROOT / "src" / "contextbridge"
ASSETS = SRC / "ui" / "assets"
BUILD = ROOT / "build" / "windows"
BUILD.mkdir(parents=True, exist_ok=True)
os.chdir(BUILD)
sys.path.insert(0, str(ROOT / "src"))
project = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]


def make_icon():
    icon = BUILD / "ContextBridge.ico"
    svg = QSvgRenderer(str(ASSETS / "icon.svg"))
    if not svg.isValid():
        raise ValueError("Invalid ContextBridge icon")
    # Preserve the multi-resolution Windows icon without a separate image library.
    sizes = (16, 24, 32, 48, 64, 128, 256)
    entries = []
    payloads = []
    offset = 6 + 16 * len(sizes)
    for size in sizes:
        image = QImage(size, size, QImage.Format.Format_RGBA8888)
        image.fill(0)
        painter = QPainter(image)
        svg.render(painter)
        painter.end()
        buffer = QBuffer()
        if not buffer.open(QIODevice.OpenModeFlag.WriteOnly) or not image.save(buffer, "PNG"):
            raise ValueError(f"Failed to render ContextBridge icon at {size}px")
        payload = bytes(buffer.data())
        # ICO encodes a dimension of 256 as zero.
        dimension = size % 256
        entries.append(struct.pack("<BBBBHHII", dimension, dimension, 0, 0, 1, 32,
                                   len(payload), offset))
        payloads.append(payload)
        offset += len(payload)
    icon.write_bytes(struct.pack("<HHH", 0, 1, len(sizes)) + b"".join(entries + payloads))
    return str(icon)


class Installer(bdist_msi):
    """One confirmation page, followed by standard MSI progress and maintenance."""

    def finalize_options(self):
        super().finalize_options()
        # cx_Freeze otherwise embeds the absolute build checkout in component IDs.
        for name in self.separate_components:
            self.separate_components[name] = "App_" + Path(name).stem

    def add_select_directory_dialog(self):
        dialog = PyDialog(self.db, "SelectDirectoryDlg", x=self.x, y=self.y, w=self.width,
                          h=self.height, attr=self.modal, title=self.title,
                          first="Next", default="Next", cancel="Cancel")
        dialog.title("Install ContextBridge")
        dialog.text("Intro", 15, 48, 335, 32, 3,
                    "Continue your coding conversations in Codex, Claude Code or Antigravity.")
        dialog.text("Contents", 15, 94, 335, 45, 3,
                    "Setup includes Python and the Antigravity SDK. You can open ContextBridge "
                    "from the Start menu. Install the clients you use separately.")
        dialog.text("Location", 15, 155, 335, 18, 3, r"{\DlgFontBold8}Install for this Windows account")
        dialog.text("Path", 15, 176, 335, 42, 3, "[TARGETDIR]")
        dialog.text("Privacy", 15, 228, 335, 25, 3, "Setup leaves your existing conversations in place.")
        dialog.nextbutton("&Install", "Cancel").event("EndDialog", "Return")
        dialog.cancelbutton("Cancel", "Next").event("SpawnDialog", "CancelDlg")

    def add_ui(self):
        super().add_ui()
        # Omit the unused license dialog and launch by installed file ID, including
        # when the profile directory contains spaces.
        self.db.OpenView("DELETE FROM `InstallUISequence` WHERE `Action`='LicenseAgreementDlg'").Execute(None)
        self.db.OpenView("UPDATE `CustomAction` SET `Type`=210, `Source`='ContextBridge.exe', "
                         "`Target`='' WHERE `Action`='VSDCA_Launch'").Execute(None)
        self.db.OpenView("UPDATE `Control` SET `Text`='Open ContextBridge' "
                         "WHERE `Dialog_`='ExitDialog' AND `Control`='LaunchOnFinish'").Execute(None)


def notices():
    yield ROOT / "scripts/windows/licenses", "licenses"
    yield Path(sys.base_prefix) / "LICENSE.txt", "licenses/Python.txt"
    for dist in distributions():
        for path in dist.files or ():
            if ".dist-info/" in str(path) and path.name.lower().startswith(("license", "notice", "copying")):
                yield path.locate(), f"licenses/{dist.name}/{path.name}"


icon = make_icon()
setup(
    cmdclass={"bdist_msi": Installer},
    name="ContextBridge",
    version=project["version"],
    description=project["description"],
    author="ContextBridge contributors",
    url="https://github.com/marcmy/ContextBridge",
    packages=[],
    executables=[
        Executable(SRC / "__main__.py", base="gui", target_name="ContextBridge.exe",
                   icon=icon, shortcut_name="ContextBridge", shortcut_dir="ProgramMenuFolder"),
        Executable(SRC / "_antigravity_harness.py", target_name="AntigravityWorker.exe"),
    ],
    options={
        "build_exe": {
            "build_exe": str(BUILD / "app"),
            "include_msvcr": True,
            "packages": ["google.antigravity", "google.protobuf", "pydantic", "anyio", "websockets"],
            "includes": ["PySide6.QtSvg", "google._upb._message", "zstandard.backend_c"],
            "excludes": ["tkinter", "unittest.test", "pytest", "PIL", "setuptools", "pip"],
            "include_files": [
                (ASSETS, "lib/contextbridge/ui/assets"),
                (ROOT / "LICENSE", "LICENSE.txt"),
                *notices(),
            ],
            "replace_paths": [("*", "")],
        },
        "bdist_msi": {
            "dist_dir": str(ROOT / "dist"),
            "output_name": "ContextBridge-Setup-x64.msi",
            "upgrade_code": "{53332789-3160-4AAA-957B-CBE01AD251EA}",
            "initial_target_dir": r"[LocalAppDataFolder]Programs\ContextBridge",
            "directories": [("ProgramMenuFolder", "TARGETDIR", ".")],
            "all_users": False,
            "install_icon": icon,
            "launch_on_finish": True,
        },
    },
)
