import base64
import binascii
import struct

import pytest
from serial_support import QuerySerial

from koheron.controller import (
    ControlServerTransport,
    KoheronController,
    PySerialTransport,
    TransportError,
    TransportTimeoutError,
)


class MockSerial:
    def __init__(self, replies):
        self.replies = bytearray(b"".join(replies))
        self.written = []
        self.reset_count = 0
        self.closed = False
        self.empty_reads = 0
        self.reply_on_write = []

    def reset_input_buffer(self):
        self.reset_count += 1

    def write(self, data):
        self.written.append(data)
        if self.reply_on_write:
            self.replies.extend(self.reply_on_write.pop(0))

    def flush(self):
        pass

    def read(self, size=1):
        if self.replies:
            data = self.replies[:size]
            del self.replies[:size]
            return bytes(data)
        self.empty_reads += 1
        return b""

    def close(self):
        self.closed = True


class MockIpc:
    def __init__(self, replies=(), error=None):
        self.replies = list(replies)
        self.error = error
        self.calls = []
        self.events = []
        self.closed = False

    def invoke(self, command, data=None):
        self.calls.append((command, data))
        if self.error is not None:
            raise self.error
        return self.replies.pop(0) if self.replies else None

    def send(self, command, data=None):
        self.events.append((command, data))

    def close(self):
        self.closed = True


def test_serial_transport_writes_and_reads_crc_checked_memory_pages():
    page = 2
    payload = bytes(range(32))
    stored_crc = binascii.crc_hqx(payload, 0xFFFF).to_bytes(2, "little")
    write_response = bytes((4, 0, page)) + stored_crc
    read_body = bytes((0, page)) + payload
    read_response = bytes((36,)) + read_body + binascii.crc_hqx(read_body, 0xFFFF).to_bytes(2, "little")
    serial = MockSerial([write_response, read_response])
    transport = PySerialTransport("unused", serial_instance=serial)

    transport.write_memory_page(page, payload)
    assert transport.read_memory_page(page) == payload

    request = bytes((page,)) + payload
    expected_crc = binascii.crc_hqx(request, 0xFFFF).to_bytes(2, "little")
    assert serial.written == [b"memw 2 " + payload + expected_crc, b"memr 2\r"]


def test_serial_transport_rejects_memory_write_stored_crc_mismatch():
    payload = bytes(32)
    serial = MockSerial([bytes((4, 0, 2, 0, 0))])
    transport = PySerialTransport("unused", serial_instance=serial)

    with pytest.raises(TransportError, match="Memory write failed"):
        transport.write_memory_page(2, payload)


def test_control_server_transport_routes_request_and_unwraps_value():
    ipc = MockIpc(
        [
            None,
            {"activeDevices": [{"serial": "10001"}], "inactiveDevices": []},
            None,
            "24.5",
        ]
    )
    transport = ControlServerTransport("SN10001", ipc=ipc, timeout=0.1)

    assert transport.query("rtact") == "24.5"
    assert ipc.calls == [
        ("ws:client-id", {"windowKind": "deviceManager"}),
        ("devices:list-all", None),
        ("ws:client-id", {"boardSerialNumber": "10001"}),
        ("serial-port:read-command", {"boardSerialNumber": "10001", "command": "rtact"}),
    ]


def test_control_server_transport_rejects_empty_command_response():
    transport = object.__new__(ControlServerTransport)
    transport._ipc = MockIpc([{}])
    transport._serial_number = "10001"

    with pytest.raises(TransportError, match="serial port may be closed"):
        transport.query("rtact")


@pytest.mark.parametrize("method,command,echo,prefix", [
    ("query_binary_delta", "%", b"", "<B"),
    ("query_binary_delta", "%", b"%\r\n", "<B"),
    ("query_binary_sized", "%", b"%\r\n", "<B"),
    ("query_binary_sized", "snapshot", b"snapshot\r\n", "<H"),
])
def test_control_server_transport_preserves_binary_frame(method, command, echo, prefix):
    payload = b"\x00\xffbinary\r\n>>"
    frame = echo + struct.pack(prefix, len(payload)) + payload

    ipc = MockIpc([{"reason": "full", "frame": base64.b64encode(frame).decode("ascii")}])
    transport = object.__new__(ControlServerTransport)
    transport._ipc = ipc
    transport._serial_number = "10001"
    assert getattr(transport, method)(command, 20) == payload
    assert ipc.calls[0][0] == "serial-port:read-binary-command"


