# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 DigitGram
"""An NFO as a video: the opening effect, then the page rolling by like film credits, with the look of the window and
a track of music. Every frame is drawn for its moment, not recorded from the screen, so a slow computer only needs
longer for it. GStreamer (as for the music) encodes it."""
import copy
import math
import os
import tempfile

import cairo
import gi
gi.require_version("Gtk", "4.0")
gi.require_version("Gdk", "4.0")
gi.require_version("PangoCairo", "1.0")
from gi.repository import Gdk, GLib, Gtk, Pango, PangoCairo  # noqa: E402

import core  # noqa: E402
import gpu  # noqa: E402
import music  # noqa: E402
import overlays  # noqa: E402
from page import Page, fill  # noqa: E402

FPS = 30
HOLD = 2.0         # seconds the page rests before and after it rolls
STILL = 8.0        # seconds every page is shown at least, also one that fits into the picture
CREDIT = 3.0       # seconds the name of the musician is shown at the end
RATE = 44100       # samples of the music a second; a frame has a whole number of them
SAMPLE = 4         # bytes: 16 bits, stereo
RAW = f"audio/x-raw,format=S16LE,rate={RATE},channels=2,layout=interleaved"
# file type: container, picture and sound, each with the encoders to try in this order (any one of them will do)
TYPES = {
    ".mp4": ("mp4mux", ("x264enc speed-preset=veryfast pass=qual quantizer=19 option-string=aq-mode=3 ! video/x-h264,profile=high",
                        "openh264enc bitrate=10000000 ! h264parse"),
             ("avenc_aac bitrate=160000", "fdkaacenc bitrate=160000", "voaacenc bitrate=160000")),
    ".webm": ("webmmux", ("vp9enc deadline=1 cpu-used=6 threads=4 row-mt=true end-usage=cq cq-level=36 target-bitrate=8000000",
                          "vp8enc deadline=1 cpu-used=6 threads=4 target-bitrate=10000000"),
              ("opusenc bitrate=128000", "vorbisenc"))}
Gst = GstController = None   # the modules, imported when a video is first asked for
_formats = None


def _works(line):
    """Whether this encoder is installed and encodes a picture or a sound: Fedora has an OpenH264 that only refuses."""
    source = (f"audiotestsrc num-buffers=9 ! {RAW} ! audioconvert ! audioresample" if "aac" in line or "opus" in line
              or "vorbis" in line else "videotestsrc num-buffers=2 ! video/x-raw,format=I420,width=320,height=240")
    try:
        pipe = Gst.parse_launch(f"{source} ! {line} ! fakesink")
    except GLib.Error:   # not installed
        return False
    pipe.set_state(Gst.State.PLAYING)
    msg = pipe.get_bus().timed_pop_filtered(3 * Gst.SECOND, Gst.MessageType.EOS | Gst.MessageType.ERROR)
    pipe.set_state(Gst.State.NULL)
    return msg is not None and msg.type == Gst.MessageType.EOS


def formats():
    """{file ending: (container, video encoder, audio encoder)} of what this computer can write, the best one first."""
    global Gst, GstController, _formats
    if _formats is None:
        gi.require_version("GstController", "1.0")
        from gi.repository import Gst, GstController
        Gst.init(None)
        _formats = {}
        for ending, (mux, videos, audios) in TYPES.items():
            video, audio = (next(filter(_works, lines), None) for lines in (videos, audios))
            if video and audio and Gst.ElementFactory.find(mux):
                _formats[ending] = (mux, video, audio)
    return _formats


