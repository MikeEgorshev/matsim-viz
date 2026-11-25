#!/usr/bin/env python3
"""
build_live.py: build the live module (MATSim module for the visualizer): java -> java/matsim-viz-live.jar.

    python build_live.py --matsim-jar <MATSim project jar> [--jdk <JDK directory>]

Build against the same jar that the run uses. The JDK comes from --jdk. If --jdk is not set,
it comes from JAVA_HOME. Otherwise the script finds javac and jar in PATH.
The Java version must be the same as for MATSim (21).
"""
from __future__ import annotations

import argparse
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

SRC = Path(__file__).resolve().parent / "java"
OUT = SRC / "matsim-viz-live.jar"


def tool(name: str, jdk: Path | None) -> str:
    """Path to javac or jar: from the given JDK, from JAVA_HOME or from PATH."""
    for home in (jdk, os.environ.get("JAVA_HOME")):
        if home:
            exe = next((p for p in (Path(home) / "bin" / f"{name}.exe", Path(home) / "bin" / name) if p.is_file()), None)
            if exe:
                return str(exe)
    found = shutil.which(name)
    if not found:
        raise SystemExit(f"{name} not found. Set --jdk or JAVA_HOME.")
    return found


def build(matsim_jar: Path, jdk: Path | None = None, out: Path = OUT) -> Path:
    if not matsim_jar.is_file():
        raise SystemExit(f"MATSim jar not found: {matsim_jar}")
    sources = [str(p) for p in sorted((SRC / "matsimviz").glob("*.java"))]
    with tempfile.TemporaryDirectory() as classes:
        for cmd in ([tool("javac", jdk), "-encoding", "UTF-8", "-nowarn", "-cp", str(matsim_jar), "-d", classes, *sources],
                    [tool("jar", jdk), "--create", "--file", str(out), "-C", classes, "."]):
            r = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace")
            if r.returncode:
                raise SystemExit(f"Build failed ({Path(cmd[0]).name}):\n{r.stdout}{r.stderr}")
    return out


def main(argv: list[str] | None = None) -> int:
    for s in (sys.stdout, sys.stderr):
        s.reconfigure(encoding="utf-8")
    ap = argparse.ArgumentParser(description="Build the live module (MATSim module for the visualizer).")
    ap.add_argument("--matsim-jar", type=Path, required=True, help="MATSim project jar that the run uses")
    ap.add_argument("--jdk", type=Path, help="JDK directory (that contains bin/javac)")
    args = ap.parse_args(argv)
    print(f"Built: {build(args.matsim_jar, args.jdk)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
