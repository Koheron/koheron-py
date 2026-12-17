#!/usr/bin/env python
# -*- coding: utf-8 -*-

import json
import math
import os
import re
import socket
import struct
import sys
from collections.abc import Callable, Mapping, Sequence
from contextlib import closing
from functools import wraps
from inspect import signature
from pathlib import Path
from types import TracebackType
from typing import Any, TextIO, TypeVar, cast
from urllib.parse import quote

import numpy as np
import requests

from .version import __version__

BLUE = "\033[94m"
YELLOW = "\033[93m"
RED = "\033[91m"
RESET = "\033[0m"

ConnectionError = requests.ConnectionError
DEFAULT_HTTP_TIMEOUT = 10.0

CommandArgument = Mapping[str, Any]
ArrayParameters = Mapping[str, str]
F = TypeVar("F", bound=Callable[..., Any])
_MISSING_COMMAND_ARGS = object()

# --------------------------------------------
# HTTP API
# --------------------------------------------

def instrument_status(host: str, timeout: float = DEFAULT_HTTP_TIMEOUT) -> dict[str, Any]:
    response = requests.get('http://{}/api/instruments'.format(host), timeout=timeout)
    response.raise_for_status()
    return cast(dict[str, Any], response.json())


def upload_instrument(
    host: str,
    zip_path: str | os.PathLike[str] | None = None,
    run: bool = False,
    timeout: float = DEFAULT_HTTP_TIMEOUT,
    *,
    filename: str | os.PathLike[str] | None = None,
) -> requests.Response:
    """Upload a ZIP archive. The 0.24 filename keyword is an alias for zip_path."""
    if zip_path is None:
        zip_path = filename
    elif filename is not None:
        raise TypeError("Pass only one of zip_path and filename")
    if zip_path is None:
        raise TypeError("Missing archive path (zip_path or filename)")

    path = Path(zip_path)
    if path.suffix.lower() != '.zip' or not path.stem:
        raise ValueError('Instrument archive must be a named .zip file')
    with path.open('rb') as f:
        files = {path.name: (path.name, f, 'application/zip')}
        r = requests.post(f'http://{host}/api/instruments/upload', files=files, timeout=timeout)
        r.raise_for_status()

    if run:
        rr = requests.get(f'http://{host}/api/instruments/run/{quote(path.stem, safe="")}', timeout=timeout)
        rr.raise_for_status()
        return rr

    return r


def run_instrument(
    host: str,
    name: str | None = None,
    restart: bool = False,
    timeout: float = DEFAULT_HTTP_TIMEOUT,
) -> requests.Response | None:
    status = instrument_status(host, timeout=timeout)
    live_instrument = status['live_instrument']

    if name is None:
        if live_instrument is None:
            raise ValueError('No instrument is running; specify an instrument name')
        name = live_instrument

    if name == live_instrument:
        if not restart:
            return None
    elif name not in status['instruments']:
        print(f'Instrument {name} not found')
        print('Available instruments:')
        for instrument in status['instruments']:
            print(f'- {instrument}')
        raise ValueError(f'Instrument {name} not found')

    response = requests.get(f'http://{host}/api/instruments/run/{quote(name, safe="")}', timeout=timeout)
    response.raise_for_status()
    return response


def _logs_base_url(host: str, endpoint: str) -> str:
    endpoint = endpoint.strip("/")
    return f'http://{host}/api/logs/{endpoint}'


def logs_bookmark(
    host: str,
    endpoint: str = 'koheron',
    timeout: float = DEFAULT_HTTP_TIMEOUT,
) -> str | None:
    """Return the latest log cursor for koheron-server."""

    url = _logs_base_url(host, endpoint) + '/bookmark'
    response = requests.get(url, timeout=timeout)
    response.raise_for_status()
    data = response.json()
    return cast(str | None, data.get('cursor'))