@pytest.mark.parametrize("command,kind,size", [
    ("%", "u8-size-prefixed-raw", 20),
    ("%ABCD", "u8-size-prefixed-raw", 20),
    ("readblob", "u16le-size-prefixed", 300),
])
def test_control_binary_proxy_selects_matching_size_framing(command, kind, size):
    payload = (b"\x00\xff\r\n>>" + bytes(size))[:size]
    prefix = bytes([size]) if kind == "u8-size-prefixed-raw" else struct.pack("<H", size)
    frame = command.encode("ascii") + b"\r\n" + prefix + payload

    class BinaryProxy:
        def invoke(self, route, request):
            assert route == "serial-port:read-binary-command"
            if request["options"]["framing"]["kind"] != kind:
                return {"reason": "invalid-frame"}
            assert request["options"]["framing"]["maximumPayloadLength"] == size
            return {"reason": "full", "frame": base64.b64encode(frame).decode("ascii")}

    transport = object.__new__(ControlServerTransport)
    transport._ipc = BinaryProxy()
    transport._serial_number = "1001"
    assert transport.query_binary_sized(command, size) == payload


def test_control_server_transport_wraps_ipc_failure():
    transport = object.__new__(ControlServerTransport)
    transport._ipc = MockIpc(error=OSError("closed"))
    transport._serial_number = "10001"

    with pytest.raises(TransportError, match="serial-port:read-command"):
        transport.query("rtact")


def test_control_server_transport_closes_ipc_after_connection_failure():
    ipc = MockIpc(error=OSError("closed"))

    with pytest.raises(TransportError, match="Unable to connect"):
        ControlServerTransport("10001", ipc=ipc)

    assert ipc.closed


def test_control_server_transport_closes_ipc_client():
    ipc = MockIpc()
    transport = object.__new__(ControlServerTransport)
    transport._ipc = ipc

    transport.close()

    assert ipc.closed


def test_pyserial_transport_crlf_and_echo_prompt_handling():
    serial = MockSerial([b"rtact\r\n", b"\r\n24.0", b"\r\n>>"])
    transport = PySerialTransport("ignored", serial_instance=serial)
    assert serial.reset_count == 1
    assert transport.query("rtact") == "24.0"
    assert serial.written == [b"rtact\r\n"]
    assert serial.replies == bytearray()


def test_pyserial_transport_stops_at_prompt_without_timeout_read():
    serial = MockSerial([b"rtact\r\n", b"\r\n10999.972", b"\r\n>>"])
    transport = PySerialTransport("ignored", serial_instance=serial)
    assert transport.query("rtact") == "10999.972"
    assert serial.empty_reads == 0


def test_pyserial_transport_multiline_reply():
    serial = MockSerial([b"status\r\nfirst line\r\n", b"second line", b"\r\n>>"])
    transport = PySerialTransport("ignored", serial_instance=serial)
    assert transport.query("status") == "first line\nsecond line"
    assert serial.replies == bytearray()


@pytest.mark.parametrize("description", ["Laser Temperature [°C]", "Laser Thermistor [Ω]"])
def test_serial_text_reply_preserves_utf8_units(description):
    reply = f"help tact\r\n{description}\r\n>>".encode("utf-8")
    serial = MockSerial([reply])
    transport = PySerialTransport("ignored", serial_instance=serial)

    assert transport.query("help tact") == description
    assert serial.written == [b"help tact\r\n"]
    assert serial.replies == bytearray()


