# Changelog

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
