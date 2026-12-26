"""Process startup for the shared observability stack."""

from vouch.logger import configure_logging
from vouch.metrics import setup_metrics
from vouch.telemetry import setup_telemetry


def initialize_observability() -> None:
    """Run initialize observability."""
    configure_logging()
    setup_telemetry()
    setup_metrics()
