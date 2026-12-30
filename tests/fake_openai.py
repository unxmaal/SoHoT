"""Scriptable fake OpenAI server on 127.0.0.1 for tests."""
from __future__ import annotations


class FakeOpenAI:
    def __init__(self):
        raise NotImplementedError

    def __enter__(self):
        raise NotImplementedError

    def __exit__(self, *exc):
        raise NotImplementedError

    @property
    def url(self):
        raise NotImplementedError

    def reply(self, fn):
        raise NotImplementedError

    def delay(self, x):
        raise NotImplementedError

    def interval(self, s):
        raise NotImplementedError

    def info(self, d):
        raise NotImplementedError
