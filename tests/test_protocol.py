import struct

import numpy as np
import pytest

import koheron.koheron as sdk


class BufferedSocket:
    def __init__(self, payload: bytes):
        self.payload = bytearray(payload)

    def recv_into(self, view):
        size = min(len(view), len(self.payload))
        view[:size] = self.payload[:size]
        del self.payload[:size]
        return size


def client_with_response(payload: bytes, return_type: str) -> sdk.KoheronClient:
    client = object.__new__(sdk.KoheronClient)
    client.sock = BufferedSocket(payload)
    client.last_device_called = "Device"
    client.last_cmd_called = "read"
    client.devices_idx = {"Device": 0}
    client.cmds_ret_types_by_device = {0: {"read": return_type}}
    return client


@pytest.mark.parametrize(
    ("cpp_type", "value", "fmt"),
    [
        ("uint8_t", 255, ">B"),
        ("int8_t", -2, ">b"),
        ("uint16_t", 65535, ">H"),
        ("int16_t", -1234, ">h"),
        ("uint32_t", 4_000_000_000, ">I"),
        ("int32_t", -123_456, ">i"),
        ("uint64_t", 2**63 + 1, ">Q"),
        ("int64_t", -(2**62), ">q"),
        ("float", 1.25, ">f"),
        ("double", -2.5, ">d"),
    ],
)
def test_build_payload_encodes_numeric_types(cpp_type, value, fmt):
    assert sdk.build_payload([{"type": cpp_type}], [value]) == bytearray(struct.pack(fmt, value))


@pytest.mark.parametrize(("value", "encoded"), [(False, b"\x00"), (True, b"\x01"), (5, b"\x01"), ([], b"\x00")])
def test_build_payload_encodes_booleans(value, encoded):
    assert sdk.build_payload([{"type": "bool"}], [value]) == encoded


def test_command_frame_preserves_integer_wrapping_and_argument_order():
    arguments = [{"type": t} for t in ["uint8_t", "int16_t", "uint32_t", "int64_t", "std::string"]]

    frame = sdk.make_command(1, 2, arguments, 257, -65538, 2**32 + 3, -(2**64) - 4, "é")

    assert frame == (
        struct.pack(">IHH", 0, 1, 2)
        + b"\x01\xff\xfe\x00\x00\x00\x03\xff\xff\xff\xff\xff\xff\xff\xfc"
        + struct.pack(">I", 2) + b"\xc3\xa9"
    )


def test_build_payload_uses_utf8_byte_length_for_strings():
    value = "température"
    encoded = value.encode()

    payload = sdk.build_payload([{"type": "const std::string &"}], [value])

    assert payload == bytearray(struct.pack(">I", len(encoded)) + encoded)


def test_build_payload_encodes_vector_and_array():
    vector = np.array([1, 2, 3], dtype="<u2")
    array = np.array([-1, 2], dtype="<i4")
    arguments = [{"type": "std::vector<uint16_t>"}, {"type": "std::array<int32_t, 2>"}]

    payload = sdk.build_payload(arguments, [vector, array])

    assert payload == bytearray(struct.pack(">I", vector.nbytes) + vector.tobytes() + array.tobytes())


@pytest.mark.parametrize(
    ("cpp_type", "dtype", "values"),
    [
        ("unsigned long long", "uint64", [1, 2**63 + 123, 2**64 - 1]),
        ("long long unsigned", "uint64", [1, 2**63 + 123, 2**64 - 1]),
        ("long long", "int64", [-2**63, -1, 2**63 - 1]),
    ],
)
def test_long_long_vector_and_array_wire_types(cpp_type, dtype, values):
    array = np.array(values, dtype=dtype)
    vector_type = f"std::vector<{cpp_type}>"
    array_type = f"std::array<{cpp_type}, 3>"

    assert sdk.build_payload([{"type": vector_type}], [array]) == struct.pack(">I", array.nbytes) + array.tobytes()
    assert sdk.build_payload([{"type": array_type}], [array]) == array.tobytes()

    vector_response = struct.pack(">IHHI", 0, 1, 2, array.nbytes) + array.tobytes()
    np.testing.assert_array_equal(client_with_response(vector_response, vector_type).recv_vector(dtype), array)

    array_response = struct.pack(">IHH", 0, 1, 2) + array.tobytes()
    np.testing.assert_array_equal(client_with_response(array_response, array_type).recv_array(3, dtype), array)


