import pytest
from types import SimpleNamespace
from gui.terminal_widget import TerminalWidget


@pytest.mark.parametrize('shape', ['block', 'line'])
def test_cursor_blink_and_visibility(qapp, shape):
    widget = TerminalWidget(SimpleNamespace(settings={'cursor_shape': shape}))
    widget.show()
    widget.setPlainText('abc ')
    widget.set_terminal_cursor(0, 1)
    assert widget._cursor_timer.isActive() and widget._cursor_on
    assert bool(widget.extraSelections()) == (shape == 'block')
    widget._cursor_timer.timeout.emit()
    assert not widget._cursor_on and not widget.extraSelections()
    widget.set_terminal_cursor(0, 2)  # a remote redraw must not restart the cycle
    assert not widget._cursor_on
    widget._cursor_timer.timeout.emit()
    assert widget._cursor_on
    widget.set_terminal_cursor(0, 0, False)
    assert not widget._cursor_timer.isActive() and not widget.extraSelections()
    widget.close()
