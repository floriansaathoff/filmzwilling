from __future__ import annotations

import json
import shutil
import socket
import subprocess
import threading
import time
from pathlib import Path

import pytest

pytestmark = pytest.mark.e2e

SCRIPT = Path(__file__).parent / "e2e" / "rate_flow.mjs"
PLAYER_SCRIPT = Path(__file__).parent / "e2e" / "player_pad.mjs"
DATA_SCIENCE_SCRIPT = Path(__file__).parent / "e2e" / "datascience_pad.mjs"
PHONE_SCRIPT = Path(__file__).parent / "e2e" / "phone_layout.mjs"
WATCH_SCRIPT = Path(__file__).parent / "e2e" / "watch_pad.mjs"
SEARCH_SCRIPT = Path(__file__).parent / "e2e" / "search_pad.mjs"
TWIN_SCRIPT = Path(__file__).parent / "e2e" / "twin_filters.mjs"
PROFILES_SCRIPT = Path(__file__).parent / "e2e" / "profiles_pad.mjs"

RATE_BASE_SCRIPT = Path(__file__).parent / "e2e" / "rate_base.mjs"
PAD_CARRY_SCRIPT = Path(__file__).parent / "e2e" / "pad_carry.mjs"


def playwright_available() -> bool:
    node = shutil.which("node")
    if not node:
        return False
    probe = subprocess.run(
        [node, "-e", "require('playwright').chromium.executablePath()"],
        capture_output=True,
        timeout=30,
    )
    return probe.returncode == 0


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def run_against_demo(tmp_path: Path, script: Path) -> dict:
    import uvicorn

    from filmzwilling.demo import prepare_demo
    from filmzwilling.service import FilmService
    from filmzwilling.web.app import create_app

    settings = prepare_demo(tmp_path / "demo")
    app = create_app(FilmService(settings))
    port = free_port()
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning"))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    for _ in range(100):
        if server.started:
            break
        time.sleep(0.05)
    try:
        result = subprocess.run(
            ["node", str(script), f"http://127.0.0.1:{port}"],
            capture_output=True,
            text=True,
            timeout=120,
        )
        assert result.returncode == 0, result.stderr + result.stdout
        info: dict = json.loads(result.stdout.strip().splitlines()[-1])
        assert info["ok"] is True
        return info
    finally:
        server.should_exit = True
        thread.join(timeout=10)


def test_keyboard_rating_flow(tmp_path: Path) -> None:
    if not playwright_available():
        pytest.skip("Playwright für Node ist nicht installiert")
    info = run_against_demo(tmp_path, SCRIPT)
    assert info["switchMs"] < 1000


def test_trailer_player_and_controller(tmp_path: Path) -> None:
    if not playwright_available():
        pytest.skip("Playwright für Node ist nicht installiert")
    run_against_demo(tmp_path, PLAYER_SCRIPT)


def test_settings_and_data_science_with_controller(tmp_path: Path) -> None:
    if not playwright_available():
        pytest.skip("Playwright für Node ist nicht installiert")
    run_against_demo(tmp_path, DATA_SCIENCE_SCRIPT)


def test_phone_layout_and_controller(tmp_path: Path) -> None:
    if not playwright_available():
        pytest.skip("Playwright für Node ist nicht installiert")
    run_against_demo(tmp_path, PHONE_SCRIPT)


def test_search_with_controller_and_phone(tmp_path: Path) -> None:
    if not playwright_available():
        pytest.skip("Playwright für Node ist nicht installiert")
    run_against_demo(tmp_path, SEARCH_SCRIPT)


def test_twin_filters_with_controller_and_phone(tmp_path: Path) -> None:
    if not playwright_available():
        pytest.skip("Playwright für Node ist nicht installiert")
    run_against_demo(tmp_path, TWIN_SCRIPT)


def test_profiles_with_controller_and_phone(tmp_path: Path) -> None:
    if not playwright_available():
        pytest.skip("Playwright für Node ist nicht installiert")
    run_against_demo(tmp_path, PROFILES_SCRIPT)


def test_open_film_at_provider_with_controller(tmp_path: Path) -> None:
    if not playwright_available():
        pytest.skip("Playwright für Node ist nicht installiert")
    run_against_demo(tmp_path, WATCH_SCRIPT)


def test_quality_bar_and_year_filter(tmp_path: Path) -> None:
    if not playwright_available():
        pytest.skip("Playwright für Node ist nicht installiert")
    run_against_demo(tmp_path, RATE_BASE_SCRIPT)


def test_held_button_does_not_act_on_the_next_page(tmp_path: Path) -> None:
    if not playwright_available():
        pytest.skip("Playwright für Node ist nicht installiert")
    run_against_demo(tmp_path, PAD_CARRY_SCRIPT)