class Scene:
    """What the video shows at any moment, put together in the same order as the layers in ui_window."""

    def __init__(self, data, name, cfg, size, text_only=False, scroller_text="", mtime=None):
        self.cfg, (self.w, self.h) = copy.deepcopy(cfg), size   # the look may be changed while the video is saved
        self.name, self.info, self.scroller_text = name, (len(data), mtime), scroller_text
        self.credit, self.rows = "", 3   # the last line of the video; how many rows roll by in a second
        self.frame = round(core.C64_FRAME * self.w) if cfg["theme"] == "c64" else 0
        self.inner = self.w - 2 * self.frame, self.h - 2 * self.frame
        p = self.page = Page(self.cfg)
        p.plain = text_only
        fill(p, data, cfg["encoding"], text_only)
        # as wide as the picture; a narrow page not much bigger than its pixels allow
        zoom = min(core.ZOOM_MAX / 100 * self.h / 1080, self.inner[0] / p.width)
        p.set_zoom(zoom)
        while p.width > self.inner[0] and zoom > core.ZOOM_MIN / 100:   # fonts do not grow exactly in proportion
            zoom -= .01
            p.set_zoom(zoom)
        self.kind = "off" if text_only else cfg["opening"]
        self.intro = {"off": 0, "modem": min(4, p.total_chars() / 2400), "glitch": .7}.get(self.kind)
        if self.intro is None:
            self.intro = overlays.opening_end(self.kind, name)
        self.way = max(0, p.height - self.inner[1])   # pixels to roll
        self._stars, self._still = {}, {}

    @property
    def seconds(self):
        return self.intro + max(STILL, 2 * HOLD + self.way / (self.rows * self.page.ch))

    def draw(self, renderer, t, level):
        """The picture t seconds into the video as a texture. level: the beat of the music, or None."""
        p, cfg, w, h = self.page, self.cfg, self.w, self.h
        kind = self.kind if t < self.intro else None
        p.time, p.level = t, level
        snap = Gtk.Snapshot()
        snap.push_clip(gpu.rect(0, 0, w, h))
        if kind == "loader":
            gpu.loader(snap, w, h, t, self.name, 1)
        elif kind == "dos":
            gpu.dos(snap, w, h, t, self.name, cfg["font"], self.info)
        else:
            self._page(snap, renderer, t, kind)
        if cfg["crt"] and not p.plain:
            self._tube(snap, t)
        if self.credit and t > self.seconds - CREDIT:
            self._credit(snap, min(1, (t - self.seconds + CREDIT) / .5))
        snap.pop()
        return renderer.render_texture(snap.to_node(), gpu.rect(0, 0, w, h))

    def _page(self, snap, renderer, t, kind):
        p, (w, h) = self.page, self.inner

        def bake(node):
            bounds, baked = node.get_bounds(), Gtk.Snapshot()
            baked.append_texture(renderer.render_texture(node, bounds), bounds)
            return baked.to_node()
        if self.frame:
            snap.append_color(gpu.rgba(core._hex(core.C64_BORDER)), gpu.rect(0, 0, self.w, self.h))
        snap.save()
        snap.translate(gpu.point(self.frame, self.frame))
        snap.push_clip(gpu.rect(0, 0, w, h))
        p.reveal = t * max(2400, p.total_chars() / 4) if kind == "modem" else None
        y = min(self.way, max(0, t - self.intro - HOLD) * self.rows * p.ch) if self.way else (p.height - h) // 2
        gpu.view(p, snap, w, h, 0, y, max(0, (w - p.width) / 2), 1, t if kind == "glitch" else None, self._stars,
                 opening=(kind, t) if kind in ("crt", "dither", "neon", "rain") else None, bake=bake)
        if self.cfg["scroller"] and not p.plain:
            size = overlays.scroller_size(h)
            strip = int(size * 3.4)
            snap.translate(gpu.point(0, h - strip))
            gpu.scroller(snap, w, strip, t, self.scroller_text, self.cfg["font"], size)
        snap.pop()
        snap.restore()

    def _tube(self, snap, t):
        live, mask = self.cfg["crt_live"], self.cfg["crt_mask"]
        if live:
            bar = max(1, int(self.h * .14))
            self._layer(snap, "bar", bar, overlays.crt_roll_y(t, self.h), overlays.crt_roll_bar)
            gpu.noise(snap, self.w, self.h, t, overlays.crt_flicker(t))
        self._layer(snap, "tube", self.h, 0, lambda cr, w, h: overlays.crt_static(
            cr, w, h, live, "lines" if mask == "lines" else None))

    def _layer(self, snap, name, h, y, paint):
        """A layer that never changes, painted once."""
        if name not in self._still:
            s = cairo.ImageSurface(cairo.FORMAT_ARGB32, self.w, h)
            paint(cairo.Context(s), self.w, h)
            self._still[name] = gpu.to_texture(s)
        snap.append_texture(self._still[name], gpu.rect(0, y, self.w, h))

    def _credit(self, snap, alpha):
        """A dark strip along the bottom edge with the name of the musician: the licence of the music asks for it."""
        cr = cairo.Context(cairo.ImageSurface(cairo.FORMAT_ARGB32, 1, 1))
        cr.set_font_options(core.FO)
        lay, size = PangoCairo.create_layout(cr), self.h / 40
        fd = Pango.FontDescription.from_string("Sans")
        fd.set_absolute_size(size * Pango.SCALE)
        lay.set_font_description(fd)
        lay.set_text(self.credit, -1)
        width, height = (v / Pango.SCALE for v in lay.get_size())
        strip = height + size
        snap.append_color(gpu.rgba((0, 0, 0), .75 * alpha), gpu.rect(0, self.h - strip, self.w, strip))
        snap.save()
        snap.translate(gpu.point((self.w - width) / 2, self.h - strip + size / 2))
        snap.append_layout(lay, gpu.rgba((1, 1, 1), alpha))
        snap.restore()


