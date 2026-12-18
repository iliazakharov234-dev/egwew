# -*- coding: utf-8 -*-
"""Точка входа PyInstaller для единого исполняемого файла Monitor.exe."""
from __future__ import annotations

import sys

from monitor.__main__ import main

if __name__ == "__main__":
    sys.exit(main())
