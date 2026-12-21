"""Isolated x86 Jet readers. The desktop bundle includes the compiled helper."""
from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

STREAM_NAME = "GeoSpectrum.SpectrumStream.exe"
STREAM_SOURCE = Path(__file__).with_name("SpectrumStream.cs")


def build_spectrum_reader(directory: Path) -> Path:
    """Build only our fixed source, never compile anything from the input file."""
    compiler = Path(os.environ["WINDIR"]) / "Microsoft.NET" / "Framework" / "v4.0.30319" / "csc.exe"
    target = directory / STREAM_NAME
    subprocess.run(
        [str(compiler), "/nologo", "/noconfig", "/target:exe", "/platform:x86", "/optimize+",
         "/reference:System.dll,System.Core.dll,System.Data.dll,System.Xml.dll,System.Web.Extensions.dll",
         f"/out:{target}", str(STREAM_SOURCE)],
        cwd=compiler.parent, check=True, capture_output=True, timeout=30, creationflags=subprocess.CREATE_NO_WINDOW,
    )
    return target


def spectrum_reader(directory: Path) -> Path | None:
    if sys.platform != "win32":
        return None
    if getattr(sys, "frozen", False):
        reader = Path(__file__).with_name(STREAM_NAME)
        return reader if reader.is_file() else None
    # In a source checkout keep the binary private to this one read. Windows
    # without the framework compiler can still use the v2 PowerShell transport.
    try:
        return build_spectrum_reader(directory)
    except (OSError, subprocess.SubprocessError):
        return None
