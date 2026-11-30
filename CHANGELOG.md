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
