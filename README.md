# MATSim Viz: visualizer of MATSim runs

A map in the browser, based on the idea of Simunto Via. It shows vehicle movement from MATSim
events, queues on links, speed and flow per link, and the iteration progress. It reads the
standard output of a MATSim run. It also works with a run that is still in progress.

[![MATSim Viz: the video, 51 seconds](promo/poster.jpg)](promo/out/matsim-viz-promo-en-720p.mp4)

The video (51 seconds) shows the map, the run progress, the editor with a test calculation, and
the trip ends. Click the picture to open it:
[English voice](promo/out/matsim-viz-promo-en-720p.mp4),
[Russian voice](promo/out/matsim-viz-promo-ru-720p.mp4).
It uses the open Berlin scenario (1 % sample, CC BY 4.0, VSP group of Technische Universität Berlin)
and a map of OpenStreetMap contributors and CARTO. The scripts that made it are in `promo/`.

## Quick start

You need Python 3.9 or later, the package `pyproj`, and a browser with internet access.

```bash
pip install -r requirements.txt
python matsim_viz.py <path>
```

`<path>` is a MATSim run output directory, or a directory that contains run output
directories. You can give more than one path.

1. Start the command. The page opens automatically: `http://127.0.0.1:8765/`.
2. To stop the server, push Ctrl+C.

### Try it with a public scenario

You do not need your own model. The MATSim open scenarios have published run outputs. This
example gets the 1 % run of the Open Berlin scenario (approximately 310 MB).

Linux, macOS, Git Bash:

```bash
mkdir -p demo/berlin && cd demo/berlin
B=https://svn.vsp.tu-berlin.de/repos/public-svn/matsim/scenarios/countries/de/berlin/berlin-v7.1/calibrated-1pct/output/berlin-v7.1-1pct
for f in output_events.xml.gz output_network.xml.gz output_config.xml logfile.log scorestats.csv modestats.csv stopwatch.csv; do curl -O "$B.$f"; done
cd ../.. && python matsim_viz.py demo
```

Windows PowerShell:

```powershell
mkdir demo\berlin; cd demo\berlin
$B = "https://svn.vsp.tu-berlin.de/repos/public-svn/matsim/scenarios/countries/de/berlin/berlin-v7.1/calibrated-1pct/output/berlin-v7.1-1pct"
"output_events.xml.gz","output_network.xml.gz","output_config.xml","logfile.log","scorestats.csv","modestats.csv","stopwatch.csv" | ForEach-Object { curl.exe -O "$B.$_" }
cd ..\..; python matsim_viz.py demo
```

Only the events file and the network file are necessary. The other files supply the "Run
progress" panel. The first opening parses the events (approximately one minute for this run).

The Open Berlin scenario comes from the VSP group of Technische Universität Berlin. Its input
and output files have the license CC BY 4.0: see <https://github.com/matsim-scenarios/matsim-berlin>.
The visualizer was also tested with the published outputs of the Kelheim scenario and of the
Sioux Falls scenario. For Sioux Falls, start the server with `--crs EPSG:26914`.

## Scenario list and main menu

Each run output directory that the server finds is one scenario. The server searches each
given path to a depth of 5 directories. It also finds the runs that start later.

- **Main menu.** With more than one scenario, the page opens the main menu. Each card shows
  the state of the run ("Running", "Completed", "Stopped", "No log") and the iteration. It
  also shows the sample size, the number of events files and the time of the last log line.
  The most recent work is first. The filter field searches in the scenario paths (the `/` key puts the cursor
  in the field). Click a card to open the map.
- **Runs without events.** A run with `controller.writeEventsInterval=0` writes no events
  file. Its card has a dashed border and the label "No events". Its page shows the network
  and the "Run progress" panel, but no vehicles. The "With events only" check box hides
  these runs.
- **Map page.** The "Scenario" list changes the scenario. The button on the left of the title
  goes back to the main menu.
- With one scenario, the page opens the map directly.

The server loads the network of a scenario when you open the scenario the first time. A
network with some hundred thousand links takes 5 to 15 seconds. Runs with an equal network
file share one loaded network.

## What the server reads

