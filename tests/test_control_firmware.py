import json

import pytest
from test_ipc import FakeSocket, make_client

from koheron.controller import ControlClient


class FirmwareSocket(FakeSocket):
    def __init__(self, *, error=None, status="completed", broken_start=False):
        super().__init__()
        self.body = ""
        self.start_error = None
        self.cancel_status = "cancelled"
        self.session_cancellation = True
        self.active_id = 7
        self.error, self.status, self.broken_start = error, status, broken_start

    def send(self, text):
        request = json.loads(text)
        self.sent.append(request)
        route, data = request["cmdName"], request.get("data")
        response = {"ok": True}
        if route == "firmware:begin-file":
            response = {"fileId": "opaque-file"}
        elif route == "firmware:append-file":
            assert data["offset"] == len(self.body)
            assert len(data["content"]) <= 12288
            self.body += data["content"]
        elif route == "firmware:finish-file":
            response = {"error": self.error, "compatibleDevices": [{"serial": "10002"}]}
        elif route == "firmware:prepare-upload":
            response = {"serial": "10002", "com": "/dev/pts/1", "filePath": "opaque-file"}
        elif route in ("firmware:start-upload", "firmware:upload-state"):
            state = {
                "id": self.active_id,
                "status": self.status,
                "progress": {"stage": "Done", "progress": 100, "errors": [], "done": self.status == "completed"},
            }
            if route == "firmware:start-upload":
                if self.broken_start:
                    raise OSError("connection lost after start")
                response = self.start_error or {"session": state}
                if self.session_cancellation:
                    response["sessionCancellation"] = True
            else:
                response = state
        elif route == "firmware:cancel-upload-session":
            assert data == {"sessionId": self.active_id, "fileId": "opaque-file"}
            self.status = self.cancel_status
            response = {"ok": self.status == "cancelled"}
        self.messages.put(json.dumps({"requestId": request["requestId"], "data": response}))


def image(tmp_path, size=30000, *, newline="\n"):
    path = tmp_path / "CTL300Pv1.2.hex"
    path.write_bytes((":" + "A" * size + newline).encode("ascii"))
    return path


@pytest.mark.parametrize("newline", ["\n", "\r\n"], ids=["lf", "crlf"])
def test_upload_transfers_chunks_and_waits_for_server_verification(monkeypatch, tmp_path, newline):
    socket = FirmwareSocket()
    ipc, _ = make_client(monkeypatch, socket)
    progress = []
    firmware = image(tmp_path, newline=newline)
    try:
        with ControlClient(ipc) as control, control.prepare_firmware(firmware, "10002") as upload:
            assert upload.upload(progress=progress.append)["status"] == "completed"
        assert socket.body == firmware.read_bytes().decode("ascii")
        routes = [m["cmdName"] for m in socket.sent]
        assert routes.count("firmware:append-file") == 3
        assert routes.count("firmware:start-upload") == 1
        assert routes[-1] == "firmware:discard-file"
        assert progress[-1]["done"] is True
    finally:
        ipc.close()


@pytest.mark.parametrize("error", ["Invalid Signature", "No Signature", "Wrong product"])
def test_rejected_file_never_starts_upload(monkeypatch, tmp_path, error):
    socket = FirmwareSocket(error=error)
    ipc, _ = make_client(monkeypatch, socket)
    try:
        with ControlClient(ipc) as control, pytest.raises(RuntimeError, match=error):
            control.prepare_firmware(image(tmp_path), "10002")
        assert not any(m["cmdName"] == "firmware:start-upload" for m in socket.sent)
        assert socket.sent[-1]["cmdName"] == "firmware:discard-file"
    finally:
        ipc.close()


def test_timeout_cancels_and_discards_without_restarting(monkeypatch, tmp_path):
    socket = FirmwareSocket(status="uploading")
    ipc, _ = make_client(monkeypatch, socket)
    try:
        with ControlClient(ipc) as control:
            with pytest.raises(TimeoutError), control.prepare_firmware(image(tmp_path), "10002") as upload:
                upload.upload(timeout=0.01)
        routes = [m["cmdName"] for m in socket.sent]
        assert routes.count("firmware:start-upload") == 1
        assert routes.count("firmware:cancel-upload-session") == 1
        assert "firmware:cancel-upload" not in routes
        assert routes[-1] == "firmware:discard-file"
    finally:
        ipc.close()


def test_uncertain_start_is_never_replayed(monkeypatch, tmp_path):
    socket = FirmwareSocket(broken_start=True)
    ipc, _ = make_client(monkeypatch, socket)
    try:
        with (
            pytest.raises(RuntimeError, match="outcome is unknown"),
            ControlClient(ipc) as control,
            control.prepare_firmware(image(tmp_path), "10002") as upload,
        ):
            with pytest.raises(OSError):
                upload.upload()
            with pytest.raises(RuntimeError, match="already"):
                upload.upload()
        assert sum(m["cmdName"] == "firmware:start-upload" for m in socket.sent) == 1
    finally:
        ipc.close()


@pytest.mark.parametrize("reply", [{"error": "port mismatch"}, {"ok": False, "error": "port mismatch"}])
def test_rejected_start_releases_staging_slot(monkeypatch, tmp_path, reply):
    socket = FirmwareSocket()
    socket.start_error = reply
    ipc, _ = make_client(monkeypatch, socket)
    with ControlClient(ipc) as control, control.prepare_firmware(image(tmp_path), "10002") as upload:
        with pytest.raises(RuntimeError, match="port mismatch"):
            upload.upload()
        with pytest.raises(RuntimeError, match="already"):
            upload.upload()
    assert [m["cmdName"] for m in socket.sent][-2:] == ["firmware:start-upload", "firmware:discard-file"]


def test_replaced_session_is_never_cancelled(monkeypatch, tmp_path):
    socket = FirmwareSocket(status="uploading")
    ipc, _ = make_client(monkeypatch, socket)
    with ControlClient(ipc) as control, pytest.raises(RuntimeError, match="session changed"):
        with control.prepare_firmware(image(tmp_path), "10002") as upload:
            upload.upload(progress=lambda _: setattr(socket, "active_id", 8))
    assert not any("cancel" in m["cmdName"] for m in socket.sent)
    assert socket.sent[-1]["cmdName"] == "firmware:discard-file"


def test_legacy_control_never_receives_global_cancel(monkeypatch, tmp_path):
    socket = FirmwareSocket(status="uploading")
    socket.session_cancellation = False
    ipc, _ = make_client(monkeypatch, socket)
    with ControlClient(ipc) as control:
        upload = control.prepare_firmware(image(tmp_path), "10002")
        with pytest.raises(TimeoutError):
            upload.upload(timeout=0.01)
        with pytest.raises(RuntimeError, match="inspect"):
            upload.close()
        assert not any("cancel" in m["cmdName"] or "discard" in m["cmdName"] for m in socket.sent)
        socket.status = "completed"
        upload.close()
        assert socket.sent[-1]["cmdName"] == "firmware:discard-file"


def test_completion_racing_cancellation_still_releases_file(monkeypatch, tmp_path):
    socket = FirmwareSocket(status="uploading")
    socket.cancel_status = "completed"
    ipc, _ = make_client(monkeypatch, socket)
    with ControlClient(ipc) as control, control.prepare_firmware(image(tmp_path), "10002") as upload:
        with pytest.raises(TimeoutError):
            upload.upload(timeout=0.01)
    assert upload.session["status"] == "completed"
    assert socket.sent[-1]["cmdName"] == "firmware:discard-file"
