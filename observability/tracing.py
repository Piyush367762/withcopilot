"""OpenTelemetry setup + helpers that trace every agent node and routing decision.

OTEL_EXPORTER = none (default) | console | otlp | gcp (Cloud Trace)
"""
from __future__ import annotations

import functools
import os

from opentelemetry import trace
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import BatchSpanProcessor, ConsoleSpanExporter, SimpleSpanProcessor

_configured = False


def setup_tracing(service_name: str = "ops-copilot", extra_processor=None) -> None:
    global _configured
    if _configured:
        return
    provider = TracerProvider(resource=Resource.create({"service.name": service_name}))
    kind = os.getenv("OTEL_EXPORTER", "none")
    if kind == "console":
        provider.add_span_processor(SimpleSpanProcessor(ConsoleSpanExporter()))
    elif kind == "otlp":
        from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
        provider.add_span_processor(BatchSpanProcessor(OTLPSpanExporter()))
    elif kind == "gcp":
        from opentelemetry.exporter.cloud_trace import CloudTraceSpanExporter
        provider.add_span_processor(BatchSpanProcessor(CloudTraceSpanExporter()))
    if extra_processor is not None:
        provider.add_span_processor(extra_processor)
    trace.set_tracer_provider(provider)
    _configured = True


def tracer():
    return trace.get_tracer("ops-copilot")


def traced_node(name: str, mode: str):
    """Wrap a LangGraph node: one span per execution with state-transition attributes."""
    def deco(fn):
        @functools.wraps(fn)
        async def wrapper(state):
            with tracer().start_as_current_span(f"agent.{name}") as span:
                span.set_attribute("agent.node", name)
                span.set_attribute("agent.mode", mode)
                span.set_attribute("state.steps_before", state.get("steps", 0))
                span.set_attribute("state.cursor_before", state.get("cursor", 0))
                span.set_attribute("state.iteration", state.get("iteration", 0))
                update = await fn(state)
                span.set_attribute("state.steps_after", update.get("steps", state.get("steps", 0)))
                span.set_attribute("state.cursor_after", update.get("cursor", state.get("cursor", 0)))
                span.set_attribute("state.changed_keys", ",".join(sorted(update)))
                return update
        return wrapper
    return deco


def traced_router(name: str):
    """Wrap a conditional edge so each routing decision is recorded as a span event."""
    def deco(fn):
        @functools.wraps(fn)
        def wrapper(state):
            dest = fn(state)
            span = trace.get_current_span()
            with tracer().start_as_current_span(f"route.{name}") as rs:
                rs.set_attribute("route.from", name)
                rs.set_attribute("route.to", dest)
            return dest
        return wrapper
    return deco


def traced_tool_call(tool: str, args: dict):
    span = tracer().start_as_current_span(f"tool.{tool}")
    return span