def stream_logs(
    host: str,
    cursor: str | None = None,
    poll_interval: float = 1.0,
    stream: TextIO | None = None,
    endpoint: str = 'koheron',
    timeout: float = DEFAULT_HTTP_TIMEOUT,
) -> None:
    """Stream logs over WebSocket, resuming through HTTP when unavailable."""

    from .log_stream import log_batches

    stream = stream or sys.stdout
    start_timestamp_us: int | None = None

    def format_elapsed(ts_us: Any) -> str | None:
        nonlocal start_timestamp_us
        if ts_us is None:
            return None
        try:
            ts_us = int(ts_us)
        except (TypeError, ValueError):
            return None
        if start_timestamp_us is None:
            start_timestamp_us = ts_us
        elapsed_seconds = (ts_us - start_timestamp_us) / 1_000_000
        return f"{elapsed_seconds:.6f}s"

    # Keep the severity labels in sync with server/runtime/syslog.hpp so we
    # strip exactly the prefixes emitted by koheron-server before coloring.
    severity_colors = {
        "PANIC": RED,
        "CRITICAL": RED,
        "ERROR": RED,
        "WARNING": YELLOW,
    }
    severity_pattern = re.compile(
        r"^(?P<label>" + "|".join(severity_colors.keys()) + r"):\s*"
    )

    with closing(log_batches(_logs_base_url(host, endpoint), cursor, poll_interval, timeout=timeout)) as batches:
        for data in batches:
            for entry in data['entries']:
                timestamp = format_elapsed(entry.get('ts'))
                message = entry['msg'].rstrip('\n')

                match = severity_pattern.match(message)
                if match:
                    label = match.group('label')
                    color = severity_colors[label]
                    message = f"{color}{message[match.end():]}{RESET}"
                if timestamp:
                    colored_timestamp = f"{BLUE}[{timestamp}]{RESET}"
                    print(f"{colored_timestamp} {message}", file=stream)
                else:
                    print(message, file=stream)
                stream.flush()


def instrument_logs_bookmark(host: str, timeout: float = DEFAULT_HTTP_TIMEOUT) -> str | None:
    return logs_bookmark(host, endpoint='koheron/instrument', timeout=timeout)


def stream_instrument_logs(
    host: str,
    cursor: str | None = None,
    poll_interval: float = 1.0,
    stream: TextIO | None = None,
    timeout: float = DEFAULT_HTTP_TIMEOUT,
) -> None:
    return stream_logs(
        host,
        cursor=cursor,
        poll_interval=poll_interval,
        stream=stream,
        endpoint='koheron/instrument',
        timeout=timeout,
    )


def _validate_timeout(timeout: float | None) -> None:
    if timeout is not None and (isinstance(timeout, bool) or not math.isfinite(timeout) or timeout <= 0):
        raise ValueError('timeout must be a finite positive number or None')


def connect(
    host: str, name: str | None = None, restart: bool = False, timeout: float | None = None,
) -> "KoheronClient":
    """Select an instrument over HTTP and connect over TCP with a per-operation timeout."""
    _validate_timeout(timeout)
    run_instrument(host, name, restart, timeout=DEFAULT_HTTP_TIMEOUT if timeout is None else timeout)
    return KoheronClient(host, timeout=timeout)


# --------------------------------------------
# Command decorator
# --------------------------------------------

def command(classname: str | None = None, funcname: str | None = None) -> Callable[[F], F]:
    def real_command(func: F) -> F:
        parameters = signature(func)

        @wraps(func)
        def wrapper(self: Any, *args: Any, **kwargs: Any) -> Any:
            wire_args = args
            if kwargs:
                # The instrument expects arguments in driver declaration order.
                bound = parameters.bind(self, *args, **kwargs)
                bound.apply_defaults()
                wire_args = (*bound.args[1:], *bound.kwargs.values())
            device_name = classname or self.__class__.__name__
            cmd_name = funcname or func.__name__
            device_id, cmd_id, cmd_args = self.client.get_ids(device_name, cmd_name)
            self.client.send_command(device_id, cmd_id, cmd_args, *wire_args)
            self.client.last_device_called = device_name
            self.client.last_cmd_called = cmd_name
            return func(self, *args, **kwargs)

        return cast(F, wrapper)

    return real_command

# --------------------------------------------
# Helper functions
# --------------------------------------------