class Track:
    """The first seconds of a music file, decoded, and its beat. A track shorter than the video starts over; a
    built-in one goes round its loop, as in the player."""

    def __init__(self, path, seconds, ready, failed):
        self.ready, self.failed, self.name = ready, failed, os.path.basename(path)
        self.builtin = os.path.dirname(path) == music.BUILTIN
        self.grid = music.grids().get(self.name) if self.builtin else None
        self.most = math.ceil(min(seconds, music.LOOP_END) if self.builtin else seconds) * RATE * SAMPLE
        self.pcm, self.beat, self.levels = bytearray(), music.Beat(), []
        self.pipe = Gst.parse_launch(f"filesrc name=file ! decodebin ! audioconvert ! audioresample ! {RAW} "
                                     "! level interval=25000000 ! appsink name=sink sync=false emit-signals=true max-buffers=50")
        self.pipe.get_by_name("file").set_property("location", path)
        self.pipe.get_by_name("sink").connect("new-sample", self._sample)
        bus = self.pipe.get_bus()
        bus.add_signal_watch()
        bus.connect("message::element", self._level)
        bus.connect("message::eos", self._end)
        bus.connect("message::error", self._end)
        self.pipe.set_state(Gst.State.PLAYING)

    def _sample(self, sink):   # in a thread of GStreamer
        buf = sink.emit("pull-sample").get_buffer()
        self.pcm += buf.extract_dup(0, buf.get_size())
        if len(self.pcm) < self.most:
            return Gst.FlowReturn.OK
        return Gst.FlowReturn.EOS   # enough: the end of the stream follows

    def _level(self, _bus, msg):
        st = msg.get_structure()
        if st.get_name() == "level":
            self.levels.append(self.beat.feed(max(st.get_value("rms") or [-60])))

    def _end(self, _bus, msg):
        self.stop()
        if msg.type == Gst.MessageType.ERROR and not self.pcm:   # a damaged end is no reason to give up
            self.failed(f"{self.name}: {msg.parse_error()[0].message}")
            return
        self.end = len(self.pcm) // SAMPLE
        self.loop = int(music.INTRO * RATE) if self.builtin and self.end > music.INTRO * RATE else 0
        if self.end:
            self.ready()
        else:
            self.failed(f"{self.name}: no sound")

    def stop(self):
        if self.pipe:
            self.pipe.get_bus().remove_signal_watch()
            self.pipe.set_state(Gst.State.NULL)
            self.pipe = None   # it refers back to the track: Python would never free the music

    def _at(self, sample):
        """Where in the track this sample of the video comes from."""
        return sample if sample < self.end else self.loop + (sample - self.loop) % (self.end - self.loop)

    def sound(self, start, count):
        out = b""
        while count:
            at = self._at(start)
            n = min(count, self.end - at)
            out += self.pcm[at * SAMPLE:(at + n) * SAMPLE]
            start, count = start + n, count - n
        return out

    def level(self, t):
        t = self._at(int(t * RATE)) / RATE
        if self.grid:
            return self.grid.at(t)
        return self.levels[min(int(t / music.Beat.STEP), len(self.levels) - 1)] if self.levels else 0.0


