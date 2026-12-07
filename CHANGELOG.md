# Changelog

## Unreleased

- Fix: the page of a run without an events file showed an empty map and gave no reason. The
  page now tells why the run has no events and how to get them.
- The main menu marks the runs without events. The "With events only" check box hides them.
- Subarea (cut-out) runs: the map opens on the simulated area. The server finds the area from
  the link capacity: 1,000,000 veh/h or more outside the area.
- The map shows the outline of the area boundary from the optional file `viz_area.geojson` in
  the run output directory.
- Fix: a network with the capacity "Infinity" gave JSON that the browser cannot read.
- Expanded intersections (ports "<node>.in.<link>" and "<node>.out.<link>"): the map draws each
  turn link as a curve from the approach link to the exit link. Labels show the node delay of a
  turn (link attribute `node_delay_s` or `t0prt_s`) and the queue wait before an intersection.
- Link shapes: the optional file `viz_link_shapes.csv.gz` ("link;points") gives the bend points
  of links. Links closed for cars are pale.
- The test network and the `--crs` examples use the zone EPSG:32633.
- Links have more contrast on the map. The network is light gray and almost opaque, so that it
  stands out from the roads of the base map. Transit links and links closed for cars stay pale.

## 0.1.0 (2026-11-25)

First release as a standalone repository.

- A map of a MATSim run in the browser: vehicles from the events, queues on links, speed and
  flow by link, and the progress of the iterations.
- A scenario list with a main menu. One server shows all run output directories that it finds
  in the given paths.
- Live mode for a run in progress. The live module (`java/`) records each iteration.
- Input: the standard output of a MATSim run. A run id before the file name, `.zst` files and
  the older `.txt` statistics tables are permitted.
- Tested with the published outputs of the Open Berlin, Kelheim and Sioux Falls scenarios.