def make_command(
    device_id: int,
    command_id: int,
    command_args: Sequence[CommandArgument] | object = _MISSING_COMMAND_ARGS,
    *args: Any,
) -> bytearray:
    buff = bytearray()
    append(buff, 0, 4)        # RESERVED
    append(buff, device_id, 2)
    append(buff, command_id, 2)
    # Payload
    if command_args is _MISSING_COMMAND_ARGS:
        append(buff, 0, 8)
    else:
        buff += build_payload(cast(Sequence[CommandArgument], command_args), args)
    return buff


def append(buff: bytearray, value: int, size: int) -> None:
    if size <= 4 or size == 8:
        for i in reversed(range(size)):
            buff.append((value >> (8 * i)) & 0xff)

def append_vector(buff: bytearray, array: np.ndarray[Any, Any], array_params: ArrayParameters) -> None:
    if cpp_to_np_types[array_params['T']] != array.dtype:
        raise TypeError('Invalid array type. Expected {} but received {}.'
                        .format(cpp_to_np_types[array_params['T']], array.dtype))

    arr_bytes = bytearray(array)
    append(buff, len(arr_bytes), 4)
    buff += arr_bytes

def append_array(buff: bytearray, array: np.ndarray[Any, Any], array_params: ArrayParameters) -> None:
    if int(array_params['N']) != len(array):
        raise ValueError('Invalid array length. Expected {} but received {}.'
                         .format(array_params['N'], len(array)))

    if cpp_to_np_types[array_params['T']] != array.dtype:
        raise TypeError('Invalid array type. Expected {} but received {}.'
                        .format(cpp_to_np_types[array_params['T']], array.dtype))

    buff += bytearray(array)

# http://stackoverflow.com/questions/14431170/get-the-bits-of-a-float-in-python
def float_to_bits(f: float) -> int:
    return struct.unpack('>l', struct.pack('>f', f))[0]

def double_to_bits(d: float) -> int:
    return struct.unpack('>q', struct.pack('>d', d))[0]

def build_payload(cmd_args: Sequence[CommandArgument], args: Sequence[Any]) -> bytearray:
    payload = bytearray()

    if len(cmd_args) != len(args):
        raise ValueError('Invalid number of arguments. Expected {} but received {}.'
                         .format(len(cmd_args), len(args)))

    for arg, value in zip(cmd_args, args):
        arg_type = arg['type']
        if arg_type in ['uint8_t','int8_t']:
            append(payload, value, 1)
        elif arg_type in ['uint16_t','int16_t']:
            append(payload, value, 2)
        elif arg_type in ['uint32_t','int32_t']:
            append(payload, value, 4)
        elif arg_type in ['uint64_t','int64_t']:
            append(payload, value, 8)
        elif arg_type == 'float':
            append(payload, float_to_bits(value), 4)
        elif arg_type == 'double':
            append(payload, double_to_bits(value), 8)
        elif arg_type == 'bool':
            payload.append(bool(value))
        elif is_std_array(arg_type):
            append_array(payload, value, get_std_array_params(arg_type))
        elif is_std_vector(arg_type):
            append_vector(payload, value, get_std_vector_params(arg_type))
        elif is_std_string(arg_type):
            encoded = value.encode()
            append(payload, len(encoded), 4)
            payload.extend(encoded)
        else:
            raise ValueError('Unsupported type "' + arg_type + '"')

    return payload

def is_std_array(_type: str) -> bool:
    base_type = _type.split('<')[0].strip()
    return (base_type == 'std::array') or (base_type == 'const std::array')

def is_std_vector(_type: str) -> bool:
    base_type = _type.split('<')[0].strip()
    return (base_type == 'std::vector') or (base_type == 'const std::vector')

def is_std_string(_type: str) -> bool:
    base_type = _type.split('&')[0].strip()
    return (base_type == 'std::string') or (base_type == 'const std::string')

def is_std_tuple(_type: str) -> bool:
    return _type.split('<')[0].strip() == 'std::tuple'

def get_std_array_params(_type: str) -> dict[str, str]:
    templates = _type.split('<')[1].split('>')[0].split(',')
    return {
      'T': templates[0].strip(),
      'N': templates[1].split('u')[0].strip()
    }

