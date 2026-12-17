import csv
import runpy
from pathlib import Path
from types import SimpleNamespace

import pytest
from serial_support import QuerySerial

from koheron import log_cli
from koheron.cli import cli
from koheron.controller import KoheronController


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    def unexpected(*args, **kwargs):
        pytest.fail("The example must not access real hardware")

    monkeypatch.setattr("serial.Serial", unexpected)
    monkeypatch.setattr("koheron.controller.ipc.WebSocketIpcClient", unexpected)


def test_python_logger_and_summary(monkeypatch, tmp_path, capsys):
    examples = Path(__file__).parents[1] / "examples"
    wire = QuerySerial({"IDN?": "Koheron,CTL200,12345,V0.19", "version": "V0.19",
                          "rtset": "10000", "rtact": "9995.5", "itec": "-0.012", "vtec": "-0.15"})
    monkeypatch.setattr("serial.Serial", lambda *args, **kwargs: wire)
    monkeypatch.setattr("time.sleep", lambda _: None)
    monkeypatch.chdir(tmp_path)
    runpy.run_path(str(examples / "ctl200_log.py"), run_name="__main__")
    assert wire.closed
    with Path("run.csv").open() as file:
        header, *rows = csv.reader(file)
    assert header == list(log_cli.HEADER)
    assert len(rows) == 60 and rows[-1][1:] == ["10000.0", "9995.5", "-0.012", "-0.15"]
    runpy.run_path(str(examples / "ctl200_summary.py"), run_name="__main__")
    assert "Mean measured minus target  -4.50 Ω" in capsys.readouterr().out


@pytest.fixture
def board(monkeypatch):
    wire = QuerySerial({
        "IDN?": "Koheron,CTL200-2-B-400,00123,V1.1", "version": "V1.1", "errlist": "ERROR",
        "help": "rtset rw f\nrtact r f\nitec r f\nvtec r f",
        "rtset": "10000", "rtact": "9995.5", "itec": "-0.012", "vtec": "-0.15",
    })

    def connect(port, baudrate, timeout):
        assert (port, baudrate) == ("COM7", 460800)
        return wire

    monkeypatch.setattr("serial.Serial", connect)
    return wire


def test_log_preserves_csv_and_checks_serial(runner, board, tmp_path):
    path = tmp_path / "my readings.csv"
    result = runner.invoke(log_cli.log, [
        "--port", "COM7", "--baud", "460800", "--serial", "SN00123", "--output", str(path),
        "--samples", "2", "--interval", "0.01",
    ])
    assert result.exit_code == 0, result.output
    assert board.closed and board.sent_lines == [
        "IDN?", "version", "help", "errlist", *(["rtset", "rtact", "itec", "vtec"] * 2),
    ]
    with path.open(newline="") as file:
        header, first, second = csv.reader(file)
    assert header == ["elapsed_s", "rtset_ohm", "rtact_ohm", "itec_A", "vtec_V"]
    assert first[1:] == second[1:] == ["10000.0", "9995.5", "-0.012", "-0.15"]
    assert float(second[0]) > float(first[0])


def test_log_distinguishes_samples_within_a_windows_clock_tick(board, tmp_path, monkeypatch):
    elapsed = 0.0

    def sleep(seconds):
        nonlocal elapsed
        elapsed += seconds

    # Older Windows Python versions can expose a 15.625 ms monotonic clock tick.
    clock = SimpleNamespace(monotonic=lambda: int(elapsed * 64) / 64, perf_counter=lambda: elapsed, sleep=sleep)
    monkeypatch.setattr(log_cli, "time", clock)
    path = tmp_path / "short.csv"
    with KoheronController("COM7", baudrate=460800, model="CTL200") as ctl:
        log_cli.record(ctl, path, samples=3, interval=0.01, chart=None)
    with path.open(newline="") as file:
        assert [float(row["elapsed_s"]) for row in csv.DictReader(file)] == [0.0, 0.01, 0.02]


