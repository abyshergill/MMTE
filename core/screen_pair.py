"""One pyte parser, independent shell and full-screen editor buffers."""
import pyte


class ScreenPair:
    def __init__(self, columns, lines, send_reply=None):
        self.primary = pyte.HistoryScreen(columns, lines, history=5000, ratio=0.5)
        if send_reply is not None:
            self.primary.write_process_input = send_reply
        self.active = self.primary

    def __getattr__(self, name):
        # Stream caches bound callbacks at attach time; resolve their target at dispatch.
        attr = getattr(self.active, name)
        if callable(attr):
            return lambda *a, **kw: getattr(self.active, name)(*a, **kw)
        return attr

    @property
    def alternate(self):
        return self.active is not self.primary

    def _mode(self, enable, modes, private):
        for mode in modes:
            if private and mode in (47, 1047, 1049):
                if enable and not self.alternate:
                    self.active = pyte.HistoryScreen(self.primary.columns, self.primary.lines, history=0)
                    self.active.write_process_input = self.primary.write_process_input
                    self.active.mode = self.primary.mode.copy()
                elif not enable:
                    self.active = self.primary
            else:
                method = self.active.set_mode if enable else self.active.reset_mode
                method(mode, private=private)

    def set_mode(self, *modes, private=False):
        self._mode(True, modes, private)

    def reset_mode(self, *modes, private=False):
        self._mode(False, modes, private)

    def reset(self):
        self.active = self.primary
        self.primary.reset()

    def resize(self, lines, columns):
        self.primary.resize(lines, columns)
        if self.alternate:
            self.active.resize(lines, columns)


def qt_column(row, column):
    """Convert pyte display cells to Qt UTF-16 offsets, skipping wide continuations."""
    if column > 0 and not row[column].data:
        column -= 1
    return len(''.join(row[i].data for i in range(column)).encode('utf-16-le')) // 2
