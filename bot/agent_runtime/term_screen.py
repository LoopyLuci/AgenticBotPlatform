"""What a terminal program shows, as text: a small screen that understands the control codes programs send.

An agent cannot look at a terminal, and the raw bytes of a full-screen program are mostly cursor movement. `Screen` keeps the
grid of characters a person would see, plus the lines that scrolled off the top. Colours and styles are read and dropped.

    s = Screen(cols=100, rows=30); s.feed(text); s.text(); s.take_scrolled(); s.take_replies()

Covers what ConPTY and ordinary terminfo programs send: printing with wrapping, cursor movement, erasing, inserting and
deleting lines and characters, scroll regions, save / restore, the alternate screen, titles (dropped) and the two questions a
program may ask a terminal (its position and its kind), whose answers `take_replies` returns for the caller to send back.
"""
from __future__ import annotations

import unicodedata
from collections import deque

MAX_SCROLLED = 2000             # lines kept that scrolled off since they were last taken
_MAX_SEQUENCE = 4096            # an escape sequence longer than this is not one


def _width(ch: str) -> int:
    if unicodedata.combining(ch) or unicodedata.category(ch) in ("Cf", "Mn", "Me"):
        return 0
    return 2 if unicodedata.east_asian_width(ch) in ("W", "F") else 1