@pytest.mark.parametrize("reply", ["Laser Temperature [°C]", "Laser Temperature [°C]".encode("utf-8")])
def test_controller_native_help_preserves_utf8_units(reply):
    uart = QuerySerial({
        "IDN?": "Koheron,CTL300E,10003,V1.0-rc59",
        "version": "V1.0-rc59",
        "help": "tact r f",
        "errlist": "ERROR",
        "help tact": reply,
    })
    controller = KoheronController(transport=uart.transport, model="CTL300E", firmware="v1")

    assert controller.command("help", "tact") == "Laser Temperature [°C]"
    assert uart.sent_lines[-1] == "help tact"


def test_serial_text_reply_replaces_invalid_utf8_without_losing_framing():
    serial = MockSerial([b"help tact\r\nLaser Temperature [\xc2\xb0C] \xff\r\n>>"])
    transport = PySerialTransport("ignored", serial_instance=serial)

    assert transport.query("help tact") == "Laser Temperature [°C] �"
    assert serial.replies == bytearray()


def test_timeout_raises_custom_exception():
    transport = PySerialTransport("ignored", serial_instance=MockSerial([]))
    with pytest.raises(TransportTimeoutError):
        transport.query("rtact")


def test_serial_reads_raw_v1_delta_frame_without_echo_or_prompt():
    payload = b"\x00" * 10
    serial = MockSerial([bytes([len(payload)]), payload])
    transport = PySerialTransport("ignored", serial_instance=serial)
    assert transport.query_binary_delta("%", 20) == payload
    assert serial.written == [b"%\r\n"]


def test_exact_binary_reads_prompt_like_payload():
    payload = b"\r\n>>ABCDEF"
    serial = MockSerial([b"%\r\n", struct.pack("<H", len(payload)), payload, b"\r\n>>"])
    transport = PySerialTransport("ignored", serial_instance=serial)
    assert transport.query_binary_sized("%", len(payload)) == payload


@pytest.mark.parametrize("reply", [
    b"wrong\r\n\x0a\x00xxxxxxxxxx\r\n>>",
    b"%\r\n\x0a\x00x",
    b"%\r\n\x0a\x00xxxxxxxxxxBAD!",
])
def test_exact_binary_rejects_bad_echo_truncation_or_prompt(reply):
    serial = MockSerial([reply])
    transport = PySerialTransport("ignored", serial_instance=serial)
    with pytest.raises((TransportError, TransportTimeoutError)):
        transport.query_binary_sized("%", 20)
    assert serial.reset_count == 1
    assert transport._desynchronized


def test_sized_binary_rejects_invalid_size_and_resets():
    serial = MockSerial([b"%\r\n\x09\x00payload\r\n>>"])
    transport = PySerialTransport("ignored", serial_instance=serial)
    with pytest.raises(TransportError, match="payload length"):
        transport.query_binary_sized("%", 20)
    assert serial.reset_count == 1
    assert transport._desynchronized
    transport._recover_if_needed()
    assert serial.reset_count == 2
    assert not transport._desynchronized


def test_next_query_recovers_late_bytes_before_writing():
    serial = MockSerial([b"%\r\n\x09\x00late bytes"])
    transport = PySerialTransport("ignored", serial_instance=serial)
    with pytest.raises(TransportError):
        transport.query_binary_sized("%", 20)
    serial.replies.extend(b" arriving later")
    serial.reply_on_write.append(b"rtact\r\n24.0\r\n>>")
    assert transport.query("rtact") == "24.0"
    assert serial.reset_count == 2


@pytest.mark.parametrize("method,command,echo,prefix", [
    ("query_binary_sized", "snapshot", b"snapshot\r\n", "<H"),
    ("query_binary_delta", "%", b"", "<B"),
])
@pytest.mark.parametrize("size,payload", [(10, b""), (21, bytes(21)), (10, bytes(11))])
def test_control_rejects_truncated_oversized_and_mismatched_frames(method, command, echo, prefix, size, payload):
    frame = echo + struct.pack(prefix, size) + payload
    transport = object.__new__(ControlServerTransport)
    transport._ipc = MockIpc([{"reason": "full", "frame": base64.b64encode(frame).decode("ascii")}])
    transport._serial_number = "10001"
    with pytest.raises(TransportError):
        getattr(transport, method)(command, 20)


