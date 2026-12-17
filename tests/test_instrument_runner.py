import pytest
import requests

from koheron import instrument_runner


@pytest.mark.parametrize("poll", ["0", "-1", "nan", "inf"])
def test_parse_args_requires_positive_poll_interval(poll):
    args = instrument_runner._parse_args(["demo.zip", "--host", "controller", "--name", "demo"])
    assert args.poll == 1.0

    with pytest.raises(SystemExit):
        instrument_runner._parse_args(
            ["demo.zip", "--host", "controller", "--name", "demo", "--poll", poll]
        )


def test_safe_bookmark_reports_request_failure(monkeypatch, capsys):
    def fail(host):
        raise requests.ConnectionError("offline")

    monkeypatch.setattr(instrument_runner, "instrument_logs_bookmark", fail)

    assert instrument_runner._safe_instrument_logs_bookmark("controller") is None
    assert "Unable to bookmark instrument logs" in capsys.readouterr().err


def test_main_uploads_runs_and_streams_from_bookmark(monkeypatch, capsys):
    calls = []
    monkeypatch.setattr(
        instrument_runner,
        "upload_instrument",
        lambda host, path, run: calls.append(("upload", host, path, run)),
    )
    monkeypatch.setattr(
        instrument_runner,
        "run_instrument",
        lambda host, name, restart: calls.append(("run", host, name, restart)),
    )
    monkeypatch.setattr(instrument_runner, "instrument_logs_bookmark", lambda host: "cursor-1")
    monkeypatch.setattr(
        instrument_runner,
        "stream_instrument_logs",
        lambda host, cursor, poll_interval: calls.append(("stream", host, cursor, poll_interval)),
    )

    result = instrument_runner.main(
        ["demo.zip", "--host", "controller", "--name", "demo", "--poll", "0.25"]
    )

    assert result == 0
    assert calls == [
        ("upload", "controller", "demo.zip", False),
        ("run", "controller", "demo", True),
        ("stream", "controller", "cursor-1", 0.25),
    ]
    assert "Uploading demo.zip" in capsys.readouterr().out


def test_main_handles_interrupted_log_stream(monkeypatch, capsys):
    monkeypatch.setattr(instrument_runner, "upload_instrument", lambda *args, **kwargs: None)
    monkeypatch.setattr(instrument_runner, "run_instrument", lambda *args, **kwargs: None)
    monkeypatch.setattr(instrument_runner, "instrument_logs_bookmark", lambda host: None)
    monkeypatch.setattr(
        instrument_runner,
        "stream_instrument_logs",
        lambda *args, **kwargs: (_ for _ in ()).throw(KeyboardInterrupt),
    )

    result = instrument_runner.main(["demo.zip", "--host", "controller", "--name", "demo"])

    assert result == 0
    assert "Log streaming interrupted" in capsys.readouterr().out
