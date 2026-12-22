"""Shared pytest setup for RemoteDroid Python tests (owned by the server agent).

* Puts <project>/host on sys.path so tests can `import rdproto`, `import rdinput`, ...
* Provides small generic fixtures (paths, free TCP ports).

Tests never inject real input: use RecordingBackend / dry_run backends only.
"""
from __future__ import annotations

import os
import socket
import sys

import pytest

PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
HOST_DIR = os.path.join(PROJECT_ROOT, "host")

if HOST_DIR not in sys.path:
    sys.path.insert(0, HOST_DIR)


def find_free_port() -> int:
    """An OS-assigned free TCP port on 127.0.0.1 (racy by nature, fine for tests)."""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@pytest.fixture
def project_root() -> str:
    return PROJECT_ROOT


@pytest.fixture
def host_dir() -> str:
    return HOST_DIR


@pytest.fixture
def free_port() -> int:
    return find_free_port()
