# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 DigitGram
"""Saving the open NFO as a video: a few choices, the name of the file, and the progress with a way to stop."""
import copy
import functools
import os
import random

import gi
gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, Gio, GLib, Gtk  # noqa: E402

import clip  # noqa: E402
import music  # noqa: E402
import page as pages  # noqa: E402
from i18n import _  # noqa: E402
from ui_common import SCROLL_ROWS, SCROLL_SPEEDS  # noqa: E402

VIDEOS = (*clip.TYPES, ".mkv", ".avi", ".mov", ".m4v", ".gif", ".png", ".pdf")   # endings, not a part of the name like ".v1"
SIZES = {(1920, 1080): "1920 × 1080", (1280, 720): "1280 × 720"}


def _tracks(app):
    """The music for the video, best first: what plays now, then the user's folder or the built-in tracks."""
    files = (music.tracks(app.cfg["music_dir"]) if app.cfg["music_dir"] else []) or music.tracks(music.BUILTIN)
    if app.cfg["music_shuffle"]:
        random.shuffle(files)
    now = app.player._current if app.player and app.player.playing else None
    return [now, *(f for f in files if f != now)] if now else files


def _stamp(path):
    """Changes when another file takes this place or its content changes; None without a file."""
    try:
        st = os.stat(path)
        return st.st_ino, st.st_size, st.st_mtime_ns
    except OSError:
        return None


