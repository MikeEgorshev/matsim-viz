#!/usr/bin/env python3
"""
matsim_viz.py - a browser visualizer for MATSim runs (in the style of Simunto Via).

The map shows vehicles that move along the MATSim events, queues on links, speed and
flow by link, and the progress of the iterations. The server also follows a run that is
in progress: it reads the events file while MATSim writes it, and it reads the log and
stopwatch.csv on each poll.

    python matsim_viz.py <path> [<path> ...] [--port 8765]

Each path is a MATSim run output directory, or a directory that contains such
directories (the server searches it to a limited depth). Each run is one scenario. With
more than one scenario, the page opens the main menu with the scenario list. On the map
page, a list changes the scenario.

While a run is in progress, output_config.xml and output_network.xml.gz do not exist.
The server finds the configuration from the "Command:" line of logfile.log, and the
network from the configuration. If the search fails, set --config, --network or --crs.

The server parses each events file one time into a cache (~/.matsim_viz). The second
opening is immediate. The server listens on 127.0.0.1 only: the model data stays local.

With a standard MATSim start, the map follows the mobsim only in iterations that write
an events file (controller.writeEventsInterval). A run with the live module of java
(matsimviz.RunMatsimLive) shows each iteration: the module writes the mobsim in the
cache format, and the server only sends its files. See Viz.live and README.md.

Dependencies: the standard library and pyproj (network coordinates to WGS84).
"""
from __future__ import annotations

import argparse
import csv
import gzip
import hashlib
import html
import io
import itertools
import json
import math
import os
import re
import shutil
import struct
import sys
import threading
import time
import webbrowser
import xml.etree.ElementTree as ET
import zlib
from array import array
from collections import deque
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

CHUNK_S = 300   # length of one animation chunk, seconds of simulation time
BIN_S = 900     # interval for the totals of flow and travel time by link
OPEN = 0xFFFF   # duration value: the vehicle did not leave the link before the end of the chunk
IDLE_S = 180    # how long to wait for more data in the events file before the file counts as truncated
FORMAT = 2      # version of the cache layout: increase it with each change of the records (also in CacheWriter.java)
WATCH_S = 5     # how frequently the page marks the recording directory of the live module
LIVE_KEEP_S = 24 * 3600  # how long a live recording stays after the last access
ALIVE_S = 90    # a run whose log is younger than this is in progress
RESCAN_S = 5    # how frequently the server searches the given directories for new runs
SCAN_DEPTH = 5  # how deep the server searches a directory for run output directories

STATIC = Path(__file__).resolve().parent / "static"
MIME = {".html": "text/html; charset=utf-8", ".js": "text/javascript; charset=utf-8",
        ".css": "text/css; charset=utf-8"}
# files that identify a run output directory; MATSim writes "<runId>.<name>" if the config sets a run id
RUN_MARKS = ("logfile.log", "output_config.xml", "output_events.xml.gz", "output_events.xml.zst")
# a link with only these modes is for public transport only (pt2matsim and GTFS converters use these names)
PT_MODES = {"pt", "bus", "rail", "tram", "subway", "metro", "train", "light_rail", "ferry", "funicular",
            "gondola", "cable_car", "monorail", "trolleybus", "artificial", "stopFacilityLink"}
OPEN_CAP = 1e6  # veh/h: a subarea (cut-out) network gives this capacity or more to the links outside the simulated area
AREA_FILE = "viz_area.geojson"  # optional file in a run directory: the boundary of the simulated area (GeoJSON, WGS84)
# Port node of an expanded intersection: "<node>.in.<link>" (end of an approach link) or "<node>.out.<link>" (start of an
# exit link). In such a network each turn is a link from an "in" port to an "out" port.
PORT_RE = re.compile(r"^(.+)\.(in|out)\.(.+)$")
DELAY_ATTRS = ("node_delay_s", "t0prt_s")  # link attributes with the node delay of a turn link, s
# Trip ends by link in a cache directory: activities that end and activities that start (two uint32 arrays), for the
# day and then for each period of OD_PERIODS. A change of the periods needs a new file name.
OD_FILE = "trip_ends.bin.gz"
OD_PERIODS = ((6 * 3600, 10 * 3600), (16 * 3600, 20 * 3600))  # morning and evening, s
TEST_KEEP = 600        # traversal lists of this number of links stay in memory for the next test calculation
TEST_TAIL_S = 12 * 3600  # a test calculation stops this long after the last arrival: a capacity near zero has no end
SHAPES_FILE = "viz_link_shapes.csv.gz"  # optional bend points of links: "link;points", points "x y,x y,…" without the ends
ZSTD_HELP = ("This run uses zstd compression (.zst). Python 3.14, or the package zstandard, is necessary "
             "(pip install zstandard).")


class InputError(Exception):
    """The input of a run is not available: no network file, no coordinate system, no pyproj."""


# ------------------------------------------------------------------- run input

_PREFIX: dict[Path, str] = {}  # run -> prefix of its output file names, when the prefix is not empty


def run_prefix(run: Path) -> str:
    """Prefix of the output file names of a run: "" or "<runId>."."""
    prefix = _PREFIX.get(run, "")
    if not prefix and not any((run / m).is_file() for m in RUN_MARKS):
        prefix = next((f.name[: -len(m)] for m in RUN_MARKS for f in run.glob(f"*.{m}")), "")
        if prefix:
            _PREFIX[run] = prefix
    return prefix


def out_file(run: Path, name: str) -> Path:
    """Path of an output file of a run: "<run>/<name>", or "<run>/<runId>.<name>" if the run has a run id."""
    return run / (run_prefix(run) + name)


def stats_file(run: Path, stem: str) -> Path:
    """A statistics table of a run: MATSim writes <stem>.csv, older versions wrote <stem>.txt."""
    f = out_file(run, stem + ".csv")
    return f if f.is_file() else out_file(run, stem + ".txt")


def _open(path: Path):
    """Open a MATSim file for reading: plain, gzip or zstd (the file name tells which)."""
    if path.suffix == ".gz":
        return gzip.open(path, "rb")
    if path.suffix == ".zst":
        try:
            from compression import zstd  # Python 3.14 and later
            return zstd.open(path, "rb")
        except ImportError:
            pass
        try:
            import zstandard
        except ImportError:
            raise InputError(ZSTD_HELP)
        return zstandard.ZstdDecompressor().stream_reader(open(path, "rb"), read_across_frames=True)
    return open(path, "rb")


def _decompressor(path: Path):
    """Factory of stream decompressors for a file that can grow (decompress, eof, unused_data), or None."""
    if path.suffix == ".gz":
        return lambda: zlib.decompressobj(31)
    if path.suffix == ".zst":
        try:
            from compression import zstd  # Python 3.14 and later
            return zstd.ZstdDecompressor
        except ImportError:
            pass
        try:
            import zstandard
        except ImportError:
            raise InputError(ZSTD_HELP)
        return lambda: zstandard.ZstdDecompressor().decompressobj()
    return None


def read_config(path: Path) -> dict[str, str]:
    """config.xml as a flat map: "module.parameter" -> value (nested parameter sets are not necessary here)."""
    out: dict[str, str] = {}
    for m in ET.parse(path).getroot().iter("module"):
        mod = "controller" if m.get("name") == "controler" else m.get("name")
        for p in m.findall("param"):
            out[f"{mod}.{p.get('name')}"] = p.get("value", "")
    return out


def find_config(run: Path, config: Path | None = None) -> tuple[dict[str, str], Path | None]:
    """Configuration of a run: output_config.xml of a completed run, or the input config of a run in progress."""
    cfg: dict[str, str] = {}
    overrides: list[str] = []
    if config is None and out_file(run, "output_config.xml").is_file():
        config = out_file(run, "output_config.xml")
    if config is None and out_file(run, "logfile.log").is_file():
        with open(out_file(run, "logfile.log"), "rb") as f:
            m = re.search(r"Command: (.*)", f.read(65536).decode("utf-8", "replace"))
        args = m.group(1).split() if m else []
        overrides = [a[9:] for a in args if a.startswith("--config:")]
        rel = next((a for a in args if a.endswith(".xml") and not a.startswith("--")), None)
        # the command gives the path from the start directory, which is one of the parents of the run directory
        config = next((b / rel for b in [run, *run.parents] if rel and (b / rel).is_file()), None)
    if config is not None:
        cfg = read_config(config)
        for o in overrides:
            key, _, value = o.partition("=")
            cfg[key.replace("controler.", "controller.", 1)] = value
    return cfg, config


def find_inputs(run: Path, config: Path | None, network: Path | None) -> tuple[dict[str, str], Path]:
    """Configuration and network file of a run: of a completed run (output_*) or of a run in progress (input)."""
    cfg, config = find_config(run, config)
    if network is None:
        network = next((f for f in (out_file(run, "output_network.xml" + ext) for ext in (".gz", ".zst", ""))
                        if f.is_file()), None)
    if network is None and config is not None and not config.name.endswith("output_config.xml"):
        network = config.parent / cfg.get("network.inputNetworkFile", "")
    if network is None or not network.is_file():
        raise InputError("The network file of the run was not found. Set --network (and --config, if it is necessary).")
    return cfg, network


def _seconds(hms: str) -> float:
    parts = [float(x) for x in hms.split(":")]
    return sum(v * 60 ** i for i, v in enumerate(reversed(parts)))