def test_serial_delta_rejects_oversized_payload_before_reading_body():
    serial = MockSerial([bytes([21]), bytes(21)])
    transport = PySerialTransport("test", serial_instance=serial)
    with pytest.raises(TransportError, match="payload length"):
        transport.query_binary_delta("%", 20)
    assert len(serial.replies) == 21


@pytest.mark.parametrize("prefix", [
    b"", b">>", b"boot\xffjunkrtact\r\n\r\n>>",
    b"version\r\nstale\r\n>>",
])
def test_serial_matches_echo_after_boot_noise_and_stale_replies(prefix):
    serial = MockSerial([prefix + b"rtact\r\n4.99137\r\n>>"])
    transport = PySerialTransport("unused", serial_instance=serial)
    assert transport.query("rtact") == "4.99137"
    assert serial.written == [b"rtact\r\n"]
    assert serial.reset_count == 1  # No per-command buffer clearing.


@pytest.mark.parametrize("boot_noise", [b"\xfb\x00", b"\xfe\x00"])
@pytest.mark.parametrize("prompt", [b"", b">>"])
def test_ctl200_write_accepts_nul_terminated_boot_noise_without_replay(boot_noise, prompt):
    serial = MockSerial([])
    serial.reply_on_write = [
        b"IDN?\r\nKoheron,CTL200-2-B-400,10014,V0.21\r\n>>",
        b"version\r\nV0.21\r\n>>",
        boot_noise + prompt + b"tprot 0\r\n0\r\n>>",
        b"lason\r\n0\r\n>>",
    ]
    transport = PySerialTransport("unused", serial_instance=serial)
    with KoheronController(transport=transport, firmware="v0", model="CTL200") as ctl:
        assert ctl.set_tprot(0) == 0
        assert ctl.lason() == 0
    assert serial.written == [b"IDN?\r\n", b"version\r\n", b"tprot 0\r\n", b"lason\r\n"]
    assert serial.reset_count == 1
    assert serial.empty_reads == 0
    assert serial.replies == bytearray()


@pytest.mark.parametrize("prefix", [b"other_", b"boot message: "])
def test_serial_still_rejects_command_echo_embedded_in_printable_text(prefix):
    serial = MockSerial([prefix + b"tprot 0\r\n0\r\n>>"])
    transport = PySerialTransport("unused", serial_instance=serial)
    with pytest.raises(TransportTimeoutError):
        transport.query("tprot 0")
    assert serial.written == [b"tprot 0\r\n"]


def test_serial_rejects_reply_without_matching_echo():
    serial = MockSerial([b"version\r\nstale\r\n>>"])
    transport = PySerialTransport("unused", serial_instance=serial)
    with pytest.raises(TransportTimeoutError):
        transport.query("rtact")
    assert serial.written == [b"rtact\r\n"]


@pytest.mark.parametrize("binary", [False, True])
def test_ascii_timeout_drains_late_reply_before_next_transaction(binary):
    serial = MockSerial([b"rtact\r\npartial"])
    transport = PySerialTransport("unused", serial_instance=serial)
    query = transport.query_binary if binary else transport.query
    with pytest.raises(TransportTimeoutError):
        query("rtact")
    serial.replies.extend(b"late\r\n>>")
    serial.reply_on_write = [b"rtact\r\n24.0\r\n>>"]
    assert query("rtact") == (b"24.0" if binary else "24.0")
    assert serial.written == [b"rtact\r\n", b"rtact\r\n"]
    assert serial.reset_count == 2


def test_serial_send_no_reply_discards_reset_bytes_before_next_query():
    serial = MockSerial([])
    serial.reply_on_write = [b"reset\r\nbooting", b"version\r\n0.21\r\n>>"]
    transport = PySerialTransport("ignored", serial_instance=serial)

    transport.send_no_reply("reset")
    assert serial.written == [b"reset\r\n"]
    assert transport.query("version") == "0.21"
    assert serial.written == [b"reset\r\n", b"version\r\n"]
    assert serial.reset_count == 2


