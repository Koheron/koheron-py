"""Latest V1 PNA replies use real metadata validation and fragmented wire reads."""

import json
import struct

import numpy as np
import pytest

from koheron import KoheronClient
from koheron.phase_noise import SingleChannelPhaseNoiseAnalyzer


class PhaseNoiseAnalyzer(SingleChannelPhaseNoiseAnalyzer):
    """SDK instruments subclass the shared client to select their driver name."""


class WireSocket:
    def __init__(self, response):
        self.response = bytearray(response)
        self.sent = []

    def recv_into(self, view):
        size = min(len(view), len(self.response), 3)
        view[:size] = self.response[:size]
        del self.response[:size]
        return size

    def sendall(self, data):
        self.sent.append(bytes(data))

    def close(self):
        pass


def driver(name, ret_type, response=b"", args=()):
    metadata = [{"class": "PhaseNoiseAnalyzer", "id": 42, "functions": [
        {"name": name, "id": 7, "ret_type": ret_type,
         "args": [{"type": arg_type} for arg_type in args]},
    ]}]
    encoded = json.dumps(metadata).encode()
    sock = WireSocket(struct.pack(">IHHI", 0, 1, 1, len(encoded)) + encoded + response)
    client = object.__new__(KoheronClient)
    client.sock = sock
    client.is_connected = True
    client.load_devices()
    return PhaseNoiseAnalyzer(client), sock


@pytest.mark.parametrize("name,fmt,values", [
    ("get_stream_status", "QQIII", (2**40, 2**35, 32768, 16384, 100)),
    ("get_stream_coverage", "QQQ", (2**50, 12, 14)),
    ("get_stream_performance", "ddddddddd", tuple(index + 0.25 for index in range(9))),
    ("get_fft_performance", "ddddd", tuple(index + 0.5 for index in range(5))),
    ("get_precision_status", "IIdIQQQdd", (4, 4, 0.01, 1, 2**40, 4, 5, 0.25, 0.5)),
    ("get_tracking_parameters", "?dddddddddd??", (True, *range(10), False, True)),
    ("get_dma_status", "QQQQ", (2**40, 2**39, 2, 0)),
    ("get_average_status", "II", (10, 100)),
    ("get_parameters", "IfIIIddIfI", (16385, 3125000.0, 16, 4096, 10, 10e6, 11e6, 0, 0.0, 2)),
])
def test_v1_tuple_receivers_preserve_order_types_and_large_counters(name, fmt, values):
    analyzer, sock = driver(name, "std::tuple<int>", struct.pack(">IHH" + fmt, 0, 42, 7, *values))
    assert getattr(analyzer, name)() == values
    assert sock.sent[-1] == struct.pack(">IHH", 0, 42, 7)
    assert not sock.response


def test_spectrum_snapshot_decodes_metadata_then_little_endian_vector():
    fmt = "QIIdIIIIIddddIdI"
    metadata = (2**48, 1, 16385, 3125000.0, 1, 10, 4096, 16, 0, 10e6, 11e6, 0.25, 0.5, 2, 0.0, 1)
    spectrum = np.array([0.0, 1.5, -2.25], dtype="<f4")
    response = struct.pack(">IHH" + fmt, 0, 42, 7, *metadata) + struct.pack(">I", spectrum.nbytes)
    analyzer, sock = driver("get_spectrum_snapshot", "std::tuple<int>", response + spectrum.tobytes())
    actual_metadata, actual = analyzer.get_spectrum_snapshot()
    assert actual_metadata == metadata
    np.testing.assert_array_equal(actual, spectrum)
    assert not sock.response


def test_spectrum_snapshot_rejects_misaligned_vector():
    response = struct.pack(">IHHQIIdIIIIIddddIdI", 0, 42, 7, *([0] * 16)) + struct.pack(">I", 3)
    analyzer, _ = driver("get_spectrum_snapshot", "std::tuple<int>", response)
    with pytest.raises(ValueError, match="Invalid spectrum byte length"):
        analyzer.get_spectrum_snapshot()


