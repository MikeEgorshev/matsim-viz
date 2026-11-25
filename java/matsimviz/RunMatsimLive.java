package matsimviz;

import org.matsim.core.controler.Controler;

/**
 * The standard org.matsim.run.RunMatsim (new Controler(args).run()) plus the live recording for the visualizer.
 * The arguments are the same: config.xml and the overrides --config:module.parameter=value.
 */
public final class RunMatsimLive {
    public static void main(String[] args) {
        Controler controler = new Controler(args);
        controler.addOverridingModule(new LiveModule());
        controler.run();
    }
}