def test_serial_mismatch_closes_before_logging(runner, board, tmp_path):
    path = tmp_path / "wrong.csv"
    result = runner.invoke(log_cli.log, [
        "--port", "COM7", "--baud", "460800", "--serial", "999", "--output", str(path),
    ])
    assert result.exit_code == 1 and "999" in result.output
    assert board.closed and "rtset" not in board.sent_lines and not path.exists()


def test_server_uses_control_without_probing_ports(runner, board, monkeypatch, tmp_path):
    class Ipc:
        def __init__(self, host, port, timeout, *, strict_discovery):
            assert (host, port) == ("lab", 3100)

        def invoke(self, command, data=None):
            if command == "ws:client-id":
                return None
            if command == "devices:list-all":
                return {"activeDevices": [{"serial": "00123"}]}
            assert command == "serial-port:read-command" and data["boardSerialNumber"] == "00123"
            return board.transport.query(data["command"])

        def close(self):
            board.close()

    monkeypatch.setattr("koheron.controller.transport.WebSocketIpcClient", Ipc)
    guide = (Path(__file__).parents[1] / "docs/cli.md").read_text(encoding="utf-8")
    command = next(line for line in guide.splitlines() if line.startswith("koheron log --server"))
    assert command in runner.invoke(cli, ["docs", "controller"]).stdout
    command = command.replace("localhost:3000", "lab:3100").replace("12345", "00123")
    monkeypatch.chdir(tmp_path)
    result = runner.invoke(cli, command.split()[1:])
    assert result.exit_code == 0 and board.closed
    assert board.sent_lines[-4:] == ["rtset", "rtact", "itec", "vtec"]
    with Path("reading.csv").open(newline="") as file:
        header, row = csv.reader(file)
    assert header == list(log_cli.HEADER) and row[1:] == ["10000.0", "9995.5", "-0.012", "-0.15"]


@pytest.mark.parametrize("args", [
    [], ["--baud", "115200"], ["--serial", "123"], ["--server", "lab"],
    ["--port", "COM7", "--interval", "nan"], ["--port", "COM7", "--interval", "0"],
    ["--port", "COM7", "--samples", "-1"],
    ["--port", "COM7", "--server", "lab"], ["--port", "COM7", "--serial", "SN"],
])
def test_bad_options_never_connect(runner, args):
    assert runner.invoke(log_cli.log, args).exit_code == 2


def test_existing_recording_is_preserved(runner, tmp_path):
    path = tmp_path / "run.csv"
    original = b"previous recording"
    path.write_bytes(original)
    result = runner.invoke(log_cli.log, ["--port", "COM7", "--output", str(path)])
    assert result.exit_code == 1 and "already exists" in result.output
    assert path.read_bytes() == original


def test_plot_closes_early_and_saved_rows_match_plot(tmp_path, board):
    pytest.importorskip("matplotlib")
    from matplotlib.backends.backend_agg import FigureCanvasAgg

    path = tmp_path / "plot.csv"
    with pytest.MonkeyPatch.context() as patch:
        patch.setenv("MPLBACKEND", "Agg")
        import matplotlib.pyplot as plt

        plt.switch_backend("Agg")
        patch.setattr(FigureCanvasAgg, "required_interactive_framework", "headless")
        patch.setattr(plt, "show", lambda **kwargs: None)
        chart = log_cli.LivePlot()
        try:
            patch.setattr(chart, "wait_until", lambda deadline: len(chart.rows) < 2)
            with KoheronController("COM7", baudrate=460800, model="CTL200") as ctl:
                log_cli.record(ctl, path, 5, 1, chart)
            with path.open(newline="") as file:
                rows = list(csv.DictReader(file))
            assert len(rows) == 2
            for line, name in zip(chart.lines, log_cli.HEADER[1:]):
                assert list(line.get_ydata()) == [float(row[name]) for row in rows]
        finally:
            plt.close(chart.figure)
