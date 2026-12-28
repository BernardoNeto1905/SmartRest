"""Traces no formato OpenTelemetry (OTLP/JSON), que o Jaeger recebe em /v1/traces.

O SDK do OpenTelemetry exporta em threads, que não existem nos Workers; aqui os spans
juntam-se durante o pedido e são enviados de uma vez no fim.
"""

import json
import os
import time
from contextlib import contextmanager
from contextvars import ContextVar

_last = 0
_current: ContextVar["Trace | None"] = ContextVar("trace", default=None)


def clock() -> int:
    """Nanossegundos desde 1970. O relógio dos Workers pode recuar uns milissegundos."""
    global _last
    _last = max(_last, time.time_ns())
    return _last


class Span:
    def __init__(self, name: str, parent: str | None, kind: int, attributes: dict):
        self.id, self.parent, self.name, self.kind = os.urandom(8).hex(), parent, name, kind
        self.attributes, self.error = attributes, None
        self.start = self.end = clock()

    def set(self, **attributes) -> None:
        self.attributes.update(attributes)


class Trace:
    def __init__(self):
        self.id = os.urandom(16).hex()
        self.spans: list[Span] = []
        self.stack: list[Span] = []

    def payload(self) -> str:
        def value(v):
            if isinstance(v, bool):
                return {"boolValue": v}
            if isinstance(v, int):
                return {"intValue": str(v)}
            return {"doubleValue": v} if isinstance(v, float) else {"stringValue": str(v)}

        def attributes(values: dict):
            return [{"key": k, "value": value(v)} for k, v in values.items() if v is not None]

        return json.dumps({"resourceSpans": [{
            "resource": {"attributes": attributes({"service.name": "smartrest-api"})},
            "scopeSpans": [{"scope": {"name": "smartrest"}, "spans": [{
                "traceId": self.id, "spanId": s.id, "parentSpanId": s.parent or "", "name": s.name,
                "kind": s.kind, "startTimeUnixNano": str(s.start), "endTimeUnixNano": str(s.end),
                "attributes": attributes(s.attributes),
                "status": {"code": 2, "message": s.error} if s.error else {}} for s in self.spans]}]}]})


@contextmanager
def trace(name: str, kind: int = 2, **attributes):
    """Começa um trace novo. kind: 1 interno, 2 servidor, 3 cliente."""
    current = Trace()
    token = _current.set(current)
    try:
        with span(name, kind, **attributes):
            yield current
    finally:
        _current.reset(token)


@contextmanager
def span(name: str, kind: int = 1, **attributes):
    current = _current.get()
    item = Span(name, current.stack[-1].id if current and current.stack else None, kind, attributes)
    if current is None:  # fora de um trace não se regista nada
        yield item
        return
    current.spans.append(item)
    current.stack.append(item)
    try:
        yield item
    except Exception as exc:
        item.error = str(exc) or type(exc).__name__
        raise
    finally:
        item.end = clock()
        current.stack.pop()
