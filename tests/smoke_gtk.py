# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 DigitGram
"""Smoke test of the whole window: open a file and use every part of the UI once; fails on any Python exception.

Run it on a hidden display, so no window shows up on your desktop, and with no sound:
    xvfb-run -a env -u WAYLAND_DISPLAY GDK_BACKEND=x11 python3 tests/smoke_gtk.py
"""
import faulthandler
import json
import os
import sys
import tempfile
import traceback
import zipfile
faulthandler.dump_traceback_later(180, exit=True)   # a hang (e.g. no window came up) fails instead of waiting
from pathlib import Path
from unittest import mock

_tmp = tempfile.TemporaryDirectory()   # everything the tests write goes in here and is removed at the end
tempfile.tempdir = _tmp.name
os.environ["XDG_CONFIG_HOME"] = tempfile.mkdtemp()   # never touch the real settings
os.environ["ADW_DEBUG_COLOR_SCHEME"] = "prefer-dark"   # a desktop in dark mode: a reset picks the Dark theme
# start like a returning user: effects sidebar open (it reports its state while the window is built)
os.makedirs(os.path.join(os.environ["XDG_CONFIG_HOME"], "nfoglow"))
with open(os.path.join(os.environ["XDG_CONFIG_HOME"], "nfoglow", "settings.json"), "w") as f:
    f.write('{"sidebar": true, "maximized": true}')   # maximize() on a window manager-less display: must not break
ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

import music  # noqa: E402
from i18n import _  # noqa: E402
import ui_app  # noqa: E402
from gi.repository import Adw, Gdk, Gio, GLib, Gst, Gtk  # noqa: E402
from ui_common import ANIMATIONS, OPENINGS, SUB_SETTINGS  # noqa: E402

DEMO = str(ROOT / "docs" / "demo.nfo")
errors = []
sys.excepthook = lambda *exc: (errors.append("".join(traceback.format_exception(*exc))), print(errors[-1], flush=True))   # errors in GTK callbacks

_player = music.Player.__init__


def silent_player(self):   # the smoke test never plays on the speakers
    _player(self)
    self.bin.set_property("audio-sink", Gst.ElementFactory.make("fakesink"))


music.Player.__init__ = silent_player


save_dialog = mock.Mock()   # stands in for the file chooser
alerts = []   # the questions the app asks, to look at them
_choose = Adw.AlertDialog.choose
Adw.AlertDialog.choose = lambda d, *a: (alerts.append(d), _choose(d, *a))[1]


