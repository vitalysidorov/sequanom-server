#!/usr/bin/env python3
import gzip
import io
from contextlib import contextmanager


@contextmanager
def gzip_input(path, mode="rb"):
    with open(path, "rb", buffering=1 << 20) as raw:
        with gzip.GzipFile(fileobj=raw, mode="rb") as stream:
            if mode == "rt":
                with io.TextIOWrapper(stream) as text:
                    yield text
            elif mode == "rb":
                yield stream
            else:
                raise ValueError(mode)
