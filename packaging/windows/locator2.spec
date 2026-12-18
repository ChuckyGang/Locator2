# PyInstaller recipe for Locator2.exe. From the repository folder:
#     pip install -r requirements.txt pyinstaller
#     pyinstaller packaging/windows/locator2.spec
# The program ends up in dist/Locator2/ (Locator2.exe and its _internal folder).
from pathlib import Path
from PyInstaller.utils.hooks import collect_data_files, collect_submodules

ROOT = Path(SPECPATH).resolve().parent.parent
icon = ROOT / "packaging" / "windows" / "locator2.ico"

a = Analysis(
    [str(ROOT / "packaging" / "windows" / "locator2_main.py")],
    pathex=[str(ROOT)],
    datas=[(str(ROOT / "web"), "web"),
           (str(ROOT / "locator2" / "templates"), "locator2/templates"),
           *collect_data_files("gerbonara"),
           *collect_data_files("pypdfium2"),
           *collect_data_files("pypdfium2_raw", include_py_files=False)],
    # locator2.extract is started as "Locator2.exe -m locator2.extract", never imported: list every module.
    hiddenimports=[f"locator2.{f.stem}" for f in (ROOT / "locator2").glob("*.py") if f.stem != "__init__"]
                  + collect_submodules("uvicorn"),
    excludes=["tkinter", "matplotlib", "IPython", "pytest"],
)
pyz = PYZ(a.pure)
exe = EXE(
    pyz, a.scripts,
    # UTF-8 mode: files are read as UTF-8 as on the Linux server, not in the Windows code page.
    [("X utf8", None, "OPTION")],          # "X utf8_mode=1" is silently ignored
    exclude_binaries=True,
    name="Locator2",
    console=True,           # the window shows the address and stops Locator2 when closed
    icon=str(icon) if icon.exists() else None,
    upx=False,              # packed programs upset virus scanners
)
coll = COLLECT(exe, a.binaries, a.datas, name="Locator2", upx=False)
