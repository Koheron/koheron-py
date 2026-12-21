import importlib
import json
from types import SimpleNamespace
from unittest.mock import patch

import click
import pytest
from jsonschema import Draft202012Validator
from serial_support import QuerySerial

from koheron.cli import cli
from koheron.cli_contracts import CONTRACTS
from koheron.cli_output import ERROR_EXIT_CODES
from koheron.controller import DeviceIdentityError, KoheronController
from koheron.serial_cli import Controller
from koheron.version import __version__


@pytest.fixture
def offline(monkeypatch):
    def unexpected(*args, **kwargs):
        raise AssertionError("Schema discovery must not connect, scan, prompt, or enter the REPL")

    for target in (
        "koheron.controller_cli.KoheronController", "koheron.serial_cli._discover", "serial.Serial",
        "koheron.koheron.KoheronClient", "koheron.koheron.run_instrument", "koheron.koheron.upload_instrument",
        "koheron.cli.run_connections", "socket.socket",
        "requests.sessions.Session.request", "click.prompt",
    ):
        monkeypatch.setattr(target, unexpected)


def catalog(runner, *path):
    result = runner.invoke(cli, ["schema", *path, "--json"])
    assert result.exit_code == 0, result.output
    assert result.stderr == ""
    document = json.loads(result.stdout)
    assert document["schema_version"] == 1
    assert document["ok"] is True
    return document["result"]


def test_catalog_is_offline_deterministic_and_does_not_expose_environment(runner, offline, monkeypatch):
    monkeypatch.setenv("HOST", "private-host.example")
    first = catalog(runner)
    monkeypatch.setenv("HOST", "another-private-host.example")
    assert catalog(runner) == first
    assert "private-host.example" not in json.dumps(first)
    assert first["cli_version"] == __version__
    paths = {tuple(entry["path"]) for entry in first["commands"]}
    assert paths == set(CONTRACTS)
    root = first["commands"][0]
    host = next(param for param in root["parameters"] if param["name"] == "host")
    assert host["envvar"] == "HOST"
    assert host["default"] == ""
    assert first["context"] == []


def test_scoped_catalog_preserves_option_scopes_and_parser_metadata(runner, offline):
    result = catalog(runner, "controller", "describe")
    assert result["selected_path"] == ["controller", "describe"]
    assert [item["path"] for item in result["commands"]] == [["controller", "describe"]]
    assert [item["path"] for item in result["context"]] == [[], ["controller"]]
    connection = {param["name"]: param for param in result["context"][1]["parameters"]}
    assert connection["firmware"]["type"]["choices"] == ["any", "v0", "v1"]
    assert connection["baudrate"]["type"]["min"] == 1
    assert connection["timeout"]["default"] == 1.0
    assert connection["timeout"]["constraints"] == {"finite": True, "exclusive_minimum": 0}
    operation = {param["name"]: param for param in result["commands"][0]["parameters"]}
    assert operation["command"]["required"] is False
    assert operation["as_json"]["is_flag"] is True
    assert "port" not in operation
    assert result["commands"][0]["behavior"]["effect"] == "inspect"
    assert result["commands"][0]["kind"] == "command"
    assert result["context"][1]["kind"] == "group"
    assert result["commands"][0]["behavior"]["required_options"] == [{"path": ["controller"], "name": "port"}]


@pytest.mark.parametrize("path,protocols,workflows", [
    (("controller", "describe"), {"text", "envelope_v1"}, ["serial_controller"]),
    (("scan",), {"text", "scan_array"}, ["serial_controller"]),
    (("commands",), {"text", "envelope_v1"}, ["fpga_server"]),
    (("run",), {"text", "envelope_v1"}, ["fpga_server"]),
    (("schema",), {"text", "envelope_v1"}, []),
    (("version",), {"text"}, []),
    (("connect",), {"text"}, ["control_server"]),
    (("live",), {"text"}, ["control_server"]),
    (("log",), {"text"}, ["control_server"]),
    (("doctor",), {"text", "envelope_v1"}, ["control_server"]),
])
def test_focused_catalog_only_includes_relevant_protocols_and_workflows(runner, offline, path, protocols, workflows):
    result = catalog(runner, *path)
    assert set(result["protocols"]) == protocols
    assert [workflow["name"] for workflow in result["workflows"]] == workflows


