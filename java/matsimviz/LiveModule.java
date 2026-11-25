package matsimviz;

import org.matsim.core.controler.AbstractModule;

/**
 * Adds the live recording for the visualizer to any runner:
 * controler.addOverridingModule(new matsimviz.LiveModule()).
 */
public final class LiveModule extends AbstractModule {
    @Override
    public void install() {
        addEventHandlerBinding().to(LiveRecorder.class);
        addControlerListenerBinding().to(LiveRecorder.class);
    }
}
