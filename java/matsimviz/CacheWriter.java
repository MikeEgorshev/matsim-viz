package matsimviz;

import java.io.BufferedWriter;
import java.io.IOException;
import java.io.OutputStream;
import java.io.UncheckedIOException;
import java.nio.ByteBuffer;
import java.nio.ByteOrder;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.Path;
import java.nio.file.StandardCopyOption;
import java.util.ArrayList;
import java.util.Arrays;
import java.util.HashMap;
import java.util.List;
import java.util.Map;
import java.util.concurrent.ArrayBlockingQueue;
import java.util.concurrent.ThreadPoolExecutor;
import java.util.concurrent.TimeUnit;
import java.util.zip.Deflater;
import java.util.zip.GZIPOutputStream;

import org.matsim.api.core.v01.Id;
import org.matsim.api.core.v01.events.Event;
import org.matsim.api.core.v01.events.LinkEnterEvent;
import org.matsim.api.core.v01.events.LinkLeaveEvent;
import org.matsim.api.core.v01.events.PersonStuckEvent;
import org.matsim.api.core.v01.events.TransitDriverStartsEvent;
import org.matsim.api.core.v01.events.VehicleEntersTrafficEvent;
import org.matsim.api.core.v01.events.VehicleLeavesTrafficEvent;
import org.matsim.vehicles.Vehicle;

/**
 * Events of one iteration to the visualizer cache: animation chunks, link totals per bin,
 * vehicles.tsv and live.json. The format and the logic are the same as in CacheBuilder in
 * matsim_viz.py. tests/test_viz_live.py compares the two outputs record by record on the same events.
 * Each change here needs the same change there (and the reverse). Increase FORMAT in both places.
 */
final class CacheWriter {
    static final int CHUNK_S = 300, BIN_S = 900, OPEN = 0xFFFF, FORMAT = 2;

    private final Path dir;
    private final LinkOrder order;
    private final int iteration;
    private final int n;

    private int[] vehPos = new int[1024];     // Id<Vehicle>.index() -> vehicle position + 1. 0 = not seen yet
    private byte[] vehKind = new byte[1024];  // kind by vehicle position
    private int vehicles;
    private final List<String> kinds = new ArrayList<>(List.of("pt"));  // kind 0 is always public transport
    private final Map<String, Integer> kindIndex = new HashMap<>(Map.of("pt", 0));
    private final Map<Id<Vehicle>, String[]> pt = new HashMap<>();      // PT vehicle -> transit line, transit route
    private int[] driver = new int[1024];     // Id<Person>.index() -> vehicle position + 1, while the vehicle is in traffic

    // open link traversals by vehicle position, linked in a list in the order of link entry
    private int[] oLink = filled(1024), oT0 = new int[1024], oKf = new int[1024];
    private int[] oPrev = new int[1024], oNext = new int[1024];
    private int head = -1, tail = -1;

    private int[] rec = new int[1 << 16];
    private int recLen;
    private final int[] cnt, ptc, ttn, tts;
    private int k, b, kend = CHUNK_S, bend = BIN_S, tLast;
    private long records;
    private int unknownLinks;
    private final List<int[]> active = new ArrayList<>();  // vehicles en route by kind at the end of each chunk
    private final BufferedWriter vehf;

    // compression and writing use a separate thread. If the disk is slow, the events thread waits for the queue
    private final ThreadPoolExecutor io = new ThreadPoolExecutor(1, 1, 0L, TimeUnit.MILLISECONDS,
            new ArrayBlockingQueue<>(8), r -> {
                Thread t = new Thread(r, "matsim-viz-writer");
                t.setDaemon(true);
                return t;
            }, (r, ex) -> {
                try {
                    ex.getQueue().put(r);
                } catch (InterruptedException e) {
                    Thread.currentThread().interrupt();
                }
            });
    private volatile String failed;

    CacheWriter(Path dir, LinkOrder order, int iteration) throws IOException {
        this.dir = dir;
        this.order = order;
        this.iteration = iteration;
        this.n = order.n;
        cnt = new int[n];
        ptc = new int[n];
        ttn = new int[n];
        tts = new int[n];
        Files.createDirectories(dir);
        vehf = Files.newBufferedWriter(dir.resolve("vehicles.tsv"), StandardCharsets.UTF_8);
        writeMeta(meta("building"));
    }

    String failure() {
        return failed;
    }

