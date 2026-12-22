"""Opt-in live official-browser acceptance tests.
Run with MAVERICK_RUN_LIVE_HARDWARE_ACCEPTANCE=1; skipped in deterministic CI.
"""
import os
import pytest
from electrical_design.hardware_evidence_research import PlaywrightHeadlessBrowserProvider

pytestmark = pytest.mark.skipif(os.getenv('MAVERICK_RUN_LIVE_HARDWARE_ACCEPTANCE') != '1', reason='live hardware acceptance is opt-in')

@pytest.mark.parametrize('url,needles', [
    ('https://www.t-hobby.com/products/fpv-brushless-motor-v2207-v2', ('V2207','2550')),
    ('https://www.hobbywing.com/en/Search?keys=XRotor', ('30902063','XRotor')),
    ('https://www.st.com/en/microcontrollers-microprocessors/stm32g0b1cb.html', ('STM32G0B1CBT6','1.7')),
])
def test_official_manufacturer_pages_render_in_bounded_browser(url, needles):
    cap=PlaywrightHeadlessBrowserProvider.capability()
    if cap.get('available') is not True: pytest.skip(f"browser unavailable: {cap}")
    artifact=PlaywrightHeadlessBrowserProvider().render(url, timeout_seconds=8.0, max_bytes=4_000_000)
    text=artifact.content.decode('utf-8','ignore')
    assert artifact.rendered is True
    assert all(n.casefold() in text.casefold() for n in needles)