| File | Use |
|---|---|
| `output_events.xml.gz`, `ITERS/it.N/N.events.xml.gz` | Vehicle movement. Necessary. |
| `output_network.xml.gz` | Network. Necessary. For a run in progress, the server uses the input network. |
| `output_config.xml` | Sample size, last iteration, coordinate system. |
| `logfile.log` | State of the run, iteration, phase. |
| `scorestats`, `modestats`, `stopwatch` (`.csv` or `.txt`) | Charts of the "Run progress" panel. |
| `viz_area.geojson` | Boundary of the simulated area. Optional. |
| `viz_link_shapes.csv.gz` | Bend points of links: `link;points`, points `x y,x y` in the network coordinates, without the link ends. Optional. |

- A run id before the file name is permitted (`<runId>.output_events.xml.gz`). The published
  outputs of the open scenarios have this form.
- The files can be `.gz`, `.zst` or not compressed. For `.zst`, Python 3.14 or the package
  `zstandard` is necessary (`pip install zstandard`).
- The coordinate system comes from the network file or from the config. If these two files
  do not give it, or give `Atlantis`, set `--crs`. `--crs` applies only to the runs that do
  not give a coordinate system.

## What is on the screen

- **Map.** Each point is a vehicle: "Cars", "Public transport", "Trucks", "Other" (taxi and
  other network modes). The check boxes in the legend hide a vehicle class. The number on
  the right shows how many vehicles of this class are on the network now. Pale long straight
  lines are PT-only links. If the transit routes use a PT pseudo-network, these lines connect
  adjacent stops and are not roads. Buses on these links do not see road traffic.
- **Subarea runs.** In a cut-out (subarea) run, the links outside the simulated area have a
  capacity of 1,000,000 veh/h or more. The visualizer uses this capacity to find the area,
  and the map opens on it. In the link details, the capacity of an outside link is "No limit".
- **Area boundary.** If the run output directory contains `viz_area.geojson`, the map shows
  its outline as a white line and opens on it. The file is a GeoJSON polygon in longitude
  and latitude (WGS84), for example the boundary of a subarea. Write only the outer ring:
  the map also draws the holes of a polygon.
- **"Color shows"**: one layer at a time.
  - *"Vehicles"*: the point color shows the vehicle class. The network has a neutral color.
  - *"Speed"*: the link color shows the ratio of the average traversal speed to the free
    speed ("Slow", "Heavy", "Congested"). The line width shows the flow.
  - *"Flow"*: the link color shows the flow in veh/h in one direction. The visualizer scales
    the sample to the full population with `qsim.flowCapacityFactor`.
- **Time bar.** Play and pause (Space key), playback speed, timeline. The gray histogram
  shows the number of vehicles on the network during the day.
- **Click on a link**: length, free speed, capacity, lanes, its two nodes, and the daily
  profiles of flow and speed. **Click on a vehicle**: ID, vehicle class, PT line and PT route,
  current link.
- **Node circles.** A circle is a node, or an expanded intersection with all its ports. The map
  shows the intersections from zoom 14 and all nodes from zoom 16. A small network shows all
  its nodes at each zoom. Click a circle to open the node editor.
- **"Trip ends"**: where the trips start and where they end. See "Trip ends" below.
- **"Run progress"** (on the right): the current iteration and phase, the simulation time
  of the mobsim, and the estimated time to the end. It also shows charts of the plan scores,
  the mode shares and the iteration duration. Under each chart, a table shows the same numbers.

## Editor and test calculation

The editor answers the question "what occurs on this link or node if its attributes change?"
without a new MATSim run.

- **Open the editor.** Click a link and then "Edit and test", or click a node circle. The editor
  opens on the right.
- **Link editor**: free speed, capacity, lanes and length. A turn link of an expanded
  intersection also has "Time on the turn": this is the node delay of the turn, and it sets the
  free speed of the turn link.
- **Node editor**: a table of the approach links (capacity, lanes, free speed) and, for an
  expanded intersection, a table of the turns (capacity, time). A click on a link name opens
  the editor of that link.
- **Edits.** The edits stay in the browser, by scenario. The visualizer does not change the
  network file. A link with an edit is yellow on the map. "Export the edits" writes
  `network_edits.json`: one record for each link, with the changed attributes in the units of
  the MATSim network file and the values before the edit.