def expanded_view(nodes: dict[str, tuple[float, float]], links: list[tuple],
                  shapes: dict[str, list[tuple[float, float]]] | None = None) -> dict[str, tuple[str, str]]:
    """Drawing of expanded intersections. Changes the port coordinates in nodes, returns {turn link id: (approach, exit)}.

    A network builder puts each port a few meters from the intersection center and to the side, thus the straight turn
    links cross the intersection as chords. For the drawing, each port goes to the axis of its link (the client offsets
    the two directions itself): the line to the far end of the link, or to the nearest bend point if the link has a shape.
    The client draws each turn link as a curve from the end of its approach link to the start of its exit link, tangent
    to both. Only the drawing changes: the length and the free speed come from the attributes.
    """
    shapes = shapes or {}
    groups: dict[str, list[tuple[float, float]]] = {}
    ports = {}
    for k in nodes:
        m = PORT_RE.match(k)
        if m:
            ports[k] = m.groups()
            groups.setdefault(m.group(1), []).append(nodes[k])
    if not ports:
        return {}
    center = {g: (sum(p[0] for p in v) / len(v), sum(p[1] for p in v) / len(v)) for g, v in groups.items()}
    ends = {r[0]: (r[1], r[2]) for r in links}
    moved = {}
    for k, (g, side, lid) in ports.items():
        if lid not in ends:
            continue
        (cx, cy), (px, py) = center[g], nodes[k]
        r2 = (px - cx) ** 2 + (py - cy) ** 2
        # the first bend point from this end of the link that is farther from the center than the port, else the far end
        seq = reversed(shapes.get(lid, ())) if side == "in" else iter(shapes.get(lid, ()))
        ox, oy = next((q for q in seq if (q[0] - cx) ** 2 + (q[1] - cy) ** 2 > r2),
                      nodes[ends[lid][0] if side == "in" else ends[lid][1]])
        d = ((ox - cx) ** 2 + (oy - cy) ** 2) ** 0.5
        if d > 0:
            # the port keeps its distance from the center, not its projection: a builder that places the port toward
            # the far node of a curved link (a loop ramp) puts it on the wrong side, and the projection keeps it there
            s = r2 ** 0.5
            moved[k] = (cx + s * (ox - cx) / d, cy + s * (oy - cy) / d)
    nodes.update(moved)
    # bend points closer to the intersection center than the port: the drawn line would go back to them
    for lid, shape in shapes.items():
        if lid not in ends:
            continue
        for node, last in ((ends[lid][0], False), (ends[lid][1], True)):
            p = ports.get(node)
            if not p:
                continue
            (cx, cy), (px, py) = center[p[0]], nodes[node]
            r2 = (px - cx) ** 2 + (py - cy) ** 2
            far = lambda q: (q[0] - cx) ** 2 + (q[1] - cy) ** 2 > r2
            while shape and not far(shape[-1] if last else shape[0]):
                shape.pop(-1 if last else 0)
    turns = {}
    for r in links:
        a, b = ports.get(r[1]), ports.get(r[2])
        if a and b and a[1] == "in" and b[1] == "out" and a[2] in ends and b[2] in ends:
            turns[r[0]] = (a[2], b[2])   # the port ids name the approach link and the exit link
    return turns


def read_shapes(path: Path | None) -> dict[str, list[tuple[float, float]]]:
    """Bend points of links (optional file "link;points", points "x y,x y,…" in the network coordinates, without ends)."""
    out: dict[str, list[tuple[float, float]]] = {}
    if path is None or not path.is_file():
        return out
    with _open(path) as f:
        rows = csv.reader(io.TextIOWrapper(f, encoding="utf-8"), delimiter=";")
        next(rows, None)
        for r in rows:
            if len(r) == 2 and r[1]:
                out[r[0]] = [tuple(float(v) for v in p.split()) for p in r[1].split(",")]
    return out


def shapes_file(run: Path, cfg: dict[str, str]) -> Path | None:
    """The link shapes of a run: viz_link_shapes.csv.gz in the run directory, or <network>_shapes.csv.gz next to the
    input network (the input configuration comes from the command line in the log, as for a run in progress)."""
    own = run / SHAPES_FILE
    if own.is_file():
        return own
    net = cfg.get("network.inputNetworkFile", "")
    if not net:
        return None
    stem = Path(net).name.split(".xml")[0]
    log = out_file(run, "logfile.log")
    if not log.is_file():
        return None
    with open(log, "rb") as f:
        m = re.search(r"Command: (.*)", f.read(65536).decode("utf-8", "replace"))
    rel = next((a for a in (m.group(1).split() if m else []) if a.endswith(".xml") and not a.startswith("--")), None)
    for b in [run, *run.parents] if rel else []:
        if (b / rel).is_file():
            cand = (b / rel).parent / Path(net).parent / f"{stem}_shapes.csv.gz"
            return cand if cand.is_file() else None
    return None


def load_network(path: Path, crs: str | None, crs_fallback: str | None,
                 shapes_path: Path | None = None) -> tuple[dict[bytes, int], bytes, int]:
    """MATSim network -> link index for the events parser, compressed JSON for the client, checksum of the ids.

    The links are in the order of their ids, compared as Java compares strings. The live module
    (LinkOrder.java) uses the same order, thus its recording and the events parser give each link the same number.
    """
    nodes: dict[str, tuple[float, float]] = {}
    links = []  # (id, from, to, length, free speed, capacity, lanes, PT only, no car)
    delay: dict[int, float] = {}  # index in links -> node delay attribute of the link, s
    cell, capperiod, crs_net = 7.5, 3600.0, None
    with _open(path) as f:
        for ev, el in ET.iterparse(f, events=("start", "end")):
            tag = el.tag
            if ev == "start":
                if tag == "links":
                    cell = float(el.get("effectivecellsize", cell))
                    capperiod = _seconds(el.get("capperiod", "01:00:00"))
            elif tag == "node":
                nodes[el.get("id")] = (float(el.get("x")), float(el.get("y")))
                el.clear()
            elif tag == "link":
                links.append((el.get("id"), el.get("from"), el.get("to"), round(float(el.get("length")), 1),
                              round(float(el.get("freespeed")), 2),
                              # a cut-out can write "Infinity", which is not valid JSON for the browser
                              round(min(float(el.get("capacity")) * 3600.0 / capperiod, 1e9), 1),
                              float(el.get("permlanes", 1)),
                              1 if set(el.get("modes", "car").split(",")) <= PT_MODES else 0,
                              # no car: a direction closed for cars (walk, bike, bus only), a footpath, a rail link
                              0 if "car" in el.get("modes", "car").split(",") else 1,
                              # free time of the QSim, s, from the values of the file: the rounded ones can give 1 s more
                              int(min(float(el.get("length")) / max(float(el.get("freespeed")), 1e-9), 1e9))))
                el.clear()
            elif tag == "attribute" and el.get("name") == "coordinateReferenceSystem" and not nodes:
                crs_net = el.text
            elif tag == "attribute" and el.get("name") in DELAY_ATTRS and el.text:
                delay[len(links)] = float(el.text)  # the attributes end before their link element
    # "Atlantis" is the MATSim name for "no real coordinate system"
    crs = next((c for c in (crs, crs_net, crs_fallback) if c and c.lower() != "atlantis"), None)
    if not crs:
        raise InputError("The coordinate system of the network is not known. Set --crs, for example EPSG:32633.")
    try:
        from pyproj import Transformer
    except ImportError:
        raise InputError("pyproj is necessary (pip install pyproj): the server converts the network coordinates to WGS84.")
    delay_of = {links[k][0]: v for k, v in delay.items()}
    ids_all = {r[0] for r in links}
    shapes = {k: v for k, v in read_shapes(shapes_path).items() if k in ids_all}
    turns = expanded_view(nodes, links, shapes)
    tr = Transformer.from_crs(crs, "EPSG:4326", always_xy=True)
    names = list(nodes)
    lon, lat = tr.transform([nodes[k][0] for k in names], [nodes[k][1] for k in names])
    ll = {k: (round(x, 6), round(y, 6)) for k, x, y in zip(names, lon, lat)}
    links.sort(key=lambda r: r[0].encode("utf-16-be"))  # the same order as String.compareTo in Java
    ids = [r[0] for r in links]
    pos = {s: i for i, s in enumerate(ids)}
    # the site of a node: its expanded intersection (all ports of one intersection have one site), or the node itself
    sites: dict[str, int] = {}

    def site(node: str) -> int:
        m = PORT_RE.match(node)
        return sites.setdefault(m.group(1) if m else node, len(sites))
    ti = [i for i, s in enumerate(ids) if s in turns]
    si = [i for i, s in enumerate(ids) if shapes.get(s)]
    flat = [p for i in si for p in shapes[ids[i]]]
    slon, slat = tr.transform([p[0] for p in flat], [p[1] for p in flat]) if flat else ([], [])
    net = {
        "crs": crs, "cell": cell, "ids": ids,
        "x0": [ll[r[1]][0] for r in links], "y0": [ll[r[1]][1] for r in links],
        "x1": [ll[r[2]][0] for r in links], "y1": [ll[r[2]][1] for r in links],
        "len": [r[3] for r in links], "fs": [r[4] for r in links], "cap": [r[5] for r in links],
        "lanes": [r[6] for r in links], "pt": [r[7] for r in links], "nocar": [r[8] for r in links],
        "out": [1 if r[5] >= OPEN_CAP else 0 for r in links], "ft": [r[9] for r in links],
        # site (node or expanded intersection) at the start and at the end of each link, and the site ids
        "sf": [site(r[1]) for r in links], "st": [site(r[2]) for r in links], "sid": list(sites),
        # turn links of expanded intersections: index of the turn link, of its approach link and of its exit link
        "turn": {"i": ti, "a": [pos[turns[ids[i]][0]] for i in ti], "b": [pos[turns[ids[i]][1]] for i in ti],
                 # node delay of the turn from a link attribute (for example, the turn time t0 of a macro model), -1: none
                 "d": [round(delay_of.get(ids[i], -1.0), 1) for i in ti]},
        # bend points of links with a shape: index of the link, number of its points, the points (WGS84), without ends
        "shape": {"i": si, "n": [len(shapes[ids[i]]) for i in si],
                  "x": [round(x, 6) for x in slon], "y": [round(y, 6) for y in slat]},
    }
    index = {s.encode("utf-8"): i for i, s in enumerate(ids)}
    crc = zlib.crc32("\n".join(ids).encode("utf-8"))
    return index, gzip.compress(json.dumps(net, separators=(",", ":")).encode("utf-8"), 6), crc


