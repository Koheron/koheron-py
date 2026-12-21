"""Exceptions for koheron-controller."""

class KoheronControllerError(Exception):
    """Base package exception."""

class ApiError(KoheronControllerError):
    """API metadata error."""

class UnknownCommandError(ApiError):
    """Raised when a command is not present in metadata."""

class CommandAccessError(ApiError):
    """Raised when a command is used with an unsupported access mode."""

class CommandValidationError(ApiError):
    """Raised when a command value fails client-side validation."""

class FirmwareError(KoheronControllerError):
    """Firmware identification or capability error."""

class FirmwareIdentificationError(FirmwareError):
    """Raised when common firmware identification cannot be read or parsed."""

class DeviceIdentityError(FirmwareIdentificationError):
    """Raised when the connected serial number differs from the expected one."""

class UnsupportedFeatureError(FirmwareError):
    """Raised when a requested feature is unavailable on the firmware."""

class TransportError(KoheronControllerError):
    """Transport communication error."""

class TransportTimeoutError(TransportError):
    """Transport timeout."""

class StatusError(KoheronControllerError):
    """Binary status error."""

class StatusFormatError(StatusError):
    """Binary status format error."""

class StatusPayloadError(StatusError):
    """Binary status payload error."""

class StatusCrcError(StatusPayloadError):
    """Binary status CRC mismatch."""

class StatusCacheError(StatusError):
    """Binary status cache error."""


class SequencerError(KoheronControllerError):
    """Sequencer compilation or transfer error."""


class SequencerCompileError(SequencerError):
    """Invalid KSEQ source, schema, or compiled image."""


class SequencerTransferError(SequencerError):
    """Sequencer image transfer or verification failure."""


class IpcRejectedError(RuntimeError):
    """Control explicitly rejected an IPC operation."""