- **Test calculation.** When you open the editor or change a value, the server sends the
  vehicles of the run through the object again, at their recorded entry times. It uses the
  queue rules of the MATSim QSim: free time, flow capacity, storage capacity, stuck time, the
  PCE of each vehicle type and `qsim.usingFastCapacityUpdate`. "Replay" uses the attributes of
  the run. "Edited" uses your edits. The result shows the mean time on each link, the total
  time on the object, the part of this time in queues, the largest load of each link, and a
  chart by the time of day.
- **Limits.** The routes do not change. The traffic before the object does not change. The
  links after the object give no limit, and transit vehicles do not stop at their stops. Thus
  the test shows the effect of the attributes on the object itself. If the run has a longer
  time than the replay on a link, a queue from the links after the object is the cause. For
  the reaction of the full network, apply the exported edits to the network and do a MATSim
  run.
- **Speed.** The first test calculation of an object reads all parsed events of the day. This
  takes some seconds for a large run. The subsequent ones take less than one second.

## Trip ends

- **What it shows.** "Generation: trips start" and "Absorption: trips end", as circles with
  the number of trips. A disc is generation, a ring is absorption. One circle is the sum of
  the links in a square of approximately 90 pixels: zoom in for more detail. The numbers are
  trips of persons of all modes, scaled to the full population.
- **Periods.** "Day", "06:00–10:00" and "16:00–20:00". In the day, generation and absorption
  are almost equal at each location. In the morning, the trips start where the persons live
  and end where they work.
- **How the server counts.** An activity that ends on a link starts a trip (`actend`). An
  activity that starts on a link ends a trip (`actstart`). An activity whose type ends with
  " interaction" is a stage of a trip and is not a trip end. The first request reads the
  events file one time (approximately two minutes for a file of 1.3 GB). The result goes to
  the cache directory as `trip_ends.bin.gz`.
- **Limit.** A recording of the live module has no activity events. Select an events file as
  the events source.

## Live mode

The "Live" button is on automatically if the run log is recent. While the button is on, the
page goes to a new events file when the mobsim starts to write it. The page follows the
simulation time with a delay of a few seconds.

The visualizer reads the file `N.events.xml.gz` while MATSim writes it. It decompresses the
gzip stream from the position where it stopped before. The visualizer does not touch the run.
The run has no information about the visualizer.

This gives a limit for the standard start. The map moves only in the iterations where MATSim
writes events (`controller.writeEventsInterval`). With `writeEventsInterval=40` and 40
iterations, these are iterations 0 and 40. The "Run progress" panel always updates. It reads
`logfile.log`, `stopwatch.csv`, `scorestats.csv` and `modestats.csv`. To get the map of each
iteration, use the live module (next section).

While the run is in progress, MATSim did not write `output_config.xml` and
`output_network.xml.gz` yet. The visualizer finds the configuration from the `Command:` line
in `logfile.log`. It finds the network from the configuration. If this fails, set them
manually with `--config`, `--network` and `--crs`.

## Live module: the map of each iteration

The live module (`java`) writes the mobsim progress directly in the visualizer format,
without an events file. With this module, the map is live in each iteration.

Build the module one time. Use the same jar that the run uses:

```powershell
python build_live.py --matsim-jar <MATSim project jar> --jdk "C:\Program Files\Microsoft\jdk-21.0.10.7-hotspot"
```

To start the run:

1. Use the class `matsimviz.RunMatsimLive` instead of `org.matsim.run.RunMatsim`.
2. Add the built jar to the classpath.
3. Give the same argument: `config.xml`.

```powershell
java -Xms4g -Xmx14g -cp "<MATSim project jar>;<repository>\java\matsim-viz-live.jar" matsimviz.RunMatsimLive scenarios\example\config.xml
```

`RunMatsimLive` does the same as the standard start (`new Controler(args).run()`) and adds
one module. To add the module to your own runner, use this line:
`controler.addOverridingModule(new matsimviz.LiveModule())`.

How it works:

