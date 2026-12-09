"""Validate bounded OTLP/HTTP acknowledgements while the SDK owns delivery and retries."""

from __future__ import annotations

from collections.abc import Sequence

import requests
from google.protobuf.message import DecodeError
from opentelemetry.exporter.otlp.proto.http.trace_exporter import (
    _OTEL_PYTHON_EXPORTER_OTLP_HTTP_TRACES_CREDENTIAL_PROVIDER,
    OTLPSpanExporter,
    _load_session_from_envvar,
)
from opentelemetry.proto.collector.trace.v1.trace_service_pb2 import ExportTraceServiceResponse
from opentelemetry.sdk.trace import ReadableSpan
from opentelemetry.sdk.trace.export import SpanExportResult

from app.infrastructure.llm.trace_delivery import UnconfirmedBatch

_MAX_ACK_BYTES = 64 * 1024


class AcknowledgedOTLPSpanExporter(OTLPSpanExporter):
    def __init__(self, endpoint: str, timeout: float) -> None:
        # Preserve the pinned SDK's configured credential provider, TLS and headers.
        session = _load_session_from_envvar(
            _OTEL_PYTHON_EXPORTER_OTLP_HTTP_TRACES_CREDENTIAL_PROVIDER
        )
        session = session if session is not None else requests.Session()
        session.stream = True
        session.hooks["response"].append(self._read_ack)
        self._rejected: int | None = None
        super().__init__(endpoint=endpoint, timeout=timeout, session=session)

    def _read_ack(self, response: requests.Response, **kwargs: object) -> None:
        self._rejected = None
        # The HTTP reason phrase and protobuf error_message are untrusted collector text.
        response.reason = f"HTTP {response.status_code}"
        try:
            if response.status_code != 200:
                return
            body = bytearray()
            for chunk in response.iter_content(chunk_size=8192):
                if len(body) + len(chunk) > _MAX_ACK_BYTES:
                    return
                body.extend(chunk)
            mime = response.headers.get("Content-Type", "").split(";")[0].strip().lower()
            if (mime and mime != "application/x-protobuf") or (body and not mime):
                return
            ack = ExportTraceServiceResponse.FromString(bytes(body))
            self._rejected = ack.partial_success.rejected_spans
        except (DecodeError, requests.RequestException, OSError):
            pass  # Headers arrived, but delivery of this batch cannot be confirmed.
        finally:
            response.close()

    def export(self, spans: Sequence[ReadableSpan]) -> SpanExportResult:
        self._rejected = None
        result = super().export(spans)
        if result == SpanExportResult.SUCCESS and self._rejected != 0:
            rejected = self._rejected
            if rejected is not None and not 0 < rejected <= len(spans):
                rejected = None
            raise UnconfirmedBatch(rejected)
        return result