def is_run(d: Path) -> bool:
    """A MATSim run output directory: it has ITERS, the log, the output config or the final events file."""
    try:
        names = [e.name for e in os.scandir(d)]
    except OSError:
        return False
    return "ITERS" in names or any(n == m or n.endswith("." + m) for n in names for m in RUN_MARKS)


def find_runs(paths: list[Path], depth: int = SCAN_DEPTH) -> dict[str, Path]:
    """Run output directories in the given paths: scenario id -> directory.

    The id is the path of the run from the given directory. It does not change when more runs appear.
    """
    out: dict[str, Path] = {}

    def scan(d: Path, left: int, found: list[Path]) -> None:
        if is_run(d):
            found.append(d)  # a run directory does not contain other runs
            return
        if left == 0:
            return
        try:
            subs = sorted(e.path for e in os.scandir(d) if e.is_dir(follow_symlinks=False) and not e.name.startswith("."))
        except OSError:
            return
        for s in subs:
            scan(Path(s), left - 1, found)

    for p in (p.resolve() for p in paths):
        found: list[Path] = []
        scan(p, depth, found)
        for r in found:
            rid = r.name if r == p else r.relative_to(p).as_posix()
            if len(paths) > 1 and r != p:
                rid = f"{p.name}/{rid}"
            out[r.as_posix() if rid in out else rid] = r  # two given directories can have the same name
    return dict(sorted(out.items(), key=lambda kv: kv[0].lower()))


# ---------------------------------------------------------- events -> cache

def _layout(p: list[bytes], *names: bytes) -> list[int]:
    """Positions of the attribute values in an event line that is split at the quotation marks."""
    return [p.index(b" " + n + b"=") + 1 for n in names]


class CacheBuilder(threading.Thread):
    """Stream parser: an events file -> animation chunks and interval totals by link.

    Chunk k contains all link traversals that overlap [k*CHUNK_S, (k+1)*CHUNK_S). Each traversal
    is 4 uint32 words: entry time, duration | kind<<16, link, vehicle. The high bit of the kind
    means: the vehicle entered traffic from a parking position and stands at the end of the link.
    A traversal that is not complete at the end of the chunk has the duration OPEN. Thus a chunk
    is ready when the simulation time passes its end, and it is applicable to a run in progress.

    Bin b contains four uint32 arrays by link: vehicles that left the link, PT vehicles that left
    the link, the number of full traversals, and the sum of the time of the full traversals (seconds).

    The live module (java/matsimviz/CacheWriter.java) writes the same format directly from the
    mobsim. A change of the logic here needs the same change there, and a larger FORMAT in the two
    places. tests/test_viz_live.py compares the two outputs record by record.
    """

    def __init__(self, events: Path, link_index: dict[bytes, int], cache: Path):
        super().__init__(daemon=True)
        self.events, self.link_index, self.cache = events, link_index, cache
        self.n_links = len(link_index)
        self.kinds = ["pt"]          # kind 0 is always public transport
        self.chunks = self.bins = 0  # how many chunks and bins are ready for the client
        self.t_last = 0
        self.active: list[list[int]] = []  # vehicles on the network by kind at the end of each chunk
        self.records = self.vehicles = self.unknown_links = 0
        self.read = 0                # bytes of the events file that the parser read
        self.state, self.error = "building", ""
        self.complete = False        # the parser read the events file to its end
        self.sig: tuple | None = None  # size and time of the events file when the parser stopped
        self.stop = threading.Event()

    def meta(self) -> dict:
        return {
            "format": FORMAT, "state": self.state, "error": self.error,
            "chunk_s": CHUNK_S, "bin_s": BIN_S, "chunks": self.chunks, "bins": self.bins,
            "t_last": self.t_last, "kinds": self.kinds, "active": self.active,
            "records": self.records, "vehicles": self.vehicles,
            "unknown_links": self.unknown_links, "links": self.n_links, "read": self.read,
        }

    def run(self) -> None:
        try:
            shutil.rmtree(self.cache, ignore_errors=True)
            self.cache.mkdir(parents=True)
            self._build()
            # the state changes to "done" after the last chunk: the client stops its polls at this word
            self.state = "done" if self.complete else "truncated"
            st = self.events.stat()
            meta = {**self.meta(), "events": str(self.events), "size": st.st_size, "mtime": st.st_mtime}
            (self.cache / "meta.json").write_text(json.dumps(meta), encoding="utf-8")
        except Exception as e:  # noqa: BLE001 - the thread must not stop without a message
            self.state, self.error = "error", f"{type(e).__name__}: {e}"
        try:
            st = self.events.stat()
            self.sig = (st.st_size, st.st_mtime)
        except OSError:
            self.sig = (-1, -1)

    def _lines(self):
        """Batches of lines of the events file. The parser reads a file that grows as the new data arrives."""
        new = _decompressor(self.events)
        d = new() if new else None
        tail, idle, done = b"", 0.0, False
        with open(self.events, "rb") as f:
            while not self.stop.is_set():
                raw = f.read(1 << 20)
                if not raw:
                    if done or idle >= IDLE_S:
                        break
                    time.sleep(0.5)
                    idle += 0.5
                    continue
                idle = 0.0
                self.read += len(raw)
                buf = tail
                while raw and d is not None:
                    if d.eof:  # one more compressed frame follows the first one
                        d = new()
                    buf += d.decompress(raw)
                    raw = d.unused_data if d.eof else b""
                buf += raw  # a plain file
                done = d.eof if d is not None else buf.rstrip().endswith(b"</events>")
                lines = buf.split(b"\n")
                tail = lines.pop()
                yield lines
        self.complete = done

    def _build(self) -> None:
        n = self.n_links
        link_index = self.link_index
        veh_index: dict[bytes, int] = {}
        veh_kind = bytearray()
        kind_index = {"pt": 0}
        pt: dict[bytes, tuple[bytes, bytes]] = {}     # PT vehicle -> (transit line, transit route)
        driver: dict[bytes, int] = {}                 # driver -> vehicle, while the vehicle is in traffic
        opened: dict[int, tuple[int, int, int]] = {}  # vehicle -> (link, entry time, kind | flag)
        rec = array("I")
        zero = array("I", bytes(4 * n))
        cnt, ptc, ttn, tts = (array("I", zero) for _ in range(4))
        assert rec.itemsize == 4 and sys.byteorder == "little"
        cache = self.cache
        vehf = open(cache / "vehicles.tsv", "w", encoding="utf-8", newline="\n")

        def new_vehicle(vb: bytes, mode: bytes) -> int:
            line = pt.get(vb)
            name = "pt" if line else mode.decode("utf-8", "replace")
            k = kind_index.get(name)
            if k is None:
                k = kind_index[name] = len(self.kinds)
                self.kinds.append(name)
            vi = veh_index[vb] = len(veh_kind)
            veh_kind.append(k)
            cols = [vb, mode if line is None else b"pt", *(line or ())]
            vehf.write("\t".join(html.unescape(c.decode("utf-8", "replace")) for c in cols) + "\n")
            return vi

        def link_of(lb: bytes) -> int | None:
            li = link_index.get(lb)
            if li is None and b"&" in lb:  # the events file escapes the id, the network index does not
                li = link_index.get(html.unescape(lb.decode("utf-8", "replace")).encode("utf-8"))
            if li is None:
                self.unknown_links += 1
            return li

        def leave_traffic(person: bytes, t: int) -> None:
            """The vehicle arrived, or MATSim removed it as stuck: its last traversal is complete."""
            vi = driver.pop(person, None)
            o = opened.pop(vi, None)
            if o is not None:
                li, t0, kf = o
                rec.extend((t0, min(t - t0, OPEN - 1) | kf << 16, li, vi))

        def flush_chunk(k: int) -> None:
            act = [0] * len(self.kinds)
            for vi, (li, t0, kf) in opened.items():
                rec.extend((t0, OPEN | kf << 16, li, vi))
                act[kf & 127] += 1
            (cache / f"chunk_{k:05d}.bin.gz").write_bytes(gzip.compress(rec.tobytes(), 1, mtime=0))
            self.records += len(rec) // 4
            del rec[:]
            vehf.flush()
            self.active.append(act)
            self.vehicles = len(veh_kind)
            self.chunks = k + 1

        def flush_bin(b: int) -> None:
            raw = cnt.tobytes() + ptc.tobytes() + ttn.tobytes() + tts.tobytes()
            (cache / f"bin_{b:05d}.bin.gz").write_bytes(gzip.compress(raw, 1, mtime=0))
            for a in (cnt, ptc, ttn, tts):
                a[:] = zero
            self.bins = b + 1

        LEFT, ENTERED = b"left link", b"entered link"
        k = b = t = 0
        kend, bend = CHUNK_S, BIN_S
        last_tb = None
        i_left = i_ent = i_in = i_out = i_drv = i_stuck = None
        try:
            for lines in self._lines():
                for line in lines:
                    p = line.split(b'"')
                    if len(p) < 6:
                        continue
                    tb = p[1]
                    if tb != last_tb:
                        if p[2] != b" type=":
                            if b"<event " in p[0]:  # an event, but the time and the type are not at their positions
                                raise ValueError(f"unexpected event line: {line[:120]!r}")
                            continue  # the XML header
                        last_tb = tb
                        self.t_last = t = int(float(tb))
                        while t >= kend:
                            flush_chunk(k)
                            k += 1
                            kend += CHUNK_S
                        while t >= bend:
                            flush_bin(b)
                            b += 1
                            bend += BIN_S
                    typ = p[3]
                    if typ == LEFT:
                        if i_left is None:
                            i_left = _layout(p, b"vehicle")[0]
                        vi = veh_index.get(p[i_left])
                        o = opened.pop(vi, None)
                        if o is None:
                            continue
                        li, t0, kf = o
                        dur = t - t0
                        rec.extend((t0, (dur if dur < OPEN else OPEN - 1) | kf << 16, li, vi))
                        if kf & 127:
                            cnt[li] += 1
                            if kf < 128:  # a full traversal, not a start from a parking position
                                ttn[li] += 1
                                tts[li] += dur
                        else:
                            ptc[li] += 1
                    elif typ == ENTERED:
                        if i_ent is None:
                            i_ent = _layout(p, b"link", b"vehicle")
                        vb = p[i_ent[1]]
                        vi = veh_index.get(vb)
                        if vi is None:
                            vi = new_vehicle(vb, b"car")
                        li = link_of(p[i_ent[0]])
                        if li is not None:
                            opened[vi] = (li, t, veh_kind[vi])
                    elif typ == b"vehicle enters traffic":
                        if i_in is None:
                            i_in = _layout(p, b"person", b"link", b"vehicle", b"networkMode")
                        vb = p[i_in[2]]
                        vi = veh_index.get(vb)
                        if vi is None:
                            vi = new_vehicle(vb, p[i_in[3]])
                        driver[p[i_in[0]]] = vi
                        li = link_of(p[i_in[1]])
                        if li is not None:
                            opened[vi] = (li, t, veh_kind[vi] | 128)
                    elif typ == b"vehicle leaves traffic":
                        if i_out is None:
                            i_out = _layout(p, b"person")[0]
                        leave_traffic(p[i_out], t)
                    elif typ == b"stuckAndAbort":
                        if i_stuck is None:
                            i_stuck = _layout(p, b"person")[0]
                        leave_traffic(p[i_stuck], t)
                    elif typ == b"TransitDriverStarts":
                        if i_drv is None:
                            i_drv = _layout(p, b"vehicleId", b"transitLineId", b"transitRouteId")
                        pt[p[i_drv[0]]] = (p[i_drv[1]], p[i_drv[2]])
            flush_chunk(k)
            flush_bin(b)
        finally:
            vehf.close()