def test_control_workflow_is_available_in_text_and_json(runner, offline):
    workflow, = catalog(runner, "log")["workflows"]
    assert workflow in catalog(runner)["workflows"]
    result = runner.invoke(cli, ["schema", "log"])
    assert result.exit_code == 0
    assert "ControlClient.list_devices()" in result.stdout
    assert "koheron docs controller --json" in result.stdout


def test_group_selection_includes_children_and_scan_describes_repeated_options(runner, offline):
    result = catalog(runner, "controller")
    assert {tuple(item["path"]) for item in result["commands"]} == {
        ("controller",), ("controller", "describe"), ("controller", "profile"),
    }
    scan = catalog(runner, "scan")["commands"][0]
    port = next(param for param in scan["parameters"] if param["name"] == "port")
    assert port["multiple"] is True
    assert scan["behavior"]["effective_defaults"]["baudrate"] == [115200, 460800]
    assert scan["behavior"]["protocol"] == "scan_array"
    assert {item["path"][0] for item in catalog(runner)["commands"] if item["path"]} == {
        "commands", "connect", "control", "controller", "devices", "docs", "doctor", "live", "log", "run", "scan",
        "schema", "upload", "version",
    }


def test_offline_controller_profiles_match_schema(runner, offline):
    schema = catalog(runner, "controller", "profile")
    entry = schema["commands"][0]
    assert entry["behavior"]["connection"] == entry["behavior"]["effect"] == "none"
    assert not entry["behavior"].get("required_options")

    def profile(*args):
        response = runner.invoke(cli, ["controller", "profile", *args, "--json"])
        validate_success(response, entry, schema["protocols"])
        document = json.loads(response.stdout)
        assert "device" not in document
        return document["result"]

    profiles = profile()["profiles"]
    products = "CTL20 CTL200 CTL300A CTL300E CTL300P DRV700 DRV800 HTC200 TEC200".split()
    assert profiles == [{"model": model, "firmware": version}
                        for model in products for version in ("v0", "v1")
                        if (model, version) != ("CTL300A", "v0")]
    for item in profiles:
        result = profile(item["model"], item["firmware"])
        assert result["model"] == item["model"] and result["firmware"] == item["firmware"]
        names = [c["command"] for c in result["commands"]]
        assert names and names == sorted(set(names))

    [info] = profile("CTL200", "v1", "rtset")["commands"]
    assert info["command"] == "rtset" and info["operations"] == ["get", "set"]
    assert (info["unit"], info["min"], info["max"]) == ("Ω", "rtmin", "rtmax")


@pytest.mark.parametrize("args,code", [
    (["profile", "CTL200"], "usage_error"),
    (["profile", "CTL300A", "v0"], "usage_error"),
    (["profile", "common", "v1"], "usage_error"),
    (["profile", "CTL200", "any"], "usage_error"),
    (["profile", "CTL200", "v0", "missing"], "unknown_command"),
    (["--port", "TEST", "profile"], "usage_error"),
])
def test_invalid_profile_is_offline(runner, offline, args, code):
    result = runner.invoke(cli, ["controller", "--json", *args])
    assert result.exit_code == 2 and result.stdout == ""
    assert json.loads(result.stderr)["error"]["code"] == code


def test_profile_text_is_offline(runner, offline):
    result = runner.invoke(cli, ["controller", "profile", "CTL200", "v0", "rtact"])
    assert result.exit_code == 0
    assert "CTL200 v0" in result.stdout and "rtact (R, format f) [Ω]" in result.stdout


def test_scan_json_error_matches_declared_schema(runner, offline):
    protocol = catalog(runner, "scan")["protocols"]["scan_array"]
    result = runner.invoke(cli, ["scan", "--timeout", "0", "--json"])

    assert result.exit_code == protocol["error_exit_codes"]["usage_error"]
    assert result.stdout == ""
    Draft202012Validator(protocol["error_schema"]).validate(json.loads(result.stderr))


@pytest.mark.parametrize("path", [("missing",), ("controller", "missing"), ("devices", "get")])
def test_unknown_paths_have_structured_errors_without_connection(runner, offline, path):
    result = runner.invoke(cli, ["schema", *path, "--json"])
    assert result.exit_code == 2
    assert result.stdout == ""
    assert json.loads(result.stderr)["error"]["code"] == "usage_error"
    assert "Available:" in result.stderr


