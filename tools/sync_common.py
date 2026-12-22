#!/usr/bin/env python3
"""Inline the shared JS sources into the HTML pages (SPEC.md section 1).

Marker pairs (each pair sits inside its own <script> element):

    /*RD-COMMON-BEGIN*/ ... /*RD-COMMON-END*/              <- src/rdcommon.js    -> viewer.html, host/host.html
    /*RD-VIEWER-INPUT-BEGIN*/ ... /*RD-VIEWER-INPUT-END*/  <- src/viewer-input.js -> viewer.html

Everything between a BEGIN marker and its END marker is replaced with "\\n" + source + "\\n".
Never hand-edit between the markers: edit the source file and run this tool again.

Usage:
    python tools/sync_common.py            update the pages
    python tools/sync_common.py --check    only report; exit 1 if any page is out of date
    python tools/sync_common.py --strict   a missing source/page/marker pair is an error (exit 2)
    python tools/sync_common.py --root DIR project root (default: the parent of this tools/ folder)

Exit codes: 0 = ok (missing files are warned about and skipped unless --strict),
            1 = --check found an out-of-date page, 2 = error (refused source, malformed markers, ...).
Nothing is written unless every page could be processed. Python 3.8+, standard library only.
"""
from __future__ import annotations

import argparse
import io
import os
import shutil
import sys
import tempfile
from typing import Dict, List, Optional, Tuple

# (marker name, source path, target pages) - paths are relative to the project root, '/'-separated.
JOBS = (
    ("RD-COMMON", "src/rdcommon.js", ("viewer.html", "host/host.html")),
    ("RD-VIEWER-INPUT", "src/viewer-input.js", ("viewer.html",)),
)

EXIT_OK = 0
EXIT_STALE = 1
EXIT_ERROR = 2


class SyncError(Exception):
    """A problem that makes syncing unsafe (always fatal)."""


class MissingMarkers(Exception):
    """The page has no marker pair for this source (warning unless --strict)."""


def marker_pair(name: str) -> Tuple[str, str]:
    return "/*%s-BEGIN*/" % name, "/*%s-END*/" % name


ALL_MARKERS = tuple(m for job in JOBS for m in marker_pair(job[0]))


def _warn(msg: str) -> None:
    sys.stderr.write("sync_common: warning: %s\n" % msg)


def _error(msg: str) -> None:
    sys.stderr.write("sync_common: error: %s\n" % msg)


def _path(root: str, rel: str) -> str:
    return os.path.join(root, *rel.split("/"))


def read_text(path: str) -> str:
    """Read UTF-8 text exactly (no newline translation)."""
    try:
        with io.open(path, "r", encoding="utf-8", newline="") as fh:
            return fh.read()
    except UnicodeDecodeError as exc:
        raise SyncError("%s is not valid UTF-8 (%s)" % (path, exc))


def write_text_atomic(path: str, text: str) -> None:
    """Write UTF-8 text exactly (no newline translation) via a temp file + os.replace."""
    directory = os.path.dirname(os.path.abspath(path))
    fd, tmp = tempfile.mkstemp(prefix="." + os.path.basename(path) + ".", suffix=".tmp", dir=directory)
    try:
        with io.open(fd, "w", encoding="utf-8", newline="") as fh:
            fh.write(text)
        try:
            shutil.copymode(path, tmp)
        except OSError:
            pass
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def source_problem(text: str) -> Optional[str]:
    """Why a source must not be inlined into an inline <script> element (None if it is fine)."""
    for marker in ALL_MARKERS:
        if marker in text:
            return "it contains the marker %s" % marker
    low = text.lower()
    if "</script" in low:
        return "it contains '</script' (would end the inline <script> element early)"
    if "<!--" in low and "<script" in low:
        return "it contains both '<!--' and '<script' (HTML script double-escape hazard)"
    return None


