#!/usr/bin/env python3
"""
Tests of the visualizer matsim_viz.py: the events parser and its cache (also for a file
that grows and for a truncated file), the input of a run in progress, the run progress from
the log, the scenario list (run id prefix, older statistics tables, zstd), and the HTTP server.

Start:
    python tests/test_viz.py
"""
import gzip
import json
import os
import shutil
import struct
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT))

import matsim_viz as mv  # noqa: E402

NETWORK = """<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE network SYSTEM "http://www.matsim.org/files/dtd/network_v2.dtd">
<network>
  <attributes><attribute name="coordinateReferenceSystem" class="java.lang.String">EPSG:32633</attribute></attributes>
  <nodes>
    <node id="a" x="650000" y="4790000"/><node id="b" x="650500" y="4790000"/><node id="c" x="651000" y="4790000"/>
  </nodes>
  <links capperiod="01:00:00" effectivecellsize="7.5">
    <link id="ab" from="a" to="b" length="500" freespeed="10" capacity="1800" permlanes="1" modes="car,pt"/>
    <link id="bc" from="b" to="c" length="500" freespeed="10" capacity="3600" permlanes="2" modes="car,pt"/>
    <link id="A&amp;B" from="c" to="a" length="1000" freespeed="20" capacity="900" permlanes="1" modes="pt"/>
  </links>
</network>
"""

# A bus (its link id has "&", its transit line name is not ASCII), a car p1 with a traversal across the
# chunk boundary (25 -> 310 with a chunk of 300 s), a truck p2 that MATSim removes as stuck, and a link
# that is not in the network.
EVENTS = """<?xml version="1.0" encoding="utf-8"?>
<events version="1.0">
	<event time="10.0" type="TransitDriverStarts" driverId="pt_drv" vehicleId="bus1" transitLineId="Linie Ü1" transitRouteId="Linie Ü1_0" departureId="d1"  />
	<event time="10.0" type="vehicle enters traffic" person="pt_drv" link="A&amp;B" vehicle="bus1" networkMode="car" relativePosition="1.0"  />
	<event time="20.0" type="vehicle enters traffic" person="p1" link="ab" vehicle="p1" networkMode="car" relativePosition="1.0"  />
	<event time="25.0" type="left link" link="ab" vehicle="p1"  />
	<event time="25.0" type="entered link" link="bc" vehicle="p1"  />
	<event time="30.0" type="left link" link="A&amp;B" vehicle="bus1"  />
	<event time="30.0" type="entered link" link="ab" vehicle="bus1"  />
	<event time="290.0" type="actend" person="p2" link="ab" x="1" y="2" actType="home"  />
	<event time="290.0" type="vehicle enters traffic" person="p2" link="ab" vehicle="p2" networkMode="truck_g1" relativePosition="1.0"  />
	<event time="295.0" type="left link" link="ab" vehicle="p2"  />
	<event time="295.0" type="entered link" link="bc" vehicle="p2"  />
	<event time="310.0" type="left link" link="bc" vehicle="p1"  />
	<event time="310.0" type="entered link" link="A&amp;B" vehicle="p1"  />
	<event time="320.0" type="vehicle leaves traffic" person="p1" link="A&amp;B" vehicle="p1" networkMode="car" relativePosition="1.0"  />
	<event time="320.0" type="actstart" person="p1" link="A&amp;B" x="1" y="2" actType="work"  />
	<event time="330.0" type="actstart" person="p3" link="bc" x="1" y="2" actType="pt interaction"  />
	<event time="400.0" type="stuckAndAbort" person="p2" link="bc" legMode="truck_g1"  />
	<event time="950.0" type="left link" link="ab" vehicle="bus1"  />
	<event time="950.0" type="entered link" link="zz" vehicle="bus1"  />
</events>
"""

O = mv.OPEN
AMPB, AB, BC = 0, 1, 2          # links in the order of their ids, as Java compares them
BUS, P1, P2 = 0, 1, 2           # vehicles in the order of their first event
PT, CAR, TRUCK, START = 0, 1, 2, 128  # kinds, and the flag "started from a parking position"
EXPECTED_CHUNKS = [
    [(20, 5, CAR | START, AB, P1), (10, 20, PT | START, AMPB, BUS), (290, 5, TRUCK | START, AB, P2),
     (25, O, CAR, BC, P1), (30, O, PT, AB, BUS), (295, O, TRUCK, BC, P2)],
    [(25, 285, CAR, BC, P1), (310, 10, CAR, AMPB, P1), (295, 105, TRUCK, BC, P2), (30, O, PT, AB, BUS)],
    [(30, O, PT, AB, BUS)],
    [(30, 920, PT, AB, BUS)],
]
SEED = "runs/exp/seed-1"        # scenario ids of the test project
PUB = "published/demo"


def check(name: str, cond: bool, detail: str = "") -> bool:
    print(f"[{'OK' if cond else 'FAIL'}] {name}" + (f"  {detail}" if detail and not cond else ""))
    return cond