def test_introspection_does_not_execute_callbacks_or_dynamic_defaults(runner, offline, monkeypatch):
    def unexpected(*args, **kwargs):
        raise AssertionError("Introspection executed a callback or default")

    @click.command()
    @click.option("--token", hidden=True, default="secret-default")
    @click.option("--server")
    @click.option("--computed", default=unexpected, callback=unexpected)
    def future(**kwargs):
        unexpected()

    monkeypatch.setitem(cli.commands, "future", future)
    scoped = catalog(runner, "future")
    assert scoped["workflows"] == []
    result = scoped["commands"][0]
    computed = next(param for param in result["parameters"] if param["name"] == "computed")
    assert computed["default"] is None
    assert computed["default_is_dynamic"] is True
    assert result["behavior"]["connection"] == "unknown"
    assert result["behavior"]["effect"] == "unknown"
    assert "secret-default" not in json.dumps(result)
    assert not any(param["name"] == "token" for param in result["parameters"])
    human = runner.invoke(cli, ["schema", "future"])
    assert human.exit_code == 0, human.output
    assert "dynamic (not evaluated)" in human.stdout
    assert "secret-default" not in human.stdout


def test_schema_respects_click_command_visibility(runner, offline, monkeypatch):
    unlisted = click.Command("unlisted", hidden=True)
    monkeypatch.setitem(cli.commands, "unlisted", unlisted)
    assert ["unlisted"] not in [item["path"] for item in catalog(runner)["commands"]]
    assert runner.invoke(cli, ["schema", "unlisted", "--json"]).exit_code == 2


@pytest.mark.parametrize("args", [[], ["controller", "describe"], ["--help"]])
def test_human_catalog_and_help_are_available_offline(runner, offline, args):
    result = runner.invoke(cli, ["schema", *args])
    assert result.exit_code == 0, result.output
    assert "offline" in result.stdout.lower()
    if args == ["controller", "describe"]:
        assert "--port" in result.stdout
        assert "connection options precede" in result.stdout
        assert "--port: text; required" in result.stdout
        assert "default: 115200; min: 1" in result.stdout
        assert "choices: any, v0, v1" in result.stdout
        assert "koheron controller --port '${PORT}'" in result.stdout
        assert "Python" in result.stdout
        assert "(optional write)" not in result.stdout
        assert "devices → commands" not in result.stdout
    elif not args:
        assert "devices lists drivers on that host" in result.stdout


def test_declared_schemas_are_valid_and_error_codes_match_runtime(runner, offline):
    result = catalog(runner)
    assert result["protocols"]["envelope_v1"]["error_exit_codes"] == ERROR_EXIT_CODES
    for protocol in result["protocols"].values():
        for name in ("success_schema", "error_schema"):
            if protocol[name] is not None:
                Draft202012Validator.check_schema(protocol[name])
    for entry in result["commands"]:
        if "result_schema" in entry["behavior"]:
            Draft202012Validator.check_schema(entry["behavior"]["result_schema"])


@pytest.mark.parametrize("path,args,option", [
    (("controller", "describe"), [], "--port"),
    (("devices",), [], "--host"),
    (("commands",), [], "--host"),
    (("run",), [], "--host"),
    (("upload",), ["archive.zip"], "--host"),
])
def test_required_options_resolve_to_parser_metadata_and_runtime_checks(
    runner, offline, monkeypatch, tmp_path, path, args, option,
):
    monkeypatch.delenv("HOST", raising=False)
    result = catalog(runner, *path)
    entries = {tuple(entry["path"]): entry for entry in [*result["context"], *result["commands"]]}
    requirement, = entries[path]["behavior"]["required_options"]
    parameter = next(param for param in entries[tuple(requirement["path"])]["parameters"]
                     if param["name"] == requirement["name"])
    assert option in parameter["opts"]
    if option == "--host":
        assert parameter["envvar"] == "HOST"
    if path == ("upload",):
        archive = tmp_path / "archive.zip"
        archive.write_bytes(b"test")
        args = [str(archive)]
    response = runner.invoke(cli, [*path, *args, "--json"])
    assert response.exit_code == 2, response.output
    assert response.stdout == ""
    error = json.loads(response.stderr)["error"]
    assert error["code"] == "usage_error"
    assert option in error["message"]


