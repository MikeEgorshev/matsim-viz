package matsimviz;

import java.io.IOException;
import java.nio.file.Files;
import java.nio.file.Path;
import java.nio.file.Paths;
import java.time.LocalDateTime;
import java.time.format.DateTimeFormatter;
import java.util.Comparator;
import java.util.stream.Stream;

import org.apache.logging.log4j.LogManager;
import org.apache.logging.log4j.Logger;
import org.matsim.api.core.v01.events.Event;
import org.matsim.api.core.v01.network.Network;
import org.matsim.core.controler.OutputDirectoryHierarchy;
import org.matsim.core.controler.events.AfterMobsimEvent;
import org.matsim.core.controler.events.StartupEvent;
import org.matsim.core.controler.listener.AfterMobsimListener;
import org.matsim.core.controler.listener.StartupListener;
import org.matsim.core.events.handler.BasicEventHandler;

import com.google.inject.Inject;
import com.google.inject.Singleton;

/**
 * Live recording of the mobsim for the visualizer, directly from MATSim: each iteration, no events file.
 *
 * The module writes only when a viewer is present. While its page is open, the visualizer updates
 * the file WATCH in the recording directory. Before each mobsim, the module checks the file age.
 * Without a viewer, the module does not process events at all. The disk keeps one iteration
 * (approximately 300 MB for a 10 % sample of a large city). The location is ~/.matsim_viz/live,
 * outside the run output directory. Thus MATSim does not find a locked file when the next run
 * uses the same directory. The file viz_live.json in the run output tells the visualizer where the recording is.
 *
 * JVM properties: -Dmatsim.viz.always=true writes each iteration also without a viewer.
 * -Dmatsim.viz.dir=path sets the root instead of ~/.matsim_viz.
 *
 * A write failure (no disk space, the directory is gone) stops only the recording. The run continues.
 */
@Singleton
public final class LiveRecorder implements BasicEventHandler, StartupListener, AfterMobsimListener {
    private static final Logger log = LogManager.getLogger(LiveRecorder.class);
    private static final long WATCH_MS = 90_000;  // the viewer updates WATCH every few seconds

    private final LinkOrder order;
    private final Path output;
    private final boolean always = Boolean.getBoolean("matsim.viz.always");
    private Path root;
    private volatile CacheWriter writer;

    @Inject
    LiveRecorder(Network network, OutputDirectoryHierarchy io) {
        this.order = new LinkOrder(network);
        this.output = Paths.get(io.getOutputPath());
    }

    @Override
    public void notifyStartup(StartupEvent event) {
        try {
            String base = System.getProperty("matsim.viz.dir", Paths.get(System.getProperty("user.home"), ".matsim_viz").toString());
            String name = LocalDateTime.now().format(DateTimeFormatter.ofPattern("yyyyMMdd-HHmmss")) + "-" + ProcessHandle.current().pid();
            Path dir = Paths.get(base, "live", name).toAbsolutePath();
            Files.createDirectories(dir);
            Files.writeString(output.resolve("viz_live.json"),
                    "{\"dir\": \"" + dir.toString().replace('\\', '/') + "\", \"pid\": " + ProcessHandle.current().pid() + "}");
            root = dir;
            log.info("viz: live recording available in " + dir + (always ? " (every iteration)" : " (when the viewer is open)"));
        } catch (IOException | RuntimeException e) {
            log.warn("viz: live recording is off: " + e);
        }
    }

    /** MATSim calls this before each mobsim: decide if the module records the iteration. */
    @Override
    public void reset(int iteration) {
        CacheWriter old = writer;
        writer = null;
        if (old != null) old.close();
        if (root == null || !(always || watched())) return;
        try {
            Files.createDirectories(root);  // the visualizer cleanup can delete the directory of an old run
            clear();
            writer = new CacheWriter(root.resolve("it." + iteration), order, iteration);
            log.info("viz: recording iteration " + iteration);
        } catch (Throwable e) {  // also out of memory: the recording must not stop the run
            log.warn("viz: iteration " + iteration + " is not recorded: " + e);
        }
    }

    @Override
    public void handleEvent(Event event) {
        CacheWriter w = writer;
        if (w == null) return;
        try {
            w.handle(event);
        } catch (Throwable e) {
            writer = null;
            log.warn("viz: recording stopped: " + e);
            w.close();
        }
    }

    @Override
    public void notifyAfterMobsim(AfterMobsimEvent event) {
        CacheWriter w = writer;
        writer = null;
        if (w == null) return;
        try {
            w.finish();
        } catch (Throwable e) {
            log.warn("viz: recording of iteration " + event.getIteration() + " is incomplete: " + e);
        }
        if (w.failure() != null) log.warn("viz: recording of iteration " + event.getIteration() + " failed: " + w.failure());
    }

    private boolean watched() {
        try {
            return System.currentTimeMillis() - Files.getLastModifiedTime(root.resolve("WATCH")).toMillis() < WATCH_MS;
        } catch (IOException e) {
            return false;
        }
    }

    /** The disk keeps one iteration: delete the old ones. A file that the visualizer reads now goes next time. */
    private void clear() throws IOException {
        try (Stream<Path> dirs = Files.list(root)) {
            for (Path d : dirs.filter(p -> p.getFileName().toString().startsWith("it.")).toList()) {
                try (Stream<Path> files = Files.walk(d)) {
                    files.sorted(Comparator.reverseOrder()).forEach(f -> {
                        try {
                            Files.delete(f);
                        } catch (IOException e) {
                            // the visualizer reads it
                        }
                    });
                }
            }
        }
    }
}