def events_files(run: Path) -> dict[str, Path]:
    """Events files of a run: one for each iteration that wrote events ("it.N"), and the final file ("output")."""
    out: dict[str, Path] = {}
    its = []
    for d in (run / "ITERS").glob("it.*"):
        if d.name[3:].isdigit():
            its.append((int(d.name[3:]), d))
    prefix = run_prefix(run)
    for i, d in sorted(its):
        for ext in (".gz", ".zst", ""):
            f = d / f"{prefix}{i}.events.xml{ext}"
            if f.is_file():
                out[f"it.{i}"] = f
                break
    for ext in (".gz", ".zst"):
        if out_file(run, "output_events.xml" + ext).is_file():
            out["output"] = out_file(run, "output_events.xml" + ext)
            break
    return out


def cache_dir(root: Path, events: Path) -> Path:
    return root / hashlib.sha1(str(events.resolve()).encode("utf-8")).hexdigest()[:16]


def orphan_caches(root: Path) -> dict[tuple, tuple[Path, dict]]:
    """Complete caches whose events file is not at its recorded path: (size, time) -> (cache directory, meta)."""
    out: dict[tuple, tuple[Path, dict]] = {}
    for d in root.iterdir() if root.is_dir() else ():
        try:
            meta = json.loads((d / "meta.json").read_text(encoding="utf-8"))
            if meta.get("format") == FORMAT and not Path(meta["events"]).exists():
                out[(meta["size"], meta["mtime"])] = (d, meta)
        except (OSError, ValueError, KeyError):
            continue
    return out


def adopt_cache(root: Path, events: Path, orphans: dict[tuple, tuple[Path, dict]], links: int | None = None) -> dict | None:
    """Give the cache of a moved events file to its new path.

    At the end of a run, MATSim moves the events of the last iteration to output_events.xml.gz,
    and later the large output can go to an archive. The size and the time of the file stay the
    same in a move. They identify the cache, and the server does not parse the file a second time.
    """
    try:
        st = events.stat()
        d, meta = orphans.pop((st.st_size, st.st_mtime))
        if links is not None and meta.get("links") != links:
            return None
        target = cache_dir(root, events)
        shutil.rmtree(target, ignore_errors=True)
        d.rename(target)
        meta["events"] = str(events)
        (target / "meta.json").write_text(json.dumps(meta), encoding="utf-8")
        return meta
    except (OSError, KeyError):
        return None


# ------------------------------------------------- test calculation, trip ends

def link_traversals(cache: Path, chunks: int, links: set[int]) -> dict[int, dict[tuple[int, int], tuple]]:
    """Traversals of some links from the animation chunks: link -> {(vehicle, entry time): (entry time, duration,
    kind and flag, vehicle)}. A traversal that is open at the end of a chunk has a record in each of these chunks.
    The complete record is in the last one, thus it replaces the open records.
    """
    out: dict[int, dict[tuple[int, int], tuple]] = {l: {} for l in links}
    needles = [(l, struct.pack("<I", l)) for l in links]
    for k in range(chunks):
        a = array("I")
        a.frombytes(gzip.decompress((cache / f"chunk_{k:05d}.bin.gz").read_bytes()))
        col = a[2::4].tobytes()  # the link column: a search in bytes is much faster than a loop on the records
        for l, needle in needles:
            p = col.find(needle)
            while p >= 0:
                if p % 4 == 0:   # not a match across two adjacent link numbers; record p / 4 starts at word p
                    t0, w, _, v = a[p:p + 4]
                    out[l][(v, t0)] = (t0, w & 0xFFFF, w >> 16 & 0xFF, v)
                p = col.find(needle, p + 1)
    return out


def read_pce(run: Path) -> tuple[dict[str, float], float]:
    """Passenger car equivalents (PCE) of a run: by vehicle type id from output_vehicles.xml (for the vehicles of a
    network mode, MATSim gives the type the name of the mode), and the PCE of the most frequent transit vehicle type.
    A run without these files gives 1 to all vehicles.
    """
    def text(name: str, limit: int) -> str:
        f = next((f for f in (out_file(run, name + ext) for ext in (".gz", ".zst", "")) if f.is_file()), None)
        if f is None:
            return ""
        with _open(f) as h:
            return h.read(limit).decode("utf-8", "replace")

    def pces(xml: str) -> dict[str, float]:
        found = ((t, re.search(r'passengerCarEquivalents pce="([^"]+)"', body))
                 for t, body in re.findall(r'<vehicleType id="([^"]+)"(.*?)</vehicleType>', xml, re.S))
        return {t: float(m.group(1)) for t, m in found if m}

    modes = pces(text("output_vehicles.xml", 1 << 20))  # the types are at the start of the file
    transit = text("output_transitVehicles.xml", 1 << 27)
    used: dict[str, int] = {}
    for t in re.findall(r'<vehicle id="[^"]+" type="([^"]+)"', transit):
        used[t] = used.get(t, 0) + 1
    return modes, pces(transit).get(max(used, key=used.get), 1.0) if used else 1.0


