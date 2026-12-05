def test_terminal_bar_sync(terminal_session):
    s = terminal_session
    bar = s.terminal.create_history_bar(s.frame)
    s.render()
    assert not bar.isEnabled()
    s.append('test line\r\n' * (s.rows + 80))
    s.render()
    assert bar.isEnabled() and bar.value() == bar.maximum() == len(s.screen.history.top)
    assert bar.pageStep() == s.rows
    bar.setValue(0)
    assert s.scroll_offset == bar.maximum()
    bar.setValue(bar.maximum())
    assert s.scroll_offset == 0
    s.scroll_history(6)
    assert bar.value() == bar.maximum() - 6
    s.clear_screen()
    assert bar.maximum() == 0 and not bar.isEnabled()
