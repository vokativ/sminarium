package com.vokativ.phoneagent.authlab;

/**
 * src/StepBack.java on the workstation: Back is handled only while a step is declared, the system is told only when that changes (so the platform
 * callback is registered once and removed at a screen's root). Prints PASS or FAIL per check and ALL PASS at the end (tests/test_step_back.py reads them).
 */
public final class StepBackCheck {
    interface Body { void run() throws Exception; }

    static int failures;

    static void check(String name, Body body) {
        try {
            body.run();
            System.out.println("PASS " + name);
        } catch (Throwable error) {
            failures++;
            System.out.println("FAIL " + name + "\t" + error);
        }
    }

    static void expect(boolean condition, String message) { if (!condition) throw new AssertionError(message); }

    public static void main(String[] args) {
        check("at a screen's root Back is not handled: the system leaves", new Body() { @Override public void run() {
            final int[] steps = {0};
            StepBack back = new StepBack(new Runnable() { @Override public void run() { steps[0]++; } }, new StepBack.Change() { @Override public void changed(boolean on) { } });
            expect(!back.handle() && steps[0] == 0, "nothing declared, nothing handled");
        } });

        check("with a step declared Back runs it and is handled; withdrawn, it is not", new Body() { @Override public void run() {
            final int[] steps = {0};
            StepBack back = new StepBack(new Runnable() { @Override public void run() { steps[0]++; } }, new StepBack.Change() { @Override public void changed(boolean on) { } });
            back.active(true);
            expect(back.handle() && steps[0] == 1, "step ran");
            expect(back.handle() && steps[0] == 2, "still a step until the screen says otherwise");
            back.active(false);
            expect(!back.handle() && steps[0] == 2, "back at the root");
        } });

        check("the system is told only when the answer changes", new Body() { @Override public void run() {
            final StringBuilder told = new StringBuilder();
            StepBack back = new StepBack(new Runnable() { @Override public void run() { } }, new StepBack.Change() { @Override public void changed(boolean on) { told.append(on ? "+" : "-"); } });
            back.active(false); back.active(true); back.active(true); back.active(true); back.active(false); back.active(false); back.active(true);
            expect("+-+".equals(told.toString()), "told " + told);
        } });

        check("a step may end the step state from inside Back (render declares the root)", new Body() { @Override public void run() {
            final StepBack[] holder = new StepBack[1];
            holder[0] = new StepBack(new Runnable() { @Override public void run() { holder[0].active(false); } }, new StepBack.Change() { @Override public void changed(boolean on) { } });
            holder[0].active(true);
            expect(holder[0].handle() && !holder[0].active(), "one step, then the root");
            expect(!holder[0].handle(), "the second Back leaves");
        } });

        System.out.println(failures == 0 ? "ALL PASS" : failures + " FAILED");
        if (failures != 0) System.exit(1);
    }
}