def replay(links: list[tuple[int, float, float]], vehs: list[tuple], stuck: float, ease: float = 0.0,
           fast: bool = True) -> tuple[list, list, list]:
    """The mobsim of some links with fixed arrivals: the queue model of the MATSim QSim (FIFO, flow capacity, storage).

    links: for each link, the free time floor(length / free speed), the flow capacity for each second and the storage
    capacity, the two in PCE of the sample. vehs, in the order of the time: (arrival time at the first link, path as
    link numbers, starts from a parking position, arrives on its last link, PCE). ease: a vehicle with this PCE or
    less does not wait for flow capacity (qsim.pcuThresholdForFlowCapacityEasing). fast: the value of
    qsim.usingFastCapacityUpdate; with False, a link collects no flow capacity for the time that its end was blocked.
    Returns: for each vehicle the times at which it left the links of its path; for each link the largest load on it
    in PCE, and the total time that vehicles waited before it because it was full, s.

    One time step is one second, as in the QSim: first the intersections move the vehicles that passed the end of a link
    to their next link (if it has storage, or after the stuck time), then each link moves the vehicles whose free time
    is over to its end, while its flow capacity permits (the rule of QueueWithBuffer in MATSim 2026.0). A vehicle that
    leaves the last link of its path has no limit ahead.
    shortcut: a transit vehicle does not stop at its stops, and the intersection serves its approach links in a
    fixed order (QSim: a random order); a full run gives these two.
    """
    n, nv, inf = len(links), len(vehs), float("inf")
    free, cap, room = [s[0] for s in links], [s[1] for s in links], [s[2] for s in links]
    q = [deque() for _ in range(n)]      # on the link: (earliest time at the link end, vehicle)
    buf = [deque() for _ in range(n)]    # passed the link end, waits for storage on the next link
    wait = [deque() for _ in range(n)]   # starts from a parking position on the link
    gate = [deque() for _ in range(n)]   # comes from outside, waits for storage on the link
    acc, acc_t = list(cap), [0] * n      # flow capacity that the link has collected, and the time of the last update
    used, bsum = [0.0] * n, [0.0] * n    # PCE on the link, and PCE in its buffer
    moved, gmoved = [0] * n, [0] * n     # when the first vehicle of the buffer (of the gate) became the first one
    wake = [inf] * n                     # a link has nothing to do before this time
    maxq, gwait = [0.0] * n, [0] * n
    step = [0] * nv
    left: list[list[int]] = [[] for _ in range(nv)]
    offering: set[int] = set()
    gated: set[int] = set()
    i = busy = 0
    t = vehs[0][0] if nv else 0
    end = vehs[-1][0] + TEST_TAIL_S if nv else 0

    def enter(l: int, v: int) -> None:
        q[l].append((t + free[l], v))
        used[l] += vehs[v][4]
        if wake[l] > t + free[l]:
            wake[l] = t + free[l]
        if used[l] > maxq[l]:
            maxq[l] = used[l]

    def grow(l: int, upto: int) -> None:
        """Collect the flow capacity of the seconds up to this one: the value for each second, up to the value minus
        the PCE in the buffer. A link at this limit collects nothing: the slow update loses these seconds, the fast
        update (QSim calculates it when a vehicle asks) counts them later."""
        if acc_t[l] < upto:
            rest = cap[l] - bsum[l]
            if acc[l] < rest:
                acc[l] = min(acc[l] + (upto - acc_t[l]) * cap[l], rest)
                acc_t[l] = upto
            elif not fast:
                acc_t[l] = upto

    def to_buffer(l: int, v: int) -> bool:
        """Move a vehicle to the buffer if the link has flow capacity."""
        grow(l, t)
        if acc[l] <= 0 and vehs[v][4] > ease:
            return False
        acc[l] -= vehs[v][4]
        acc_t[l] = t
        bsum[l] += vehs[v][4]
        if not buf[l]:
            moved[l] = t
        buf[l].append(v)
        return True

    while (i < nv or busy) and t <= end:
        if not offering and not gated:   # no vehicle waits for storage: go to the next event
            t = max(t, min(min(wake), vehs[i][0] if i < nv else inf))
            if t > end:
                break
        while i < nv and vehs[i][0] <= t:
            l = vehs[i][1][0]
            if vehs[i][2]:
                wait[l].append(i)
                wake[l] = min(wake[l], t)
            else:
                if not gate[l]:
                    gmoved[l] = t
                gate[l].append(i)
                gated.add(l)
            busy += 1
            i += 1
        for l in sorted(offering):       # intersections: from the end of a link to the next link
            b = buf[l]
            while b:
                v = b[0]
                path, k = vehs[v][1], step[v] + 1
                if k < len(path):
                    if used[path[k]] >= room[path[k]] and t - moved[l] <= stuck:
                        break
                    step[v] = k
                    enter(path[k], v)
                else:
                    busy -= 1
                if not fast:
                    grow(l, t - 1)       # the seconds before this one had the vehicle in the buffer
                b.popleft()
                bsum[l] -= vehs[v][4]
                left[v].append(t)
                moved[l] = t
            if not b:
                bsum[l] = 0.0            # no rounding rest
                offering.discard(l)
        for l in sorted(gated):          # arrivals from outside
            g = gate[l]
            while g and (used[l] < room[l] or t - gmoved[l] > stuck):
                v = g.popleft()
                gmoved[l] = t
                gwait[l] += t - vehs[v][0]
                enter(l, v)
            if not g:
                gated.discard(l)
        for l in range(n):               # links: from the queue to the buffer
            if wake[l] > t:
                continue
            qq, w = q[l], wait[l]
            while qq and qq[0][0] <= t:
                v = qq[0][1]
                if vehs[v][3] and step[v] == len(vehs[v][1]) - 1:  # arrives here: flow capacity is not necessary
                    left[v].append(t)
                    busy -= 1
                elif not to_buffer(l, v):
                    break
                qq.popleft()
                used[l] -= vehs[v][4]
            if not qq:
                used[l] = 0.0            # no rounding rest
            while w and to_buffer(l, w[0]):
                w.popleft()
            if buf[l]:
                offering.add(l)
            if not qq and not w:
                wake[l] = inf
            elif not w and qq[0][0] > t:
                wake[l] = qq[0][0]
            elif buf[l]:
                wake[l] = t + 1          # the capacity grows again when the buffer is empty
            else:
                wake[l] = max(t + 1, acc_t[l] + int(-acc[l] / cap[l]) + 1)
        t += 1
    return left, maxq, gwait


class OdCounter(threading.Thread):
    """Counts the trip ends by link from an events file: the activities that end on a link (generation of a trip)
    and the activities that start on it (absorption). An activity whose type ends with " interaction" is a stage of
    a trip and not its end. The result is two uint32 arrays by link for the day and for each period of OD_PERIODS; a
    complete count goes to the cache directory.
    """
    EVENT = re.compile(rb'time="([0-9.]+)" type="act(start|end)"[^>]*')
    LINK = re.compile(rb' link="([^"]*)"')
    TYPE = re.compile(rb' actType="([^"]*)"')

    def __init__(self, events: Path, link_index: dict[bytes, int], out: Path):
        super().__init__(daemon=True)
        self.events, self.link_index, self.out = events, link_index, out
        self.size = events.stat().st_size
        self.read = 0
        self.state, self.error = "building", ""
        self.data = b""

    def meta(self) -> dict:
        return {"state": self.state, "error": self.error, "read": self.read, "size": self.size, "periods": OD_PERIODS}

    def run(self) -> None:
        n, index = len(self.link_index), self.link_index
        ends = [array("I", bytes(4 * n)) for _ in range(2 + 2 * len(OD_PERIODS))]  # generation, absorption; day, periods
        tail = last = b""
        complete = False
        try:
            with _open(self.events) as f:
                raw = getattr(f, "fileobj", None)  # gzip: the position in the compressed file shows the progress
                try:
                    while True:
                        block = f.read(1 << 22)
                        if not block:
                            break
                        last = (last + block)[-64:]
                        buf = tail + block
                        cut = buf.rfind(b"\n") + 1
                        tail, buf = buf[cut:], buf[:cut]
                        for m in self.EVENT.finditer(buf):
                            s = m.group(0)
                            typ, link = self.TYPE.search(s), self.LINK.search(s)
                            if typ is None or link is None or typ.group(1).endswith(b" interaction"):
                                continue
                            lb = link.group(1)
                            li = index.get(lb)
                            if li is None and b"&" in lb:  # the events file escapes the id, the network index does not
                                li = index.get(html.unescape(lb.decode("utf-8", "replace")).encode("utf-8"))
                            if li is not None:
                                k, t = m.group(2) == b"start", float(m.group(1))
                                ends[k][li] += 1
                                for j, (t0, t1) in enumerate(OD_PERIODS):
                                    if t0 <= t < t1:
                                        ends[2 + 2 * j + k][li] += 1
                        if raw is not None:
                            self.read = raw.tell()
                    complete = b"</events>" in last
                except EOFError:  # MATSim writes the file at this moment: the count has the part that exists
                    pass
            self.data = gzip.compress(b"".join(a.tobytes() for a in ends), 6, mtime=0)
            if complete and self.out.parent.is_dir():
                tmp = self.out.with_suffix(".tmp")
                tmp.write_bytes(self.data)
                tmp.replace(self.out)
            self.state = "done" if complete else "truncated"
        except Exception as e:  # noqa: BLE001 - the thread must not stop without a message
            self.state, self.error = "error", f"{type(e).__name__}: {e}"


# -------------------------------------------------------------------- server

def _rows(path: Path) -> list[list[str]]:
    """Rows of a MATSim statistics table: ";" separates the columns of a .csv file, a tab those of an older .txt file."""
    try:
        with open(path, newline="", encoding="utf-8") as f:
            text = f.read()
    except OSError:
        return []
    return list(csv.reader(text.splitlines(), delimiter=";" if ";" in text.partition("\n")[0] else "\t"))


def _table(path: Path) -> dict:
    """MATSim statistics table -> header and numeric rows. A row that is not complete is ignored."""
    rows = _rows(path)
    out = []
    for r in rows[1:]:
        try:
            out.append([float(x) for x in r])
        except ValueError:
            continue
    # older versions write "ITERATION" or "Iteration": the client reads the column "iteration"
    head = ["iteration", *rows[0][1:]] if rows and rows[0] else []
    return {"head": head, "rows": [r for r in out if len(r) == len(head)]}


PHASES = [  # marker in the log -> phase of the iteration. The latest marker in the log applies
    ("iteration start", "BEGINS"),
    ("replanning", "calling notifyReplanning"),
    ("mobsim", "all ControlerBeforeMobsimListeners called"),
    ("scoring", "fires scoring event"),
    ("iteration end", "fires iteration end event"),
    ("shutdown", "calling notifyShutdown"),
    ("completed", "shutdown completed"),
]

_LOGS: dict[Path, tuple[int, dict]] = {}  # run -> (size of the log, state that the parser read from it)