def test_phase_snapshot_preserves_signed_radians_and_metadata():
    samples = np.array([-np.pi, 0.25, 3.0], dtype="<f4")
    response = struct.pack(">IHHQIf?", 0, 42, 7, 2**45, 4, 0.125, True) + samples.tobytes()
    analyzer, sock = driver("get_phase_snapshot", "std::tuple<int>", response)
    analyzer.npts = samples.size
    sequence, bits, scale, valid, actual = analyzer.get_phase_snapshot()
    assert (sequence, bits, scale, valid) == (2**45, 4, 0.125, True)
    np.testing.assert_array_equal(actual, samples)
    assert not sock.response


@pytest.mark.parametrize("name,args,types,fmt", [
    ("set_dds_freq", (1, 10e6), ("uint32_t", "double"), "Id"),
    ("set_phase_precision", (4,), ("uint32_t",), "I"),
    ("set_cic_rate", (16,), ("uint32_t",), "I"),
    ("set_tracking_enabled", (True,), ("bool",), "?"),
    ("set_tracking_bandwidth", (100.5,), ("double",), "d"),
    ("set_tracking_max_step", (1.5,), ("double",), "d"),
    ("set_tracking_max_correction", (20.5,), ("double",), "d"),
    ("set_channel", (1,), ("uint32_t",), "I"),
    ("set_fft_navg", (100,), ("uint32_t",), "I"),
    ("set_analyzer_mode", (1,), ("uint32_t",), "I"),
    ("set_interferometer_delay", (1e-6,), ("double",), "d"),
    ("save_config", (), (), ""),
])
def test_v1_setters_and_oscillator_alias_emit_metadata_selected_rpc(name, args, types, fmt):
    command = "set_local_oscillator" if name == "set_dds_freq" else name
    response = struct.pack(">IHH?", 0, 42, 7, True) if name == "set_phase_precision" else b""
    analyzer, sock = driver(command, "bool" if response else "void", response, types)
    assert getattr(analyzer, name)(*args) is (True if response else None)
    assert sock.sent[-1] == struct.pack(">IHH" + fmt, 0, 42, 7, *args)


def test_phase_and_density_receivers_keep_the_sdk_array_and_vector_types():
    values = np.array([-1.0, 0.0, 2.5], dtype="<f4")
    for name, ret_type, prefix in (
        ("get_phase", "std::array<float, 3>", struct.pack(">IHH", 0, 42, 7)),
        ("get_phase_noise", "std::vector<float>", struct.pack(">IHHI", 0, 42, 7, values.nbytes)),
    ):
        analyzer, sock = driver(name, ret_type, prefix + values.tobytes())
        analyzer.npts = 3
        np.testing.assert_array_equal(getattr(analyzer, name)(), values)
        assert not sock.response


@pytest.mark.parametrize("navg", [0, -1, 1.5, True, np.bool_(True)])
def test_numerical_averaging_rejects_invalid_counts_before_rpc(navg):
    analyzer, sock = driver("get_parameters", "std::tuple<int>")
    sent = list(sock.sent)
    with pytest.raises(ValueError, match="positive integer"):
        analyzer.phase_noise(navg)
    assert sock.sent == sent


def test_numerical_density_has_correct_integrated_power_and_frequency_scaling(monkeypatch):
    pytest.importorskip("scipy")
    analyzer, _ = driver("get_parameters", "std::tuple<int>")
    analyzer.npts = 256
    fs = 256.0
    phase = np.cos(2 * np.pi * 32 * np.arange(analyzer.npts) / analyzer.npts)
    monkeypatch.setattr(analyzer, "get_parameters", lambda: (129, fs))
    monkeypatch.setattr(analyzer, "get_phase", lambda: phase)
    monkeypatch.setattr(analyzer, "get_carrier_power", lambda navg: 1.0)

    frequencies, density_db = analyzer.phase_noise(navg=2, window="boxcar")
    density = 2 * 10 ** (density_db / 10)
    assert frequencies.shape == (129,)
    assert np.argmax(density) == 32
    assert np.sum(density) * (fs / analyzer.npts) == pytest.approx(0.5, abs=1e-4)

    frequency_bins, frequency_db = analyzer.frequency_noise(window="boxcar")
    np.testing.assert_array_equal(frequency_bins, frequencies)
    np.testing.assert_allclose(frequency_db[1:], density_db[1:] + 10 * np.log10(2) + 20 * np.log10(frequencies[1:]))