def test_ethernet_discovery_help_identifies_drivers_within_one_host(runner, offline):
    devices = runner.invoke(cli, ["devices", "--help"])
    assert devices.exit_code == 0
    assert "driver classes in one running FPGA instrument" in devices.stdout
    commands = runner.invoke(cli, ["commands", "--help"])
    assert commands.exit_code == 0
    assert "Driver class name from 'devices'" in commands.stdout


@pytest.fixture
def hardware(monkeypatch):
    uart = QuerySerial({"IDN?": "Koheron,CTL200,12345,V0.19", "version": "V0.19", "lason": "0", "err": "0"})

    def connect(*args, **kwargs):
        return KoheronController(transport=uart.transport, **kwargs)

    monkeypatch.setattr("koheron.controller_cli.KoheronController", connect)
    monkeypatch.setattr("koheron.serial_cli._discover", lambda *args: [
        Controller("TEST", "CTL200", "12345", "V0.19", 115200),
    ])

    class Client:
        devices_idx = {"Acquisition": 2}
        commands = [{"class": "Acquisition", "id": 2, "functions": [
            {"name": "read", "id": 1, "args": [], "ret_type": "float"},
        ]}]

        def __init__(self, **kwargs):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

    monkeypatch.setattr("koheron.koheron.KoheronClient", Client)
    monkeypatch.setattr("koheron.koheron.run_instrument", lambda *args, **kwargs: object())
    monkeypatch.setattr("koheron.koheron.upload_instrument", lambda *args, **kwargs: None)
    return uart


def validate_success(result, entry, protocols):
    assert result.exit_code == 0, result.output
    assert result.stderr == ""
    document = json.loads(result.stdout)
    protocol = protocols[entry["behavior"]["protocol"]]
    Draft202012Validator(protocol["success_schema"]).validate(document)
    if "result_schema" in entry["behavior"]:
        Draft202012Validator(entry["behavior"]["result_schema"]).validate(document["result"])


@patch("koheron.controller.ipc.WebSocketIpcClient", autospec=True)
def test_workflow_examples_execute_and_match_advertised_output_schemas(ipc, runner, hardware):
    ipc.return_value.invoke.return_value = {"activeDevices": [{"serial": "12345"}], "inactiveDevices": []}
    result = catalog(runner)
    entries = {tuple(entry["path"]): entry for entry in result["commands"]}
    values = {"PORT": "TEST", "BAUDRATE": "115200", "SERIAL": "12345",
              "SERVER": "lab:3000", "HOST": "fpga.example", "DEVICE": "Acquisition"}
    for workflow in result["workflows"]:
        for step in workflow["steps"]:
            assert entries[tuple(step["command"])]["behavior"]["effect"] in {"none", "probe", "inspect"}
            args = [values[arg[2:-1]] if arg.startswith("${") else arg for arg in step["argv"][1:]]
            if step["command"] == ["scan"]:
                assert args[args.index("--port") + 1] == "TEST"
            response = runner.invoke(cli, args)
            validate_success(response, entries[tuple(step["command"])], result["protocols"])
            if step["command"] == ["doctor"]:
                assert args[args.index("--server") + 1] == "lab:3000"
                assert json.loads(response.stdout)["result"]["checks"][-1]["status"] == "ok"
    ipc.return_value.invoke.assert_called_with("devices:list-all")
    assert hardware.sent_lines.count("lason 0") == 0
    assert "lason 1" not in hardware.sent_lines


@pytest.mark.parametrize("command", ["run", "upload", "schema"])
def test_other_json_commands_match_declared_schemas(runner, hardware, tmp_path, command):
    result = catalog(runner)
    entry = next(item for item in result["commands"] if item["path"] == [command])
    if command == "schema":
        args = ["schema", "--json"]
    elif command == "upload":
        archive = tmp_path / "demo.zip"
        archive.write_bytes(b"test")
        args = ["--host", "fpga.example", "upload", str(archive), "--json"]
    else:
        args = ["--host", "fpga.example", "run", "demo", "--json"]
    validate_success(runner.invoke(cli, args), entry, result["protocols"])


def test_commands_schema_accepts_unnamed_arguments_and_optional_return_types(runner, monkeypatch):
    class Client:
        devices_idx = {"Control": 2}
        commands = [{"class": "Control", "id": 2, "functions": [
            {"name": "reset", "id": 1, "args": [{"type": "uint32_t"}], "ret_type": None},
            {"name": "start", "id": 2, "args": []},
        ]}]

        def __init__(self, host, unixsock, timeout):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

    monkeypatch.setattr("koheron.koheron.KoheronClient", Client)
    advertised = catalog(runner, "commands")
    response = runner.invoke(cli, ["--host", "fpga.example", "commands", "--json"])

    validate_success(response, advertised["commands"][0], advertised["protocols"])


