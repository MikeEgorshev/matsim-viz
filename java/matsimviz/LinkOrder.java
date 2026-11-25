package matsimviz;

import java.nio.charset.StandardCharsets;
import java.util.Arrays;
import java.util.HashMap;
import java.util.Map;
import java.util.zip.CRC32;

import org.matsim.api.core.v01.Id;
import org.matsim.api.core.v01.network.Link;
import org.matsim.api.core.v01.network.Network;

/**
 * The link order that the visualizer also uses: by ID, in the Java string order
 * (load_network in matsim_viz.py sorts in the same way). With the checksum of the IDs,
 * the visualizer can make sure that it has the same network.
 */
final class LinkOrder {
    final int n;
    final long crc;
    private final int[] pos;  // Id<Link>.index() -> link position. -1 = the link is not in the network

    LinkOrder(Network network) {
        String[] ids = network.getLinks().keySet().stream().map(Object::toString).sorted().toArray(String[]::new);
        n = ids.length;
        Map<String, Integer> at = new HashMap<>(2 * n);
        for (int i = 0; i < n; i++) at.put(ids[i], i);
        pos = new int[Id.getNumberOfIds(Link.class)];
        Arrays.fill(pos, -1);
        for (Id<Link> id : network.getLinks().keySet()) pos[id.index()] = at.get(id.toString());
        CRC32 sum = new CRC32();
        sum.update(String.join("\n", ids).getBytes(StandardCharsets.UTF_8));
        crc = sum.getValue();
    }

    int of(Id<Link> id) {
        int i = id.index();
        return i < pos.length ? pos[i] : -1;
    }
}
