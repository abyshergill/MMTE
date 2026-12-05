from types import SimpleNamespace
from unittest.mock import Mock
from PyQt6.QtCore import QPoint
from PyQt6.QtTest import QTest


def test_wheel_burst_only_paints_once(terminal_session, monkeypatch):
    s = terminal_session
    s.append('example\r\n' * (s.rows + 80))
    render = Mock()
    monkeypatch.setattr(s, 'render', render)
    event = SimpleNamespace(angleDelta=lambda: QPoint(0, 120), pixelDelta=lambda: QPoint())
    for _ in range(6):
        s.terminal.scroll_wheel(event)
    assert s.scroll_offset == 18
    render.assert_not_called()
    QTest.qWait(80)
    render.assert_called_once()


def test_boundary_skips_render(terminal_session, monkeypatch):
    render = Mock()
    monkeypatch.setattr(terminal_session, 'render', render)
    assert not terminal_session.scroll_history(-3)
    render.assert_not_called()