class Screen:
    def __init__(self, cols: int = 100, rows: int = 30) -> None:
        self.cols, self.rows = cols, rows
        self.grid = self._blank()
        self.x = self.y = 0
        self.top, self.bottom = 0, rows - 1
        self._saved = (0, 0)
        self._main: list | None = None          # the ordinary screen, kept while the alternate one shows
        self._pending = ""                      # an escape sequence whose end has not arrived
        self._wrap = False                      # the last column was written: the next character starts a new line
        self.scrolled: deque[str] = deque(maxlen=MAX_SCROLLED)
        self.lost = 0                           # scrolled lines dropped before they were taken
        self._replies: list[str] = []

    # ---- reading ------------------------------------------------------------------------------
    def text(self) -> str:
        lines = ["".join(r).rstrip() for r in self.grid]
        while lines and not lines[-1]:
            lines.pop()
        return "\n".join(lines)

    def take_scrolled(self) -> tuple[list[str], int]:
        """The lines that left the top since the last call, and how many older ones were dropped."""
        out, lost = list(self.scrolled), self.lost
        self.scrolled.clear()
        self.lost = 0
        return out, lost

    def take_replies(self) -> str:
        out = "".join(self._replies)
        self._replies.clear()
        return out

    # ---- writing ------------------------------------------------------------------------------
    def feed(self, data: str) -> None:
        data, self._pending = self._pending + data, ""
        i, n = 0, len(data)
        while i < n:
            ch = data[i]
            if ch == "\x1b":
                used = self._escape(data, i)
                if used == 0:
                    if n - i <= _MAX_SEQUENCE:
                        self._pending = data[i:]
                        return
                    used = 1
                i += used
                continue
            i += 1
            if ch == "\n" or ch in "\x0b\x0c":
                self._wrap = False
                self._down()
            elif ch == "\r":
                self.x, self._wrap = 0, False
            elif ch == "\b":
                self.x, self._wrap = max(0, self.x - 1), False
            elif ch == "\t":
                self.x = min(self.cols - 1, (self.x // 8 + 1) * 8)
            elif ch >= " " and ch != "\x7f":
                self._put(ch)

    def _put(self, ch: str) -> None:
        width = _width(ch)
        if width == 0:
            if self.x and not self._wrap:
                self.grid[self.y][self.x - 1] += ch
            return
        if self._wrap or self.x + width > self.cols:
            self.x, self._wrap = 0, False
            self._down()
        row = self.grid[self.y]
        row[self.x] = ch
        if width == 2 and self.x + 1 < self.cols:
            row[self.x + 1] = ""
        self.x += width
        if self.x >= self.cols:
            self.x, self._wrap = self.cols - 1, True

    def _escape(self, data: str, i: int) -> int:
        """Handle the sequence at data[i]; returns its length, or 0 when its end has not arrived."""
        if i + 1 >= len(data):
            return 0
        kind = data[i + 1]
        if kind == "[":
            j = i + 2
            while j < len(data) and not "@" <= data[j] <= "~":
                if data[j] < " ":                   # broken off by a control character
                    return j - i
                j += 1
            if j >= len(data):
                return 0
            self._csi(data[i + 2:j], data[j])
            return j - i + 1
        if kind in "]PX^_":                         # a title or another string: dropped up to its end
            for j in range(i + 2, len(data)):
                if data[j] == "\x07":
                    return j - i + 1
                if data[j] == "\x1b":
                    if j + 1 >= len(data):
                        return 0
                    return j - i + (2 if data[j + 1] == "\\" else 0)
            return 0
        if kind in " #%()*+-./":                    # character sets: one more character
            return 3 if i + 2 < len(data) else 0
        if kind == "7":
            self._saved = (self.x, self.y)
        elif kind == "8":
            self._move(*self._saved)
        elif kind == "D":
            self._down()
        elif kind == "E":
            self.x, self._wrap = 0, False
            self._down()
        elif kind == "M":
            if self.y == self.top:
                self._insert_lines(self.top, 1)
            else:
                self._move(self.x, self.y - 1)
        elif kind == "c":
            self.grid = self._blank()
            self.top, self.bottom = 0, self.rows - 1
            self._move(0, 0)
        return 2

    def _csi(self, params: str, final: str) -> None:
        private = params[:1] in ("?", ">", "=", "<")
        nums = []
        for part in params.lstrip("?>=<").split(";"):
            digits = part.split(":")[0].strip(" !\"$'")
            nums.append(min(int(digits), 9999) if digits.isascii() and digits.isdigit() else 0)
        first = nums[0]
        n = max(1, first)
        if private:
            if final in "hl" and params[0] == "?" and any(v in (47, 1047, 1049) for v in nums):
                self._alternate(final == "h")
            return
        if final == "A":
            self._move(self.x, max(self.top if self.y >= self.top else 0, self.y - n))
        elif final in "Be":
            self._move(self.x, min(self.bottom if self.y <= self.bottom else self.rows - 1, self.y + n))
        elif final in "Ca":
            self._move(self.x + n, self.y)
        elif final == "D":
            self._move(self.x - n, self.y)
        elif final == "E":
            self._move(0, self.y + n)
        elif final == "F":
            self._move(0, self.y - n)
        elif final in "G`":
            self._move(n - 1, self.y)
        elif final == "d":
            self._move(self.x, n - 1)
        elif final in "Hf":
            self._move((nums[1] if len(nums) > 1 and nums[1] else 1) - 1, n - 1)
        elif final == "J":
            if first == 0:
                self._erase(self.y, self.x, self.cols)
                self._clear_rows(self.y + 1, self.rows)
            elif first == 1:
                self._clear_rows(0, self.y)
                self._erase(self.y, 0, self.x + 1)
            elif first == 2:
                self._clear_rows(0, self.rows)
        elif final == "K":
            start, end = {0: (self.x, self.cols), 1: (0, self.x + 1), 2: (0, self.cols)}.get(first, (0, 0))
            self._erase(self.y, start, end)
        elif final == "X":
            self._erase(self.y, self.x, min(self.cols, self.x + n))
        elif final == "P":
            row = self.grid[self.y]
            del row[self.x:self.x + n]
            row.extend([" "] * (self.cols - len(row)))
        elif final == "@":
            row = self.grid[self.y]
            row[self.x:self.x] = [" "] * min(n, self.cols)
            del row[self.cols:]
        elif final == "L" and self.top <= self.y <= self.bottom:
            self._insert_lines(self.y, n)
        elif final == "M" and self.top <= self.y <= self.bottom:
            self._delete_lines(self.y, n)
        elif final == "S":
            self._delete_lines(self.top, n)
        elif final == "T":
            self._insert_lines(self.top, n)
        elif final == "r":
            top = n - 1
            bottom = (nums[1] if len(nums) > 1 and nums[1] else self.rows) - 1
            if 0 <= top < bottom < self.rows:
                self.top, self.bottom = top, bottom
                self._move(0, 0)
        elif final == "s":
            self._saved = (self.x, self.y)
        elif final == "u":
            self._move(*self._saved)
        elif final == "n" and first == 6:
            self._replies.append(f"\x1b[{self.y + 1};{self.x + 1}R")
        elif final == "n" and first == 5:
            self._replies.append("\x1b[0n")
        elif final == "c" and first == 0:
            self._replies.append("\x1b[?1;0c")

    # ---- the grid -----------------------------------------------------------------------------
    def _row(self) -> list[str]:
        return [" "] * self.cols

    def _blank(self) -> list[list[str]]:
        return [self._row() for _ in range(self.rows)]

    def _move(self, x: int, y: int) -> None:
        self.x = max(0, min(self.cols - 1, x))
        self.y = max(0, min(self.rows - 1, y))
        self._wrap = False

    def _erase(self, y: int, start: int, end: int) -> None:
        self._wrap = False
        self.grid[y][start:end] = [" "] * max(0, end - start)

    def _clear_rows(self, start: int, end: int) -> None:
        self._wrap = False
        for y in range(start, end):
            self.grid[y] = self._row()

    def _down(self) -> None:
        if self.y != self.bottom:
            self.y = min(self.rows - 1, self.y + 1)
            return
        gone = self.grid.pop(self.top)
        self.grid.insert(self.bottom, self._row())
        if self.top == 0 and self._main is None:    # a full-screen program's scrolling is not a history
            if len(self.scrolled) == self.scrolled.maxlen:
                self.lost += 1
            self.scrolled.append("".join(gone).rstrip())

    def _insert_lines(self, at: int, n: int) -> None:
        for _ in range(min(n, self.bottom - at + 1)):
            self.grid.pop(self.bottom)
            self.grid.insert(at, self._row())

    def _delete_lines(self, at: int, n: int) -> None:
        for _ in range(min(n, self.bottom - at + 1)):
            self.grid.pop(at)
            self.grid.insert(self.bottom, self._row())

    def _alternate(self, on: bool) -> None:
        if on and self._main is None:
            self._main = [self.grid, self.x, self.y]
            self.grid = self._blank()
        elif not on and self._main is not None:
            self.grid, x, y = self._main
            self._main = None
            self._move(x, y)
        self.top, self.bottom = 0, self.rows - 1
