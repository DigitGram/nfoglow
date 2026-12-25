# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 DigitGram
"""From bytes to text: CP437 or UTF-8 (and NFOs broken by a wrong encoding), ANSI art with its colours and cursor
moves, and the NFO inside a ZIP or a pyReScene .srr. No drawing here."""
import os
import re
import zipfile

from core import VGA, is_art

NFO_SUFFIXES = (".nfo", ".diz", ".ans", ".asc")
ARCHIVES = (".zip", ".srr")
BROWSE_SUFFIXES = (*NFO_SUFFIXES, ".srr")   # what the arrow keys step through in a folder
MAX_MEMBER = 4 * 1024 * 1024   # largest NFO read from a ZIP; guards against zip bombs
MAX_SRR = 64 * 1024 * 1024     # an SRR stores proof pictures too; MAX_MEMBER holds for the NFO in it
MAX_ROWS = 10000               # ANSI art ends here, so a bad file cannot make millions of lines
MAX_CELLS = 2_000_000          # ANSI lines end here: a SAUCE width of 65535 times 10000 rows would fill the memory


LABELS = {"cp437": "CP437", "cp850": "CP850", "latin-1": "Latin-1", "utf-8": "UTF-8"}   # the encodings to choose from
PORTAL_DOCS = f"/run/user/{os.getuid()}/doc/"


def real_path(path):
    """A file opened through the file manager or the file chooser of a Flatpak arrives as /run/user/N/doc/ID/NAME (the
    document portal), a folder that holds only that file: the arrow keys would find no other NFO. The portal keeps the
    real path of the file; it is used when the sandbox can read it (the Flatpak has the home folder read-only)."""
    if not path.startswith(PORTAL_DOCS):
        return path
    try:
        host = os.fsdecode(os.getxattr(path, "user.document-portal.host-path")).rstrip("\0")
        # the sandbox has its own /usr, /etc and /tmp: a file of the same name there is not the one that was opened
        same = os.path.isfile(host) and os.stat(host).st_size == os.stat(path).st_size
    except OSError:
        return path
    return host if same else path


def decode(data, enc="auto"):
    """bytes -> (text, encoding label, SAUCE width or None).
    Auto: UTF-16 with its mark at the start ("Unicode" in the old Windows Notepad), UTF-8 when the bytes are valid
    UTF-8, else CP437 (the NFO standard)."""
    width = None
    if len(data) >= 128 and data[-128:].startswith(b"SAUCE00"):
        width = int.from_bytes(data[-128 + 96:-128 + 98], "little") or None   # TInfo1 = columns for ANSI
        data = data[:-128]
        cut = data.rfind(b"\x1a")   # EOF marker; only SAUCE comments follow it
        data = data[:cut] if cut >= 0 else data
    if enc == "auto" and data.startswith((b"\xff\xfe", b"\xfe\xff")) and b"\0" in data:   # a NUL byte: not just two CP437 characters
        return data.decode("utf-16", "replace"), "UTF-16", width
    data = data.rstrip(b"\x1a")
    if data.startswith(b"\xef\xbb\xbf"):
        data = data[3:]
    if enc in ("auto", "utf-8"):
        try:
            text = data.decode("utf-8")
            if enc == "auto" and (fixed := _undo_double_encoding(text)):
                return fixed, "CP437 ← UTF-8", width
            return text, "UTF-8", width
        except UnicodeDecodeError:
            if enc == "utf-8":
                return data.decode("utf-8", "replace"), "UTF-8", width
    enc = "cp437" if enc == "auto" else enc
    return data.decode(enc, "replace"), LABELS[enc], width


def _undo_double_encoding(text):
    """CP437 NFOs that an editor read as Latin-1/Windows-1252 and saved as UTF-8 show "ÛÛÛ" instead of "███".
    Returns the repaired text, or None when the text does not look like that."""
    if any(0x2500 <= ord(ch) <= 0x259F for ch in text):
        return None   # real block characters: proper UTF-8
    for enc in ("latin-1", "cp1252"):
        try:
            fixed = text.encode(enc).decode("cp437")
        except UnicodeError:
            continue
        # a few accented letters are not art, and neither is German text: ß Ä Ö Ü become ▀ ─ ╓ ▄ here, but alone,
        # while broken art always has runs of blocks or lines
        if sum(is_art(ch) for ch in fixed) >= 10 and re.search(r"[─-▟]{3}", fixed):
            return fixed
    return None


def is_ansi(text):
    return "\x1b[" in text