class SaveClip:
    """One go at it, from the first question to the file."""

    def __init__(self, window):
        w = self.w = window
        self.app, self.job, self.video = w.app, None, None   # video: the finished file until it is written
        self.formats = clip.formats()
        if not self.formats:
            w.toast(_("No video encoder found. Install GStreamer’s “good” plugins."))
            return
        w.stop_crawl()
        self.tracks = _tracks(self.app)
        # the NFO as it is now: the window may show another one before the questions are answered
        self.source, self.name, self.scenes = w.path, w.name, {}
        try:
            mtime = os.stat(w.path).st_mtime
        except OSError:
            mtime = None
        self.make = functools.partial(clip.Scene, w.data, w.name, copy.deepcopy(w.cfg), text_only=w.text_only,
                                      scroller_text=w._scroller_text(), mtime=mtime)
        sizes, speeds = list(SIZES), list(SCROLL_SPEEDS)
        self.size = Adw.ComboRow(title=_("Size"), model=Gtk.StringList.new(list(SIZES.values())))
        self.speed = Adw.ComboRow(title=_("Speed"), model=Gtk.StringList.new([_(v) for v in SCROLL_SPEEDS.values()]),
                                  selected=speeds.index(self.app.cfg["scroll_speed"]))
        first = self.tracks[0] if self.tracks else ""
        self.music = Adw.SwitchRow(title=_("Music"), active=bool(first) and self.app.cfg["music"], sensitive=bool(first),
                                   use_markup=False,
                                   subtitle="Stennish" if os.path.dirname(first) == music.BUILTIN else os.path.basename(first))
        self.length = Gtk.Label(css_classes=["numeric", "dim-label"])
        length = Adw.ActionRow(title=_("Length"))
        length.add_suffix(self.length)
        rows = Gtk.ListBox(selection_mode=Gtk.SelectionMode.NONE, css_classes=["boxed-list"])
        for row in (self.size, self.speed, self.music, length):
            rows.append(row)

        def show(*_a):
            scene = self.scene(sizes[self.size.get_selected()], speeds[self.speed.get_selected()])
            self.speed.set_visible(scene.way > 0)   # a short NFO stands still
            seconds = round(scene.seconds)
            self.length.set_label(f"{seconds // 60}:{seconds % 60:02}")
        for row in (self.size, self.speed):
            row.connect("notify::selected", show)
        show()
        ask = Adw.AlertDialog.new(_("Save as video"), _("The NFO with its look and its opening effect, rolling by like film credits."))
        ask.set_extra_child(rows)
        ask.add_response("no", _("Cancel"))
        ask.add_response("save", _("Save…"))
        ask.set_response_appearance("save", Adw.ResponseAppearance.SUGGESTED)
        ask.set_default_response("save")
        ask.set_close_response("no")
        ask.choose(w, None, lambda d, res: self.ask_name() if d.choose_finish(res) == "save" else self.drop())

    def drop(self):
        """The end: the callbacks of GTK refer back to this object, so Python never frees it; its big parts go here."""
        self.scenes.clear()
        self.make = self.chosen = self.job = self.video = None

    def scene(self, size, speed):
        if size not in self.scenes:
            self.scenes[size] = self.make(size=size)
        self.chosen = self.scenes[size]
        self.chosen.rows = SCROLL_ROWS[speed]
        return self.chosen

    # ------------------------------------------------------------ the name of the file

    def ask_name(self):
        name = os.path.splitext(self.name.split(" › ")[-1])[0]
        self.chooser = Gtk.FileDialog(initial_name=name + next(iter(self.formats)))
        self.choose()

    def choose(self):
        self.chooser.save(self.w, None, self.named)

    def ask_again(self, body, replace=None):
        """Nothing was saved; the way on is another name (or to replace the file)."""
        self.problem = body, replace
        self.w._ask_other_name(body, self.choose, replace, self.drop)

    def named(self, chooser, result):
        if not self.w.get_application():   # closed in the meantime
            self.drop()
            return
        try:
            path = chooser.save_finish(result).get_path()
        except GLib.Error:   # cancelled
            if self.video:   # not a reason to throw minutes of work away: back to the question
                self.ask_again(*self.problem)
            else:
                self.drop()
            return
        if path is None:   # a network folder
            self.ask_again(_("NfoGlow cannot write to this location. Choose a folder on this computer."))
            return
        name = os.path.basename(path)
        base, ending = os.path.splitext(name)
        endings = " / ".join(self.formats)
        try:
            pages._check_target(path, self.source)
            if not os.access(path if os.path.exists(path) else os.path.dirname(os.path.realpath(path)), os.W_OK):
                raise PermissionError(f"{path}: {os.strerror(13)}")   # now, not after minutes of work
        except pages.WouldOverwrite:
            self.ask_again(_("An export cannot replace NFO, text or archive files. Choose a name ending in {ending}.").format(
                ending=endings))
            return
        except OSError as e:
            self.ask_again(_("Could not save the video: {error}").format(error=e))
            return
        if ending.lower() not in self.formats:   # the name must not promise another format than the one written
            chooser.set_initial_name((base if ending.lower() in VIDEOS else name) + next(iter(self.formats)))
            self.ask_again(_("Choose a name ending in {ending}.").format(ending=endings))
            return
        chooser.set_initial_name(name)   # in case it cannot be written
        self.path, self.before = path, _stamp(path)
        if self.video:
            self.write()
        else:
            self.start(ending.lower())

    # ------------------------------------------------------------ the video

    def start(self, ending):
        self.formats = {ending: self.formats[ending]}   # from now on the video is one of these
        self.bar = Gtk.ProgressBar(show_text=True)
        self.dialog = Adw.AlertDialog.new(_("Saving the video…"), None)
        self.dialog.set_extra_child(self.bar)
        self.dialog.add_response("stop", _("Cancel"))
        self.dialog.set_close_response("stop")
        self.dialog.connect("response", lambda *_a: self.finish(cancel=True))
        self.dialog.present(self.w)
        self.awake = self.app.inhibit(self.w, Gtk.ApplicationInhibitFlags.IDLE | Gtk.ApplicationInhibitFlags.SUSPEND,
                                      _("Saving the video…"))
        self.w.saving = self   # the window behind stands still and leaves the graphics card to the video
        self.w._animate_update()
        self.chosen.credit = f"{_('Music (CC BY 4.0)')}: Stennish"   # shown only with a built-in track
        self.job = clip.Job(self.chosen, self.w.get_renderer(), ending, self.tracks if self.music.get_active() else [],
                            self.progress, self.done, self.failed)

    def progress(self, part):
        self.bar.set_fraction(part)
        self.bar.set_text(f"{int(part * 100)} %")

    def finish(self, cancel=False):
        """The end of the work, whichever way: the dialog goes and the window moves again."""
        if self.w.saving is not self:
            return   # closing the dialog comes here once more
        self.w.saving = None
        if self.awake:
            self.app.uninhibit(self.awake)
        if self._gone(self.dialog):   # not if it is closing already: libadwaita aborts the app when told twice
            GLib.timeout_add(100, self._gone, self.dialog)
        self.w._animate_update()
        if cancel:
            self.job.cancel()
            self.drop()

    def _gone(self, dialog):
        """libadwaita 1.5 does not close a dialog that has not been drawn yet, but opens it: try until it is gone."""
        if dialog not in list(self.w.get_dialogs()):
            return False
        dialog.force_close()
        return True

    def failed(self, error):
        self.finish()
        self.w.toast(_("Could not save the video: {error}").format(error=error))
        self.drop()

    def done(self, video):
        self.finish()
        self.video = video
        self.write()

    def write(self, replace=False):
        now = _stamp(self.path)
        if now and now != self.before and not replace:
            self.ask_again(_("“{name}” was created or changed while the video was being made. Replace it?").format(
                name=os.path.basename(self.path)), lambda: self.write(replace=True))
            return
        try:
            pages._save(self.path, self.video)
        except OSError as e:
            self.ask_again(_("Could not save the video: {error}").format(error=e))
            return
        path = self.path
        toast = Adw.Toast(title=_("Video saved"), button_label=_("Open"), timeout=8)
        toast.connect("button-clicked", lambda *_a: Gtk.FileLauncher(file=Gio.File.new_for_path(path)).launch(self.w, None, None))
        self.w.toasts.add_toast(toast)
        self.drop()