@pytest.mark.parametrize("args,exit_code,code", [
    (["schema", "missing", "--json"], 2, "usage_error"),
    (["controller", "--port", "TEST", "describe", "missing", "--json"], 2, "unknown_command"),
    (["controller", "--port", "TEST", "--expect-serial", "wrong", "describe", "--json"], 1, "identity_mismatch"),
])
def test_error_contract_matches_actual_failures(runner, hardware, args, exit_code, code):
    advertised = catalog(runner)
    result = runner.invoke(cli, args)
    assert result.exit_code == exit_code
    assert result.stdout == ""
    document = json.loads(result.stderr)
    protocol = advertised["protocols"]["envelope_v1"]
    Draft202012Validator(protocol["error_schema"]).validate(document)
    assert protocol["error_exit_codes"][code] == exit_code
    assert document["error"]["code"] == code


def test_schema_does_not_start_repl_even_in_terminal(runner, offline, monkeypatch):
    module = importlib.import_module("koheron.cli")
    terminal = SimpleNamespace(isatty=lambda: True)
    monkeypatch.setattr(module, "sys", SimpleNamespace(stdin=terminal, stdout=terminal))
    assert catalog(runner, "schema")["commands"][0]["behavior"]["connection"] == "none"


@pytest.mark.parametrize("topic", ["quickstart", "controller", "ethernet", "live"])
def test_docs_are_offline_and_match_schema(runner, offline, topic):
    advertised = catalog(runner, "docs")
    response = runner.invoke(cli, ["docs", topic, "--json"])
    validate_success(response, advertised["commands"][0], advertised["protocols"])
    guide = json.loads(response.stdout)["result"]
    assert guide["topic"] == topic and topic in guide["available_topics"]
    human = runner.invoke(cli, ["docs", topic])
    assert human.exit_code == 0
    assert human.stdout == f"{guide['title']}\n\n{guide['text']}\n"


def controller_example(runner, snippet):
    result = runner.invoke(cli, ["docs", "controller", "--json"])
    guide = json.loads(result.stdout)["result"]["text"]
    return next(block for block in guide.split("\n\n") if block.startswith("from koheron") and snippet in block)


def test_controller_profile_example_is_offline(runner, offline):
    scope = {}
    exec(controller_example(runner, "load_api_for_firmware"), scope)
    info = scope["info"]
    assert info.readable and info.writable
    assert (info.unit, info.min, info.max) == ("Ω", "rtmin", "rtmax")


@pytest.mark.parametrize("connection", ["KoheronController(", "KoheronController.connect("])
@pytest.mark.parametrize("serial", ["12345", "12346"])
def test_controller_doc_examples_read_thermistor(runner, monkeypatch, connection, serial):
    wire = QuerySerial({"IDN?": f"Koheron,CTL200,{serial},V0.19", "version": "V0.19", "rtact": "9950.5"})

    def serial_port(port, *, baudrate, timeout):
        assert (port, baudrate) == ("/dev/ttyUSB0", 460800)
        return wire

    def control(serial_number, *, host, timeout, strict_discovery):
        assert (serial_number, host, strict_discovery) == ("12345", "localhost:3000", True)
        return wire.transport

    monkeypatch.setattr("serial.Serial", serial_port)
    monkeypatch.setattr("koheron.controller.firmware.ControlServerTransport", control)
    code = controller_example(runner, connection)
    if connection == "KoheronController(" or serial == "12345":
        exec(code, {})
        assert wire.sent_lines == ["IDN?", "version", "rtact"]
    else:
        with pytest.raises(DeviceIdentityError):
            exec(code, {})
        assert "rtact" not in wire.sent_lines
    assert wire.closed


def test_doctor_report_matches_schema(runner, offline, monkeypatch):
    monkeypatch.setattr("serial.tools.list_ports.comports", lambda: [])
    schema = catalog(runner, "doctor")
    result = runner.invoke(cli, ["doctor", "--json"])
    validate_success(result, schema["commands"][0], schema["protocols"])
