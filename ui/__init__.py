"""Trace replay viewer — the graphical user interface of stage 10 (D-8).

Nothing in this package is part of the EC. It runs scripted scenarios
against the simulator, records every command and signal that crosses the
equipment boundary, and turns the recording into a self-contained HTML
page that animates it. The page holds no elevator logic: everything it
shows is read back from the trace.

    python3 -m ui.build_replay            # writes ui/out/replay.html
"""