def get_std_vector_params(_type: str) -> dict[str, str]:
    return {'T': _type.split('<')[1].split('>')[0].split(',')[0].strip()}

cpp_to_np_types: dict[str, str] = {
  'bool': 'bool',
  'unsigned char': 'uint8', 'char': 'int8',
  'uint8_t': 'uint8', 'int8_t': 'int8',
  'uint16_t': 'uint16', 'int16_t': 'int16',
  'uint32_t': 'uint32', 'unsigned int': 'uint32',
  'int32_t': 'int32', 'int': 'int32',
  'uint64_t': 'uint64', 'unsigned long long': 'uint64', 'long long unsigned': 'uint64',
  'int64_t': 'int64', 'long long': 'int64',
  'float': 'float32',
  'double': 'float64'
}

# --------------------------------------------
# KoheronClient
# --------------------------------------------

class KoheronClient:
    def __init__(
        self, host: str = '', port: int = 36000, unixsock: str = '', *, timeout: float | None = None,
    ) -> None:
        ''' Initialize connection with koheron-server

        Args:
            host: A string with the IP address
            port: Port of the TCP connection (must be an integer)
            timeout: Positive socket-operation timeout in seconds, or None for the socket default.
        '''
        if not isinstance(host, str):
            raise TypeError('IP address must be a string')

        if not isinstance(port, int) or isinstance(port, bool):
            raise TypeError('Port number must be an integer')

        _validate_timeout(timeout)

        self.host = host
        self.port = port
        self.unixsock = unixsock
        self.is_connected = False
        self.sock: socket.socket | None = None
        self.last_device_called = ''
        self.last_cmd_called = ''

        if not host and not unixsock:
            raise ValueError('Unknown socket type')
        family = socket.AF_INET if host else getattr(socket, 'AF_UNIX', None)
        if family is None:
            raise ValueError('Unix sockets are unavailable on this platform; use host for TCP')

        try:
            self.sock = socket.socket(family, socket.SOCK_STREAM)
            if timeout is not None:
                self.sock.settimeout(timeout)
            if host:
                # Prevent delayed ACK on Ubuntu
                self.sock.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 4 * 1024 * 1024)

                #   Disable Nagle algorithm for real-time response:
                self.sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
                tcp_nodelay = self.sock.getsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY)
                assert tcp_nodelay == 1

            self.sock.connect((host, port) if host else unixsock)
            self.is_connected = True
        except BaseException as exc:
            self.close()
            if isinstance(exc, OSError):
                if host:
                    raise ConnectionError('Failed to connect to {}:{} : {}'.format(host, port, exc)) from exc
                raise ConnectionError('Failed to connect to unix socket address ' + unixsock) from exc
            raise

        try:
            self.check_version()
            self.load_devices()
        except BaseException:
            self.close()
            raise

    def _require_socket(self) -> socket.socket:
        if self.sock is None:
            raise ConnectionError('Socket connection is closed')
        return self.sock

    def check_version(self) -> None:
        try:
            self.send_command(1, 0)
        except ConnectionError as exc:
            raise ConnectionError('Failed to retrieve the server version') from exc
        server_version = self.recv_string(check_type=False)
        server_major, server_minor = map(int, server_version.split('.')[:2])
        client_major, client_minor = map(int, __version__.split('.')[:2])
        if server_major < client_major:
            print(f'Warning: server {server_version} predates client {__version__} and may be incompatible. '
                  'Check which client versions the instrument supports.')
        elif server_major > client_major or server_minor > client_minor:
            print(f'Warning: client {__version__} may be incompatible with newer server {server_version}.')
            print('Upgrade your client with "pip install --upgrade koheron"')

    def load_devices(self) -> None:
        try:
            self.send_command(1, 1)
        except ConnectionError as exc:
            raise ConnectionError('Failed to send initialization command') from exc

        self.commands = self.recv_json(check_type=False)
        self.devices_idx = {}
        self.cmds_idx_by_device = {}
        self.cmds_args_by_device = {}
        self.cmds_ret_types_by_device = {}

        for device in self.commands:
            self.devices_idx[device['class']] = device['id']
            cmds_idx = {}
            cmds_args = {}
            cmds_ret_type = {}
            for cmd in device['functions']:
                cmds_idx[cmd['name']] = cmd['id']
                cmds_args[cmd['name']] = cmd.get('args', [])
                cmds_ret_type[cmd['name']] = cmd.get('ret_type', None)
            self.cmds_idx_by_device[device['id']] = cmds_idx
            self.cmds_args_by_device[device['id']] = cmds_args
            self.cmds_ret_types_by_device[device['id']] = cmds_ret_type

    def get_ids(self, device_name: str, command_name: str) -> tuple[int, int, Sequence[CommandArgument]]:
        device_id = self.devices_idx[device_name]
        cmd_id = self.cmds_idx_by_device[device_id][command_name]
        cmd_args = self.cmds_args_by_device[device_id][command_name]
        return device_id, cmd_id, cmd_args

    def check_ret_type(self, expected_types: Sequence[str]) -> None:
        device_id = self.devices_idx[self.last_device_called]
        ret_type = self.cmds_ret_types_by_device[device_id][self.last_cmd_called]
        ret_type = ret_type.split('&')[0].strip()
        if ret_type not in expected_types:
            raise TypeError('{}::{} returns a {}.'.format(self.last_device_called, self.last_cmd_called, ret_type))

    def check_ret_array(self, dtype: str, arr_len: int) -> None:
        device_id = self.devices_idx[self.last_device_called]
        ret_type = self.cmds_ret_types_by_device[device_id][self.last_cmd_called]
        if not is_std_array(ret_type):
            raise TypeError(
                'Expect call to recv_array [{}::{} returns a {}].'.format(
                    self.last_device_called,
                    self.last_cmd_called,
                    ret_type,
                )
            )
        params = get_std_array_params(ret_type)
        if dtype != cpp_to_np_types[params['T']]:
            raise TypeError(
                '{}::{} expects elements of type {}.'.format(
                    self.last_device_called,
                    self.last_cmd_called,
                    params['T'],
                )
            )
        if arr_len != int(params['N']):
            raise ValueError(
                '{}::{} expects {} elements.'.format(
                    self.last_device_called,
                    self.last_cmd_called,
                    params['N'],
                )
            )

    def check_ret_vector(self, dtype: str) -> None:
        device_id = self.devices_idx[self.last_device_called]
        ret_type = self.cmds_ret_types_by_device[device_id][self.last_cmd_called]
        if not is_std_vector(ret_type):
            raise TypeError(
                'Expect call to recv_vector [{}::{} returns a {}].'.format(
                    self.last_device_called,
                    self.last_cmd_called,
                    ret_type,
                )
            )
        vect_type = get_std_vector_params(ret_type)['T']
        if dtype != cpp_to_np_types[vect_type]:
            raise TypeError(
                '{}::{} expects elements of type {}.'.format(
                    self.last_device_called,
                    self.last_cmd_called,
                    vect_type,
                )
            )

    def check_ret_tuple(self) -> None:
        device_id = self.devices_idx[self.last_device_called]
        ret_type = self.cmds_ret_types_by_device[device_id][self.last_cmd_called]
        if not is_std_tuple(ret_type):
            raise TypeError(
                '{}::{} returns a {} not a std::tuple.'.format(
                    self.last_device_called,
                    self.last_cmd_called,
                    ret_type,
                )
            )

    # -------------------------------------------------------
    # Send/Receive
    # -------------------------------------------------------

    def send_command(
        self,
        device_id: int,
        cmd_id: int,
        cmd_args: Sequence[CommandArgument] | None = None,
        *args: Any,
    ) -> None:
        cmd = make_command(device_id, cmd_id, cmd_args or (), *args)
        try:
            self._require_socket().sendall(cmd)
        except OSError as exc:
            raise ConnectionError('send_command: Socket connection broken') from exc

    def recv_all(self, n_bytes: int) -> bytes:
        """Receive exactly n_bytes bytes or raise ConnectionError."""
        buf = bytearray(n_bytes)
        view = memoryview(buf)
        recv_into = self._require_socket().recv_into
        while view:
            n = recv_into(view)
            if n == 0:
                raise ConnectionError('recv_all: Socket connection broken.')
            view = view[n:]
        return bytes(buf)

    def recv_dynamic_payload(self) -> bytes:
        reserved, _class_id, _func_id, length = struct.unpack('>IHHI', self.recv_all(struct.calcsize('>IHHI')))
        if reserved != 0:
            raise ConnectionError(f'Invalid protocol header: reserved field is {reserved}, expected 0')
        return self.recv_all(length)

    def recv(self, fmt: str = 'I') -> Any:
        fmt_ = '>IHH' + fmt
        response = struct.unpack(fmt_, self.recv_all(struct.calcsize(fmt_)))
        if response[0] != 0:
            raise ConnectionError(f'Invalid protocol header: reserved field is {response[0]}, expected 0')
        t = response[3:]
        if len(t) == 1:
            return t[0]
        else:
            return t

    def recv_int8(self) -> int:
        self.check_ret_type(['int8_t', 'char', 'signed char'])
        return self.recv(fmt='b')

    def recv_uint8(self) -> int:
        self.check_ret_type(['uint8_t', 'unsigned char'])
        return self.recv(fmt='B')

    def recv_int16(self) -> int:
        self.check_ret_type(['int16_t', 'short'])
        return self.recv(fmt='h')

    def recv_uint16(self) -> int:
        self.check_ret_type(['uint16_t'])
        return self.recv(fmt='H')

    def recv_uint32(self) -> int:
        self.check_ret_type(['uint32_t', 'unsigned int'])
        return self.recv()

    def recv_uint64(self) -> int:
        self.check_ret_type(['uint64_t', 'unsigned long'])
        return self.recv(fmt='Q')

    def recv_int32(self) -> int:
        self.check_ret_type(['int32_t', 'int'])
        return self.recv(fmt='i')

    def recv_float(self) -> float:
        self.check_ret_type(['float'])
        return self.recv(fmt='f')

    def recv_double(self) -> float:
        self.check_ret_type(['double'])
        return self.recv(fmt='d')

    def recv_bool(self) -> bool:
        self.check_ret_type(['bool'])
        return self.recv(fmt='?')

    def recv_string(self, check_type: bool = True) -> str:
        if check_type:
            self.check_ret_type(['const std::string', 'std::string', 'const char *', 'const char*'])
        return self.recv_dynamic_payload().decode('utf8')

    def recv_json(self, check_type: bool = True) -> Any:
        if check_type:
            self.check_ret_type(['const std::string', 'std::string', 'const char *', 'const char*'])
        return json.loads(self.recv_string(check_type=False))

    def recv_vector(self, dtype: str = 'uint32', check_type: bool = True) -> np.ndarray[Any, Any]:
        '''Receive a numpy array with unknown length.'''
        if check_type:
            self.check_ret_vector(dtype)
        np_dtype = np.dtype(dtype)
        buff = self.recv_dynamic_payload()
        return np.frombuffer(buff, dtype=np_dtype.newbyteorder('<'))

    def recv_array(
        self,
        shape: int | Sequence[int],
        dtype: str = 'uint32',
        check_type: bool = True,
    ) -> np.ndarray[Any, Any]:
        '''Receive a numpy array with known shape.'''
        arr_len = int(np.prod(shape))
        if check_type:
            self.check_ret_array(dtype, arr_len)
        np_dtype = np.dtype(dtype)
        self.recv(fmt='')
        buff = self.recv_all(np_dtype.itemsize * arr_len)
        return np.frombuffer(buff, dtype=np_dtype.newbyteorder('<')).reshape(shape)

    def recv_tuple(self, fmt: str, check_type: bool = True) -> tuple[Any, ...]:
        if check_type:
            self.check_ret_tuple()
        return tuple(self.recv(fmt))

    def close(self) -> None:
        """Close the server socket. Calling this method more than once is safe."""
        sock = getattr(self, 'sock', None)
        self.sock = None
        self.is_connected = False
        if sock is not None:
            sock.close()

    def __enter__(self) -> "KoheronClient":
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        self.close()

    def __del__(self) -> None:
        try:
            self.close()
        except Exception:
            pass