class Smoke(ui_app.App):
    def do_activate(self):
        w = ui_app.Window(self)
        w.set_default_size(640, 600)   # narrow: the sidebar collapses over the NFO
        w.present()
        out = tempfile.mkdtemp()
        def export_spares_the_open_file():
            before, asked = Path(DEMO).read_bytes(), len(alerts)
            copy = Path(out, "copy.nfo")
            copy.write_bytes(before)
            w.load(str(copy))
            for name in ("saved.png", "copy.nfo"):
                save_dialog.save_finish.return_value = Gio.File.new_for_path(f"{out}/{name}")
                w._saved(save_dialog, None)
            if copy.read_bytes() != before or len(alerts) != asked + 1 or Path(out, "saved.png").read_bytes()[1:4] != b"PNG":
                raise AssertionError("the save dialog replaced the open NFO or did not save")
            w.load(DEMO)
        def a_picture_needs_a_folder_on_this_computer():
            remote = mock.Mock(**{"save_finish.return_value.get_path.return_value": None})   # e.g. an sftp:// folder
            w._saved(remote, None)
            if alerts[-1].get_body() != _("NfoGlow cannot write to this location. Choose a folder on this computer."):
                raise AssertionError("a place without a path should be explained")
            alerts[-1].force_close()
        def another_name_opens_the_save_dialog_again():
            if save_dialog.save.call_count != 1:
                raise AssertionError("\"Choose another name\" did not open the save dialog again")
        def srr(*names):
            stored = (b"jjj\0\0" + (13 + len(n)).to_bytes(2, "little") + len(n).to_bytes(4, "little")
                      + len(n).to_bytes(2, "little") + n + n for n in map(str.encode, names))   # each NFO holds its own name
            return b"iii\0\0\7\0" + b"".join(stored)
        def arrows_go_through_the_archive():
            folder = Path(tempfile.mkdtemp())
            (folder / "a.srr").write_bytes(srr("a_1.nfo", "a_2.nfo", "file_id.diz"))
            (folder / "b.nfo").write_bytes(b"b.nfo")
            def shows(name, label):
                button = w.members_label.get_label() if w.members_button.get_visible() else None
                if (w.data, button) != (name.encode(), label):
                    raise AssertionError(f"expected {name} {label}, the window shows {w.data} {button}")
            w.load(str(folder / "a.srr"))
            shows("a_1.nfo", "1/3")
            for step, name, label in ((1, "a_2.nfo", "2/3"), (1, "file_id.diz", "3/3"), (1, "b.nfo", None), (1, "b.nfo", None),
                                      (-1, "a_1.nfo", "1/3"), (-1, "a_1.nfo", "1/3")):
                w.browse(step)
                shows(name, label)
            w.lookup_action("member").activate(GLib.Variant("i", 1))
            shows("a_2.nfo", "2/3")
            if w.members_menu.get_item_attribute_value(1, "label").unpack() != "a__2.nfo" or w.member != 1:
                raise AssertionError("the menu of the archive is wrong")
            (folder / "a.srr").write_bytes(srr("a_0.nfo", "a_1.nfo", "a_2.nfo"))
            w.reread()   # the same NFO, now at another place
            shows("a_2.nfo", "3/3")
            if w.title.get_title() != "a_2.nfo":
                raise AssertionError("the title should name the NFO, not the archive")
            (folder / "a.srr").write_bytes(srr("a_2.nfo"))
            w.reread()   # now the only one
            shows("a_2.nfo", None)
            pack = folder / "pack.zip"
            with zipfile.ZipFile(pack, "w") as z:
                for name in ("1.nfo", "2.nfo", "3.nfo", *(f"x/{i}.nfo" for i in range(1500))):
                    z.writestr(name, name)
            pack.write_bytes(pack.read_bytes().replace(b"2.nfo2.nfo", b"2.nfo?????", 1))   # its checksum is wrong now
            w.load(str(pack))
            w.browse(1)   # skips the damaged one
            shows("3.nfo", "3/1503")
            w.browse(-1)
            shows("1.nfo", "1/1503")
            if w.members_menu.get_n_items() != 500:
                raise AssertionError("the menu of a huge archive must stay short")
            os.unlink(pack)
            w.browse(1)   # gone: the window keeps what it shows
            shows("1.nfo", "1/1503")
            w.load(DEMO)
        def arrows_skip_a_file_that_cannot_be_read():
            folder = Path(tempfile.mkdtemp())
            (folder / "b.nfo").write_bytes(bytes(5 << 20))   # too big
            (folder / "c.srr").write_bytes(b"no SRR")
            for name in ("a.nfo", "d.nfo"):
                (folder / name).write_text(name)
            w.load(str(folder / "a.nfo"))
            for step, name in ((1, "d.nfo"), (-1, "a.nfo"), (-1, "a.nfo")):
                w.browse(step)
                if w.name != name:
                    raise AssertionError(f"the arrow keys should have gone to {name}, the window shows {w.name}")
            w.load(DEMO)
        def only_a_click_on_a_link_opens_it():
            path = Path(tempfile.mkdtemp(), "a.nfo")
            path.write_text("hello\nwww.example.org")
            w.load(str(path))
            view, page, launched = w.view, w.page, []
            left, row = view.offset() + page.padx, page.pady + 1.5 * page.ch
            with mock.patch.object(Gtk.UriLauncher, "launch", lambda self, *_a: launched.append(self.get_uri())):
                for x, y in ((left + page.cw, row), (left + 20 * page.cw, row), (left - page.cw, row),
                             (left + page.cw, row + 2 * page.ch)):   # on it, then beside and below it
                    view._begin(None, x, y)
                    view._end(None, 0, 0)
            if launched != ["https://www.example.org"]:
                raise AssertionError(f"only the click on the link should open it: {launched}")
            w.load(DEMO)
        def text_keys_stay_in_the_search_field():
            w.page.sel = None
            w.entry.grab_focus()
            typing = w._unless_typing(w, None, "win.select-all") or w.page.sel
            w.view.grab_focus()
            if typing or not w._unless_typing(w, None, "win.select-all") or not w.page.sel:
                raise AssertionError("Ctrl+A is for the search field while it has the focus, else for the NFO")
            before = [c.get_propagation_phase() for c in w.observe_controllers()
                      if isinstance(c, Gtk.ShortcutController) and c.get_n_items() == 3]
            if before != [Gtk.PropagationPhase.CAPTURE]:
                raise AssertionError("the lists of the sidebar would take Ctrl+A first")
            if any(self.get_accels_for_action(a) for a in ("win.select-all", "win.copy", "app.undo")):
                raise AssertionError("an accelerator of the app takes this key away from the text fields")
            w.search.set_search_mode(False)
        def a_random_look_is_saved_only_when_kept():
            def click(step):
                self._grouping = False   # each one a click of its own, an own step for Undo
                step()
            def disk_is(expected, why):
                if look_on_disk() != expected:
                    raise AssertionError(why)
            undo_list, before, shown = self.looks_before, look_on_disk(), {k: self.cfg[k] for k in ui_app.LOOK}
            click(self.roll_look)
            click(lambda: self.change("custom", {**shown["custom"], "bg": "#654321"}))
            disk_is(before, "a color picked on top of a random look should wait for Keep")
            if not w.split.get_show_sidebar():
                raise AssertionError("the sidebar with the Keep card should open")
            self.keep_look()
            kept = look_on_disk()
            self.undo()
            self.undo()
            disk_is(kept, "Undo should not throw away the look that was kept")
            self.undo_look()
            click(self.roll_look)
            click(self.undo_look)
            w.split.set_show_sidebar(False)
            self.undo()
            disk_is(kept, "Undo should not save a random look that nobody kept")
            if not w.split.get_show_sidebar():
                raise AssertionError("Undo back to a look on trial should open the sidebar with the Keep card")
            self.undo_look()
            w.split.set_show_sidebar(False)
            self.looks_before = [*undo_list, (shown, False)]
            self.undo()
            disk_is(before, "Undo with the sidebar shut should be saved")
        def a_close_request_with_a_dialog_open_keeps_the_page():   # libadwaita 1.5 may ask the window first
            w._closed()
            if not w.page.rows or not w.path:
                raise AssertionError("closing the dialog should not empty the window behind it")
        def a_closed_window_saves_nothing():
            save_dialog.save_finish.return_value = Gio.File.new_for_path(f"{out}/closed.png")
            other[0]._saved(save_dialog, None)
            if os.path.exists(f"{out}/closed.png"):
                raise AssertionError("a closed window saved an empty picture")
            chosen = mock.Mock()
            chosen.open_finish.return_value = Gio.File.new_for_path(w.path)
            other[0]._opened(chosen, None)
            if other[0].page.rows or other[0].path:
                raise AssertionError("a closed window opened a file")
        def touchpad_zooms_step_by_step():
            ctl = mock.Mock()
            ctl.get_current_event_state.return_value = Gdk.ModifierType.CONTROL_MASK
            for unit, dy, percent in ((Gdk.ScrollUnit.WHEEL, 1, 90), (Gdk.ScrollUnit.WHEEL, .125, 90), (Gdk.ScrollUnit.SURFACE, 5, 90)):
                w.zoom_to(100)
                ctl.get_unit.return_value = unit
                for _i in range({1: 1, .125: 8, 5: 8}[dy]):
                    w._wheel(ctl, 0, dy)
                if round(w.page.zoom * 100) != percent:
                    raise AssertionError(f"Ctrl+scroll by {dy} ({unit}): {w.page.zoom}")
        def a_failed_update_check_shows_in_the_dialog():
            dialog = Adw.PreferencesDialog()
            page, group = Adw.PreferencesPage(), Adw.PreferencesGroup()
            with mock.patch.object(ui_app.core, "update_check_offered", lambda: True):
                group.add(self._updates()[0])
            page.add(group)
            dialog.add(page)
            dialog.present(w)
            with mock.patch.object(Adw.PreferencesDialog, "add_toast") as note:
                self._update_checked(None, OSError())
            dialog.force_close()
            if not note.called:
                raise AssertionError("the note about the failed check is not in the preferences")
        def an_archive_and_two_dialogs_in_every_window():
            path = Path(tempfile.mkdtemp(), "a.srr")
            path.write_bytes(srr("a_1.nfo", "a_2.nfo"))
            for window in [x for x in self.get_windows() if isinstance(x, ui_app.Window)]:
                window.load(str(path))
                window.browse(1)
                self.preferences(parent=window)
                self.shortcuts()   # a second dialog on top
        def a_new_language_keeps_the_nfo_of_the_archive():
            old = self.get_windows()
            self._rebuild()
            if set(old) & set(self.get_windows()):
                raise AssertionError("a new language should close every old window, whatever dialogs are open")
            if {x.data for x in self.get_windows() if isinstance(x, ui_app.Window) and x.path} != {b"a_2.nfo"}:
                raise AssertionError("a new language should not go back to the first NFO")
        def remembered_sidebar():   # neither the start nor folding it in a narrow window may forget it
            if not self.cfg["sidebar"]:
                raise AssertionError("the sidebar was open when NfoGlow closed, but the setting got lost")
        def press_reset_of(title):   # the Reset button in the preferences row with this title
            def walk(widget):
                if isinstance(widget, Adw.ActionRow) and widget.get_title() == _(title):
                    return widget.get_last_child()
                child = widget.get_first_child()
                while child:
                    found = walk(child)
                    if found:
                        return found
                    child = child.get_next_sibling()
            row = walk(w.get_visible_dialog())
            button = row and next(b for b in iter_children(row) if isinstance(b, Gtk.Button))
            button.emit("clicked")

        def iter_children(widget):
            child = widget.get_first_child()
            while child:
                yield child
                yield from iter_children(child)
                child = child.get_next_sibling()

        def custom_colors_are_default():
            if self.cfg["custom"] != ui_app.core.DEFAULTS["custom"] or self.cfg["theme"] != "paper":
                raise AssertionError(f"reset of the custom colors: {self.cfg['custom']}, theme {self.cfg['theme']}")

        def every_choice_has_its_gear():
            """Each row on the effect pages of the preferences (not a switch, not inside a folded row) belongs to a
            switch with a gear (SUB_SETTINGS) or is set in the sidebar itself; and every such switch has its gear."""
            in_sidebar = {"glow_mode", "glow", "opening"}   # the glow buttons, the strength slider, the opening choice
            subs = {k for keys in SUB_SETTINGS.values() for k in keys}
            by_row = {}
            for key, row in self._rows.items():   # one row can carry two settings (the ramp: its switch and colours)
                by_row.setdefault(id(row), set()).add(key)
            dialog = w.get_visible_dialog()
            for page in iter_children(dialog):
                if not isinstance(page, Adw.PreferencesPage) or page.get_title() not in (_("Effects"), _("Animation"),
                                                                                         _("Music")):
                    continue
                for row in iter_children(page):
                    if (not isinstance(row, Adw.PreferencesRow) or isinstance(row, Adw.SwitchRow)
                            or row.get_ancestor(Adw.ExpanderRow) not in (None, row)
                            or isinstance(row.get_parent(), Adw.ExpanderRow) or type(row) is Adw.PreferencesRow):
                        continue
                    keys = by_row.get(id(row), set())
                    if not keys & (subs | in_sidebar):
                        raise AssertionError(f"a setting in the preferences without a gear in the sidebar: "
                                             f"{', '.join(keys) or row.get_title()} on {page.get_title()}")
            for switch, keys in SUB_SETTINGS.items():
                if keys[0] not in self._rows:
                    raise AssertionError(f"the gear of {switch} leads to {keys[0]}, which has no row in the preferences")
            gears = [b for b in iter_children(w) if isinstance(b, Gtk.Button)
                     and b.get_icon_name() == "emblem-system-symbolic" and b.get_ancestor(Adw.ActionRow)]
            if len(gears) != len(SUB_SETTINGS):
                raise AssertionError(f"{len(gears)} gears in the sidebar, {len(SUB_SETTINGS)} expected")

        def every_effect_is_in_sidebar_and_preferences():
            """Each on/off effect has a switch in the sidebar (or is set behind the gear of one) and a row in the
            preferences."""
            in_sidebar = {getattr(r, "action", None) for r in iter_children(w)}
            behind_gears = {k for keys in SUB_SETTINGS.values() for k in keys}
            for key in ui_app.BOOL_ACTIONS:
                if key.replace("_", "-") not in in_sidebar and key not in behind_gears:
                    raise AssertionError(f"{key}: no switch in the effects sidebar")
                if key not in self._rows:
                    raise AssertionError(f"{key}: no row in the preferences")

        def moving_effects_get_the_clock():
            """An effect that moves must start the frame clock, or it stands still on the screen."""
            self.apply_style("neon")
            for key in ANIMATIONS:
                if not isinstance(self.cfg[key], bool):
                    continue
                self.apply_style("neon")
                if not self.cfg[key]:
                    self.activate_action(key.replace("_", "-"), None)   # as a click on its switch (Live CRT brings the tube)
                if not (w._animating_page() or w._overlay_moving()):
                    raise AssertionError(f"{key} is on, but nothing runs the frame clock")
            self.apply_style("neon")

        def reset_question_is_wide():   # a wide box, not a narrow tower
            box = alerts[-1].get_extra_child()
            if box.get_width() < 400:
                raise AssertionError(f"the reset question is only {box.get_width()} px wide")

        def look_on_disk():
            with open(ui_app.core.CONFIG, encoding="utf-8") as f:
                return {k: v for k, v in json.load(f).items() if k in ui_app.LOOK}

        def disk_is(expected, why):   # a rolled look is shown, but only "Keep" writes it to the settings file
            def check():
                if look_on_disk() != expected():
                    raise AssertionError(why)
            return check
        saved, other, font, busy = {}, [], [], []

        def closed_window_stops_watching():   # else it reloads its file on every change, though nobody sees it
            if not (other[0]._monitor.is_cancelled() and other[0].path is None):
                raise AssertionError("a closed window still watches its file")
            if other[0].page.rows or other[0].page._fx or other[0].data:   # over 100 MB with a big NFO
                raise AssertionError("a closed window keeps its page in memory")
        def undid_style():   # Undo takes back a whole style click, and also a kept random look
            if self._style() != "neon":
                raise AssertionError(f"Undo should be back at the Neon style, not {self._style()!r}")
        def gpu_matches_cairo():   # the window (graphics card) shows what the export (cairo) draws
            import cairo
            import gpu
            from gi.repository import Graphene
            p, W, H = w.page, 700, 500
            p.time = 0.0   # the animations (stars, sparkle, sheen) move with it: compare one fixed moment, not a random one
            snap = ui_app.Gtk.Snapshot()
            gpu.view(p, snap, W, H, 0, 0, 0, 1.0, None, {})
            png = os.path.join(out, "gpu.png")
            w.get_renderer().render_texture(snap.to_node(), Graphene.Rect().init(0, 0, W, H)).save_to_png(png)
            a = cairo.ImageSurface.create_from_png(png)
            b = cairo.ImageSurface(cairo.FORMAT_ARGB32, W, H)
            cr = cairo.Context(b)
            cr.set_source_rgb(*p._colors()[0])
            cr.paint()
            p.stars(cr, W, H)
            p.paint(cr, 0, background=False)
            da, db = bytes(a.get_data()), bytes(b.get_data())
            off = sum(1 for i in range(0, len(da), 4) if max(abs(da[i + j] - db[i + j]) for j in range(3)) > 40)
            if off > len(da) / 4 * .01:
                raise AssertionError(f"window and export differ in {off} pixels")
        def wheel_leaves_the_slider():   # scrolling the sidebar over the strength slider must not change the glow
            glow = w.strength.get_value()
            ours = [c for c in w.strength.observe_controllers() if isinstance(c, ui_app.Gtk.EventControllerScroll)
                    and c.get_propagation_phase() == ui_app.Gtk.PropagationPhase.CAPTURE]
            if not ours:
                raise AssertionError("the slider has no wheel catcher of its own")
            ours[0].emit("scroll", 0.0, 3.0)
            if w.strength.get_value() != glow:
                raise AssertionError("the mouse wheel moved the strength slider")
        def scroller_names_the_file():
            if "{ hello demo.nfo" not in w._scroller_text():
                raise AssertionError(w._scroller_text())
        def ended():
            if w.loading is not None or w.view.opening is not None or w.page.reveal is not None:
                raise AssertionError("an effect on opening did not end")
        adj = w.scroller.get_vadjustment()
        def crawling(on, why):
            if (w._crawl_tick is not None, w.lookup_action("auto-scroll").get_state().unpack()) != (on, on):
                raise AssertionError(why)
        def auto_scroll_starts():
            w.zoom_to(30)
            w.activate_action("win.auto-scroll", None)
            crawling(False, "nothing to scroll: the whole page is in view")
            w.zoom_to(200)
            adj.set_value(0)
            with mock.patch.object(self, "inhibit", return_value=7), mock.patch.object(self, "uninhibit") as release:
                w.activate_action("win.auto-scroll", None)   # a hidden display has no session to keep awake: say it has
                crawling(True, "the auto-scroll did not start")
                if w._awake != 7:
                    raise AssertionError("the auto-scroll should keep the screen awake")
                with mock.patch.object(ui_app.Window, "is_suspended", lambda _w: True):
                    w.notify("suspended")
                if w._awake or release.call_args != mock.call(7):
                    raise AssertionError("a window nobody sees should not keep the screen awake")
                w.notify("suspended")
                w.stop_crawl()
                if w._awake or release.call_count != 2:
                    raise AssertionError("the screen should be free to go dark after the auto-scroll")
                w.activate_action("win.auto-scroll", None)
                w.activate_action("win.search", None)
                crawling(False, "opening the search did not stop the auto-scroll")
                w.entry.set_text("nfo")
                for go, on, why in ((lambda: w.entry.emit("search-changed"), False, "a match should not roll away"),
                                    (lambda: w.step(1), False, "the next match should not roll away"),
                                    (w.reload, True, "a file that changed should not stop the auto-scroll")):
                    w.activate_action("win.auto-scroll", None)
                    go()
                    crawling(on, why)
                w.stop_crawl()
                w.entry.set_text("p r e s e n t s")   # at the top, out of view from there
                at = round((adj.get_upper() - adj.get_page_size()) * .8)
                adj.set_value(at)
                w.activate_action("win.auto-scroll", None)
                w.reload()
                if adj.get_value() != at:
                    raise AssertionError(f"a reload should leave the auto-scroll at {at}, not at {adj.get_value()}")
                w.stop_crawl()
                w.search.set_search_mode(False)
                adj.set_value(0)
            w.activate_action("win.auto-scroll", None)
        def auto_scroll_goes_on_from_where_the_wheel_went():
            if not 0 < adj.get_value() < 100:
                raise AssertionError(f"the auto-scroll moved to {adj.get_value()}")
            w._key(None, Gdk.KEY_Control_L, 0, 0)
            crawling(True, "Ctrl alone (for Ctrl+wheel) must not stop the auto-scroll")
            adj.set_value(200)
        def a_key_stops_the_auto_scroll():
            if not 200 < adj.get_value() < 300:
                raise AssertionError(f"the auto-scroll should go on from 200, not {adj.get_value()}")
            at = adj.get_value()
            if not w._key(None, Gdk.KEY_space, 0, 0) or adj.get_value() != at:
                raise AssertionError("Space should stop the auto-scroll and nothing more")
            crawling(False, "Space did not stop the auto-scroll")
        def the_auto_scroll_ends_at_the_end():
            crawling(False, "the auto-scroll goes on at the end of the page")
            w.activate_action("win.auto-scroll", None)
            if adj.get_value() != 0:
                raise AssertionError("at the end the auto-scroll should start from the top")
            w.view._begin(None, 5, 5)
            crawling(False, "a click did not stop the auto-scroll")
            w.activate_action("win.auto-scroll", None)
            w.load(DEMO)
            crawling(False, "opening a file did not stop the auto-scroll")
        def videos_are_saved_or_stopped():
            import clip
            import time
            import ui_clip
            def wait(done, why):
                until = time.monotonic() + 25
                while not done():
                    if time.monotonic() > until:
                        raise AssertionError(why)
                    GLib.MainContext.default().iteration(False)
                    time.sleep(.001)
            def start(name):
                """Answers the questions."""
                w.get_visible_dialog().emit("response", "save")
                wait(lambda: dialogs.save.called, "no question for the name of the video")
                saver, dialogs.save.called = dialogs.save.call_args[0][2].__self__, False
                saver.music.set_active(True)
                answer(saver, name)
                return saver
            def answer(saver, name):
                dialogs.save_finish.side_effect = None if name else GLib.Error("dismissed")
                dialogs.save_finish.return_value = name and Gio.File.new_for_path(str(name))
                saver.named(dialogs, None)
            def question(text):
                """The dialog that asks for another name, with this text."""
                if not alerts[-1].get_mapped() or text not in alerts[-1].get_body():
                    raise AssertionError(f"expected a question with {text!r}, not {alerts[-1].get_body()!r}")
                return alerts[-1]
            def freed(saver, job=None, file=None):
                if saver.chosen or saver.video or saver.scenes or job and (job.scene or job.track or not file.closed):
                    raise AssertionError("the pages, the music or the file of a video stay in memory")
            if not clip.formats():
                raise AssertionError("no video encoder: is gstreamer1.0-plugins-good missing?")
            ending = next(iter(clip.formats()))
            video, nfo = Path(out, "clip" + ending), Path(out, "clip.nfo")
            nfo.write_bytes(b"spare me")
            dialogs = mock.Mock()
            with mock.patch.object(ui_clip.Gtk, "FileDialog", lambda **_k: dialogs), \
                    mock.patch.dict(ui_clip.SIZES, {(320, 180): "tiny"}, clear=True), \
                    mock.patch.multiple(clip, HOLD=.3, STILL=1.0, CREDIT=.5):
                w.save_video()
                with mock.patch.object(self, "inhibit", return_value=7), mock.patch.object(self, "uninhibit") as release:
                    saver = start(video)
                    job, scene = saver.job, saver.chosen
                    wait(lambda: job.file, "the video did not start")
                    file = job.file
                    wait(lambda: w.saving is None, "the video did not get done")
                if not video.exists() or video.stat().st_size < 2000 or not scene.credit.endswith("Stennish"):
                    raise AssertionError("the video is missing or empty, or does not name the musician")
                if release.call_args_list != [mock.call(7)]:
                    raise AssertionError("the screen should be free to go dark after the video")
                freed(saver, job, file)
                video.unlink()

                w.save_video()
                saver = start(video)
                job = saver.job
                wait(lambda: job.i > 3, "the video did not start")
                file = job.file
                saver.dialog.emit("response", "stop")
                if w.saving or video.exists():
                    raise AssertionError("Cancel should stop the video and leave no file")
                freed(saver, job, file)

                w.save_video()
                saver = start(video)
                w.close()   # closes only the dialog, which is not even drawn yet
                if w.saving and Adw.get_minor_version() == 5:   # ignores that, the video goes on
                    saver.dialog.emit("response", "stop")
                if w.saving or not w.get_application():
                    raise AssertionError("closing the progress dialog should stop the video and keep the window")
                freed(saver)
                wait(lambda: saver.dialog not in list(w.get_dialogs()), "the progress dialog should go away")

                # names: nothing starts before there is one that fits
                w.save_video()
                saver = start(nfo)
                if w.saving or nfo.read_bytes() != b"spare me":
                    raise AssertionError("a video must not replace an NFO")
                question(ending)
                for name, better in (("clip", "clip"), ("clip.mkv", "clip"), ("clip.png", "clip"), ("Game.v1.2-GRP", "Game.v1.2-GRP")):
                    answer(saver, Path(out, name))
                    if w.saving or Path(out, name).exists():
                        raise AssertionError(f"{name} does not say what is in the file")
                    if dialogs.set_initial_name.call_args != mock.call(better + ending):
                        raise AssertionError(f"instead of {name} the app suggests {dialogs.set_initial_name.call_args}")
                    question(ending)
                remote = mock.Mock(**{"get_path.return_value": None})   # e.g. an sftp:// folder
                dialogs.save_finish.return_value = remote
                saver.named(dialogs, None)
                if w.saving:
                    raise AssertionError("a file without a path cannot be written")
                saver.video, asked = b"a finished one", len(alerts)
                with mock.patch.object(ui_app.Window, "get_application", lambda _w: None):   # its window was closed
                    answer(saver, None)
                freed(saver)
                if len(alerts) != asked:
                    raise AssertionError("a closed window cannot ask")

                # another NFO is opened while the questions are open: the video still shows the first
                w.save_video()
                shown, w.data, w.name = (w.data, w.name), b"another one", "other.nfo"
                try:
                    good, bad = ui_clip._tracks(self)[0], Path(out, "bad.mp3")
                    bad.write_bytes(b"junk" * 300)
                    w.get_visible_dialog().emit("response", "save")
                    wait(lambda: dialogs.save.called, "no question for the name of the video")
                    saver, dialogs.save.called = dialogs.save.call_args[0][2].__self__, False
                    if (saver.chosen.info[0], saver.name) != (len(shown[0]), shown[1]):
                        raise AssertionError("the video should show the NFO it was asked for")
                finally:
                    w.data, w.name = shown
                # a damaged track is skipped; a file that comes up meanwhile is not replaced unasked; a failed write is no end
                saver.music.set_active(True)
                saver.tracks = [str(bad), good]
                answer(saver, video)
                job = saver.job
                wait(lambda: job.i > 3, "a damaged track should be skipped")
                video.write_bytes(b"new")
                wait(lambda: w.saving is None, "the video did not get done")
                wait(lambda: alerts[-1].get_mapped(), "no question about the new file")
                question(video.name)
                if video.read_bytes() != b"new":
                    raise AssertionError("a file made meanwhile was replaced without a question")
                answer(saver, None)
                question(video.name)
                with mock.patch.object(ui_clip.pages, "_save", side_effect=OSError(28, "disk full")):
                    alerts[-1].emit("response", "replace")
                    wait(lambda: "disk full" in alerts[-1].get_body(), "a failed write should ask for another name")
                if not saver.video or dialogs.set_initial_name.call_args != mock.call(video.name):
                    raise AssertionError("a failed write must not lose the video, nor suggest another ending")
                answer(saver, video)
                if video.stat().st_size < 2000:
                    raise AssertionError("the video was not written to the second name")
                freed(saver)

                # errors: a message, not a dialog that waits for ever, not even if the first close() is ignored (libadwaita 1.5)
                close, ignored = Adw.AlertDialog.force_close, set()
                def second_time(dialog):
                    if dialog in ignored:
                        close(dialog)
                    ignored.add(dialog)
                for tracks, broken in (([str(bad)], None), ([], "TemporaryFile"), ([good], "TemporaryFile")):
                    w.save_video()
                    with mock.patch.object(w, "toast") as toast, mock.patch.object(Adw.AlertDialog, "force_close", second_time), \
                            mock.patch.object(clip.tempfile, broken or "gettempdir", side_effect=OSError(28, "disk full")):
                        w.get_visible_dialog().emit("response", "save")
                        wait(lambda: dialogs.save.called, "no question for the name of the video")
                        saver, dialogs.save.called = dialogs.save.call_args[0][2].__self__, False
                        saver.music.set_active(bool(tracks))
                        saver.tracks = tracks
                        answer(saver, video)
                        wait(lambda: w.saving is None, "an error should end the video")
                        wait(lambda: saver.dialog not in list(w.get_dialogs()), "the progress dialog stays after an error")
                    if not toast.called or ("disk full" if broken else bad.name) not in toast.call_args[0][0]:
                        raise AssertionError(f"an error should be shown, not {toast.call_args}")
                    freed(saver)
            for alert in alerts:
                alert.force_close()
        def full_screen_shows_only_the_nfo():   # without a window manager the window never gets there: say it did
            sidebar = self.cfg["sidebar"]
            w.split.set_show_sidebar(True)
            kept = self.cfg["sidebar"]
            with mock.patch.object(ui_app.Window, "is_fullscreen", lambda _w: True):
                w._fullscreen_changed()
                if w.toolbar.get_reveal_top_bars() or w.split.get_show_sidebar() or self.cfg["sidebar"] != kept:
                    raise AssertionError("full screen should hide the bars, and not save that for the sidebar")
                w._hide_pointer()
                w.view._pointer_moved(None, 300, 300)
                w._pointer_moved(None, 300, 300)
                if w.view.get_cursor().get_name() == "none" or w.toolbar.get_reveal_top_bars():
                    raise AssertionError("a moved pointer should show, without the header bar")
                w._hide_pointer()
                w.view._pointer_moved(None, 300, 300)
                if w.view.get_cursor().get_name() != "none":
                    raise AssertionError("a resting pointer should stay hidden")
                for y, bar in ((0, True), (20, True), (300, False)):
                    w._pointer_moved(None, 300, y)
                    if w.toolbar.get_reveal_top_bars() != bar:
                        raise AssertionError(f"pointer at {y}: header bar shown should be {bar}")
                with mock.patch.object(w, "unfullscreen") as leave:
                    w._escape(None, Gdk.KEY_Escape)
                if not leave.called:
                    raise AssertionError("Esc should leave full screen")
                if not w._menu_key(None, Gdk.KEY_F10, 0, Gdk.ModifierType(0)) or not w.menu_button.get_active():
                    raise AssertionError("F10 should open the main menu in full screen")
                w._pointer_moved(None, 300, 301)
                if not w.toolbar.get_reveal_top_bars():
                    raise AssertionError("the header bar should stay while its menu is open")
                w.menu_button.popdown()
                if w.toolbar.get_reveal_top_bars():
                    raise AssertionError("the header bar should go with its menu")
            w._fullscreen_changed()
            if not w.toolbar.get_reveal_top_bars():
                raise AssertionError("the header bar should come back after full screen")
            for saved in (True, False):   # the sidebar as it was; this window is too narrow for it, so say it has room
                w.split.set_show_sidebar(False)
                with mock.patch.dict(self.cfg, sidebar=saved), mock.patch.object(self, "change"):
                    w._fullscreen_changed()
                if w.split.get_show_sidebar() != saved:
                    raise AssertionError(f"after full screen the sidebar should be shown: {saved}")
            w.split.set_show_sidebar(sidebar)
        steps = [
            remembered_sidebar,
            lambda: w.load(DEMO),
            lambda: w.activate_action("win.toggle-effects", None),
            wheel_leaves_the_slider,
            *[(lambda s=s: self.activate_action("style", GLib.Variant("s", s))) for s in ui_app.STYLES],
            gpu_matches_cairo,   # in the last style, with every effect of it
            lambda: [self.activate_action(a, None) for a in ("stars", "scroller", "wobble")],
            *[step for k in OPENINGS if k != "off" for step in (   # every effect runs through to its end
                  lambda k=k: (self.change("opening", k), w.replay_opening()), *[lambda: None] * 28, ended)],
            lambda: self.activate_action("theme", GLib.Variant("s", "c64")),
            lambda: None if self.cfg["ramp_colors"] == list(ui_app.THEME_RAMPS["c64"]) else (_ for _ in ()).throw(
                AssertionError("the C64 theme did not bring its colour ramp")),
            lambda: self.change("opening", "loader"),
            lambda: w.load(DEMO),               # opens with the tape loader on the C64 screen ...
            lambda: None if w.loading is not None else (_ for _ in ()).throw(AssertionError("no tape loader")),
            lambda: w._key(None, ui_app.Gdk.KEY_space, 0, 0),   # ... which a key skips
            lambda: None if w.loading is None else (_ for _ in ()).throw(AssertionError("loader not skipped")),
            lambda: self.activate_action("style", GLib.Variant("s", "neon")),
            lambda: self.activate_action("style", GLib.Variant("s", "demoscene")),
            lambda: self.activate_action("undo", None),
            undid_style,
            lambda: self.change("scroller_text", "{ hello {name}"),
            scroller_names_the_file,
            lambda: self.change("wobble_amount", "high"),
            lambda: saved.update(look_on_disk()),
            lambda: self.activate_action("roll-look", None),
            disk_is(lambda: saved, "a rolled look was written to the settings before Keep"),
            lambda: self.activate_action("keep-look", None),
            disk_is(lambda: {k: self.cfg[k] for k in ui_app.LOOK}, "Keep did not write the rolled look"),
            lambda: self.activate_action("undo", None),
            undid_style,
            lambda: (saved.clear(), saved.update(look_on_disk())),
            lambda: self.activate_action("roll-look", None),
            lambda: self.activate_action("undo-look", None),
            disk_is(lambda: saved, "Back did not leave the settings as they were"),
            # a change at the sidebar is a trial too: not on disk until Keep, and Keep/Back only while it differs
            lambda: (w.split.set_show_sidebar(True), saved.clear(), saved.update(look_on_disk()),
                     self.change("sheen", not self.cfg["sheen"])),
            disk_is(lambda: saved, "a change at the sidebar was written before Keep"),
            lambda: None if self.lookup_action("keep-look").get_enabled() else (_ for _ in ()).throw(
                AssertionError("no Keep after a change at the sidebar")),
            lambda: self.change("sheen", not self.cfg["sheen"]),   # changed back by hand: nothing left to keep
            lambda: None if not self.lookup_action("keep-look").get_enabled() else (_ for _ in ()).throw(
                AssertionError("Keep is still on after the change was taken back")),
            lambda: self.change("sheen", not self.cfg["sheen"]),
            lambda: self.activate_action("undo-look", None),
            disk_is(lambda: saved, "Back after a change at the sidebar left the settings changed"),
            lambda: self.change("sheen", not self.cfg["sheen"]),
            lambda: self.activate_action("keep-look", None),
            disk_is(lambda: {k: self.cfg[k] for k in ui_app.LOOK}, "Keep did not write the change"),
            lambda: (w.split.set_show_sidebar(False), self.change("sheen", not self.cfg["sheen"])),   # shut: saved at once
            disk_is(lambda: {k: self.cfg[k] for k in ui_app.LOOK}, "a change with the sidebar shut was not saved"),
            lambda: w.split.set_show_sidebar(True),
            lambda: (font.clear(), font.append(self.cfg["font"]), self.toggle_dos_font()),   # the other font is copied
            lambda: (saved.clear(), saved.update({k: self.cfg[k] for k in ui_app.LOOK}), w.activate_action("win.copy-look", None)),
            lambda: self.toggle_dos_font(),   # ... and the one we started with is back
            lambda: self.activate_action("style", GLib.Variant("s", "demoscene")),
            lambda: w.activate_action("win.paste-look", None),   # reads the clipboard: the result shows in the next step
            lambda: None if {k: self.cfg[k] for k in ui_app.LOOK} == saved else (_ for _ in ()).throw(
                AssertionError("Paste look did not bring the copied look back (the DOS font too)")),
            lambda: self.activate_action("undo", None),   # the paste was one step on the Undo list, the font included
            lambda: None if {k: self.cfg[k] for k in ui_app.LOOK} != saved and self.cfg["font"] == font[0] else (
                _ for _ in ()).throw(AssertionError("Undo did not take back the pasted look and font")),
            # two changes are two steps on the Undo list, even if the main loop is never idle
            lambda: (saved.clear(), saved.update({k: self.cfg[k] for k in ui_app.LOOK}), busy.append(GLib.timeout_add(0, lambda: True))),
            lambda: self.change("sheen", not self.cfg["sheen"]),
            lambda: self.change("sparkle", not self.cfg["sparkle"]),
            lambda: self.activate_action("undo", None),
            lambda: None if (self.cfg["sheen"], self.cfg["sparkle"]) == (not saved["sheen"], saved["sparkle"]) else (
                _ for _ in ()).throw(AssertionError("one Undo took back two changes")),
            lambda: (self.activate_action("undo", None), GLib.source_remove(busy.pop())),
            # a pasted look brings its own custom colours: Back brings yours back
            lambda: (saved.clear(), saved.update(self.cfg["custom"]),
                     self.apply_look({"theme": "custom", "custom": {**saved, "bg": "#123456"}})),
            lambda: self.activate_action("undo-look", None),
            lambda: None if self.cfg["custom"] == saved and look_on_disk()["custom"] == saved else (_ for _ in ()).throw(
                AssertionError("Back did not bring the custom colors back")),
            lambda: self.activate_action("music", None),
            lambda: self.activate_action("music", None),
            lambda: w.activate_action("win.view", GLib.Variant("s", "text")),
            lambda: w.activate_action("win.view", GLib.Variant("s", "art")),
            lambda: (w.search.set_search_mode(True), w.entry.set_text("release"), w.step(1), w.search.set_search_mode(False)),
            lambda: [w.activate_action(a, None) for a in ("win.zoom-in", "win.zoom-out", "win.fit-width", "win.fit-width",
                                                         "win.zoom-reset", "win.select-all", "win.copy", "win.copy-all", "win.reload")],
            lambda: (w.browse(1), w.browse(-1)),
            lambda: (other.append(ui_app.Window(self)), other[0].load(DEMO), other[0].present(), other[0].close()),
            closed_window_stops_watching,
            a_closed_window_saves_nothing,
            lambda: w.present(),
            arrows_go_through_the_archive,
            arrows_skip_a_file_that_cannot_be_read,
            only_a_click_on_a_link_opens_it,
            lambda: (w.split.set_show_sidebar(False), w.search.set_search_mode(True)),   # it lies over the search field here
            lambda: None,
            text_keys_stay_in_the_search_field,
            a_random_look_is_saved_only_when_kept,
            lambda: w.split.set_show_sidebar(True),
            touchpad_zooms_step_by_step,
            auto_scroll_starts,
            lambda: None,
            auto_scroll_goes_on_from_where_the_wheel_went,
            lambda: None,
            a_key_stops_the_auto_scroll,
            lambda: (adj.set_value(adj.get_upper() - adj.get_page_size() - 5), w.activate_action("win.auto-scroll", None)),
            lambda: None,
            lambda: None,
            the_auto_scroll_ends_at_the_end,
            full_screen_shows_only_the_nfo,
            videos_are_saved_or_stopped,
            export_spares_the_open_file,
            lambda: alerts[-1].emit("response", "again"),
            another_name_opens_the_save_dialog_again,
            a_picture_needs_a_folder_on_this_computer,
            lambda: (w.page.export(f"{out}/a.png"), w.page.export(f"{out}/a.pdf")),
            lambda: self.preferences(),
            every_choice_has_its_gear,
            every_effect_is_in_sidebar_and_preferences,
            moving_effects_get_the_clock,
            lambda: w.get_visible_dialog().close(),
            a_failed_update_check_shows_in_the_dialog,
            lambda: self.preferences(),
            a_close_request_with_a_dialog_open_keeps_the_page,
            lambda: w.get_visible_dialog().close(),
            lambda: (self.preferences(), self._confirm_reset(w.get_visible_dialog())),
            reset_question_is_wide,
            lambda: (alerts[-1].close(), w.get_visible_dialog().close()),
            lambda: (self.change("theme", "paper"), self.change("custom", {"bg": "#000000", "text": "#111111",
                                                                           "art": "#222222", "link": "#333333"}),
                     self.preferences()),
            lambda: press_reset_of("Back to the default colors"),
            custom_colors_are_default,
            lambda: w.get_visible_dialog().close(),
            lambda: self.shortcuts(),
            lambda: w.get_visible_dialog().close(),
            lambda: self.about(),
            lambda: w.get_visible_dialog().close(),
            lambda: self.change("font", ui_app.core.FONT),   # a rolled look may have kept the VGA font: start without it
            lambda: self.activate_action("dos-font", None),
            lambda: None if self.cfg["recent"] and self.cfg["font"] == ui_app.core.DOS_FONT else (_ for _ in ()).throw(
                AssertionError("before the reset: a recent file and the DOS font were expected")),
            lambda: self.reset(),
            lambda: None if not self.cfg["recent"] and self.cfg["font"] == ui_app.core.FONT
            and not self.lookup_action("dos-font").get_state().unpack() else (_ for _ in ()).throw(
                AssertionError("a reset should empty the recent files and switch the DOS font off")),
            lambda: None if self.cfg["theme"] == "dark" else (_ for _ in ()).throw(
                AssertionError("a reset on a dark desktop should pick the Dark theme")),
            an_archive_and_two_dialogs_in_every_window,
            lambda: None,   # libadwaita 1.5 cannot close a dialog that is not on the screen yet
            a_new_language_keeps_the_nfo_of_the_archive,
            lambda: self.quit(),
        ]

        def run(i=0):
            try:
                steps[i]()
            except Exception:
                errors.append(f"step {i}: {traceback.format_exc()}")
            if i + 1 < len(steps):
                GLib.timeout_add(150, lambda: run(i + 1) and False)
            return False
        GLib.timeout_add(300, run)


app = Smoke()
app.set_flags(app.get_flags() | Gio.ApplicationFlags.NON_UNIQUE)
app.run([sys.argv[0]])
with open(ui_app.core.CONFIG, "w") as f:
    f.write("{broken")
if not ui_app.App().first_start:   # the damaged file is set aside: pick the theme of the desktop again
    errors.append("a start after a damaged settings file should count as a first start")
if errors:
    print("\n".join(errors))
    sys.exit(1)
print("smoke test passed")
