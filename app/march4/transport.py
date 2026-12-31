"""Local byte transport for isolated policies. No model gets a host handle."""

from __future__ import annotations

import math
from threading import Lock, Thread
from time import monotonic
from typing import Protocol

MAX_FRAME = 1 << 20
class Model(Protocol):
    def exchange(self, payload: bytes, *, timeout: float, max_bytes: int) -> bytes: ...


class TransportError(Exception):
    """No trusted complete response. Do not infer success or release a hold."""

    def __init__(self, code: str):
        super().__init__(code)
        self.code = code


def _deadline(payload, timeout, max_bytes):
    if type(payload) is not bytes or len(payload) > MAX_FRAME:
        raise ValueError("invalid request frame")
    if type(max_bytes) is not int or not 0 < max_bytes <= MAX_FRAME:
        raise ValueError("invalid response limit")
    if type(timeout) not in (int, float) or not 0 < timeout <= 86400 or not math.isfinite(timeout):
        raise ValueError("invalid timeout")
    return monotonic() + timeout


def _bounded(call, deadline, stop=None):
    # Keep I/O out of the caller's thread. A stalled read/write must time out too.
    if monotonic() >= deadline:
        raise TransportError("timeout")
    replies = []

    def work():
        try:
            replies.append(call())
        except TransportError as error:
            replies.append(error)
        except BaseException:
            replies.append(TransportError("crash"))

    task = Thread(target=work, daemon=True)
    task.start()
    task.join(max(0, deadline - monotonic()))
    if task.is_alive() or monotonic() >= deadline:
        if stop:
            stop()
            task.join()
        raise TransportError("timeout")
    reply = replies[0]
    if isinstance(reply, TransportError):
        raise reply
    return reply


class InProcess:
    """Only for trusted, bounded fixtures. A timeout discards a thread's eventual reply."""

    def __init__(self, policy):
        if not callable(policy):
            raise ValueError("expected a byte policy")
        self.policy = policy
        self._actor = None
        self._binding = Lock()

    def bind(self, actor):
        """Do not accidentally reuse a stateful local policy for another actor."""
        with self._binding:
            if self._actor is not None and self._actor != actor:
                raise ValueError("use separate in-process contexts")
            self._actor = actor

    def exchange(self, payload: bytes, *, timeout: float, max_bytes: int) -> bytes:
        deadline = _deadline(payload, timeout, max_bytes)
        answer = _bounded(lambda: self.policy(payload), deadline)
        if type(answer) is not bytes:
            raise TransportError("framing")
        if len(answer) > max_bytes:
            raise TransportError("oversize")
        return answer


def exchange(model: Model, payload: bytes, *, timeout: float, max_bytes: int) -> bytes:
    """Enforce a host deadline even for a replacement that ignores its contract."""
    if type(model) is InProcess:
        return model.exchange(payload, timeout=timeout, max_bytes=max_bytes)
    deadline = _deadline(payload, timeout, max_bytes)
    return _bounded(lambda: model.exchange(payload, timeout=timeout, max_bytes=max_bytes), deadline)