def test_serial_send_no_reply_does_not_change_normal_query_timeout():
    serial = MockSerial([])
    transport = PySerialTransport("ignored", serial_instance=serial)
    transport.send_no_reply("reset")
    with pytest.raises(TransportTimeoutError):
        transport.query("version")
    assert serial.written == [b"reset\r\n", b"version\r\n"]


@pytest.mark.parametrize("command,reply,expected", [
    ("version", "0.21", "0.21"),
    ("model", "CTL200-0-B-600", "CTL200-0-B-600"),
    ("serial", "10008", "10008"),
    ("tecon", "1", 1),
])
def test_ctl200_observation_recovers_after_power_cycle_timeout(command, reply, expected):
    serial = MockSerial([])
    serial.reply_on_write = [
        b"IDN?\r\nKoheron,CTL200-0-B-600,10008,0.21\r\n>>",
        b"version\r\n0.21\r\n>>",
        b"",  # The board is not yet answering after a power cycle.
        f"{command}\r\n{reply}\r\n>>".encode(),
    ]
    transport = PySerialTransport("unused", serial_instance=serial)
    with KoheronController(transport=transport, firmware="v0", model="CTL200") as ctl:
        assert getattr(ctl, command)() == expected
    assert serial.written[-2:] == [f"{command}\r\n".encode()] * 2
    assert serial.reset_count == 2  # Initialization and timeout recovery.


@pytest.mark.parametrize("command,args", [
    ("model", ("save", "CTL200-0-B-600")),
    ("serial", ("save", "10008")),
    ("tecon", ("1",)),
])
def test_ctl200_write_is_not_repeated_after_timeout(command, args):
    serial = MockSerial([])
    serial.reply_on_write = [
        b"IDN?\r\nKoheron,CTL200-0-B-600,10008,0.21\r\n>>",
        b"version\r\n0.21\r\n>>",
        b"",
    ]
    transport = PySerialTransport("unused", serial_instance=serial)
    with KoheronController(transport=transport, firmware="v0", model="CTL200") as ctl:
        with pytest.raises(TransportTimeoutError):
            ctl.command(command, *args)
    assert serial.written[-1:] == [f"{command} {' '.join(args)}\r\n".encode()]
    assert len(serial.written) == 3


def test_connect_by_serial_through_control_uses_known_devices_only(monkeypatch):
    ipc = MockIpc([None, {"activeDevices": [{"serial": "00123"}]}, None,
                   "Koheron,CTL200,00123,V0.19", "V0.19"])

    def connect(host, port, timeout, *, strict_discovery):
        assert (host, port, timeout, strict_discovery) == ("lab", 3100, 3, True)
        return ipc

    monkeypatch.setattr("koheron.controller.transport.WebSocketIpcClient", connect)
    monkeypatch.setattr("serial.tools.list_ports.comports", lambda: pytest.fail("Unexpected local search"))
    with KoheronController.connect("SN00123", server="lab:3100", timeout=3) as ctl:
        assert ctl.actual_serial == "00123"
    assert ipc.closed
    assert [name for name, data in ipc.calls] == [
        "ws:client-id", "devices:list-all", "ws:client-id", "serial-port:read-command", "serial-port:read-command",
    ]


def test_recovery_stops_on_continuous_input_and_retries_before_next_write():
    serial = MockSerial([])
    transport = PySerialTransport("ignored", serial_instance=serial)
    transport.send_no_reply("reset")
    serial.replies.extend(b"x" * 100000)
    with pytest.raises(TransportError, match="recover"):
        transport.query("rtact")
    assert serial.replies
    assert serial.written == [b"reset\r\n"]
    assert transport._desynchronized
    serial.replies.clear()
    serial.reply_on_write.append(b"rtact\r\n24.0\r\n>>")
    assert transport.query("rtact") == "24.0"
    assert serial.written == [b"reset\r\n", b"rtact\r\n"]
