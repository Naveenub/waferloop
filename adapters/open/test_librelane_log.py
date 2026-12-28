from adapters.open.parsers import log_tail, parse_librelane_log

# Captured from LibreLane 3.0.17's logger with output redirected to a file.
RICH = """\
[04:57:13] INFO     Running 'OpenROAD.Floorplan' at 'runs/pnr/01'        flow.py:3
[04:57:13] ERROR    The following error was encountered while running the t.py:4
                    flow:
                    OpenROAD.Floorplan failed
[04:57:13] ERROR    LibreLane will now quit.                              t.py:5
"""


def test_rich_records_are_joined() -> None:
    [v] = parse_librelane_log(RICH)
    assert v["message"] == (
        "The following error was encountered while running the flow: OpenROAD.Floorplan failed"
    )


def test_tool_error_codes() -> None:
    [v] = parse_librelane_log("[ERROR GRT-0116] Global routing finished with congestion.\n")
    assert v["message"] == "Global routing finished with congestion."


def test_log_tail_keeps_the_end() -> None:
    assert log_tail("a\n\nb\nRuntimeError: boom\n", 2) == "b\nRuntimeError: boom"
