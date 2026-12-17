import json
from pathlib import Path

import pytest

from koheron.controller.status_config import StatusConfigDecoder

_FIXTURE = json.loads((Path(__file__).parent / 'fixtures' / 'statusConfig.json').read_text())


def test_shared_status_vectors():
    decoder = StatusConfigDecoder()
    decoder.set_schema(_FIXTURE['schema'])
    for vector in _FIXTURE['vectors']:
        decoded = decoder.decode(bytes.fromhex(vector['hex']))
        assert decoded['statusConfig'] == vector['sample']['statusConfig']
        assert decoded['stale'] == vector['sample']['stale']
        assert decoded.get('reason') == vector['sample'].get('reason')
    assert decoded['statusConfig']['status'][1]['value'] == '18446744073709551615'


def test_rejects_other_protocols_and_malformed_samples_atomically():
    decoder = StatusConfigDecoder()
    raw = bytes.fromhex(_FIXTURE['vectors'][0]['hex'])
    with pytest.raises(ValueError):
        decoder.decode(raw)
    decoder.set_schema(_FIXTURE['schema'])
    for invalid in (b'KC01' + raw[4:], raw[:-1], raw + b'\x00', raw[:4] + b'\xff' * 4 + raw[8:]):
        with pytest.raises(ValueError):
            decoder.decode(invalid)
    decoder.decode(raw)
    with pytest.raises(ValueError):
        decoder.decode(raw)
    decoder.decode(bytes.fromhex(_FIXTURE['vectors'][1]['hex']))


def test_status_subscription_uses_acquisition_events_and_disposes_without_binary_rpc():
    from koheron.controller.ipc import ControlClient

    class FakeIpc:
        def __init__(self):
            self.sent = []
            self.callback = None

        def invoke(self, command, data):
            assert command == 'ws:client-id'

        def subscribe(self, command, callback):
            assert command == 'serial-port:stscfg-data'
            self.callback = callback
            return lambda: setattr(self, 'callback', None)

        def send(self, command, data):
            self.sent.append((command, data))

    ipc = FakeIpc()
    client = ControlClient(ipc=ipc, board_serial_number='10005')
    received = []
    stop = client.subscribe_status(received.append)
    ipc.callback({'stale': False})
    assert received == [{'stale': False}]
    stop()
    stop()
    assert ipc.callback is None
    assert [command for command, _ in ipc.sent] == [
        'serial-port:start-stscfg-acquisition', 'serial-port:stop-stscfg-acquisition',
    ]


def test_accepts_integral_json_numbers_from_cpp_but_rejects_boolean_versions():
    import copy
    schema = copy.deepcopy(_FIXTURE['schema'])
    schema['revision'] = 1.0
    schema['config'][0]['apiIndex'] = 0.0
    schema['errorDefinitions'][0]['errno'] = 31.0
    decoder = StatusConfigDecoder()
    decoder.set_schema(schema)
    decoder.decode(bytes.fromhex(_FIXTURE['vectors'][0]['hex']))
    schema['version'] = True
    with pytest.raises(ValueError):
        decoder.set_schema(schema)


def test_first_status_callback_can_close_subscription_before_start_returns():
    from koheron.controller.ipc import ControlClient

    class ImmediateIpc:
        def __init__(self):
            self.sent = []

        def invoke(self, command, data):
            return {"ok": True}

        def subscribe(self, command, callback):
            self.callback = callback
            return lambda: None

        def send(self, command, data):
            self.sent.append(command)
            if command == "serial-port:start-stscfg-acquisition":
                self.callback({"stale": False})

    ipc = ImmediateIpc()
    client = ControlClient(ipc=ipc, board_serial_number="10006")
    stop = client.subscribe_status(lambda sample: client.close())
    assert client._status_unsubscribe is None
    stop()
    assert ipc.sent == ["serial-port:start-stscfg-acquisition", "serial-port:stop-stscfg-acquisition"]
