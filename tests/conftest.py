import asyncio
from pathlib import Path

import pytest
from click.testing import CliRunner


@pytest.fixture(autouse=True)
def headless_terminal():
    """Simulated applications must not require a real console, including on Windows."""
    from prompt_toolkit.application import create_app_session
    from prompt_toolkit.input import DummyInput
    from prompt_toolkit.output import DummyOutput

    with create_app_session(input=DummyInput(), output=DummyOutput()):
        yield


@pytest.fixture
def runner() -> CliRunner:
    return CliRunner()


@pytest.fixture
def live_session(monkeypatch):
    """Drive the real Live application with simulated terminal input and output."""
    from prompt_toolkit.application import Application
    from prompt_toolkit.input import create_pipe_input
    from prompt_toolkit.output import DummyOutput

    from koheron import repl, repl_live

    def run(controller, exercise, *, output=None, app_options=None, **options):
        with create_pipe_input() as pipe:
            async def drive(app):
                try:
                    await asyncio.wait_for(exercise(pipe, app), 10)
                except Exception as exc:
                    if not app.is_done:
                        app.exit(exception=exc)

            def application(**kwargs):
                app = Application(input=pipe, output=output or DummyOutput(), **(app_options or {}), **kwargs)
                app.pre_run_callables.append(lambda: app.create_background_task(drive(app)))
                return app

            monkeypatch.setattr(repl_live, "Application", application)
            options.setdefault("style", repl._prompt_style())
            return repl_live.run_live(controller, **options)

    return run


@pytest.fixture
def api_path(tmp_path: Path) -> Path:
    path = tmp_path / "api.yml"
    path.write_text('''
commands:
  - command: rtact
    description: Actual temperature
    type: R
    unit: degC
    default: null
    min: -40
    max: 120
    format: f
    flags: []
  - command: rtset
    description: Temperature setpoint
    type: R/W
    unit: degC
    default: 25
    min: 0
    max: 100
    format: f
    flags: []
  - command: lason
    description: Laser state
    type: R/W
    unit: null
    default: 0
    min: 0
    max: 1
    format: u
    flags: [boolean]
  - command: save
    description: Save
    type: W
    unit: null
    default: null
    min: null
    max: null
    format: null
  - command: bad-name
    description: Invalid identifier
    type: R/W
    unit: null
    default: null
    min: null
    max: null
    format: f
    flags: []
  - command: commands
    description: Conflict
    type: R/W
    unit: null
    default: null
    min: null
    max: null
    format: f
    flags: []
  - command: blob
    description: Binary
    type: R/W
    unit: null
    default: null
    min: null
    max: null
    format: b
    flags: [binary]
  - command: missingtype
    description: Missing type defaults to read/write
    unit: null
    default: null
    min: null
    max: null
    format: f
    flags: []
''', encoding='utf-8')
    return path