    void handle(Event e) {
        if (failed != null) return;
        int t = (int) e.getTime();
        if (t != tLast) {
            tLast = t;
            while (t >= kend) {
                flushChunk();
                k++;
                kend += CHUNK_S;
            }
            while (t >= bend) {
                flushBin();
                b++;
                bend += BIN_S;
            }
        }
        if (e instanceof LinkLeaveEvent ev) {
            int v = vehOf(ev.getVehicleId());
            if (v < 0 || oLink[v] < 0) return;
            int li = oLink[v], t0 = oT0[v], kf = oKf[v], dur = t - t0;
            unlink(v);
            put(t0, (dur < OPEN ? dur : OPEN - 1) | kf << 16, li, v);
            if ((kf & 127) != 0) {
                cnt[li]++;
                if (kf < 128) {  // full traversal, not a departure from a parking position
                    ttn[li]++;
                    tts[li] += dur;
                }
            } else {
                ptc[li]++;
            }
        } else if (e instanceof LinkEnterEvent ev) {
            int v = vehOf(ev.getVehicleId());
            if (v < 0) v = newVehicle(ev.getVehicleId(), "car");
            open(v, order.of(ev.getLinkId()), t, vehKind[v]);
        } else if (e instanceof VehicleEntersTrafficEvent ev) {
            int v = vehOf(ev.getVehicleId());
            if (v < 0) v = newVehicle(ev.getVehicleId(), ev.getNetworkMode());
            int p = ev.getPersonId().index();
            if (p >= driver.length) driver = Arrays.copyOf(driver, Math.max(p + 1, driver.length * 2));
            driver[p] = v + 1;
            open(v, order.of(ev.getLinkId()), t, vehKind[v] | 128);
        } else if (e instanceof VehicleLeavesTrafficEvent ev) {
            leaveTraffic(ev.getPersonId().index(), t);
        } else if (e instanceof PersonStuckEvent ev) {
            leaveTraffic(ev.getPersonId().index(), t);
        } else if (e instanceof TransitDriverStartsEvent ev) {
            pt.put(ev.getVehicleId(), new String[] {ev.getTransitLineId().toString(), ev.getTransitRouteId().toString()});
        }
    }

    /** End of the iteration: the last chunk, the last bin, the state "done". */
    void finish() {
        if (failed == null) {
            flushChunk();
            k++;
            flushBin();
            b++;
        }
        final String done = meta(failed == null ? "done" : "error");
        io.execute(() -> writeMeta(done));
        close();
    }

    /** Stop the recording without a final result (the iteration stopped before its end). */
    void close() {
        io.shutdown();
        try {
            io.awaitTermination(120, TimeUnit.SECONDS);
            vehf.close();
        } catch (IOException | InterruptedException e) {
            failed = e.toString();
        }
    }

    private int vehOf(Id<Vehicle> id) {
        int i = id.index();
        return i < vehPos.length ? vehPos[i] - 1 : -1;
    }

    private int newVehicle(Id<Vehicle> id, String mode) {
        String[] line = pt.get(id);
        String name = line != null ? "pt" : mode;
        Integer kind = kindIndex.get(name);
        if (kind == null) {
            kind = kinds.size();
            kindIndex.put(name, kind);
            kinds.add(name);
        }
        int v = vehicles++;
        int i = id.index();
        if (i >= vehPos.length) vehPos = Arrays.copyOf(vehPos, Math.max(i + 1, vehPos.length * 2));
        vehPos[i] = v + 1;
        if (v >= vehKind.length) {
            int size = vehKind.length * 2;
            vehKind = Arrays.copyOf(vehKind, size);
            int old = oLink.length;
            oLink = Arrays.copyOf(oLink, size);
            Arrays.fill(oLink, old, size, -1);
            oT0 = Arrays.copyOf(oT0, size);
            oKf = Arrays.copyOf(oKf, size);
            oPrev = Arrays.copyOf(oPrev, size);
            oNext = Arrays.copyOf(oNext, size);
        }
        vehKind[v] = kind.byteValue();
        try {
            vehf.write(id + "\t" + name + (line != null ? "\t" + line[0] + "\t" + line[1] : "") + "\n");
        } catch (IOException e) {
            throw new UncheckedIOException(e);
        }
        return v;
    }

    private void open(int v, int li, int t, int kf) {
        if (li < 0) {  // the link is not in the network of the run
            unknownLinks++;
            return;
        }
        if (oLink[v] < 0) {  // a new traversal goes to the list tail. A second entry without a leave keeps the position
            oPrev[v] = tail;
            oNext[v] = -1;
            if (tail >= 0) oNext[tail] = v; else head = v;
            tail = v;
        }
        oLink[v] = li;
        oT0[v] = t;
        oKf[v] = kf;
    }

    private void unlink(int v) {
        int p = oPrev[v], q = oNext[v];
        if (p >= 0) oNext[p] = q; else head = q;
        if (q >= 0) oPrev[q] = p; else tail = p;
        oLink[v] = -1;
    }

