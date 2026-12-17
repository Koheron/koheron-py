"""Run customer-facing examples from the packaged Markdown without hardware."""

import re
import runpy
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from serial_support import QuerySerial

from koheron.cli import cli
from koheron.controller import KoheronController, discovery

ROOT = Path(__file__).parents[1]


def python_block(document, heading, index=0):
    section = (ROOT / document).read_text(encoding="utf-8").split(f"## {heading}\n", 1)[1].split("\n## ", 1)[0]
    return section.split("```python\n")[index + 1].split("\n```", 1)[0]


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    def unexpected(*args, **kwargs):
        pytest.fail("Onboarding examples must use simulated connections in tests")

    for name in (
        "serial.Serial", "serial.tools.list_ports.comports", "koheron.controller.transport.WebSocketIpcClient",
    ):
        monkeypatch.setattr(name, unexpected)


def test_documented_log_and_csv_analysis(runner, tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    guide = (ROOT / "docs/cli.md").read_text(encoding="utf-8")
    command = next(line for line in guide.splitlines() if line.startswith("koheron log --port"))
    wire = QuerySerial({"IDN?": "Koheron,CTL200,12345,V0.19", "version": "V0.19",
                          "rtset": "10000", "rtact": "9995.5", "itec": "-0.012", "vtec": "-0.15"})
    monkeypatch.setattr("serial.Serial", lambda *args, **kwargs: wire)
    monkeypatch.setattr("koheron.log_cli.time.sleep", lambda seconds: None)
    result = runner.invoke(cli, command.split()[1:])
    assert result.exit_code == 0, result.output
    summarize = runpy.run_path(str(ROOT / "examples" / "ctl200_summary.py"))["summarize"]
    assert "Samples  60" in summarize(tmp_path / "run.csv")


def test_analysis_distinguishes_mean_and_peak(tmp_path):
    summarize = runpy.run_path(str(ROOT / "examples" / "ctl200_summary.py"))["summarize"]
    path = tmp_path / "run.csv"
    path.write_text("rtset_ohm,rtact_ohm\n10000,10002\n9999,9997\n")
    assert summarize(path).splitlines() == [
        "Samples  2", "Mean measured minus target  +0.00 Ω", "Largest absolute difference  2.00 Ω",
    ]
    for invalid in ("", "rtact_ohm\n1", "rtset_ohm,rtact_ohm\n", "rtset_ohm,rtact_ohm\n10,nan"):
        path.write_text(invalid)
        with pytest.raises(ValueError):
            summarize(path)


def test_offline_metadata_example(capsys):
    exec(python_block("docs/usage.md", "Find measurements on your board"), {})
    assert "Sensor resistance Ω" in capsys.readouterr().out


@pytest.mark.parametrize("document", ["README.md", "docs/pypi.md", "koheron docs"])
def test_first_reading(runner, document, monkeypatch, capsys):
    wire = QuerySerial({"IDN?": "Koheron,CTL200,12345,V0.19", "version": "V0.19", "rtact": "9995.5"})

    def connect(port, baudrate, timeout):
        assert (port, baudrate) == ("/dev/ttyUSB0", 460800)
        return wire

    def probe(port, baudrate, timeout):
        if baudrate != 460800:
            raise TimeoutError
        return discovery.Controller(port, "CTL200", "12345", "V0.19", baudrate)

    monkeypatch.setattr("serial.tools.list_ports.comports", lambda: [SimpleNamespace(device="/dev/ttyUSB0")])
    monkeypatch.setattr(discovery, "_probe", probe)
    monkeypatch.setattr("serial.Serial", connect)
    if document == "koheron docs":
        guide = runner.invoke(cli, ["docs"])
        code = guide.stdout[guide.stdout.index("from koheron import"):guide.stdout.index("If Koheron Control")]
    else:
        code = python_block(document, "Read a CTL200 thermistor")
    exec(code, {})
    assert "9995.5 Ω" in capsys.readouterr().out and wire.closed
    assert wire.sent_lines == ["IDN?", "version", "rtact"]


def test_onboarding_links_point_to_packaged_files():
    for name in ("README.md", "docs/usage.md", "examples/README.md"):
        path = ROOT / name
        for href in re.findall(r"\]\(([^)]+)\)", path.read_text(encoding="utf-8")):
            if "://" in href:
                continue
            target, _, anchor = href.partition("#")
            destination = path.parent / target if target else path
            assert destination.is_file(), href
            if anchor:
                headings = re.findall(r"^#+ (.+)$", destination.read_text(encoding="utf-8"), re.MULTILINE)
                slugs = {re.sub(r"[^\w -]", "", heading.lower()).replace(" ", "-") for heading in headings}
                assert anchor in slugs, href


@pytest.fixture
def control_devices():
    with patch("koheron.controller.ipc.WebSocketIpcClient", autospec=True) as ipc:
        ipc.return_value.invoke.side_effect = [None, {
            "activeDevices": [{"boardName": "CTL200-2-B-400", "boardType": "CTL200", "serial": "00123"}],
            "inactiveDevices": [{"boardType": "TEC200", "serial": "456"}],
        }]
        yield ipc.return_value
        assert [c.args[0] for c in ipc.return_value.invoke.call_args_list] == ["ws:client-id", "devices:list-all"]
        ipc.return_value.close.assert_called_once()


def test_control_discovery_prints_board_names_and_serials(control_devices, capsys):
    runpy.run_path(str(ROOT / "examples/control_discovery.py"), run_name="__main__")
    assert capsys.readouterr().out.splitlines() == [
        "activeDevices:", "  CTL200-2-B-400 (SN00123)", "inactiveDevices:", "  TEC200 (SN456)",
    ]


def test_control_guide_lists_only_active_boards_without_a_scan(control_devices, runner, capsys):
    snippet = python_block("docs/usage.md", "Control WebSocket IPC")
    assert snippet in runner.invoke(cli, ["docs", "controller"]).stdout
    exec(snippet, {})
    assert capsys.readouterr().out.strip() == "CTL200 00123"


@pytest.mark.parametrize("document,heading,index", [
    ("README.md", "Use Koheron Control", 0), ("docs/usage.md", "Control WebSocket IPC", 1),
])
def test_control_example_checks_identity_without_local_scan(document, heading, index, monkeypatch, capsys):
    wire = QuerySerial({"IDN?": "Koheron,CTL200,12345,V0.19", "version": "V0.19", "rtact": "9995.5"})

    def connect(serial, *, host, timeout, strict_discovery):
        assert (serial, host, strict_discovery) == ("12345", "localhost:3000", True)
        return wire.transport

    monkeypatch.setattr("koheron.controller.firmware.ControlServerTransport", connect)
    exec(python_block(document, heading, index), {})
    assert wire.closed and wire.sent_lines == ["IDN?", "version", "rtact"]
    assert "9995.5 Ω" in capsys.readouterr().out


@pytest.mark.parametrize("enabled", [False, True])
def test_settling_requires_active_loop_and_consecutive_samples(monkeypatch, enabled):
    measure = runpy.run_path(str(ROOT / "examples/ctl200_set_resistance.py"))["measure_settling"]
    replies = {"IDN?": "Koheron,CTL200,12345,V0.19", "version": "V0.19", "tecon": str(int(enabled)),
               "rtmin": "8000", "rtmax": "12000", "rtset 10000": "10000", "rtset": "10000", "rtact": "9999"}
    wire = QuerySerial(replies)
    readings = iter(["9990", "10001", "10002", "10000", "9999", "10000"])

    elapsed = 0

    def advance(seconds):
        nonlocal elapsed
        elapsed += seconds
        replies["rtact"] = next(readings)

    clock = SimpleNamespace(monotonic=lambda: elapsed, sleep=advance)
    monkeypatch.setitem(measure.__globals__, "time", clock)
    with KoheronController(transport=wire.transport, model="CTL200") as ctl:
        if enabled:
            assert measure(ctl, 10000) == 6
            assert wire.sent_lines.count("rtact") == 7
        else:
            with pytest.raises(RuntimeError, match="temperature control"):
                measure(ctl, 10000)
            assert "rtset 10000" not in wire.sent_lines
