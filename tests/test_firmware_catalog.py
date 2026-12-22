"""Cross-check SDK profiles when a generated V1 firmware catalog is available."""
import os
from pathlib import Path

import pytest
import yaml

from koheron.controller.api import load_api_for_firmware, packaged_profiles

PRODUCTS = {model for model, version in packaged_profiles() if version == "v1"}
# These commands use identity, discovery, status or binary transfer protocols.
PROTOCOL_COMMANDS = {"IDN?", "errlist", "fmt%", "fmtlist", "fmtseq", "logerr", "memr", "memw", "stmsk"}
READ_ONLY = {"bdid", "model", "muxon", "userdata", "usrmode"}


@pytest.mark.parametrize("model", sorted(PRODUCTS))
def test_offline_v1_metadata(model):
    api = load_api_for_firmware(model, "v1")
    assert api.get_command("version").default is None
    assert api.get_command("tms").unit == "ms"
    for name in READ_ONLY:
        assert api.get_command(name).type == "R"
    for name, fmt in {"model": "s", "serial": "u", "tboard": "f", "version": "s", "userdata": "s",
                      "tms": "Q", "save": "x", "regs": "x", "ecrc": "x", "profiler": "s"}.items():
        assert api.get_command(name).format == fmt
    if model in {"CTL300A", "CTL300P"}:
        assert api.get_command("pfet").unit == "mW"


def _commands(root, name):
    path = root / name / "api.generated.yml"
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    return {entry["command"]: entry for entry in data["commands"] if not entry["hidden"]}


def test_generated_firmware_catalog():
    if "KOHERON_FIRMWARE_CATALOG" not in os.environ:
        pytest.skip("Set KOHERON_FIRMWARE_CATALOG to the generated V1 API directory")
    root = Path(os.environ["KOHERON_FIRMWARE_CATALOG"])
    assert {p.parent.name for p in root.glob("*/api.generated.yml")} == PRODUCTS | {"common"}
    common = _commands(root, "common")
    for model in sorted(PRODUCTS):
        fw = common | _commands(root, model)
        api = load_api_for_firmware(model, "v1")
        assert set(api.commands()) == set(fw) - PROTOCOL_COMMANDS, model
        for name in api.commands():
            info = api.get_command(name)
            entry = fw[name]
            access = "R" if name in READ_ONLY or entry["write_mode"] == "Expert write" else entry["type"]
            assert (info.type, info.format, info.unit) == (access, entry["format"], entry["unit"]), (model, name)
            assert ("sequencer" in info.flags) == ("CFLAG_SEQ_SCALAR" in entry["flags"]), (model, name)
            for key in ("min", "max"):
                if entry[key] is not None:
                    assert str(getattr(info, key)) == str(entry[key]), (model, name, key)
            cases = entry.get("schema", {}).get("cases", [])
            writes = [case for case in cases if case["access"].endswith("-write")]
            if writes:
                lengths = {len(case["request"]) for case in writes}
                assert info.accepts_pair == (2 in lengths), (model, name)
                assert ("optional_pair" in info.flags) == (lengths == {1, 2}), (model, name)