def read_log(run: Path) -> dict:
    """Progress of a run from the end of logfile.log: iteration, phase, mobsim clock, age of the last line."""
    log = {"iteration": None, "phase": "", "clock": "", "veh": None, "stamp": None, "age_s": None}
    try:
        with open(out_file(run, "logfile.log"), "rb") as f:
            # the size comes from the open file: the directory entry of a file that MATSim writes can be old
            size = f.seek(0, 2)
            hit = _LOGS.get(run)
            if hit and hit[0] == size:
                log = dict(hit[1])
            else:
                f.seek(max(0, size - 300_000))
                tail = f.read().decode("utf-8", "replace")
                its = re.findall(r"### ITERATION (\d+) ", tail)
                if not its and size > 300_000:  # a long shutdown report follows the last iteration: look farther back
                    f.seek(max(0, size - 16_000_000))
                    its = re.findall(rb"### ITERATION (\d+) ", f.read())
                if its:
                    log["iteration"] = int(its[-1])
                pos, phase = max((tail.rfind(mark), name) for name, mark in PHASES)
                if pos >= 0:
                    log["phase"] = phase
                if phase == "mobsim":
                    sims = re.findall(r"NEW QSim\) AT (\S+) : #Veh=(\d+)", tail[pos:])
                    if sims:
                        log["clock"], log["veh"] = sims[-1][0], int(sims[-1][1])
                stamps = re.findall(r"^(\d{4}-\d\d-\d\d[T ]\d\d:\d\d:\d\d)", tail[-4000:], re.M)
                if stamps:
                    log["stamp"] = datetime.fromisoformat(stamps[-1]).timestamp()
                _LOGS[run] = (size, dict(log))
    except OSError:
        return log
    if log["stamp"] is not None:
        log["age_s"] = round(time.time() - log["stamp"])
    return log