class Job:
    """Saves one video, a frame at a time while the main loop has nothing else to do, so the window stays alive.
    progress(0..1) after each frame, done(bytes of the file) at the end, or failed(text). After cancel(): none of them.
    tracks: the music, the first file that can be played; empty for a silent video."""

    def __init__(self, scene, renderer, ending, tracks, progress, done, failed):
        self.scene, self.renderer, self.format, self.tracks = scene, renderer, formats()[ending], list(tracks)
        self.progress, self.done, self.failed = progress, done, failed
        self.pipe = self.track = self.file = None
        self.i, self.count = 0, round(scene.seconds * FPS)
        self._source = GLib.idle_add(self._begin)   # later, so that an error finds the caller ready for it

    def _begin(self):
        self._source = None
        self._try(self._next_track if self.tracks else self._encode)
        return False

    def _try(self, work):
        """An error ends the job with a message, else the progress would stand still for ever."""
        try:
            work()
        except Exception as e:
            self._fail(str(e))

    def _next_track(self, error=None):
        """A file that cannot be played is skipped, as in the player."""
        if not self.tracks:
            raise RuntimeError(error)
        self.track = Track(self.tracks.pop(0), self.scene.seconds, lambda: self._try(self._encode),
                           lambda text: self._try(lambda: self._next_track(text)))

    def _encode(self):
        mux, video, audio = self.format
        s = self.scene
        if not (self.track and self.track.builtin):
            s.credit = ""
        line = (f"{mux} name=mux ! fdsink name=file sync=false "
                f"appsrc name=picture format=time caps=video/x-raw,format=BGRx,width={s.w},height={s.h},framerate={FPS}/1 "
                f"! videoconvert n-threads=2 ! video/x-raw,format=I420,colorimetry=bt709 ! {video} ! queue ! mux. ")
        if self.track:
            line += (f"appsrc name=sound format=time caps={RAW} ! volume name=volume ! audioconvert ! audioresample "
                     f"! {audio} ! queue ! mux. ")
        cache = GLib.get_user_cache_dir()   # /tmp is often in memory
        os.makedirs(cache, exist_ok=True)
        self.file = tempfile.TemporaryFile(dir=cache)   # has no name, so nothing is left behind, whatever happens
        self.pipe = Gst.parse_launch(line)
        self.pipe.get_bus().add_signal_watch()
        self.pipe.get_by_name("file").set_property("fd", self.file.fileno())
        self.picture, self.sound = self.pipe.get_by_name("picture"), self.pipe.get_by_name("sound")
        if self.track:
            self._fade(self.pipe.get_by_name("volume"), s.seconds)
        if s.credit and mux == "mp4mux":   # webmmux writes the text with backslashes before spaces and brackets
            self.pipe.get_by_name("mux").add_tag_value(Gst.TagMergeMode.REPLACE, Gst.TAG_COMMENT, s.credit)
        bus = self.pipe.get_bus()
        bus.connect("message::eos", self._finished)
        bus.connect("message::error", lambda _b, msg: self._fail(msg.parse_error()[0].message))
        self.pipe.set_state(Gst.State.PLAYING)
        self._source = GLib.idle_add(self._step)

    def _fade(self, volume, seconds):
        curve = GstController.InterpolationControlSource(mode=GstController.InterpolationMode.LINEAR)
        for at, v in ((0, 0), (.5, 1), (seconds - 2, 1), (seconds, 0)):
            curve.set(int(at * Gst.SECOND), v / 10)   # the element goes up to ten times the volume
        volume.add_control_binding(GstController.DirectControlBinding.new(volume, "volume", curve))

    def _push(self, source, data):
        buf = Gst.Buffer.new_wrapped_bytes(data)
        buf.pts = self.i * Gst.SECOND // FPS
        buf.duration = Gst.SECOND // FPS
        source.emit("push-buffer", buf)

    def _step(self):
        s = self.scene
        if self.picture.get_property("current-level-bytes") > 6 * s.w * s.h * 4:   # the encoder is behind
            self._source = GLib.timeout_add(10, self._step)
            return False
        if self.i >= self.count:
            self._source = None
            for source in filter(None, (self.picture, self.sound)):
                source.emit("end-of-stream")
            return False
        t = self.i / FPS
        try:
            picture = s.draw(self.renderer, t, self.track.level(t) if self.track else None)
        except Exception as e:
            self._fail(str(e))
            return False
        loader = Gdk.TextureDownloader.new(picture)
        loader.set_format(Gdk.MemoryFormat.B8G8R8A8_PREMULTIPLIED)
        self._push(self.picture, loader.download_bytes()[0])
        if self.track:
            n = RATE // FPS
            self._push(self.sound, GLib.Bytes.new(self.track.sound(self.i * n, n)))
        self.i += 1
        self.progress(self.i / self.count)
        self._source = GLib.idle_add(self._step)
        return False

    def _finished(self, *_a):
        self.file.seek(0)
        data = self.file.read()
        self._stop()
        self.done(data)

    def _fail(self, text):
        self._stop()
        self.failed(text)

    def _stop(self):
        if self._source:
            GLib.source_remove(self._source)
            self._source = None
        if self.pipe:
            self.pipe.get_bus().remove_signal_watch()
            self.pipe.set_state(Gst.State.NULL)
        if self.track:
            self.track.stop()
        if self.file:
            self.file.close()
        # GStreamer's callbacks refer back to the job, so Python never frees it: its pages, music and file go here
        self.pipe = self.picture = self.sound = self.track = self.file = self.scene = self.renderer = None

    def cancel(self):
        self._stop()
