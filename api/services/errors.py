"""Shared service-layer exceptions.

These are safe to surface to API clients: messages never contain secrets,
API keys or tracebacks.
"""


class ServiceError(Exception):
    """Base class for recoverable service-layer failures."""

    status_code = 502

    def __init__(self, message: str):
        super().__init__(message)
        self.message = message


class RoutingError(ServiceError):
    status_code = 502


class RoutingTimeout(RoutingError):
    status_code = 504


class GeocodingError(ServiceError):
    status_code = 502


class NoStationsError(ServiceError):
    """Raised when no usable fuel stations are available for a route."""

    status_code = 503

    def __init__(self, message: str = "No geocoded fuel stations are available. "
                                      "Run the station import command first."):
        super().__init__(message)