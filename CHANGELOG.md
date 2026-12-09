# Changelog

## Unreleased

- A video of the visualizer (51 seconds, English and Russian voice) is in `promo/out/`, with the
  scripts that made it: `promo/capture.py` sets each frame of the page (simulation time, camera,
  pointer, captions), `promo/encode.py` makes the MP4 with the voice lines in Blender.
- The map is faster on a large network (measured on 390 000 links, 2.2 million curve segments of
  turns, integrated graphics: from 33 to 67 frames per second). The curves of the turn links are
  drawn only for the view; from far, a turn is a straight segment. A pointer move does not start
  a picking pass over all layers. The labels of the trip ends are made only for the view. A new
  color of the links does not send the positions to the GPU again.
- Editor of a link and of a node. Click a link and then "Edit and test", or click a node
  circle. You can change the free speed, the capacity, the lanes and the length of a link, and
  the capacity and the time of each turn of an expanded intersection. The edits stay in the
  browser, and "Export the edits" writes them to `network_edits.json`. The network file does
  not change.
- Test calculation of the object in the editor. The server sends the vehicles of the run
  through the link or the node again with the queue rules of the MATSim QSim (flow capacity,
  storage, stuck time, PCE, `qsim.usingFastCapacityUpdate`), with the attributes of the run and
  with the edits. The routes do not change, and the links after the object give no limit.
- Trip ends on the map: circles with the number of trips that start (generation) and that end
  (absorption), for the day, for 06:00–10:00 and for 16:00–20:00. The server counts them from
  the activity events one time and keeps the result in the cache.
- The map shows node circles: the intersections from zoom 14, all nodes from zoom 16.
- The network data of the page has the site (node or expanded intersection) of each link end
  and the free time of the QSim for each link.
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
