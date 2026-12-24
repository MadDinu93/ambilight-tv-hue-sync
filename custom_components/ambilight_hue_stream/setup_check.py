"""Why the setup does not get on with a TV: what answers at its address, and a report about that.

Before the setup is finished there is no panel, so this is the only way to tell about a TV that cannot be set up.
Blocking network I/O, must run in the executor. The report is only shown; see `report.py` for what may be in it.
"""

from __future__ import annotations

import socket
from typing import Any
from urllib.parse import quote

import requests

from .discovery import PROBE_TIMEOUT, TV_INTERFACES, get, system_of
from .report import model_of, plain
from .tv import Tv, unauthorized

ISSUES = "https://github.com/MadDinu93/ambilight-tv-hue-sync/issues/new"


def _port(host: str, port: int) -> str:
    try:
        socket.create_connection((host, port), PROBE_TIMEOUT).close()
    except ConnectionRefusedError:
        return "closed"
    except (OSError, UnicodeError):  # the latter for something that cannot be an address
        return "no answer"
    return "open"


def _system(tv: Tv) -> tuple[str, dict | None]:
    response = get(tv.url("system"))
    try:
        system = system_of(response.json())
    except ValueError:
        system = None
    return f"HTTP {response.status_code}, {'Philips TV' if system else 'not the answer of a Philips TV'}", system


def _colors(tv: Tv) -> str:
    response = get(tv.url("ambilight/measured"))
    if unauthorized(response):
        return f"HTTP {response.status_code}, needs a pairing"
    try:
        offered = isinstance(response.json()["layer1"], dict)
    except (ValueError, KeyError, TypeError):
        offered = False
    return f"HTTP {response.status_code}, {'colors without a pairing' if offered else 'no colors'}"


def check_tv(host: str) -> dict[str, Any]:
    """`problem`: the error to show; `system`: what the TV tells about itself; `answers`: every request, for the report."""
    ports, answers, system = [], [], None
    for scheme, port, versions in TV_INTERFACES:
        ports.append(_port(host, port))
        answers.append(f"Port {port} ({scheme}): {ports[-1]}")
        if ports[-1] != "open":
            continue
        for version in versions:
            tv = Tv(host, scheme=scheme, port=port, version=version)
            path = "system"
            try:
                text, found = _system(tv)
                answers.append(f"{port}, version {version}, {path}: {text}")
                if found:
                    system = system or found
                    path = "colors"
                    answers.append(f"{port}, version {version}, {path}: {_colors(tv)}")
                    break
            except requests.RequestException as exc:  # only its kind: the text has the address in it
                answers.append(f"{port}, version {version}, {path}: {type(exc).__name__}")
                break  # another version would only wait as long again
    if system:
        problem = "pair_failed"  # it is there, so it must be the pairing
    else:
        problem = "tv_silent" if set(ports) == {"no answer"} else "not_a_tv"
    return {"problem": problem, "system": system, "answers": answers}


def build(
    *, check: dict[str, Any], problem: str, step: str, failure: str, wrong_pins: int, model: str | None, versions: tuple[str, str]
) -> str:
    """`failure` is what the pairing said, already without anything secret; `model` what the TV announces on the network."""
    system = check["system"] or {}
    if system:
        about = [
            f"System: {plain(system.get('platform'))}, API {plain(system.get('api'))}, Android {'yes' if system.get('android') else 'no'}",
            f"Lists Ambilight: {'yes' if system.get('ambilight') else 'no'}, pairing type: {plain(system.get('pairing'))}",
        ]
    else:
        about = ["System: unknown, it did not answer like a Philips TV"]
    return "\n".join([
        f"Ambilight TV + Hue Sync {versions[0]}, Home Assistant {versions[1]}",
        "",
        "[Setup]",
        f"Stopped at: {step}",
        f"Problem: {problem}",
        f"Pairing: {failure or 'not tried'}",
        f"PINs refused: {wrong_pins}",
        "",
        "[TV]",
        f"Model: {model_of(system.get('model'), system.get('name'), model)}",
        *about,
        "",
        "[Answers]",
        *check["answers"],
    ])


def issue_url(report: str) -> str:
    """A new issue on GitHub with the report filled in. Nothing is sent before the user submits it there."""
    body = f"TV model (on the sticker at the back, for example 55OLED806):\n\nWhat happens during the setup:\n\n```\n{report}\n```\n"
    return f"{ISSUES}?title={quote('TV setup report: ', safe='')}&body={quote(body, safe='')}"