def test_build_payload_rejects_invalid_arguments():
    with pytest.raises(ValueError, match="Invalid number of arguments"):
        sdk.build_payload([{"type": "uint32_t"}], [])
    with pytest.raises(ValueError, match="Unsupported type"):
        sdk.build_payload([{"type": "custom"}], [1])
    with pytest.raises(ValueError, match="Invalid array length"):
        sdk.build_payload([{"type": "std::array<uint16_t, 2>"}], [np.array([1], dtype="uint16")])
    with pytest.raises(TypeError, match="Invalid array type"):
        sdk.build_payload([{"type": "std::vector<uint16_t>"}], [np.array([1], dtype="uint32")])


@pytest.mark.parametrize(
    ("method", "return_type", "fmt", "value"),
    [
        ("recv_int8", "int8_t", "b", -2),
        ("recv_uint8", "uint8_t", "B", 250),
        ("recv_int16", "int16_t", "h", -1234),
        ("recv_uint16", "uint16_t", "H", 65000),
        ("recv_int32", "int32_t", "i", -123_456),
        ("recv_uint32", "uint32_t", "I", 4_000_000_000),
        ("recv_uint64", "uint64_t", "Q", 2**63 + 1),
        ("recv_float", "float", "f", 1.25),
        ("recv_double", "double", "d", -2.5),
        ("recv_bool", "bool", "?", True),
    ],
)
def test_scalar_receivers_decode_protocol_values(method, return_type, fmt, value):
    response = struct.pack(">IHH" + fmt, 0, 1, 2, value)
    client = client_with_response(response, return_type)

    result = getattr(client, method)()

    if isinstance(value, float):
        assert result == pytest.approx(value)
    else:
        assert result == value


def test_dynamic_receivers_decode_strings_vectors_and_arrays():
    text = "température".encode()
    string_response = struct.pack(">IHHI", 0, 1, 2, len(text)) + text
    assert client_with_response(string_response, "std::string").recv_string() == "température"

    vector = np.array([1, 2, 3], dtype="<u2")
    vector_response = struct.pack(">IHHI", 0, 1, 2, vector.nbytes) + vector.tobytes()
    decoded_vector = client_with_response(vector_response, "std::vector<uint16_t>").recv_vector("uint16")
    np.testing.assert_array_equal(decoded_vector, vector)

    array = np.array([[1, 2], [3, 4]], dtype="<i4")
    array_response = struct.pack(">IHH", 0, 1, 2) + array.tobytes()
    decoded_array = client_with_response(array_response, "std::array<int32_t, 4>").recv_array((2, 2), "int32")
    np.testing.assert_array_equal(decoded_array, array)


def test_tuple_receiver_and_return_type_validation():
    response = struct.pack(">IHHif", 0, 1, 2, 7, 1.5)
    client = client_with_response(response, "std::tuple<int32_t, float>")
    assert client.recv_tuple("if") == pytest.approx((7, 1.5))

    client = client_with_response(b"", "int16_t")
    with pytest.raises(TypeError, match="returns a int16_t"):
        client.recv_uint32()


def test_return_container_metadata_is_validated():
    client = client_with_response(b"", "std::array<uint16_t, 4>")
    with pytest.raises(TypeError, match="expects elements"):
        client.check_ret_array("uint32", 4)
    with pytest.raises(ValueError, match="expects 4 elements"):
        client.check_ret_array("uint16", 3)

    client = client_with_response(b"", "std::vector<uint16_t>")
    with pytest.raises(TypeError, match="expects elements"):
        client.check_ret_vector("uint32")


def test_scalar_receiver_rejects_invalid_or_truncated_header():
    invalid = client_with_response(struct.pack(">IHHI", 1, 1, 2, 42), "uint32_t")
    with pytest.raises(sdk.ConnectionError, match="Invalid protocol header"):
        invalid.recv_uint32()

    truncated = client_with_response(struct.pack(">IHH", 0, 1, 2), "uint32_t")
    with pytest.raises(sdk.ConnectionError, match="connection broken"):
        truncated.recv_uint32()