def _color256(n):
    if n < 16:
        return VGA[n]
    if n < 232:
        n -= 16
        return tuple((0, 95, 135, 175, 215, 255)[v] / 255 for v in (n // 36, n // 6 % 6, n % 6))
    return ((8 + (n - 232) * 10) / 255,) * 3


_TOKEN = re.compile(r"\x1b\[([0-9;?]*)([A-Za-z])|(.)", re.S)


def parse_ansi(text, width=None):
    """ANSI art -> (lines, colors); colors[r][c] = (fg, bg) as RGB tuples.
    Handles SGR colours (16, 256, true colour, bold = bright, blink = bright background like iCE colour),
    cursor movement, and clearing the screen (2J) or a line (K).
    shortcut: no scroll regions or line wrapping modes; ANSI art rarely uses them."""
    width = width or 80
    grid, cleared = {}, None
    erase = MAX_CELLS   # cells that K may still clear: a file full of them would take minutes
    r = c = 0
    cut = False   # something was written below the last row
    fg, bg, bold, blink, inverse, saved = 7, 0, False, False, False, (0, 0)

    def cell(ch):
        f = VGA[fg + 8] if isinstance(fg, int) and bold and fg < 8 else (VGA[fg] if isinstance(fg, int) else fg)
        b = VGA[bg + 8] if isinstance(bg, int) and blink and bg < 8 else (VGA[bg] if isinstance(bg, int) else bg)
        return (ch, *((b, f) if inverse else (f, b)))

    def blank_page():   # \xa0, the blank 0xFF of CP437, is a space too
        return all(ch.isspace() and b == VGA[0] for ch, _f, b in grid.values())
    for m in _TOKEN.finditer(text):
        if m[3] is not None:
            ch = m[3]
            if ch == "\n":
                r, c = r + 1, 0   # not held at the last row: what lies below MAX_ROWS is cut, not piled into one line
            elif ch == "\r":
                c = 0
            elif ch == "\t":
                c = min(width - 1, (c // 8 + 1) * 8)
            elif ch >= " ":
                if c >= width:
                    r, c = r + 1, 0
                if r < MAX_ROWS:
                    grid[r, c] = cell(ch)
                else:
                    cut = True   # not kept: a 4 MB file would hold hundreds of MB of cells nobody sees
                c += 1
            continue
        # [:9]: int() raises on more than 4300 digits
        args = [int(p[:9]) if p.isdigit() else 0 for p in m[1].replace("?", "").split(";")] if m[1] else []
        n = max(args[0], 1) if args else 1
        cmd = m[2]
        if cmd == "m":
            args = args or [0]
            i = 0
            while i < len(args):
                a = args[i]
                if a == 0:
                    fg, bg, bold, blink, inverse = 7, 0, False, False, False
                elif a == 1: bold = True
                elif a == 22: bold = False
                elif a in (5, 6): blink = True
                elif a == 25: blink = False
                elif a == 7: inverse = True
                elif a == 27: inverse = False
                elif 30 <= a <= 37: fg = a - 30
                elif a == 39: fg = 7
                elif 40 <= a <= 47: bg = a - 40
                elif a == 49: bg = 0
                elif 90 <= a <= 97: fg = a - 90 + 8
                elif 100 <= a <= 107: bg = a - 100 + 8
                elif a in (38, 48) and i + 1 < len(args):
                    if args[i + 1] == 5 and i + 2 < len(args):
                        col, i = _color256(args[i + 2]), i + 2
                    elif args[i + 1] == 2 and i + 4 < len(args):
                        col, i = tuple(v / 255 for v in args[i + 2:i + 5]), i + 4
                    else:
                        col = None
                    if col:
                        fg, bg = (col, bg) if a == 38 else (fg, col)
                i += 1
        elif cmd == "A": r = max(0, r - n)
        elif cmd == "B": r += n
        elif cmd == "C":
            if c >= width:   # the row is full: DOS was in the next one already
                r, c = r + 1, 0
            c = min(width - 1, c + n)
        elif cmd == "D": c = max(0, c - n)
        elif cmd in "Hf":
            r, c = (max(args[0] - 1, 0) if args else 0), (max(args[1] - 1, 0) if len(args) > 1 else 0)
        elif cmd == "s": saved = (r, c)
        elif cmd == "u": r, c = saved
        elif cmd == "J" and args[:1] == [2]:   # as in DOS, the cursor goes home
            if not blank_page():
                cleared = grid, cut
            grid, cut, r, c = {}, False, 0, 0
        elif cmd == "K" and r < MAX_ROWS:
            span = {0: range(c, width), 1: range(min(c + 1, width)), 2: range(width)}.get(args[0] if args else 0, ())
            erase -= len(span)
            blank = cell(" ")
            for x in span if erase >= 0 else ():
                if blank[2] == VGA[0]:
                    grid.pop((r, x), None)
                else:   # a coloured background fills the line
                    grid[r, x] = blank
    # a file that clears the screen at its end: show what was there before
    if cleared and not cut and blank_page():
        grid, cut = cleared
    widths = {}
    for y, x in grid:
        widths[y] = max(widths.get(y, 0), x + 1)
    lines, colors = [], []
    default, left = (VGA[7], VGA[0]), MAX_CELLS
    for y in range(MAX_ROWS if cut else max(widths, default=-1) + 1):
        left -= widths.get(y, 0)
        if left < 0:   # 25 times a full 80-column ANSI: only a file made to blow up gets here
            break
        cells = [grid.get((y, x), (" ", *default)) for x in range(widths.get(y, 0))]
        lines.append("".join(t[0] for t in cells))
        colors.append([t[1:] for t in cells])
    return lines, colors


def _nfos(entries):
    """The (name, entry) pairs that are NFOs: .nfo first, then .diz, .ans and .asc; the main folder
    before its subfolders, then by name."""
    entries = [(name.replace("\\", "/"), entry) for name, entry in entries]   # old DOS packers wrote cd1\a.nfo
    def rank(name):   # by its ending, not os.path.splitext: a member named ".nfo" has no extension there
        return next((i for i, s in enumerate(NFO_SUFFIXES) if name.lower().endswith(s)), None)
    # __MACOSX: what macOS puts into a ZIP beside each file, with the same ending but no text in it
    return sorted((e for e in entries if rank(e[0]) is not None and not e[0].startswith("__MACOSX/")),
                  key=lambda e: (rank(e[0]), e[0].count("/"), e[0].lower()))


def _read_file(path, limit=MAX_MEMBER):
    """The bytes of a file, at most limit: a video dropped by mistake or /dev/zero must not fill the memory."""
    with open(path, "rb") as f:
        data = f.read(limit + 1)
    if len(data) > limit:
        raise OSError("file too large")
    return data


def srr_files(data):
    """{name: bytes} of the files a pyReScene .srr stores (the NFO, SFV, ...).
    An SRR is a RAR without its contents: an SRR header block (type 0x69), then one "stored file" block (0x6A)
    per file, then the RAR headers, which hold no files. Each block starts with CRC (2), type (1), flags (2)
    and header size (2); a stored file adds its size (4), the name length (2) and the name."""
    if not data.startswith(b"iii"):
        raise OSError("not an SRR file")
    files, pos = {}, 0
    while pos + 7 <= len(data):
        kind, size = data[pos + 2], int.from_bytes(data[pos + 5:pos + 7], "little")
        if size < 7 or (kind != 0x69 and kind != 0x6A):
            break
        if kind == 0x6A:
            length = int.from_bytes(data[pos + 7:pos + 11], "little")
            name_len = int.from_bytes(data[pos + 11:pos + 13], "little")
            if size < 13 + name_len:
                break   # damaged: many tiny blocks with long names would fill the memory
            name = data[pos + 13:pos + 13 + name_len].decode("utf-8", "replace")
            files[name] = data[pos + size:pos + size + length]
            pos += length
        pos += size
    return files


def read(path):
    """(bytes, display name) of an NFO file, or of the first NFO inside a ZIP or a pyReScene .srr."""
    return read_member(path)[:2]


def read_member(path, member=None):
    """(bytes, display name, names of all NFOs in the archive, index of this one); a plain file has no names.
    member: (index, name) of the one to read, else the first. An archive that changed since is searched for the name.
    Raises OSError for unreadable files and archives without an NFO."""
    def pick():
        if not nfos:
            raise OSError("no NFO inside")
        names = [name for name, _entry in nfos]
        index, name = member or (0, names[0])
        if index >= len(names) or names[index] != name:
            index = names.index(name) if name in names else 0
        return names, index
    low = path.lower()
    if not low.endswith(ARCHIVES):
        return _read_file(path), os.path.basename(path), [], 0
    try:
        if low.endswith(".zip"):
            with zipfile.ZipFile(path) as z:
                # the entries, not only their names: two can have the same one. The later one is the newer one
                nfos = _nfos((i.filename, i) for i in reversed(z.infolist()) if i.file_size <= MAX_MEMBER)
                names, index = pick()
                data = z.read(nfos[index][1])
        else:
            files = srr_files(_read_file(path, MAX_SRR))
            nfos = _nfos((name, data) for name, data in files.items() if len(data) <= MAX_MEMBER)
            names, index = pick()
            data = nfos[index][1]
    except OSError:
        raise
    except Exception as e:   # encrypted, an unknown packing method, or one of a dozen errors for damaged data
        raise OSError(str(e) or type(e).__name__) from e
    return data, f"{os.path.basename(path)} › {os.path.basename(names[index])}", names, index
