#!/usr/bin/env python3
"""
End-to-end test of the live module for the visualizer (java): real MATSim runs of small
scenarios with the module, and a comparison of its recording with the parse of the events
file of the same iteration, record by record.

The test needs a MATSim jar (it also supplies the scenarios test/scenarios/equil and
pt-simple) and a JDK of the version that MATSim uses. Without them the test is skipped:

    set MATSIM_JAR=<MATSim project jar>
    set JAVA_HOME=<JDK 21 directory>
    python tests/test_viz_live.py

Each MATSim start has a heap of 256 MB. There are five starts, approximately one minute in total.
"""
import gzip
import json
import os
import re
import subprocess
import sys
import tempfile
import threading
import time
import zipfile
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT))

import build_live  # noqa: E402
import matsim_viz as mv  # noqa: E402

CRS = "EPSG:3857"  # the tutorial scenarios have arbitrary coordinates: each metric coordinate system is applicable
SAME_KEYS = ("format", "chunk_s", "bin_s", "chunks", "bins", "t_last", "kinds", "active", "records",
             "vehicles", "unknown_links", "links")


def check(name: str, cond: bool, detail: str = "") -> bool:
    print(f"[{'OK' if cond else 'FAIL'}] {name}" + (f"  {detail}" if detail and not cond else ""), flush=True)
    return cond


def set_params(text: str, module: str, **params: str) -> str:
    """Set parameters of a module in the text of config.xml: replace or insert them, and change nothing else."""
    head, sep, rest = text.partition(f'<module name="{module}">')
    assert sep, module
    body, end, tail = rest.partition("</module>")
    for name, value in params.items():
        new = f'<param name="{name}" value="{value}" />'
        body, n = re.subn(rf'<param\s+name="{name}"\s+value="[^"]*"\s*/>', new, body)
        if not n:
            body = "\n\t\t" + new + body
    return head + sep + body + end + tail


def differences(java: Path, py: Path, jm: dict, pm: dict) -> list[str]:
    """Differences between the live recording and the parser cache of the same events. Empty: they are equal."""
    diff = [f"{k}: {jm.get(k)!r} != {pm.get(k)!r}"[:200] for k in SAME_KEYS if jm.get(k) != pm.get(k)]
    for kind, total in (("chunk", pm["chunks"]), ("bin", pm["bins"])):
        for i in range(total):
            name = f"{kind}_{i:05d}.bin.gz"
            a = gzip.decompress((java / name).read_bytes()) if (java / name).is_file() else None
            if a != gzip.decompress((py / name).read_bytes()):
                diff.append(name)
    if (java / "vehicles.tsv").read_text(encoding="utf-8") != (py / "vehicles.tsv").read_text(encoding="utf-8"):
        diff.append("vehicles.tsv")
    return diff


