package matsimviz;

import java.nio.file.Paths;

import org.matsim.api.core.v01.network.Network;
import org.matsim.core.api.experimental.events.EventsManager;
import org.matsim.core.events.EventsUtils;
import org.matsim.core.events.MatsimEventsReader;
import org.matsim.core.events.handler.BasicEventHandler;
import org.matsim.core.network.NetworkUtils;

/**
 * Test start of the live recording without a mobsim: the same CacheWriter replays an events file.
 * The tests use it (comparison with the Python parser). It also measures the recording overhead.
 *
 *   java -cp matsim.jar;matsim-viz-live.jar matsimviz.Replay network events directory [noop]
 *
 * With a fourth argument, the program only reads the events. This gives the read time without recording.
 */
public final class Replay {
    public static void main(String[] args) throws Exception {
        Network network = NetworkUtils.readNetwork(args[0]);
        boolean noop = args.length > 3;
        CacheWriter writer = noop ? null : new CacheWriter(Paths.get(args[2]), new LinkOrder(network), -1);
        long[] count = {0}, spent = {0}, timed = {0};
        int[] random = {0x9E3779B9};
        EventsManager events = EventsUtils.createEventsManager();
        events.addHandler((BasicEventHandler) event -> {
            count[0]++;
            if (writer == null) return;
            int x = random[0];  // measure the recording time on a random one of each 16 events
            x ^= x << 13;
            x ^= x >>> 17;
            x ^= x << 5;
            random[0] = x;
            if ((x & 15) != 0) {
                writer.handle(event);
                return;
            }
            long t0 = System.nanoTime();
            writer.handle(event);
            spent[0] += System.nanoTime() - t0;
            timed[0]++;
        });
        long start = System.nanoTime();
        events.initProcessing();
        new MatsimEventsReader(events).readFile(args[1]);
        events.finishProcessing();
        if (writer != null) writer.finish();
        System.out.printf(java.util.Locale.ROOT, "events %d seconds %.1f recorder_ns_per_event %.0f%s%n", count[0],
                (System.nanoTime() - start) / 1e9, timed[0] > 0 ? (double) spent[0] / timed[0] : 0.0,
                writer != null && writer.failure() != null ? " failed " + writer.failure() : "");
    }
}
