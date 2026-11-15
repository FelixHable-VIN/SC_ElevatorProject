"""The graphical user interface of stage 10 (D-8, D-24).

Nothing in this package is part of the EC. Two views of the whole
controller, driven only through the simulator's test-control interface:

* a **live console**: a local server runs the EC and a browser page
  operates any landing, any cab and every staff and building control;
* a **replay**: scripted scenarios, one or more per use case, recorded
  with every command and signal that crosses the equipment boundary and
  turned into a self-contained HTML page that animates them.

The page holds no elevator logic: everything it shows is read back from
the trace and from the simulator's reported status.

    python3 -m ui.live                    # http://127.0.0.1:8765/
    python3 -m ui.build_replay            # writes ui/out/replay.html
"""