- **Without a viewer, the module does nothing.** While the visualizer page is open, the server
  updates the file `WATCH` in the recording directory every few seconds. Before each mobsim,
  the module checks the age of this file (90 s). The module writes the iteration only if the
  file is recent. Thus the map is live from the next mobsim after you open the page. A
  minimized tab is also a viewer. Close the tab when you do not need the map.
- **The disk keeps one iteration.** This is approximately 300 MB for a 10 % sample of a large
  city. The module deletes the old recording when the next one starts. The recording directory
  is `~/.matsim_viz/live/<date-time-pid>`, outside the run output directory. The file
  `viz_live.json` in the run output tells the visualizer where this directory is. At start,
  the server deletes the recordings that nobody used for one day.
- **A recording failure does not touch the run.** If the disk is full or the directory is
  gone, the recording stops with a warning in the log. The run continues.
- In the events source list, the recorded iteration has the name "Iteration N (live
  recording)". After the end of the mobsim, it stays available until the recording of the
  next iteration starts.

JVM properties:

- `-Dmatsim.viz.always=true`: write each iteration, also without a viewer.
- `-Dmatsim.viz.dir=<path>`: the recording root instead of `~/.matsim_viz`.

The live recording must be identical, record by record, to the parsed events file of the same
iteration. The link order is common (by ID). The logic is in two places: `CacheWriter.java`
and `CacheBuilder` (`matsim_viz.py`). `tests/test_viz_live.py` checks this on real runs of
small scenarios.

## How the map shows movement

A vehicle moves along a link at free speed and stops at the tail of the queue. The queue
position is the number of vehicles that entered the link before and did not leave it yet. The
queue step is `effectivecellsize / (lanes × storageCapacityFactor)`. Thus the map shows the
queue and the time when the queue fills the full link. This method does not need the future
leave time. Thus a run in progress shows in the same way as a completed run.

Simplifications:

- A PT vehicle takes the same place in the queue as a car, although its equivalent length is
  different.
- The map does not show modes without network movement (walk, ride as passenger, teleported
  modes).
- In the "Speed" and "Flow" modes, the visualizer counts vehicles at the link leave event, as
  `VolumesAnalyzer` of MATSim does. The traversal time uses only full traversals. It does not
  use the first link after parking.

## Cache

The visualizer parses the events one time. For a 10 % sample of a large city, this takes
approximately two minutes per iteration (700 MB gzip, 32 million link traversals). The result
is in `~/.matsim_viz` (`--cache-dir`), approximately 290 MB per iteration. The next opening is
immediate. At start, the server deletes the caches whose events file is gone or changed. It
also prints the used disk space.

The visualizer identifies a moved events file by its size and time. The cache then goes to the
moved file without a new parse. This occurs at the end of a run, when MATSim moves the events
of the last iteration to `output_events.xml.gz`. It also occurs after you move the output to an
archive.

`CacheBuilder` (`matsim_viz.py`) describes the cache layout. If you change the layout,
increase `FORMAT` in `CacheBuilder` and in `CacheWriter.java`.

## Requirements and limits

- Python 3.9 or later (the tests use Python 3.12), the standard library and `pyproj` (network
  coordinates to WGS84). To build the live module, you need a JDK of the same version as
  MATSim (21).
- The browser needs internet access for the map page. It loads MapLibre GL and deck.gl from
  unpkg.com and the base map from basemaps.cartocdn.com. The main menu opens without internet
  access. The model data stays on your computer: the server listens only on `127.0.0.1`.
- One server shows all runs that it finds in the given paths. Each opened scenario keeps its
  network in memory until the server stops.
- The server reads the MATSim events in XML format (`.xml`, `.xml.gz`, `.xml.zst`).

## Tests

```bash
python tests/test_viz.py
```

The end-to-end test of the live module starts real MATSim on small scenarios from its jar.
It does five runs with a 256 MB heap, in approximately one minute. If `MATSIM_JAR` and `JAVA_HOME` are
not set, the test skips:

```powershell
$env:MATSIM_JAR = "<MATSim project jar>"; $env:JAVA_HOME = "C:\Program Files\Microsoft\jdk-21.0.10.7-hotspot"; python tests\test_viz_live.py
```

## License

MIT License. See the file `LICENSE`.
