"""Small, low-cardinality application metrics."""

from functools import lru_cache
from typing import Any

from opentelemetry import metrics
from opentelemetry.sdk.metrics import MeterProvider
from opentelemetry.sdk.metrics.export import PeriodicExportingMetricReader
from opentelemetry.sdk.resources import Resource

from vouch.config import settings


@lru_cache(maxsize=1)
def get_meter():
    return metrics.get_meter(settings.otel_service_name)


def setup_metrics() -> None:
    if isinstance(metrics.get_meter_provider(), MeterProvider):
        return

    from opentelemetry.exporter.otlp.proto.http.metric_exporter import OTLPMetricExporter

    reader = PeriodicExportingMetricReader(OTLPMetricExporter())
    resource = Resource.create({"service.name": settings.otel_service_name})
    metrics.set_meter_provider(MeterProvider(resource=resource, metric_readers=[reader]))


@lru_cache(maxsize=None)
def counter(name: str, description: str):
    return get_meter().create_counter(name, description=description)


@lru_cache(maxsize=None)
def histogram(name: str, description: str, unit: str = "ms"):
    return get_meter().create_histogram(name, description=description, unit=unit)


def record_counter(name: str, description: str, *, value: int = 1, attributes: dict[str, Any] | None = None) -> None:
    counter(name, description).add(value, attributes or {})


def record_duration(name: str, description: str, duration_ms: float, *, attributes: dict[str, Any] | None = None) -> None:
    histogram(name, description).record(duration_ms, attributes or {})
