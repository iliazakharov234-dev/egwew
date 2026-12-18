#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""Сборка единого исполняемого файла Monitor.exe (PyInstaller onefile, консоль).

Запуск из корня проекта:
    python scripts\\build_exe.py

Результат:
    dist\\Monitor.exe

Сборка ведётся во временной ASCII-папке %TEMP%\\opencode\\exe_build\\, поэтому
не зависит от кириллицы в пути проекта и не создаёт файлов build/ и .spec в
проекте. Используется только стандартная библиотека Python и установленный
PyInstaller; сторонние пакеты не устанавливаются.
"""
from __future__ import annotations

import hashlib
import importlib.util
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DIST_DIR = ROOT / "dist"
EXE_NAME = "Monitor.exe"
HIDDEN_IMPORTS = (
    "monitor.web.server",
    "monitor.web.api",
    "monitor.web.auth",
    "monitor.web.compat",
    "monitor.web.pages",
    "monitor.web.router",
    "importlib.util",
    "webbrowser",
)

VERSION_INFO = """# UTF-8
VSVersionInfo(
  ffi=FixedFileInfo(
    filevers=(1, 0, 0, 0),
    prodvers=(1, 0, 0, 0),
    mask=0x3f,
    flags=0x0,
    OS=0x40004,
    fileType=0x1,
    subtype=0x0,
    date=(0, 0)
  ),
  kids=[
    StringFileInfo([
      StringTable('040904b0', [
        StringStruct('CompanyName', 'Учебный проект'),
        StringStruct('FileDescription', 'Система мониторинга сетевой доступности веб-приложения'),
        StringStruct('FileVersion', '1.0.0.0'),
        StringStruct('InternalName', 'Monitor'),
        StringStruct('OriginalFilename', 'Monitor.exe'),
        StringStruct('ProductName', 'Мониторинг доступности'),
        StringStruct('ProductVersion', '1.0.0.0')
      ])
    ]),
    VarFileInfo([VarStruct('Translation', [1033, 1200])])
  ]
)
"""


class BuildError(Exception):
    """Понятная ошибка сборки Monitor.exe."""


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _copy_monitor_tree(src: Path, dst: Path) -> None:
    def ignore(_directory: str, names: list[str]) -> set[str]:
        return {
            name
            for name in names
            if name == "__pycache__" or name.endswith((".pyc", ".pyo"))
        }

    shutil.copytree(src, dst, ignore=ignore)


def _prepare_sources(src: Path) -> None:
    required = {
        "monitor": ROOT / "monitor",
        "packaging/exe_entry.py": ROOT / "packaging" / "exe_entry.py",
        "demo/target_app.py": ROOT / "demo" / "target_app.py",
        "docs/db_schema.sql": ROOT / "docs" / "db_schema.sql",
        "config/config.example.json": ROOT / "config" / "config.example.json",
    }
    missing = [rel for rel, path in required.items() if not path.exists()]
    if missing:
        raise BuildError(
            "не найдены исходные файлы: " + ", ".join(missing)
        )
    if not (ROOT / "monitor" / "web" / "static").is_dir():
        raise BuildError("не найдена папка monitor/web/static")

    _copy_monitor_tree(ROOT / "monitor", src / "monitor")
    (src / "demo").mkdir(parents=True, exist_ok=True)
    shutil.copyfile(ROOT / "demo" / "target_app.py", src / "demo" / "target_app.py")
    (src / "docs").mkdir(parents=True, exist_ok=True)
    shutil.copyfile(ROOT / "docs" / "db_schema.sql", src / "docs" / "db_schema.sql")
    (src / "config").mkdir(parents=True, exist_ok=True)
    shutil.copyfile(
        ROOT / "config" / "config.example.json",
        src / "config" / "config.example.json",
    )
    shutil.copyfile(ROOT / "packaging" / "exe_entry.py", src / "exe_entry.py")


def build() -> tuple[Path, int, str]:
    """Собирает Monitor.exe и возвращает (путь, размер, sha256)."""
    if importlib.util.find_spec("PyInstaller") is None:
        raise BuildError(
            "PyInstaller не установлен для текущего интерпретатора Python "
            f"({sys.executable})."
        )
    if os.name != "nt":
        raise BuildError("сборка Monitor.exe поддерживается только в Windows.")

    temp_root = Path(tempfile.gettempdir()) / "opencode"
    work_dir = temp_root / "exe_build"
    if work_dir.exists():
        shutil.rmtree(work_dir, ignore_errors=False)
    src = work_dir / "src"
    spec_dir = work_dir / "spec"
    pyi_build = work_dir / "pyinstaller_build"
    pyi_dist = work_dir / "pyinstaller_dist"
    for directory in (src, spec_dir, pyi_build, pyi_dist):
        directory.mkdir(parents=True, exist_ok=True)

    succeeded = False
    try:
        _prepare_sources(src)
        version_file = work_dir / "version_info.txt"
        version_file.write_text(VERSION_INFO, encoding="utf-8")

        command = [
            sys.executable,
            "-m",
            "PyInstaller",
            "--noconfirm",
            "--clean",
            "--onefile",
            "--console",
            "--name",
            "Monitor",
            "--distpath",
            str(pyi_dist),
            "--workpath",
            str(pyi_build),
            "--specpath",
            str(spec_dir),
            "--paths",
            str(src),
            "--add-data",
            f"{src / 'monitor' / 'web' / 'static'};monitor/web/static",
            "--add-data",
            f"{src / 'docs' / 'db_schema.sql'};docs",
            "--add-data",
            f"{src / 'demo' / 'target_app.py'};demo",
            "--add-data",
            f"{src / 'config' / 'config.example.json'};config",
            "--version-file",
            str(version_file),
            "--exclude-module",
            "tkinter",
        ]
        for module in HIDDEN_IMPORTS:
            command.extend(["--hidden-import", module])
        command.append(str(src / "exe_entry.py"))

        try:
            completed = subprocess.run(
                command,
                cwd=str(src),
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=600,
                check=False,
            )
        except subprocess.TimeoutExpired as exc:
            raise BuildError("PyInstaller не завершился за 600 с.") from exc
        except OSError as exc:
            raise BuildError(f"не удалось запустить PyInstaller: {exc}") from exc
        if completed.returncode != 0:
            output = (completed.stdout or "").strip()
            tail = "\n".join(output.splitlines()[-30:])
            raise BuildError(
                f"PyInstaller завершился с кодом {completed.returncode}.\n{tail}"
            )

        built_exe = pyi_dist / EXE_NAME
        if not built_exe.is_file() or built_exe.stat().st_size == 0:
            raise BuildError(f"PyInstaller не создал {built_exe}")

        DIST_DIR.mkdir(parents=True, exist_ok=True)
        target = DIST_DIR / EXE_NAME
        tmp_target = DIST_DIR / (EXE_NAME + ".tmp")
        try:
            shutil.copyfile(built_exe, tmp_target)
            os.replace(tmp_target, target)
        except OSError as exc:
            try:
                tmp_target.unlink()
            except OSError:
                pass
            raise BuildError(
                f"не удалось записать {target}: {exc} "
                "(возможно, Monitor.exe сейчас запущен)"
            ) from exc
        size = target.stat().st_size
        digest = _sha256_file(target)
        succeeded = True
        return target, size, digest
    finally:
        if succeeded:
            shutil.rmtree(work_dir, ignore_errors=True)


def main() -> int:
    try:
        exe_path, size, digest = build()
    except BuildError as exc:
        print(f"Ошибка сборки Monitor.exe: {exc}", file=sys.stderr)
        return 1
    except OSError as exc:
        print(f"Ошибка ввода-вывода при сборке Monitor.exe: {exc}", file=sys.stderr)
        return 1
    try:
        rel_exe = exe_path.relative_to(ROOT).as_posix()
    except ValueError:
        rel_exe = str(exe_path)
    print("Monitor.exe собран.")
    print(f"  Путь:    {rel_exe}")
    print(f"  Размер:  {size} байт ({size / (1024 * 1024):.2f} МБ)")
    print(f"  SHA-256: {digest}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