def main() -> int:
    jar, jdk = os.environ.get("MATSIM_JAR"), os.environ.get("JAVA_HOME")
    if not jar or not jdk or not Path(jar).is_file():
        print("[SKIP] MATSIM_JAR (a MATSim project jar) and JAVA_HOME (a JDK) are necessary: see the top of this file")
        return 0
    try:
        import pyproj  # noqa: F401
    except ImportError:
        print("[SKIP] pyproj is not installed")
        return 0
    results = []
    tmp = Path(tempfile.mkdtemp(prefix="viz_live_"))
    live_jar = build_live.build(Path(jar), Path(jdk), tmp / "matsim-viz-live.jar")
    results.append(check("the module compiles against the MATSim jar", live_jar.is_file()))
    java = next(p for p in (Path(jdk) / "bin" / "java.exe", Path(jdk) / "bin" / "java") if p.is_file())
    with zipfile.ZipFile(jar) as z:
        for name in z.namelist():
            m = re.fullmatch(r"test/scenarios/(equil|pt-simple)/([^/]+\.xml)", name)
            if m:
                (tmp / m.group(1)).mkdir(exist_ok=True)
                (tmp / m.group(1) / m.group(2)).write_bytes(z.read(name))

    def run(scenario: str, tag: str, iterations: int, *props: str, main_class: str = "matsimviz.RunMatsimLive",
            args: tuple = ()) -> tuple[Path, str]:
        """A run of a small scenario with the module -> output directory and log."""
        out = tmp / f"out_{tag}"
        cfg = (tmp / scenario / "config.xml").read_text(encoding="utf-8")
        cfg = set_params(cfg, "controller", outputDirectory=out.as_posix(), lastIteration=str(iterations),
                         overwriteFiles="deleteDirectoryIfExists", writeEventsInterval="1")
        (tmp / scenario / f"config_{tag}.xml").write_text(cfg, encoding="utf-8")
        cmd = [str(java), "-Xms32m", "-Xmx256m", "-XX:+UseSerialGC", f"-Dmatsim.viz.dir={tmp / 'vizroot'}", *props,
               "-cp", os.pathsep.join([jar, str(live_jar)]), main_class, *(args or (f"config_{tag}.xml",))]
        r = subprocess.run(cmd, cwd=tmp / scenario, capture_output=True, text=True, encoding="utf-8",
                           errors="replace", timeout=600)
        return out, r.stdout + r.stderr + f"\n[exit code {r.returncode}]"

    def live_dir(out: Path) -> tuple[Path, list[Path]]:
        root = Path(json.loads((out / "viz_live.json").read_text(encoding="utf-8"))["dir"])
        return root, sorted(root.glob("it.*"))

    def parsed(out: Path, scenario: str, iteration: int, tag: str):
        """Parse the events file of an iteration with the same code that the visualizer uses."""
        index, net_json, crc = mv.load_network(tmp / scenario / "network.xml", CRS, None)
        events = out / "ITERS" / f"it.{iteration}" / f"{iteration}.events.xml.gz"
        if not events.is_file():  # MATSim moves the events of the last iteration to the final file
            events = out / "output_events.xml.gz"
        b = mv.CacheBuilder(events, index, tmp / f"py_{tag}")
        b.run()
        return b, crc, events

    # --- cars: two mobsims in sequence, the module records each iteration ---
    out, log = run("equil", "cars", 1, "-Dmatsim.viz.always=true")
    ok = "[exit code 0]" in log
    results.append(check("equil: the run with the module completes", ok, log[-1500:]))
    if not ok:
        return 1
    results.append(check("equil: the module recorded the two iterations", all(f"viz: recording iteration {i}" in log for i in (0, 1)),
                         "\n".join(l for l in log.splitlines() if "viz:" in l)))
    root, its = live_dir(out)
    results.append(check("equil: only the last iteration stays on the disk", [d.name for d in its] == ["it.1"], str(its)))
    jm = json.loads((its[-1] / "live.json").read_text(encoding="utf-8"))
    b, crc, events = parsed(out, "equil", 1, "cars")
    results.append(check("equil: the recording is complete, the iteration and the network checksum are the same",
                         (jm["state"], jm["iteration"], jm["links_crc"]) == ("done", 1, crc), str(jm)[:300]))
    diff = differences(its[-1], b.cache, jm, b.meta())
    results.append(check(f"equil: the live recording is equal to the parse of the events ({b.records} records, {b.chunks} chunks)",
                         b.state == "done" and b.records > 1000 and not diff, f"{b.state} {b.error} {diff[:6]}"))

    # --- the same without a mobsim: replay of the events file through the recorder ---
    replay = tmp / "replay"
    _, rlog = run("equil", "replay", 0, main_class="matsimviz.Replay",
                  args=(str(tmp / "equil" / "network.xml"), str(events), str(replay)))
    rm = json.loads((replay / "live.json").read_text(encoding="utf-8")) if (replay / "live.json").is_file() else {}
    results.append(check("equil: the replay of the events gives the same recording",
                         bool(rm) and not differences(replay, b.cache, rm, b.meta()), rlog[-600:]))

    # --- public transport ---
    out, log = run("pt-simple", "pt", 0, "-Dmatsim.viz.always=true")
    root, its = live_dir(out) if "[exit code 0]" in log else (None, [])
    results.append(check("pt-simple: the run with the module completes, the iteration is recorded", [d.name for d in its] == ["it.0"], log[-1500:]))
    if its:
        jm = json.loads((its[-1] / "live.json").read_text(encoding="utf-8"))
        b, crc, _ = parsed(out, "pt-simple", 0, "pt")
        diff = differences(its[-1], b.cache, jm, b.meta())
        veh = (its[-1] / "vehicles.tsv").read_text(encoding="utf-8")
        results.append(check("pt-simple: the recording is equal to the parse, the PT vehicle has its transit line",
                             not diff and jm["kinds"] == ["pt"] and "\tpt\tgelb\tgelb_1" in veh, f"{diff[:6]} {veh!r}"))

    # --- without a viewer the module records nothing ---
    out, log = run("equil", "idle", 1)
    root, its = live_dir(out)
    results.append(check("no viewer: the recording directory is announced, no iteration is recorded",
                         "[exit code 0]" in log and not its and "viz: recording" not in log, f"{its} {log[-400:]}"))

    # --- with a viewer: the visualizer marks the directory, the module records from the next mobsim ---
    index, net_json, crc = mv.load_network(tmp / "equil" / "network.xml", CRS, None)
    viewer = mv.Viz(tmp / "out_watch", {}, index, net_json, tmp / "vizroot", crc)
    stop = threading.Event()

    def watch() -> None:
        while not stop.is_set():
            viewer.watched = 0.0  # the test marks the directory on each poll, not one time in some seconds
            viewer.status()
            time.sleep(0.05)

    t = threading.Thread(target=watch, daemon=True)
    t.start()
    out, log = run("equil", "watch", 1)
    stop.set()
    t.join()
    keys = list(viewer.sources())
    results.append(check("with a viewer: the recorded iteration is a source for the visualizer",
                         "[exit code 0]" in log and keys[-1:] == ["live.1"] and viewer.meta("live.1")["state"] == "done",
                         f"{keys} " + "\n".join(l for l in log.splitlines() if "viz:" in l)))

    print(f"\n{sum(results)}/{len(results)} checks passed")
    return 0 if all(results) else 1


if __name__ == "__main__":
    sys.exit(main())