def replace_between(text: str, name: str, source: str) -> str:
    """Return text with everything between the marker pair replaced by "\\n" + source + "\\n"."""
    begin, end = marker_pair(name)
    n_begin = text.count(begin)
    n_end = text.count(end)
    if n_begin == 0 and n_end == 0:
        raise MissingMarkers(name)
    if n_begin != 1 or n_end != 1:
        raise SyncError("expected exactly one %s and one %s, found %d and %d" % (begin, end, n_begin, n_end))
    start = text.index(begin) + len(begin)
    stop = text.index(end)
    if stop < start:
        raise SyncError("%s appears before %s" % (end, begin))
    low = text.lower()
    open_tag = low.rfind("<script", 0, start)
    if open_tag < 0 or low.rfind("</script", 0, start) > open_tag:
        raise SyncError("%s is not inside a <script> element" % begin)
    if "</script" in low[start:stop]:
        raise SyncError("the %s markers span more than one <script> element" % name)
    if low.find("</script", stop) < 0:
        raise SyncError("%s is not inside a <script> element" % end)
    return text[:start] + "\n" + source + "\n" + text[stop:]


def run(root: str, check: bool = False, strict: bool = False, out=None) -> int:
    out = out if out is not None else sys.stdout
    missing = False

    # 1. Load and vet every available source.
    sources: Dict[str, str] = {}
    for name, src_rel, _targets in JOBS:
        src_path = _path(root, src_rel)
        if not os.path.isfile(src_path):
            _warn("source %s not found; skipping the %s markers" % (src_rel, name))
            missing = True
            continue
        try:
            text = read_text(src_path)
        except (OSError, SyncError) as exc:
            _error(str(exc))
            return EXIT_ERROR
        if text.startswith("﻿"):
            text = text[1:]
        problem = source_problem(text)
        if problem:
            _error("refusing to inline %s: %s" % (src_rel, problem))
            return EXIT_ERROR
        sources[name] = text

    # 2. Group marker names by target page (preserving order).
    per_target: List[Tuple[str, List[str]]] = []
    for name, _src_rel, targets in JOBS:
        if name not in sources:
            continue
        for target_rel in targets:
            for entry in per_target:
                if entry[0] == target_rel:
                    entry[1].append(name)
                    break
            else:
                per_target.append((target_rel, [name]))

    # 3. Compute every new page first; write nothing if anything is wrong.
    planned: List[Tuple[str, str, str, str]] = []  # (target_rel, path, old, new)
    for target_rel, names in per_target:
        path = _path(root, target_rel)
        if not os.path.isfile(path):
            _warn("target %s not found; skipped" % target_rel)
            missing = True
            continue
        try:
            old = read_text(path)
        except (OSError, SyncError) as exc:
            _error(str(exc))
            return EXIT_ERROR
        new = old
        for name in names:
            try:
                new = replace_between(new, name, sources[name])
            except MissingMarkers:
                begin, end = marker_pair(name)
                _warn("%s has no %s ... %s markers; skipped" % (target_rel, begin, end))
                missing = True
            except SyncError as exc:
                _error("%s: %s" % (target_rel, exc))
                return EXIT_ERROR
        planned.append((target_rel, path, old, new))

    if strict and missing:
        _error("--strict: a source, page or marker pair is missing (see warnings above)")
        return EXIT_ERROR

    # 4. Report / write.
    stale = False
    for target_rel, path, old, new in planned:
        if new == old:
            out.write("up to date: %s\n" % target_rel)
        elif check:
            out.write("OUT OF DATE: %s (run: python tools/sync_common.py)\n" % target_rel)
            stale = True
        else:
            try:
                write_text_atomic(path, new)
            except OSError as exc:
                _error("cannot write %s: %s" % (target_rel, exc))
                return EXIT_ERROR
            out.write("updated: %s\n" % target_rel)
    return EXIT_STALE if stale else EXIT_OK


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        description="Inline src/rdcommon.js and src/viewer-input.js into viewer.html and host/host.html."
    )
    parser.add_argument("--check", action="store_true", help="do not write; exit 1 if any page is out of date")
    parser.add_argument("--strict", action="store_true", help="treat a missing source/page/marker pair as an error")
    parser.add_argument("--root", default=None, help="project root (default: parent of this tools/ folder)")
    args = parser.parse_args(argv)
    root = args.root or os.path.join(os.path.dirname(os.path.abspath(__file__)), os.pardir)
    return run(os.path.abspath(root), check=args.check, strict=args.strict)


if __name__ == "__main__":
    sys.exit(main())