def read_chunk(cache: Path, k: int) -> list[tuple]:
    words = struct.iter_unpack("<4I", gzip.decompress((cache / f"chunk_{k:05d}.bin.gz").read_bytes()))
    return [(t0, w & 0xFFFF, w >> 16 & 0xFF, link, veh) for t0, w, link, veh in words]


def read_bin(cache: Path, b: int, n: int) -> list[tuple]:
    """-> for each link: (vehicles that left, PT vehicles that left, full traversals, sum of their time)."""
    raw = gzip.decompress((cache / f"bin_{b:05d}.bin.gz").read_bytes())
    return [tuple(struct.unpack_from("<I", raw, 4 * (s * n + i))[0] for s in range(4)) for i in range(n)]


def get(url: str) -> tuple[int, dict, bytes]:
    try:
        with urllib.request.urlopen(url, timeout=10) as r:
            return r.status, dict(r.headers), r.read()
    except urllib.error.HTTPError as e:
        return e.code, dict(e.headers), e.read()


def main() -> int:
    try:
        import pyproj  # noqa: F401
    except ImportError:
        print("[SKIP] pyproj is not installed: the visualizer cannot read a network without it")
        return 0
    results = []
    tmp = Path(tempfile.mkdtemp(prefix="viz_test_"))

    # --- layout of a run in progress: no output_* files, the configuration is only in the Command line of the log ---
    proj = tmp / "proj"
    run = proj / "runs" / "exp" / "seed-1"
    (run / "ITERS" / "it.0").mkdir(parents=True)
    (proj / "scenarios").mkdir()
    (proj / "scenarios" / "net.xml").write_text(NETWORK, encoding="utf-8")
    (proj / "scenarios" / "config.xml").write_text(
        '<config><module name="global"><param name="coordinateSystem" value="EPSG:32633"/></module>'
        '<module name="network"><param name="inputNetworkFile" value="net.xml"/></module>'
        '<module name="qsim"><param name="flowCapacityFactor" value="0.1"/></module>'
        '<module name="controler"><param name="lastIteration" value="40"/></module></config>', encoding="utf-8")
    stamp = time.strftime("%Y-%m-%dT%H:%M:%S")
    (run / "logfile.log").write_text("\n".join([
        f"{stamp},100  INFO Gbl:76 Command: org.matsim.run.RunMatsim scenarios/config.xml --config:controler.lastIteration=7",
        f"{stamp},200  INFO AbstractController:137 ### ITERATION 3 BEGINS",
        f"{stamp},300  INFO ControlerListenerManagerImpl:221 calling notifyReplanning on X with priority 0.0",
        f"{stamp},400  INFO ControlerListenerManagerImpl:251 [it.3] all ControlerBeforeMobsimListeners called.",
        f"{stamp},500  INFO QSim:552 SIMULATION (NEW QSim) AT 08:00:00 : #Veh=123 lost=0 simT=28800.0s realT=10s; (s/r): 2880.0",
    ]) + "\n", encoding="utf-8")
    (run / "stopwatch.csv").write_text(
        "iteration;BEGIN iteration;BEGIN mobsim;END mobsim;END iteration;;replanning;mobsim;iteration\n"
        "0;09:00:00;09:00:01;09:03:01;09:03:22;;;00:03:00;00:03:22\n"
        "1;09:03:22;09:03:40;09:05:00;09:05:21;;00:00:17;00:01:20;00:01:59\n"
        "2;09:05:21;09:05:4", encoding="utf-8")  # MATSim writes the last row at this moment
    (run / "scorestats.csv").write_text("iteration;avg_executed;avg_worst\n0;10.5;1.0\n1;11.5;2.0\n", encoding="utf-8")
    events = run / "ITERS" / "it.0" / "0.events.xml.gz"
    events.write_bytes(gzip.compress(EVENTS.encode("utf-8")))

    cfg, network = mv.find_inputs(run, None, None)
    results.append(check("input of a run in progress: the Command line gives the network", network == proj / "scenarios" / "net.xml", str(network)))
    results.append(check("input: a command-line override is stronger than the file, controler -> controller",
                         cfg.get("controller.lastIteration") == "7", str(cfg)))

    link_index, net_json, crc = mv.load_network(network, None, cfg.get("global.coordinateSystem"))
    net = json.loads(gzip.decompress(net_json))
    results.append(check("network: three links in id order, \"&\" is not escaped",
                         list(link_index) == [b"A&B", b"ab", b"bc"], str(list(link_index))))
    results.append(check("network: coordinates in WGS84", abs(net["x0"][AB] - 16.848) < 0.01 and abs(net["y0"][AB] - 43.25) < 0.01,
                         f'{net["x0"][AB]}, {net["y0"][AB]}'))
    results.append(check("network: capacity for each hour, flag \"PT only\"",
                         net["cap"] == [900.0, 1800.0, 3600.0] and net["pt"] == [1, 0, 0], str((net["cap"], net["pt"]))))
    results.append(check("network: no link is outside a simulated area", net["out"] == [0, 0, 0], str(net["out"])))
    results.append(check("network: flag \"no car\" for the link of PT only", net["nocar"] == [1, 0, 0], str(net["nocar"])))
    results.append(check("network: free time of the QSim, floor(length / free speed)", net["ft"] == [50, 50, 50], str(net["ft"])))
    results.append(check("network: each node is a site, with the site at the start and at the end of each link",
                         [(net["sid"][a], net["sid"][b]) for a, b in zip(net["sf"], net["st"])]
                         == [("c", "a"), ("a", "b"), ("b", "c")], str((net["sid"], net["sf"], net["st"]))))
    # a subarea (cut-out) network: the capacity outside the simulated area has no limit, also "Infinity"
    sub = tmp / "sub.network.xml"
    sub.write_text(NETWORK.replace('capacity="3600"', 'capacity="1000000"').replace('capacity="900"', 'capacity="Infinity"'),
                   encoding="utf-8")
    snet = json.loads(gzip.decompress(mv.load_network(sub, None, None)[1]))
    results.append(check("subarea network: links outside the area are marked, an infinite capacity becomes a number",
                         snet["out"] == [1, 0, 1] and snet["cap"][0] == 1e9, str((snet["out"], snet["cap"]))))
    results.append(check("network without expanded intersections: no turn links", net["turn"] == {"i": [], "a": [], "b": [], "d": []},
                         str(net["turn"])))
    # an expanded intersection x: ports 8 m from the center and 2 m to the side; the drawing moves them to the link
    # axis, and the turn link from the "in" port to the "out" port knows its approach link and its exit link
    nodes = {"w": (649900.0, 4790000.0), "e": (650100.0, 4790000.0),
             "x.in.we": (649992.0, 4789998.0), "x.out.xe": (650008.0, 4790002.0)}
    xlinks = [("we", "w", "x.in.we"), ("xe", "x.out.xe", "e"), ("we:xe", "x.in.we", "x.out.xe")]
    turns = mv.expanded_view(nodes, xlinks)
    near = lambda p, q: abs(p[0] - q[0]) < 1e-6 and abs(p[1] - q[1]) < 1e-6
    # a shape of the approach "we": the port goes to the line toward the bend point next to the intersection; a bend point
    # closer to the center than the port goes away
    nodes2 = {"w": (649900.0, 4790000.0), "e": (650100.0, 4790000.0),
              "x.in.we": (649992.0, 4789998.0), "x.out.xe": (650008.0, 4790002.0)}
    shp = {"we": [(649950.0, 4790050.0), (649996.0, 4790001.0)]}
    mv.expanded_view(nodes2, xlinks, shp)
    px, py = nodes2["x.in.we"]
    results.append(check("expanded intersection with a link shape: the port on the line to the bend point, near points removed",
                         abs((px - 650000.0) * 50 - (py - 4790000.0) * -50) < 1e-6 and shp["we"] == [(649950.0, 4790050.0)],
                         str((nodes2["x.in.we"], shp))))
    shp_file = tmp / "net_shapes.csv.gz"
    shp_file.write_bytes(gzip.compress("link;points\nab;650250.00 4790100.00\n".encode("utf-8")))
    snet2 = json.loads(gzip.decompress(mv.load_network(network, None, cfg.get("global.coordinateSystem"), shp_file)[1]))
    results.append(check("network with a shapes file: the bend points of a link come in WGS84",
                         snet2["shape"]["i"] == [AB] and snet2["shape"]["n"] == [1] and 16.0 < snet2["shape"]["x"][0] < 18.0,
                         str(snet2["shape"])))
    r = 68 ** 0.5  # the port keeps its distance from the center
    results.append(check("expanded intersection: ports on the link axis, the turn knows its approach and exit",
                         near(nodes["x.in.we"], (650000.0 - r, 4790000.0)) and near(nodes["x.out.xe"], (650000.0 + r, 4790000.0))
                         and turns == {"we:xe": ("we", "xe")}, str((nodes, turns))))
    # a loop ramp: the far node of "we" is east, but its shape comes from the north; the builder put the port toward the
    # far node (east, the exit side). The drawing puts it on the north, where the link really arrives
    nodes3 = {"w": (650100.0, 4789900.0), "e": (649900.0, 4790000.0),
              "x.in.we": (650008.0, 4789998.0), "x.out.xe": (649992.0, 4790002.0)}
    mv.expanded_view(nodes3, xlinks, {"we": [(650000.0, 4790060.0)]})
    xnet = tmp / "x.network.xml"
    xnet.write_text(NETWORK.replace(
        '<node id="c" x="651000" y="4790000"/>',
        '<node id="c" x="651000" y="4790000"/><node id="b.in.ab" x="650492" y="4789998"/>'
        '<node id="b.out.bc" x="650508" y="4790002"/>').replace(
        'from="a" to="b" length="500"', 'from="a" to="b.in.ab" length="500"').replace(
        'from="b" to="c"', 'from="b.out.bc" to="c"').replace(
        '</links>', '<link id="ab:bc" from="b.in.ab" to="b.out.bc" length="1" freespeed="0.08" capacity="1800" '
        'permlanes="1" modes="car"><attributes><attribute name="t0prt_s" class="java.lang.Double">12.40</attribute>'
        '</attributes></link></links>'), encoding="utf-8")
    xj = json.loads(gzip.decompress(mv.load_network(xnet, None, None)[1]))
    results.append(check("expanded network: the turn link has the node delay from its attribute",
                         xj["turn"]["d"] == [12.4] and xj["ids"][xj["turn"]["i"][0]] == "ab:bc", str(xj["turn"])))
    results.append(check("expanded network: the free time of the turn link is from the value of the file, not the rounded one",
                         xj["ft"][xj["turn"]["i"][0]] == 12 and xj["fs"][xj["turn"]["i"][0]] == 0.08, str(xj["ft"])))
    xs = [(xj["sid"][a], xj["sid"][b]) for a, b in zip(xj["sf"], xj["st"])]
    results.append(check("expanded network: the ports of an intersection are one site, the turn link is inside it",
                         sorted(xj["sid"]) == ["a", "b", "c"] and xs[xj["turn"]["i"][0]] == ("b", "b")
                         and xs[xj["ids"].index("ab")] == ("a", "b"), str(xs)))
    results.append(check("expanded intersection, loop ramp: the port goes to the side where the shape arrives",
                         near(nodes3["x.in.we"], (650000.0, 4790000.0 + r)), str(nodes3["x.in.we"])))

    # --- test calculation: the queue model of the QSim ---
    # one link: 5 s of free time, one vehicle for each 2 s; three vehicles arrive together from outside
    three = [(0, [0], False, False, 1.0)] * 3
    left = mv.replay([(5, 0.5, 10.0)], three, 10.0)[0]
    results.append(check("replay: free time + 1 s, then the flow capacity gives the interval", left == [[6], [8], [10]], str(left)))
    left, maxq, _ = mv.replay([(5, 0.5, 10.0)], [(0, [0], False, False, 2.0)] * 3, 10.0)
    results.append(check("replay: a vehicle of 2 PCE uses the flow capacity and the storage of two cars",
                         left == [[6], [10], [14]] and maxq == [6.0], str((left, maxq))))
    left = mv.replay([(5, 0.5, 10.0)], [(0, [0], False, False, 0.3)] * 3, 10.0, 0.3)[0]
    results.append(check("replay: a vehicle below the PCE threshold does not wait for flow capacity", left == [[6]] * 3, str(left)))
    left = mv.replay([(5, 0.5, 10.0)], [(0, [0], True, True, 1.0)] * 2, 10.0)[0]
    results.append(check("replay: a vehicle from a parking position goes to the link end, with the flow capacity",
                         left == [[1], [3]], str(left)))
    # link 0 gives one vehicle for each 16 s to link 1, which has storage for one vehicle. A vehicle from outside
    # is on link 1 when the second vehicle arrives: the end of link 0 is blocked for 6 s (t = 17..22).
    block = [(0, [0, 1], False, False, 1.0)] * 3 + [(12, [1], False, False, 1.0)]
    two = [(0, 0.0625, 10.0), (10, 1.0, 1.0)]
    fast, slow = mv.replay(two, block, 100.0), mv.replay(two, block, 100.0, 0.0, False)
    results.append(check("replay: a full link holds the vehicle before it; the fast capacity update counts the blocked time",
                         fast[0] == [[1, 12], [23, 34], [34, 45], [23]] and fast[1] == [3.0, 1.0], str(fast)))
    results.append(check("replay: the slow capacity update loses the blocked time (usingFastCapacityUpdate=false)",
                         slow[0] == [[1, 12], [23, 34], [39, 50], [23]], str(slow)))
    left = mv.replay(two, block, 3.0)[0]
    results.append(check("replay: after the stuck time, the vehicle goes to the full link", left[1] == [20, 31], str(left)))

    # --- full parse of the events ---
    cache = tmp / "cache" / "full"
    b = mv.CacheBuilder(events, link_index, cache)
    b.run()
    m = b.meta()
    results.append(check("parser: state done", m["state"] == "done", f'{m["state"]} {m["error"]}'))
    results.append(check("parser: kinds, the first one is PT", m["kinds"] == ["pt", "car", "truck_g1"], str(m["kinds"])))
    got = [read_chunk(cache, k) for k in range(m["chunks"])]
    results.append(check("parser: the chunks are as expected (an open traversal is OPEN, then the real duration)",
                         got == EXPECTED_CHUNKS, str(got)))
    results.append(check("parser: vehicles on the network at the end of each chunk", m["active"] == [[1, 1, 1], [1, 0, 0], [1, 0, 0], [0, 0, 0]], str(m["active"])))
    results.append(check("parser: the link that is not in the network is counted, 12 records", (m["unknown_links"], m["records"]) == (1, 12),
                         str((m["unknown_links"], m["records"]))))
    b0, b1 = read_bin(cache, 0, 3), read_bin(cache, 1, 3)
    results.append(check("bin 0: exits, PT apart, time of full traversals only",
                         b0 == [(0, 1, 0, 0), (2, 0, 0, 0), (1, 0, 1, 285)], str(b0)))
    results.append(check("bin 1: the bus left ab", m["bins"] == 2 and b1[AB] == (0, 1, 0, 0), str(b1)))
    veh = (cache / "vehicles.tsv").read_text(encoding="utf-8").splitlines()
    results.append(check("vehicles: kind and transit line", veh == ["bus1\tpt\tLinie Ü1\tLinie Ü1_0", "p1\tcar", "p2\ttruck_g1"], str(veh)))
    results.append(check("the cache has the signature of the events file", json.loads((cache / "meta.json").read_text(encoding="utf-8"))["size"] == events.stat().st_size))

    # --- a file that grows: the run is in progress ---
    raw = events.read_bytes()
    growing = tmp / "growing.events.xml.gz"
    growing.write_bytes(raw[: len(raw) // 2])
    live = mv.CacheBuilder(growing, link_index, tmp / "cache" / "live")
    live.start()
    time.sleep(1.5)
    results.append(check("file that grows: the parser waits for more data", live.is_alive() and live.state == "building", live.state))
    with open(growing, "ab") as f:
        f.write(raw[len(raw) // 2:])
    live.join(timeout=20)
    got_live = [read_chunk(tmp / "cache" / "live", k) for k in range(live.chunks)]
    results.append(check("file that grows: the same result after the rest arrives", live.state == "done" and got_live == EXPECTED_CHUNKS,
                         f"{live.state} {live.error}"))

    # --- a truncated file: the run stopped in the middle of the mobsim ---
    idle, mv.IDLE_S = mv.IDLE_S, 0
    cut = mv.CacheBuilder(tmp / "cut.events.xml.gz", link_index, tmp / "cache" / "cut")
    cut.events.write_bytes(raw[: len(raw) - 40])
    cut.run()
    mv.IDLE_S = idle
    results.append(check("truncated file: state truncated, no error", cut.state == "truncated" and not cut.error, f"{cut.state} {cut.error}"))

    # --- two compressed frames in one file (gzip members): the parser reads through them ---
    two = mv.CacheBuilder(tmp / "two.events.xml.gz", link_index, tmp / "cache" / "two")
    text = EVENTS.encode("utf-8")
    two.events.write_bytes(gzip.compress(text[:900]) + gzip.compress(text[900:]))
    two.run()
    results.append(check("two gzip members: the same result", two.state == "done"
                         and [read_chunk(two.cache, k) for k in range(two.chunks)] == EXPECTED_CHUNKS, f"{two.state} {two.error}"))

    # --- zstd: MATSim writes .zst files if global.compressionType = zstd ---
    try:
        import zstandard
    except ImportError:
        print("[SKIP] zstandard is not installed: no check of .zst files")
    else:
        z = zstandard.ZstdCompressor()
        (tmp / "z.events.xml.zst").write_bytes(z.compress(text))
        (tmp / "z.network.xml.zst").write_bytes(z.compress(NETWORK.encode("utf-8")))
        zb = mv.CacheBuilder(tmp / "z.events.xml.zst", link_index, tmp / "cache" / "zst")
        zb.run()
        results.append(check("zstd: events and network give the same result as gzip",
                             zb.state == "done" and [read_chunk(zb.cache, k) for k in range(zb.chunks)] == EXPECTED_CHUNKS
                             and mv.load_network(tmp / "z.network.xml.zst", None, None)[2] == crc, f"{zb.state} {zb.error}"))

    # --- a published run: each output file has the run id before its name, the statistics are older .txt tables ---
    pub = proj / "published" / "demo"
    pub.mkdir(parents=True)
    (pub / "demo.output_network.xml.gz").write_bytes(gzip.compress(NETWORK.encode("utf-8"), mtime=0))
    (pub / "demo.output_events.xml.gz").write_bytes(raw)
    (pub / "demo.output_config.xml").write_text(
        '<config><module name="qsim"><param name="flowCapacityFactor" value="0.25"/></module>'
        '<module name="controller"><param name="lastIteration" value="2"/></module></config>', encoding="utf-8")
    (pub / "demo.logfile.log").write_text(
        "2020-01-01 10:00:00,100  INFO AbstractController:137 ### ITERATION 2 BEGINS\n"
        "2020-01-01 10:05:00,900  INFO MatsimRuntimeModifications:103 S H U T D O W N   ---   shutdown completed.\n", encoding="utf-8")
    (pub / "demo.scorestats.txt").write_text("ITERATION\tavg. EXECUTED\tavg. WORST\n0\t1.5\t0.5\n", encoding="utf-8")
    (pub / "demo.stopwatch.txt").write_text(
        "Iteration\tBEGIN iteration\tEND iteration\t\tmobsim\titeration\n0\t10:00:00\t10:02:00\t\t00:01:00\t00:02:00\n", encoding="utf-8")
    shutil.copytree(pub, proj / "published" / "demo2")  # a second run of the same scenario: an equal network file
    area = {"type": "Polygon", "coordinates": [[[16.84, 43.24], [16.86, 43.24], [16.85, 43.26], [16.84, 43.24]]]}
    (pub / mv.AREA_FILE).write_text(json.dumps(area), encoding="utf-8")
    (proj / "published" / "demo2" / mv.AREA_FILE).write_text("[1, 2]", encoding="utf-8")  # JSON, but not GeoJSON
    (proj / "broken").mkdir()
    (proj / "broken" / "logfile.log").write_text("no command line\n", encoding="utf-8")  # a run without input

    hub = mv.Hub([proj], tmp / "cache" / "srv")
    results.append(check("scenario list: the search finds the runs, the id is the path from the given directory",
                         list(hub.runs) == ["broken", PUB, PUB + "2", SEED], str(list(hub.runs))))
    s = {r["id"]: r for r in hub.summary()["runs"]}
    results.append(check("scenario list: a run in progress",
                         (s[SEED]["state"], s[SEED]["iteration"], s[SEED]["last_iteration"], s[SEED]["sample"], s[SEED]["events"],
                          s[SEED]["group"], s[SEED]["name"]) == ("running", 3, 7, 0.1, 1, "runs/exp", "seed-1"), str(s[SEED])))
    results.append(check("scenario list: a published run with a run id prefix is completed, a log without time is no log",
                         (s[PUB]["state"], s[PUB]["iteration"], s[PUB]["last_iteration"], s[PUB]["sample"], s[PUB]["events"])
                         == ("completed", 2, 2, 0.25, 1) and s["broken"]["state"] == "nolog", f'{s[PUB]} {s["broken"]}'))
    pv = hub.open(PUB)
    pst = pv.status()
    results.append(check("published run: network, events source and older .txt tables are found",
                         list(pv.sources()) == ["output"] and pv.sources()["output"].name == "demo.output_events.xml.gz"
                         and pst["score"] == {"head": ["iteration", "avg. EXECUTED", "avg. WORST"], "rows": [[0.0, 1.5, 0.5]]}
                         and pst["stopwatch"] == [{"it": 0, "s": 120.0, "mobsim": 60.0, "replanning": 0.0}], str(pst)[:400]))
    results.append(check("scenario list: runs with an equal network file share one parsed network",
                         hub.open(PUB + "2").link_index is pv.link_index and len(hub.nets) == 1, str(len(hub.nets))))
    results.append(check("area boundary: the GeoJSON of the run directory, nothing for a file that is not GeoJSON",
                         pv.area() == area and hub.open(PUB + "2").area() is None and hub.open(SEED).area() is None,
                         str(pv.area())))
    try:
        hub.open("broken")
        broken = ""
    except mv.InputError as e:
        broken = str(e)
    results.append(check("scenario list: a run without a network gives a clear error", "--network" in broken, broken))

    # --- run progress ---
    viz = hub.open(SEED)
    st = viz.status()
    results.append(check("progress: iteration, phase and mobsim clock from the log",
                         (st["log"]["iteration"], st["log"]["phase"], st["log"]["clock"], st["log"]["veh"]) == (3, "mobsim", "08:00:00", 123),
                         str(st["log"])))
    results.append(check("progress: the log is fresh", st["log"]["age_s"] is not None and st["log"]["age_s"] < 60, str(st["log"]["age_s"])))
    results.append(check("progress: stopwatch without the row that is not complete",
                         st["stopwatch"] == [{"it": 0, "s": 202.0, "mobsim": 180.0, "replanning": 0.0},
                                             {"it": 1, "s": 119.0, "mobsim": 80.0, "replanning": 17.0}], str(st["stopwatch"])))
    results.append(check("progress: score table and last iteration", st["score"]["rows"] == [[0.0, 10.5, 1.0], [1.0, 11.5, 2.0]]
                         and st["last_iteration"] == 7, str(st["score"])))
    results.append(check("progress: events source it.0", [s["key"] for s in st["sources"]] == ["it.0"], str(st["sources"])))

    # --- HTTP ---
    mv.Handler.hub = hub
    server = ThreadingHTTPServer(("127.0.0.1", 0), mv.Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{server.server_address[1]}"
    q = f"run={SEED}"
    code, head, body = get(base + "/")
    results.append(check("HTTP: the page is available", code == 200 and b"MATSim Viz" in body, str(code)))
    code, head, body = get(base + "/api/runs")
    results.append(check("HTTP: scenario list", code == 200 and [r["id"] for r in json.loads(body)["runs"]] == list(hub.runs), str(code)))
    codes = [get(base + p)[0] for p in ("/api/network", "/api/status?run=none", "/api/run?run=broken", f"/api/run?{q}")]
    results.append(check("HTTP: no scenario and unknown scenario are 404, a scenario without input is 409",
                         codes == [404, 404, 409, 200], str(codes)))
    code, head, body = get(base + f"/api/network?{q}")
    results.append(check("HTTP: the network is gzip", code == 200 and head.get("Content-Encoding") == "gzip"
                         and json.loads(gzip.decompress(body))["ids"] == ["A&B", "ab", "bc"], str(code)))
    for _ in range(50):
        code, head, body = get(base + f"/api/meta?{q}&src=it.0")
        if json.loads(body).get("state") != "building":
            break
        time.sleep(0.2)
    results.append(check("HTTP: the first meta request starts the parser, and the parser gets to done",
                         code == 200 and json.loads(body)["state"] == "done", body[:200].decode("utf-8", "replace")))
    code, head, body = get(base + f"/api/chunk?{q}&src=it.0&i=0")
    results.append(check("HTTP: a chunk is 6 records of 16 bytes", code == 200 and len(gzip.decompress(body)) == 96, str(code)))
    code, head, body = get(base + f"/api/link?{q}&src=it.0&i={BC}")
    results.append(check("HTTP: profile of the link bc", code == 200 and json.loads(body)["rows"] == [[1, 0, 1, 285], [0, 0, 0, 0]], body.decode()))
    # test calculation of the link ab: p1 and p2 start from a parking position (1 s), the bus drives the 500 m at
    # 10 m/s and its next link is unknown, thus it arrives (50 s). With the free speed 5 m/s, the bus needs 100 s.
    code, head, body = get(base + f"/api/test?{q}&src=it.0&kind=link&i={AB}")
    t = json.loads(body)
    tl = t["links"][0] if code == 200 and t.get("links") else {}
    results.append(check("HTTP: test calculation of a link, run and replay",
                         code == 200 and not t["edited"] and t["vehicles"] == 3 and tl["n"] == 3 and tl["sum"] == [930, 52]
                         and tl["free"] == [51] and tl["fsum"] == [52], body[:300].decode()))
    edit = urllib.parse.quote(json.dumps({str(AB): {"fs": 5}}))
    code, head, body = get(base + f"/api/test?{q}&src=it.0&kind=link&i={AB}&e={edit}")
    t = json.loads(body)
    results.append(check("HTTP: test calculation with an edit of the free speed",
                         code == 200 and t["edited"] and t["links"][0]["sum"] == [930, 52, 102] and t["links"][0]["free"] == [51, 101] and t["links"][0]["fsum"] == [52, 102],
                         body[:300].decode()))
    code, head, body = get(base + f"/api/test?{q}&src=it.0&kind=node&i={net['st'][AB]}")
    t = json.loads(body)
    results.append(check("HTTP: test calculation of a node has the links that end at the node",
                         code == 200 and [x["i"] for x in t["links"]] == [AB], body[:300].decode()))
    zero = urllib.parse.quote(json.dumps({str(AB): {"cap": 0}}))
    codes = [get(base + p)[0] for p in (f"/api/test?{q}&src=it.0&kind=link&i=9", f"/api/test?{q}&src=it.0&kind=area&i=0",
                                        f"/api/test?{q}&src=it.0&kind=link&i={AB}&e={zero}",
                                        f"/api/test?{q}&src=it.0&kind=link&i={AB}&e=%5B1%5D",
                                        f"/api/test?{q}&src=it.0&kind=link&i={AB}&e=" + urllib.parse.quote('{"1": {"cap": null}}'))]
    results.append(check("HTTP: test calculation: a wrong link, kind or edit is 404", codes == [404] * 5, str(codes)))
    mv.OD_PERIODS = ((0, 300), (300, 600))  # the events of the test are in the first minutes of the day
    for _ in range(50):
        code, head, body = get(base + f"/api/od?{q}&src=it.0")
        if json.loads(body).get("state") != "building":
            break
        time.sleep(0.2)
    od = json.loads(body)
    code2, head, body = get(base + f"/api/oddata?{q}&src=it.0")
    ends = struct.unpack("<18I", gzip.decompress(body)) if code2 == 200 else ()
    results.append(check("HTTP: trip ends: generation on ab, absorption on A&B, a PT stop activity is not a trip end",
                         code == 200 and od["state"] == "done" and ends[:6] == (0, 1, 0, 1, 0, 0), f"{od} {ends}"))
    results.append(check("HTTP: trip ends by period: the generation at 290 s and the absorption at 320 s",
                         ends[6:] == (0, 1, 0, 0, 0, 0, 0, 0, 0, 1, 0, 0) and od["periods"] == [[0, 300], [300, 600]], f"{od} {ends}"))
    code, head, body = get(base + f"/api/vehicle?{q}&src=it.0&i=0")
    results.append(check("HTTP: vehicle 0 is the bus with its transit line", code == 200 and json.loads(body) ==
                         {"id": "bus1", "mode": "pt", "line": "Linie Ü1", "route": "Linie Ü1_0"}, body.decode()))
    bad = [f"/api/chunk?{q}&src=it.0&i=99", f"/api/chunk?{q}&src=it.0&i=-1", f"/api/chunk?{q}&src=it.9&i=0",
           f"/api/chunk?{q}&src=it.0&i=x", f"/api/link?{q}&src=it.0&i=3", f"/api/vehicle?{q}&src=it.0&i=7",
           f"/api/unknown?{q}", "/matsim_viz.py", "/..%2Fmatsim_viz.py", "/../matsim_viz.py", "/static/index.html"]
    codes = [get(base + p)[0] for p in bad]
    results.append(check("HTTP: wrong indexes, sources and paths are 404", codes == [404] * len(bad), str(codes)))
    req = urllib.request.Request(base + "/api/runs", headers={"Host": "evil.example:8765"})
    try:
        code = urllib.request.urlopen(req, timeout=10).status
    except urllib.error.HTTPError as e:
        code = e.code
    results.append(check("HTTP: a foreign name in the Host header is 403 (DNS rebinding)", code == 403, str(code)))
    # a new run in the same directory: the events file is different, the complete cache is not applicable
    events.write_bytes(gzip.compress(EVENTS.replace('"950.0"', '"960.0"').encode("utf-8")))
    viz.meta("it.0")
    viz.builders["it.0"].join(timeout=20)
    results.append(check("cache: a changed events file is parsed again",
                         viz.meta("it.0")["t_last"] == 960, str(viz.meta("it.0")["t_last"])))
    again = mv.Viz(run, cfg, link_index, net_json, tmp / "cache" / "srv", crc)
    results.append(check("cache: a second opening reads the complete cache from the disk, without a parse",
                         again.meta("it.0")["state"] == "done" and not again.builders))
    server.shutdown()

    # --- the run completed: MATSim moved the events of the last iteration to output_events.xml.gz ---
    events.rename(run / "output_events.xml.gz")
    with open(run / "logfile.log", "a", encoding="utf-8") as f:
        f.write(f"{stamp},900  INFO MatsimRuntimeModifications:103 S H U T D O W N   ---   shutdown completed.\n")
    moved = mv.Viz(run, cfg, link_index, net_json, tmp / "cache" / "srv", crc)
    results.append(check("cache: size and time identify the moved events file, no second parse",
                         list(moved.sources()) == ["output"] and moved.meta("output")["state"] == "done"
                         and moved.meta("output")["t_last"] == 960 and not moved.builders, str(list(moved.sources()))))
    results.append(check("progress: the run is completed", moved.status()["log"]["phase"] == "completed", moved.status()["log"]["phase"]))

    # --- live recording of the MATSim module (java): a source without a parse ---
    live_root = tmp / "cache" / "srv" / "live" / "20261124-1"
    shutil.copytree(cache, live_root / "it.5")  # the live recording and the parser cache have the same format
    (live_root / "it.5" / "live.json").write_text(
        json.dumps({**m, "state": "building", "iteration": 5, "links_crc": crc}), encoding="utf-8")
    (run / "viz_live.json").write_text(json.dumps({"dir": live_root.as_posix(), "pid": 1}), encoding="utf-8")
    lv = mv.Viz(run, cfg, link_index, net_json, tmp / "cache" / "srv", crc)
    results.append(check("live module: the recorded iteration is the last source", list(lv.sources()) == ["output", "live.5"], str(list(lv.sources()))))
    results.append(check("live module: the state comes from live.json, no parser starts",
                         lv.meta("live.5")["state"] == "building" and not lv.builders, str(lv.meta("live.5")["state"])))
    results.append(check("live module: chunks and link profile come from the recording directory",
                         read_chunk(lv.cache_of("live.5"), 0) == EXPECTED_CHUNKS[0]
                         and lv.link_series("live.5", BC)["rows"][0] == [1, 0, 1, 285]))
    results.append(check("live module: a status poll marks a viewer with the WATCH file",
                         lv.status()["module"] and (live_root / "WATCH").is_file()))
    (live_root / "it.5" / "live.json").write_text("{", encoding="utf-8")  # the module writes the file at this moment
    results.append(check("live module: a live.json that is not complete does not break the source", lv.meta("live.5")["state"] == "building"))
    other = mv.Viz(run, cfg, link_index, net_json, tmp / "cache" / "srv", crc + 1)
    (live_root / "it.5" / "live.json").write_text(
        json.dumps({**m, "state": "building", "iteration": 5, "links_crc": crc}), encoding="utf-8")
    results.append(check("live module: a recording for a different network is an error, not wrong data", other.meta("live.5")["state"] == "error"))

    # --- cache cleanup ---
    root = tmp / "cache" / "srv"
    (root / "partial").mkdir()
    (root / "partial" / "chunk_00000.bin.gz").write_bytes(b"x" * 10)
    (root / "orphan").mkdir()
    (root / "orphan" / "meta.json").write_text(json.dumps({"events": str(tmp / "missing.gz"), "size": 1, "mtime": 1}), encoding="utf-8")
    old = root / "live" / "old" / "it.1"
    old.mkdir(parents=True)
    (old / "chunk_00000.bin.gz").write_bytes(b"x" * 10)
    for f in (old / "chunk_00000.bin.gz", old.parent):
        os.utime(f, (time.time() - 2 * 86400,) * 2)
    kept, freed = mv.prune_cache(root)
    left = sorted(d.name for d in root.iterdir())
    results.append(check("cleanup: the cache of a missing file is removed, the complete one and the fresh partial one stay",
                         "orphan" not in left and "partial" in left and len(left) == 3 and freed > 0, str(left)))
    results.append(check("cleanup: a live recording older than one day is removed, the fresh one stays",
                         sorted(d.name for d in (root / "live").iterdir()) == ["20261124-1"], str(list((root / "live").iterdir()))))

    print(f"\n{sum(results)}/{len(results)} checks passed")
    return 0 if all(results) else 1


if __name__ == "__main__":
    sys.exit(main())