class Viz:
    """One run: its network, its events sources and their caches."""

    def __init__(self, run: Path, cfg: dict[str, str], link_index: dict[bytes, int],
                 net_json: bytes, cache_root: Path, links_crc: int = 0):
        self.run, self.cfg, self.link_index, self.net_json = run, cfg, link_index, net_json
        self.cache_root, self.links_crc = cache_root, links_crc
        self.builders: dict[str, CacheBuilder] = {}
        self.lock = threading.Lock()
        self.watched = 0.0  # time of the last mark in the recording directory of the live module
        self._live: tuple[str, Path, dict] | None = None
        self._topo: dict | None = None
        self._trav: dict[int, dict] = {}   # link -> traversals in the source _trav_of, for the test calculation
        self._trav_of: tuple | None = None
        self._pce: tuple[dict[str, float], float] | None = None
        self.scan = threading.Lock()
        self.counters: dict[str, OdCounter] = {}

    def live_root(self) -> Path | None:
        """Recording directory of the live module (java), if the run uses the module."""
        try:
            root = Path(json.loads((self.run / "viz_live.json").read_text(encoding="utf-8"))["dir"])
            root.mkdir(parents=True, exist_ok=True)  # the cache cleanup can remove the directory of a long run
        except (OSError, ValueError, KeyError):
            return None
        return root

    def live(self) -> tuple[str, Path, dict] | None:
        """Iteration that the live module recorded or records now: source key, directory, state.

        The module writes the cache format directly. Thus there is nothing to parse: the server only sends the files.
        """
        root = self.live_root()
        its = [d for d in root.glob("it.*") if d.name[3:].isdigit()] if root else []
        if not its:
            return None
        d = max(its, key=lambda p: int(p.name[3:]))
        try:
            meta = json.loads((d / "live.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):  # the module writes the file at this moment: give the last known state
            return self._live if self._live and self._live[1] == d else None
        if (meta.get("format"), meta.get("links"), meta.get("links_crc")) != (FORMAT, len(self.link_index), self.links_crc):
            meta = {**meta, "state": "error",
                    "error": "the live recording is for a different network or a different format version"}
        self._live = (f"live.{d.name[3:]}", d, meta)
        return self._live

    def area(self) -> dict | None:
        """Boundary of the simulated area for the map outline: the GeoJSON object in AREA_FILE, if the run has the file."""
        f = self.run / AREA_FILE
        try:
            g = json.loads(f.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return None
        except (OSError, ValueError):
            g = None
        if isinstance(g, dict) and "type" in g:
            return g
        print(f"{f} is not used: the file is not a GeoJSON object", flush=True)
        return None

    def sources(self) -> dict[str, Path]:
        """Sources: the events files by iteration, the final file, and the live recording (the last one)."""
        out = events_files(self.run)
        if f"it.{self.cfg.get('controller.lastIteration', '')}" in out:
            out.pop("output", None)  # the final file is a copy of the last iteration: do not parse it a second time
        live = self.live()
        if live:
            out[live[0]] = live[1]
        return out

    def cache_dir(self, events: Path) -> Path:
        return cache_dir(self.cache_root, events)

    def cache_of(self, key: str) -> Path:
        """Directory with the chunks of a source: the cache of an events file, or the live recording."""
        path = self.sources()[key]
        return path if key.startswith("live.") else self.cache_dir(path)

    def _disk_meta(self, events: Path) -> dict | None:
        """A complete cache from the disk, if it is for the same events file and the same network."""
        try:
            meta = json.loads((self.cache_dir(events) / "meta.json").read_text(encoding="utf-8"))
            st = events.stat()
        except (OSError, ValueError):
            return None
        same = (meta.get("format") == FORMAT and meta.get("size") == st.st_size
                and meta.get("mtime") == st.st_mtime and meta.get("links") == len(self.link_index))
        return meta if same else None

    def meta(self, key: str, start: bool = True) -> dict | None:
        """State of the cache of a source. With start, the server starts to build a cache that does not exist."""
        if key.startswith("live."):
            live = self.live()
            if live is None or live[0] != key:
                raise KeyError(key)
            return live[2]
        events = self.sources()[key]
        with self.lock:
            b = self.builders.get(key)
            if b is not None and b.events == events:
                st = events.stat()
                # the parser stopped, and the file changed after that (a new run in the same directory,
                # or more data after a pause): parse the file again
                if b.sig is None or b.sig == (st.st_size, st.st_mtime):
                    return b.meta()
            meta = self._disk_meta(events) or adopt_cache(
                self.cache_root, events, orphan_caches(self.cache_root), len(self.link_index))
            if meta is None and start:
                b = self.builders[key] = CacheBuilder(events, self.link_index, self.cache_dir(events))
                b.start()
                meta = b.meta()
            return meta

    def status(self) -> dict:
        """Run progress: iterations, phase, mobsim clock, MATSim tables, events sources."""
        run = self.run
        sw = _table_stopwatch(stats_file(run, "stopwatch"))
        module = self.live_root()
        if module and time.time() - self.watched > WATCH_S:
            try:  # the mark "a viewer is present": without a fresh mark the module does not record the next iteration
                (module / "WATCH").touch()
                self.watched = time.time()
            except OSError:
                pass
        srcs = []
        for key, path in self.sources().items():
            m = self.meta(key, start=False)
            srcs.append({"key": key, "state": m["state"] if m else "", "chunks": m["chunks"] if m else 0})
        return {
            "log": read_log(run), "stopwatch": sw, "sources": srcs, "module": module is not None,
            "score": _table(stats_file(run, "scorestats")), "modes": _table(stats_file(run, "modestats")),
            "last_iteration": int(self.cfg.get("controller.lastIteration", 0) or 0),
        }

    def link_series(self, key: str, li: int) -> dict:
        """Profile of one link by bin: all four counters."""
        meta = self.meta(key, start=False)
        if meta is None or not 0 <= li < meta["links"]:
            raise KeyError(key)
        d, n = self.cache_of(key), meta["links"]
        # shortcut: decompresses all bins of the day (about 0.4 s for each click); if the client needs
        # many profiles at a time, write a second file by link in the parser
        rows = []
        for b in range(meta["bins"]):
            raw = gzip.decompress((d / f"bin_{b:05d}.bin.gz").read_bytes())
            rows.append([struct.unpack_from("<I", raw, 4 * (s * n + li))[0] for s in range(4)])
        return {"bin_s": meta["bin_s"], "rows": rows}

    def vehicle(self, key: str, vi: int) -> dict:
        with open(self.cache_of(key) / "vehicles.tsv", encoding="utf-8") as f:
            row = next(itertools.islice(f, vi, vi + 1)).rstrip("\n").split("\t")
        return dict(zip(("id", "mode", "line", "route"), row))

    def topo(self) -> dict:
        """Link attributes and topology for the test calculation, from the network JSON (read at the first use)."""
        if self._topo is None:
            net = json.loads(gzip.decompress(self.net_json))
            n, sf, st = len(net["ids"]), net["sf"], net["st"]
            turn = net["turn"]
            exit_of = dict(zip(turn["i"], turn["b"]))       # turn link -> its exit link
            turns: dict[int, list[int]] = {}                # approach link -> its turn links
            inside: dict[int, list[int]] = {}               # site -> the turn links in it
            for l, a in zip(turn["i"], turn["a"]):
                turns.setdefault(a, []).append(l)
                inside.setdefault(sf[l], []).append(l)
            into: dict[int, list[int]] = {}                 # site -> the links that end in it (not turn links)
            outof: dict[int, list[int]] = {}
            for l in range(n):
                if l not in exit_of:
                    into.setdefault(st[l], []).append(l)
                    outof.setdefault(sf[l], []).append(l)
            self._topo = {"n": n, "cell": net["cell"], "sites": len(net["sid"]), "st": array("I", st), "ft": net["ft"],
                          **{k: array("d", net[k]) for k in ("len", "fs", "cap", "lanes")},
                          "exit": exit_of, "turns": turns, "inside": inside, "into": into, "outof": outof}
        return self._topo

    def traversals(self, key: str, meta: dict, links: set[int]) -> dict[int, dict]:
        """Traversals of the links from the chunks of a source; the lists of the last links stay in memory."""
        with self.scan:
            sig = (key, meta["chunks"])
            if sig != self._trav_of or len(self._trav) > TEST_KEEP:  # a different source, or a source that grows
                self._trav, self._trav_of = {}, sig
            new = links - self._trav.keys()
            if new:
                self._trav.update(link_traversals(self.cache_of(key), meta["chunks"], new))
            return {l: self._trav[l] for l in links}

    def test(self, key: str, kind: str, i: int, edits: dict[int, dict[str, float]]) -> dict:
        """Test calculation of one network object: a link, or a node with its approach links and turn links.

        The vehicles of the run pass the object again at their recorded entry times (function replay): one time with
        the attributes of the run, and one time with the edited attributes. The routes and the times before the object
        do not change, and the links after the object give no limit. Thus the result shows the effect of the attributes
        on the object itself, not the reaction of the full network.
        """
        meta = self.meta(key, start=False)
        if meta is None or kind not in ("link", "node"):
            raise KeyError(key)
        T = self.topo()
        if kind == "node":
            if not 0 <= i < T["sites"]:
                raise KeyError(i)
            obj = T["into"].get(i, []) + T["inside"].get(i, [])
        else:
            if not 0 <= i < T["n"]:
                raise KeyError(i)
            obj = [i]
        if not obj:  # a node without an approach link
            return {"bin_s": BIN_S, "vehicles": 0, "edited": False, "links": []}
        # the links that a vehicle can take after each link of the object: a record there tells that it did not arrive
        after = {l: [T["exit"][l]] if l in T["exit"] else T["turns"].get(l) or T["outof"].get(T["st"][l], []) for l in obj}
        trav = self.traversals(key, meta, set(obj) | {x for l in obj for x in after[l]})
        num = {l: j for j, l in enumerate(obj)}
        start = {k: (l, r) for l in obj for k, r in trav[l].items() if r[1] != OPEN}
        # a traversal that follows a traversal of the same vehicle on a link of the object is not the start of a path
        follows = {(r[3], r[0] + r[1]) for _, r in start.values() if r[1]} & start.keys()
        if self._pce is None:
            self._pce = read_pce(self.run)
        pce = [self._pce[1] if k == "pt" else self._pce[0].get(k, 1.0) for k in meta["kinds"]]
        vehs = []
        for k, (l, r) in start.items():
            if k in follows:
                continue
            path, obs = [num[l]], [r[1]]
            while r[1]:
                nxt = start.get((r[3], r[0] + r[1]))
                if nxt is None:
                    break
                l, r = nxt
                path.append(num[l])
                obs.append(r[1])
            arrives = not any((r[3], r[0] + r[1]) in trav[x] for x in after[l])
            kf = start[k][1][2]
            vehs.append((k[1], path, bool(kf & 128), arrives, pce[kf & 127], obs))
        vehs.sort(key=lambda v: v[0])
        flow_f = float(self.cfg.get("qsim.flowCapacityFactor") or 1)
        stor_f = float(self.cfg.get("qsim.storageCapacityFactor") or flow_f)
        stuck = float(self.cfg.get("qsim.stuckTime") or 10)
        ease = float(self.cfg.get("qsim.pcuThresholdForFlowCapacityEasing") or 0)
        fast = (self.cfg.get("qsim.usingFastCapacityUpdate") or "true").lower() != "false"

        def spec(e: dict[int, dict[str, float]]) -> list[tuple[int, float, float]]:
            """Free time, flow capacity and storage capacity of each link of the object, as the QSim calculates them."""
            out = []
            for l in obj:
                length, fs, cap, lanes = (e.get(l, {}).get(k, T[k][l]) for k in ("len", "fs", "cap", "lanes"))
                c = max(cap / 3600.0 * flow_f, 1e-9)
                free = int(length / fs) if e.get(l, {}).keys() & {"len", "fs"} else T["ft"][l]
                out.append((free, c, max(length * lanes / T["cell"] * stor_f, c, length / fs * c)))
            return out

        runs = [spec({})] + ([spec(edits)] if any(l in edits for l in obj) else [])
        results = [replay(s, vehs, stuck, ease, fast) for s in runs]
        nb = max(1, meta["bins"])
        # by link: [vehicles, time of the run, time of each replay, time without other vehicles for each replay], and
        # the same by the bin of the entry time
        R = len(runs)
        tot = [[0, 0] + [0] * 2 * R for _ in obj]
        bins = [[[0, 0] + [0] * 2 * R for _ in range(nb)] for _ in obj]
        lost = [[0] * len(obj) for _ in runs]
        for v, (t0, path, parked, arrives, _, obs) in enumerate(vehs):
            t = t0
            for s, j in enumerate(path):
                for row in (tot[j], bins[j][min(nb - 1, t // BIN_S)]):
                    row[0] += 1
                    row[1] += obs[s]
                t += obs[s]
            for r, (left, _, _) in enumerate(results):
                t = t0
                for s, j in enumerate(path):
                    if s >= len(left[v]):   # the replay stopped before this vehicle left the link
                        lost[r][j] += 1
                        continue
                    # alone on the link: 1 s from a parking position; the free time to an arrival, 1 s more to pass
                    alone = 1 if parked and s == 0 else runs[r][j][0] + (not (arrives and s == len(path) - 1))
                    for row in (tot[j], bins[j][min(nb - 1, t // BIN_S)]):
                        row[2 + r] += left[v][s] - t
                        row[2 + R + r] += alone
                    t = left[v][s]
        return {"bin_s": BIN_S, "stuck": stuck, "vehicles": len(vehs), "edited": len(runs) > 1, "links": [{
            "i": l, "n": tot[j][0], "sum": tot[j][1:2 + R], "fsum": tot[j][2 + R:],
            "free": [s[j][0] + 1 for s in runs], "room": [round(s[j][2], 2) for s in runs],
            "maxq": [round(r[1][j], 2) for r in results], "gate": [r[2][j] for r in results], "lost": [x[j] for x in lost],
            "bins": bins[j]} for j, l in enumerate(obj)]}

    def od(self, key: str) -> dict:
        """State of the count of the trip ends of a source. The first call starts the count."""
        if key.startswith("live."):
            return {"state": "none", "error": "A live recording has no activity events. Select an events file."}
        events = self.sources()[key]
        f = self.cache_dir(events) / OD_FILE
        if f.is_file():
            return {"state": "done", "periods": OD_PERIODS}
        with self.lock:
            c = self.counters.get(key)
            # count again if the events file is a different one, or if it grew after a count that was not complete
            if c is None or c.events != events or (c.state != "building" and events.stat().st_size != c.size):
                c = self.counters[key] = OdCounter(events, self.link_index, f)
                c.start()
            return c.meta()

    def od_data(self, key: str) -> bytes:
        """The counted trip ends: uint32 arrays by link (generation, absorption) for the day and for each period, gzip."""
        f = self.cache_dir(self.sources()[key]) / OD_FILE
        if f.is_file():
            return f.read_bytes()
        c = self.counters.get(key)
        if c is None or not c.data:
            raise KeyError(key)
        return c.data


def _table_stopwatch(path: Path) -> list[dict]:
    """Stopwatch table -> for each iteration: duration, replanning and mobsim in seconds."""
    rows = _rows(path)
    if not rows or "" not in rows[0]:
        return []
    head = rows[0]
    first = head.index("") + 1  # the phase durations follow the empty column
    col = {name: first + i for i, name in enumerate(head[first:])}
    out = []
    for r in rows[1:]:
        if len(r) != len(head):  # MATSim writes this row at this moment
            continue
        dur = {name: _seconds(r[i]) if r[i] else 0.0 for name, i in col.items()}
        out.append({"it": int(r[0]), "s": dur.get("iteration", 0.0), "mobsim": dur.get("mobsim", 0.0),
                    "replanning": dur.get("replanning", 0.0)})
    return out


class Hub:
    """All scenarios of the server: the search for runs, the summary for the main menu, one Viz for each opened run."""

    def __init__(self, paths: list[Path], cache_root: Path, config: Path | None = None,
                 network: Path | None = None, crs: str | None = None):
        self.paths, self.cache_root = paths, cache_root
        self.config, self.network, self.crs = config, network, crs
        self.runs = find_runs(paths)
        self.scanned = time.time()
        self.viz: dict[str, Viz] = {}
        self.nets: dict[tuple, tuple[dict[bytes, int], bytes, int]] = {}  # network content -> parsed network
        self.cfgs: dict[str, dict[str, str]] = {}
        self.lock = threading.Lock()

    def default(self) -> str:
        """The scenario of a request that does not name one: applicable only if there is one scenario."""
        if len(self.runs) != 1:
            raise KeyError("run")
        return next(iter(self.runs))

    def open(self, rid: str) -> Viz:
        """The Viz of a scenario. The first call finds the input of the run and loads its network."""
        # shortcut: one lock for all scenarios, thus a large network that loads (some seconds) also delays
        # the requests for the other scenarios; use one lock for each scenario if this becomes a problem
        with self.lock:
            viz = self.viz.get(rid)
            if viz is None:
                run = self.runs[rid]
                try:
                    cfg, network = find_inputs(run, self.config, self.network)
                except ET.ParseError as e:
                    raise InputError(f"The configuration of the run is not valid XML: {e}")
                # --crs applies only to a run that does not give its coordinate system: the scenarios of
                # one server can have different coordinate systems
                fallback = cfg.get("global.coordinateSystem", "")
                if not fallback or fallback.lower() == "atlantis":
                    fallback = self.crs
                # runs of one scenario have equal copies of the network: parse the network one time for all of them
                shp = shapes_file(run, cfg)
                key = (hashlib.sha1(network.read_bytes()).hexdigest(), fallback, str(shp))
                if key not in self.nets:
                    print(f"Network of {rid}: {network}" + (f", link shapes: {shp}" if shp else ""), flush=True)
                    self.nets[key] = load_network(network, None, fallback, shp)
                # shortcut: each opened scenario and each network stay in memory (about 20 MB for 100 000 links);
                # remove the oldest ones if one server process must show hundreds of different networks
                viz = self.viz[rid] = Viz(run, cfg, *self.nets[key][:2], self.cache_root, self.nets[key][2])
            return viz

    def summary(self) -> dict:
        """Scenario list for the main menu and for the list on the map page. It does not load a network."""
        if time.time() - self.scanned > RESCAN_S:  # a run that started after the server start must also appear
            self.scanned = time.time()
            self.runs = find_runs(self.paths)
        runs = []
        for rid, run in self.runs.items():
            cfg = self.cfgs.get(rid)
            if not cfg:
                try:
                    cfg = self.cfgs[rid] = find_config(run, self.config)[0]
                except (OSError, ET.ParseError):
                    cfg = {}
            log = read_log(run)
            state = ("completed" if log["phase"] == "completed" else "nolog" if log["age_s"] is None
                     else "running" if log["age_s"] < ALIVE_S else "stopped")
            try:
                sample = float(cfg.get("qsim.flowCapacityFactor") or 0)
                updated = log["stamp"] or run.stat().st_mtime
            except (ValueError, OSError):
                sample, updated = 0.0, 0.0
            group, _, name = rid.rpartition("/")
            runs.append({
                "id": rid, "name": name, "group": group, "state": state,
                "iteration": log["iteration"], "phase": log["phase"], "clock": log["clock"], "updated": updated,
                "last_iteration": int(cfg.get("controller.lastIteration", 0) or 0), "sample": sample,
                "events": len(events_files(run)), "live": (run / "viz_live.json").is_file(),
            })
        return {"paths": [str(p.resolve()) for p in self.paths], "runs": runs}


def prune_cache(root: Path) -> tuple[int, int]:
    """Remove the caches whose events file changed or does not exist, and the caches that are not complete.

    Returns the bytes that stay and the bytes that the function removed. The cache of one iteration
    of a city is hundreds of megabytes, and a full disk gives no warning.
    """
    kept = freed = 0
    for d in (root / "live").iterdir() if (root / "live").is_dir() else ():
        # live recordings: remove those that nobody used for one day
        files = [f for f in d.rglob("*") if f.is_file()]
        size = sum(f.stat().st_size for f in files)
        if time.time() - max((f.stat().st_mtime for f in [d, *files])) > LIVE_KEEP_S:
            shutil.rmtree(d, ignore_errors=True)
            freed += size
        else:
            kept += size
    for d in root.iterdir() if root.is_dir() else ():
        if not d.is_dir() or d.name == "live":
            continue
        size = sum(f.stat().st_size for f in d.iterdir())
        try:
            meta = json.loads((d / "meta.json").read_text(encoding="utf-8"))
            st = Path(meta["events"]).stat()
            stale = (meta["format"], meta["size"], meta["mtime"]) != (FORMAT, st.st_size, st.st_mtime)
        except (OSError, ValueError, KeyError):
            # no meta.json: the cache is not complete; keep a fresh one, as a second server can build it now
            stale = (d / "meta.json").exists() or time.time() - d.stat().st_mtime > 3600
        if stale:
            shutil.rmtree(d, ignore_errors=True)
            freed += size
        else:
            kept += size
    return kept, freed


class Handler(BaseHTTPRequestHandler):
    hub: Hub

    def log_message(self, *args) -> None:  # no console output: there are hundreds of requests each minute
        pass

    def _send(self, body: bytes, ctype: str = "application/json; charset=utf-8",
              gz: bool = False, code: int = 200) -> None:
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        if gz:
            self.send_header("Content-Encoding", "gzip")
        self.end_headers()
        self.wfile.write(body)

    def _json(self, obj, code: int = 200) -> None:
        self._send(json.dumps(obj, ensure_ascii=False).encode("utf-8"), code=code)

    def do_GET(self) -> None:  # noqa: N802
        u = urlparse(self.path)
        q = {k: v[0] for k, v in parse_qs(u.query).items()}
        hub = self.hub
        # a foreign site whose name points to 127.0.0.1 (DNS rebinding) must not read the model data
        if self.headers.get("Host", "").rsplit(":", 1)[0] not in ("127.0.0.1", "localhost"):
            return self._json({"error": "the server answers only to 127.0.0.1 and localhost"}, code=403)
        try:
            if u.path == "/api/runs":
                return self._json(hub.summary())
            if not u.path.startswith("/api/"):
                f = STATIC / (u.path.lstrip("/") or "index.html")
                if f.parent != STATIC or f.suffix not in MIME or not f.is_file():
                    raise KeyError(u.path)
                return self._send(f.read_bytes(), MIME[f.suffix])
            rid = q.get("run") or hub.default()
            viz = hub.open(rid)
            if u.path == "/api/run":
                self._json({"id": rid, "name": viz.run.name, "path": str(viz.run), "cfg": {
                    k: viz.cfg.get(k, "") for k in (
                        "qsim.flowCapacityFactor", "qsim.storageCapacityFactor",
                        "controller.lastIteration", "controller.writeEventsInterval")}, "area": viz.area()})
            elif u.path == "/api/network":
                self._send(viz.net_json, gz=True)
            elif u.path == "/api/status":
                self._json(viz.status())
            elif u.path == "/api/meta":
                self._json(viz.meta(q["src"]))
            elif u.path in ("/api/chunk", "/api/bin"):
                meta = viz.meta(q["src"], start=False)
                kind, total = ("chunk", "chunks") if u.path == "/api/chunk" else ("bin", "bins")
                i = int(q["i"])
                if meta is None or not 0 <= i < meta[total]:
                    raise KeyError(i)
                f = viz.cache_of(q["src"]) / f"{kind}_{i:05d}.bin.gz"
                self._send(f.read_bytes(), "application/octet-stream", gz=True)
            elif u.path == "/api/link":
                self._json(viz.link_series(q["src"], int(q["i"])))
            elif u.path == "/api/vehicle":
                self._json(viz.vehicle(q["src"], int(q["i"])))
            elif u.path == "/api/test":
                # edits: {"<link>": {"len": m, "fs": m/s, "cap": veh/h, "lanes": n}}, each value more than zero
                raw = json.loads(q.get("e") or "{}")
                if not isinstance(raw, dict) or not all(isinstance(d, dict) for d in raw.values()):
                    raise ValueError("the edits must be an object of objects")
                edits = {int(l): {k: float(v) for k, v in d.items() if k in ("len", "fs", "cap", "lanes")}
                         for l, d in raw.items()}
                if any(not 0 < v < 1e12 for d in edits.values() for v in d.values()):
                    raise ValueError("an edited attribute must be more than zero")
                self._json(viz.test(q["src"], q.get("kind", "link"), int(q["i"]), edits))
            elif u.path == "/api/od":
                self._json(viz.od(q["src"]))
            elif u.path == "/api/oddata":
                self._send(viz.od_data(q["src"]), "application/octet-stream", gz=True)
            else:
                raise KeyError(u.path)
        except InputError as e:  # the scenario exists, but the server cannot show it: the page shows this text
            self._json({"error": str(e)}, code=409)
        except (KeyError, ValueError, TypeError, StopIteration, OSError) as e:
            self._json({"error": f"{type(e).__name__}: {e}"}, code=404)
        except (BrokenPipeError, ConnectionError):
            pass  # the user closed the tab during the answer


def main(argv: list[str] | None = None) -> int:
    for s in (sys.stdout, sys.stderr):
        s.reconfigure(encoding="utf-8")
    ap = argparse.ArgumentParser(description="Browser visualizer for MATSim runs.")
    ap.add_argument("paths", type=Path, nargs="+", metavar="path",
                    help="A MATSim run output directory (with ITERS and logfile.log), or a directory that contains runs")
    ap.add_argument("--config", type=Path, help="config.xml, if the server does not find it")
    ap.add_argument("--network", type=Path, help="Network file, if the server does not find it")
    ap.add_argument("--crs", help="Coordinate system for a run that does not give one in its network or config, "
                                  "for example EPSG:32633")
    ap.add_argument("--port", type=int, default=8765)
    ap.add_argument("--cache-dir", type=Path, default=Path.home() / ".matsim_viz",
                    help="Directory for the parsed events (default: ~/.matsim_viz)")
    ap.add_argument("--no-browser", action="store_true", help="Do not open the browser")
    args = ap.parse_args(argv)

    for p in args.paths:
        if not p.is_dir():
            raise SystemExit(f"The directory does not exist: {p.resolve()}")
    hub = Handler.hub = Hub(args.paths, args.cache_dir, args.config, args.network, args.crs)
    if not hub.runs:
        raise SystemExit("No MATSim run output directory was found (a directory with logfile.log or ITERS).")
    if len(hub.runs) == 1:  # one scenario: find its input now, before the browser opens
        try:
            print(f"Links: {len(hub.open(hub.default()).link_index)}", flush=True)
        except InputError as e:
            raise SystemExit(str(e))
    else:
        print(f"Scenarios: {len(hub.runs)}", flush=True)
    url = f"http://127.0.0.1:{args.port}/"
    try:
        server = ThreadingHTTPServer(("127.0.0.1", args.port), Handler)
    except OSError as e:
        raise SystemExit(f"Port {args.port} is not available ({e}). Set a different port with --port.")
    orphans = orphan_caches(args.cache_dir)  # before the cleanup: the cache of a moved events file is still identifiable
    for run in hub.runs.values():
        for f in events_files(run).values() if orphans else ():
            if not (cache_dir(args.cache_dir, f) / "meta.json").is_file():
                adopt_cache(args.cache_dir, f, orphans)
    kept, freed = prune_cache(args.cache_dir)
    print(f"Events cache: {args.cache_dir}, {kept / 1e6:.0f} MB"
          + (f" (removed {freed / 1e6:.0f} MB of old cache)" if freed else ""), flush=True)
    print(f"Open in the browser: {url}  (stop: Ctrl+C)", flush=True)
    if not args.no_browser:
        webbrowser.open(url)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