    /** The vehicle arrived or MATSim removed it as stuck: its last traversal is complete. */
    private void leaveTraffic(int person, int t) {
        int v = person < driver.length ? driver[person] - 1 : -1;
        if (v < 0) return;
        driver[person] = 0;
        if (oLink[v] < 0) return;
        put(oT0[v], Math.min(t - oT0[v], OPEN - 1) | oKf[v] << 16, oLink[v], v);
        unlink(v);
    }

    private void put(int t0, int durKind, int link, int veh) {
        if (recLen + 4 > rec.length) rec = Arrays.copyOf(rec, rec.length * 2);
        rec[recLen++] = t0;
        rec[recLen++] = durKind;
        rec[recLen++] = link;
        rec[recLen++] = veh;
    }

    private void flushChunk() {
        int[] act = new int[kinds.size()];
        for (int v = head; v >= 0; v = oNext[v]) {
            put(oT0[v], OPEN | oKf[v] << 16, oLink[v], v);
            act[oKf[v] & 127]++;
        }
        final int[] data = Arrays.copyOf(rec, recLen);
        records += recLen / 4;
        recLen = 0;
        active.add(act);
        try {
            vehf.flush();
        } catch (IOException e) {
            throw new UncheckedIOException(e);
        }
        final Path file = dir.resolve(String.format("chunk_%05d.bin.gz", k));
        final String meta = metaAfter(k + 1, b);
        io.execute(() -> {
            writeGz(file, data);
            writeMeta(meta);  // a chunk is marked as ready only after its file is written
        });
    }

    private void flushBin() {
        final int[] data = new int[4 * n];
        System.arraycopy(cnt, 0, data, 0, n);
        System.arraycopy(ptc, 0, data, n, n);
        System.arraycopy(ttn, 0, data, 2 * n, n);
        System.arraycopy(tts, 0, data, 3 * n, n);
        Arrays.fill(cnt, 0);
        Arrays.fill(ptc, 0);
        Arrays.fill(ttn, 0);
        Arrays.fill(tts, 0);
        final Path file = dir.resolve(String.format("bin_%05d.bin.gz", b));
        io.execute(() -> writeGz(file, data));
    }

    private String meta(String state) {
        return metaJson(state, k, b);
    }

    private String metaAfter(int chunks, int bins) {
        return metaJson("building", chunks, bins);
    }

    private String metaJson(String state, int chunks, int bins) {
        StringBuilder s = new StringBuilder(512 + active.size() * 24);
        s.append("{\"format\": ").append(FORMAT).append(", \"state\": \"").append(state)
                .append("\", \"error\": ").append(quote(failed == null ? "" : failed))
                .append(", \"iteration\": ").append(iteration)
                .append(", \"chunk_s\": ").append(CHUNK_S).append(", \"bin_s\": ").append(BIN_S)
                .append(", \"chunks\": ").append(chunks).append(", \"bins\": ").append(bins)
                .append(", \"t_last\": ").append(tLast).append(", \"kinds\": [");
        for (int i = 0; i < kinds.size(); i++) s.append(i > 0 ? ", " : "").append(quote(kinds.get(i)));
        s.append("], \"active\": [");
        for (int i = 0; i < active.size(); i++) s.append(i > 0 ? ", " : "").append(Arrays.toString(active.get(i)));
        s.append("], \"records\": ").append(records).append(", \"vehicles\": ").append(vehicles)
                .append(", \"unknown_links\": ").append(unknownLinks).append(", \"links\": ").append(n)
                .append(", \"links_crc\": ").append(order.crc).append(", \"read\": 0}");
        return s.toString();
    }

    private static String quote(String s) {
        return '"' + s.replace("\\", "\\\\").replace("\"", "\\\"").replace("\n", " ") + '"';
    }

    private void writeGz(Path file, int[] data) {
        if (failed != null) return;
        ByteBuffer bytes = ByteBuffer.allocate(4 * data.length).order(ByteOrder.LITTLE_ENDIAN);
        bytes.asIntBuffer().put(data);
        try (OutputStream out = new GZIPOutputStream(Files.newOutputStream(file), 1 << 16) {
            {
                def.setLevel(Deflater.BEST_SPEED);
            }
        }) {
            out.write(bytes.array());
        } catch (IOException e) {  // the disk is full or the directory is gone: the recording stops, the run continues
            failed = e.toString();
        }
    }

    private void writeMeta(String json) {
        Path file = dir.resolve("live.json"), tmp = dir.resolve("live.json.tmp");
        try {
            Files.writeString(tmp, json);
            Files.move(tmp, file, StandardCopyOption.REPLACE_EXISTING);
        } catch (IOException e) {
            // the visualizer reads the file now: the next state write will succeed
        }
    }

    private static int[] filled(int size) {
        int[] a = new int[size];
        Arrays.fill(a, -1);
        return a;
    }
}
