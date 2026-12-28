# SPDX-License-Identifier: GPL-3.0-or-later

"""The playback engine of one media viewer: a GstPlay and its video sink.

Freeing a GstPlay can crash: SIGSEGV in
``g_type_check_instance_is_fundamentally_a`` under ``gst_message_new_custom``
in libgstplay. Measured, not explained: freeing it right after
``pause()`` then ``stop()`` under a ``Gtk.MediaStream`` in a ``Gtk.Video``
crashed 6 of 7 twelve-cycle runs, while a plain ``stop()`` then free
survived 500 cycles; the real viewer on ``main`` crashed 4 times in about
415 open/close cycles. The precise trigger is not identified, and waiting
for STOPPED removed the crash in every variant tested. So an
:class:`Engine` is never dropped directly:

* ``release()`` stops the pipeline, waits for the adapter to report
  ``STOPPED``, disconnects every handler and drops the references from an
  idle callback;
* that idle clears ``_releasing`` and queues the GstPlay refs; a second,
  single main-context idle drains the queue one hold at a time. The
  unref stays on the main thread because the hold includes the sink's
  GTK paintable, which must not lose its last reference anywhere else.
  Before that unref the pipeline is taken to NULL, on the main thread:
  see :func:`_free_hold` for the deadlock that prevents;
* until then the engine sits in ``_releasing``, so it outlives the viewer
  that closed it;
* at quit :func:`shutdown_all` stops every live engine, then drains any
  queued holds synchronously, because the interpreter would otherwise
  free a playing GstPlay during teardown.

Handlers are connected once, in ``__init__``, and their ids are kept so
that release can undo every one of them. Events reach the owner by a
method call, ``owner._engine_event(name, *args)``; a closure that
captured the owner would leak it (see MEMORY-LEAKS.md).

This module imports only ctypes (for ``malloc_trim``), threading, Gst,
GstPlay, GstPbutils, GLib, Gdk and Gtk, and GstApp and GstVideo when the
first inline engine is made.
"""

import ctypes
import gc
import threading
import time

import gi

gi.require_version('Gtk', '4.0')
gi.require_version('Gdk', '4.0')
gi.require_version('Gst', '1.0')
gi.require_version('GstPlay', '1.0')
gi.require_version('GstPbutils', '1.0')

from gi.repository import (  # noqa: F401
    Gdk, GLib, Gst, GstPbutils, GstPlay, Gtk)

# GstApp and GstVideo, imported when the first appsink engine is made: the
# viewer's engine does not need them.
GstApp = GstVideo = None

# How long release waits for STOPPED before dropping the engine anyway.
STOP_TIMEOUT_MS = 1000

# The idle source that returns freed heap to the system, or 0.
_trim_source = 0


def _trim_heap():
    global _trim_source
    _trim_source = 0
    try:
        ctypes.CDLL('libc.so.6').malloc_trim(0)
    except (OSError, AttributeError):
        pass
    return False


def warm_up():
    """Initialise GStreamer ahead of the first engine, so that engine's
    creation does not pay for it (about 12 ms) on top of the import."""
    Gst.init(None)


def schedule_trim():
    """Give the heap an engine freed back to the system, once, from an
    idle. A pipeline's streaming threads leave their memory in glibc
    arenas, and each load and stop on the same engine added about 16 MB
    of resident memory that ``malloc_trim`` takes back (measured; about
    2 ms)."""
    global _trim_source
    if not _trim_source:
        _trim_source = GLib.idle_add(_trim_heap)


# Engines that were asked to release and have not been dropped yet. A
# strong reference: the engine must outlive the viewer that closed it.
_releasing = set()
# Every engine not yet dropped, for shutdown_all().
_all = set()
# True while shutdown_all() sweeps: no engine may be built.
_shutting_down = False
# GstPlay/sink/paintable lists still held after Engine attributes were
# cleared. Drained one-at-a-time on the main context.
_pending_holds = []
# Idle source that drains _pending_holds, or 0.
_unref_source = 0


def _free_hold(hold):
    """Take the pipeline of *hold* to NULL here, on the main thread, then
    drop the references.

    Left to the last unref, ``gst_play_dispose`` joins the GstPlay thread,
    and that thread takes the pipeline to NULL itself: it waits for the
    playsink lock, held by a streaming thread inside gtk4paintablesink's
    state change, which waits for the main thread, which is in the join.
    That deadlock hung ``media progressive`` in CI (gdb, GStreamer 1.28.9,
    gst-plugin-gtk4 0.15.2). On the main thread the sink's state change
    runs inline and waits for no one, and the GstPlay thread later finds
    the pipeline already at NULL. A NULL transition is synchronous. Doing
    any of this on another thread is not an option: the sink aborts when
    touched off the main thread."""
    play = hold[0] if hold else None
    if play is not None:
        try:
            pipeline = play.get_pipeline()
        except (TypeError, RuntimeError):
            pipeline = None
        if pipeline is not None:
            pipeline.set_state(Gst.State.NULL)
            pipeline = None
    hold.clear()


def _queue_hold(hold, sync=False):
    """Unref *hold* on the main context, or immediately when *sync*."""
    global _unref_source
    if sync:
        _free_hold(hold)
        schedule_trim()
        return
    _pending_holds.append(hold)
    if not _unref_source:
        _unref_source = GLib.idle_add(_unref_one_hold)


def _unref_one_hold():
    """Drop one queued hold; keep the idle armed while more remain."""
    global _unref_source
    if not _pending_holds:
        _unref_source = 0
        return False
    _free_hold(_pending_holds.pop(0))
    schedule_trim()
    if _pending_holds:
        return True
    _unref_source = 0
    return False


def _drain_pending_holds():
    """Drop every queued hold now (quit path)."""
    global _unref_source
    if _unref_source:
        GLib.source_remove(_unref_source)
        _unref_source = 0
    while _pending_holds:
        _free_hold(_pending_holds.pop(0))
    schedule_trim()


class FrameHolder:
    """The ``paintable`` of an appsink engine: the newest frame as a
    ``Gdk.MemoryTexture``. :class:`mediastream.EngineStream` forwards its
    paintable vfuncs to these methods, exactly as it does to the sink's
    paintable, so it is a duck-typed stand-in, not a Gdk.Paintable."""

    def __init__(self):
        self.texture = None

    def snapshot(self, snapshot, width, height):
        if self.texture is not None:
            self.texture.snapshot(snapshot, width, height)

    def get_intrinsic_width(self):
        return self.texture.get_width() if self.texture is not None else 0

    def get_intrinsic_height(self):
        return self.texture.get_height() if self.texture is not None else 0

    def get_intrinsic_aspect_ratio(self):
        if self.texture is None or self.texture.get_height() <= 0:
            return 0.0
        return self.texture.get_width() / self.texture.get_height()


class Engine:
    """One GstPlay with its ``gtk4paintablesink``, owned by one viewer.

    ``owner`` gets ``_engine_event(name, *args)`` for: ``state-changed``
    (a ``GstPlay.PlayState``), ``position`` / ``duration`` (nanoseconds),
    ``media-info`` (a ``PlayMediaInfo``), ``seek-done`` (position),
    ``end-of-stream``, ``error`` (a ``GLib.Error``), ``missing-plugin``
    (description, installer detail), ``frame`` and ``size``.

    *user_agent*, when given, is set on the HTTP source of a streamed
    URI: reverse proxies refuse the library default. *gl* is false for
    inline GIFVs, which take their frames in system memory through an
    appsink and a ``Gdk.MemoryTexture`` and never create a GL context.
    *force_sw_decoders* asks playbin3 to ignore hardware decoders. Use it
    for GIFVs, whose short muted clips should keep playing when a hardware
    decoder rejects an otherwise supported stream.
    """

    def __init__(self, owner=None, user_agent=None, gl=True,
                 force_sw_decoders=False):
        if _shutting_down:
            raise RuntimeError('the application is quitting')
        Gst.init(None)
        self.owner = owner
        self.user_agent = user_agent
        self.sink = None
        self.paintable = None
        # The newest frame of an appsink engine, and its hand-off.
        self._frame_lock = threading.Lock()
        self._latest = None
        self._frame_idle = False
        self._info = self._info_key = None
        outer = None
        # *gl* false is an inline GIFV: small, decoded in software, with
        # no need for a GL context. gtk4paintablesink creates one on the
        # main thread whatever the caps (about 70 ms, and the driver
        # libraries it loads stay resident, +78 MB measured), so the
        # frames go to an appsink and become a Gdk.MemoryTexture instead.
        # The viewer (*gl* true) keeps the sink and, with a GL context,
        # glsinkbin.
        if not gl:
            outer = self._make_frame_sink()
        if outer is None:
            sink = Gst.ElementFactory.make('gtk4paintablesink')
            if sink is None:
                raise RuntimeError('gtk4paintablesink is not available')
            self.sink = sink
            self.paintable = sink.props.paintable
            outer = sink
            if gl and self.paintable.props.gl_context:
                gl_sink = Gst.ElementFactory.make('glsinkbin')
                if gl_sink is not None:
                    gl_sink.props.sink = sink
                    outer = gl_sink
        self.play = GstPlay.Play(
            video_renderer=GstPlay.PlayVideoOverlayVideoRenderer.new_with_sink(
                None, outer))
        self.adapter = GstPlay.PlaySignalAdapter.new(self.play)
        if force_sw_decoders:
            pipeline = self.play.get_pipeline()
            flags = pipeline.get_property('flags')
            pipeline.set_property(
                'flags', flags | type(flags).FORCE_SW_DECODERS)
        self.uri = None
        self.state = GstPlay.PlayState.STOPPED
        self.released = False
        self._ever_loaded = False
        # stop() asked and its STOPPED not reported yet.
        self._stopping = False
        # load() done and no state change reported since.
        self._fresh = False
        # A load that arrived while a stop was in flight.
        self._pending_uri = None
        # start() was asked while that load waited.
        self._pending_play = False
        self._finished = False
        # How the engine got dropped: 'stopped' (STOPPED arrived),
        # 'settled' (already STOPPED), 'timeout' or 'never-loaded'.
        self.how = None
        self._timeout = 0
        self._stop_timeout = 0
        self._bus = None
        self._handlers = []
        self._ua_handlers = []
        _all.add(self)

        self._connect(self.adapter, 'state-changed', self._on_state)
        self._connect(self.adapter, 'position-updated', self._on_position)
        self._connect(self.adapter, 'duration-changed', self._on_duration)
        self._connect(self.adapter, 'media-info-updated', self._on_media_info)
        self._connect(self.adapter, 'seek-done', self._on_seek_done)
        self._connect(self.adapter, 'end-of-stream', self._on_end)
        self._connect(self.adapter, 'error', self._on_error)
        if isinstance(self.paintable, FrameHolder):
            self._connect(self.sink, 'new-sample', self._on_new_sample)
        else:
            self._connect(self.paintable, 'invalidate-contents',
                          self._on_frame)
            self._connect(self.paintable, 'invalidate-size', self._on_size)
        pipeline = self.play.get_pipeline()
        # These two outlive _disconnect_all: a source created while the
        # engine winds down (a load in flight when it is released) must
        # still be named. They set one property from a string and reach
        # neither the owner nor anything else, so they cannot leak.
        self._ua_handlers = [
            (pipeline, pipeline.connect('source-setup',
                                        self._on_source_setup)),
            (pipeline, pipeline.connect('deep-element-added',
                                        self._on_deep_element))]
        bus = pipeline.get_bus()
        if bus is not None:
            bus.add_signal_watch()
            self._bus = bus
            self._connect(bus, 'message', self._on_bus_message)

    def _make_frame_sink(self):
        """An appsink for software frames, with its :class:`FrameHolder`
        as ``paintable``; None when GstApp or GstVideo is missing (the
        caller then falls back to ``gtk4paintablesink``)."""
        global GstApp, GstVideo
        try:
            if GstApp is None:
                gi.require_version('GstApp', '1.0')
                gi.require_version('GstVideo', '1.0')
                from gi.repository import GstApp as _app, GstVideo as _video
                GstApp, GstVideo = _app, _video
            sink = Gst.ElementFactory.make('appsink')
        except (ValueError, ImportError):
            return None
        if sink is None:
            return None
        sink.props.caps = Gst.Caps.from_string('video/x-raw,format=RGBA')
        sink.props.emit_signals = True
        sink.props.sync = True
        # Two buffers and dropping: a frame that the main thread has not
        # taken by the next one is stale, and nothing may queue up.
        sink.props.max_buffers = 2
        sink.props.drop = True
        sink.props.enable_last_sample = False
        # Only new-sample is wired, no new-preroll: a paused inline engine
        # shows no frame until play() (mediainline always plays from
        # _on_prepared, so the poster is never replaced by a paused frame).
        self.sink = sink
        self.paintable = FrameHolder()
        return sink

    def _connect(self, obj, signal, callback):
        self._handlers.append((obj, obj.connect(signal, callback)))

    # Frames of an appsink engine

    def _on_new_sample(self, sink):
        """A GStreamer streaming thread: copy the frame out and hand it
        to the main thread, touching nothing else. Frames arriving
        before the main thread has taken the last one replace it."""
        sample = sink.pull_sample()
        if sample is None:
            return Gst.FlowReturn.OK
        buffer = sample.get_buffer()
        caps = sample.get_caps()
        # The caps rarely change: parse them once per distinct caps.
        if self._info_key is None or not caps.is_equal(self._info_key):
            self._info = GstVideo.VideoInfo.new_from_caps(caps)
            self._info_key = caps
        info = self._info
        # A buffer's own GstVideoMeta says what its stride is.
        meta = GstVideo.buffer_get_video_meta(buffer)
        stride = meta.stride[0] if meta is not None else info.stride[0]
        ok, mapped = buffer.map(Gst.MapFlags.READ)
        if not ok:
            return Gst.FlowReturn.OK
        try:
            data = GLib.Bytes.new(mapped.data)
        finally:
            buffer.unmap(mapped)
        with self._frame_lock:
            self._latest = (info.width, info.height, stride, data)
            if self._frame_idle:
                return Gst.FlowReturn.OK
            self._frame_idle = True
        GLib.idle_add(self._publish_frame)
        return Gst.FlowReturn.OK

    def _clear_frame(self):
        """Forget the previous media's frame, on the main thread: one
        still queued for it must not count as the first frame of the next
        media."""
        with self._frame_lock:
            self._latest = None
        if isinstance(self.paintable, FrameHolder):
            self.paintable.texture = None

    def _publish_frame(self):
        with self._frame_lock:
            frame, self._latest = self._latest, None
            self._frame_idle = False
        holder = self.paintable
        if frame is None or self._finished or not isinstance(
                holder, FrameHolder):
            return False
        width, height, stride, data = frame
        if data.get_size() < stride * height:
            return False
        resized = (holder.texture is None
                   or holder.texture.get_width() != width
                   or holder.texture.get_height() != height)
        holder.texture = Gdk.MemoryTexture.new(
            width, height, Gdk.MemoryFormat.R8G8B8A8,
            data, stride)
        if resized:
            self._emit('size')
        self._emit('frame')
        return False

    def _disconnect_all(self):
        handlers, self._handlers = self._handlers, []
        for obj, handler_id in handlers:
            try:
                obj.disconnect(handler_id)
            except (TypeError, RuntimeError):
                pass
        if self._bus is not None:
            self._bus.remove_signal_watch()
            self._bus = None

    def _emit(self, name, *args):
        owner = self.owner
        if owner is not None:
            owner._engine_event(name, *args)

    # Handlers: each only relays, so none holds the owner.

    def _on_state(self, _adapter, state):
        self.state = state
        stopped = state == GstPlay.PlayState.STOPPED
        if stopped:
            self._stopping = False
            self._clear_stop_timeout()
            schedule_trim()
        self._fresh = False
        if self.released:
            if stopped:
                self._finish('stopped')
            return
        if stopped and self._pending_uri is not None:
            # The stop this load waited for is done; a stale STOPPED can
            # never arrive after the new load, because it started here.
            uri, self._pending_uri = self._pending_uri, None
            self._start_load(uri)
            return
        self._emit('state-changed', state)

    def _on_position(self, _adapter, position):
        self._emit('position', position)

    def _on_duration(self, _adapter, duration):
        self._emit('duration', duration)

    def _on_media_info(self, _adapter, info):
        self._emit('media-info', info)

    def _on_seek_done(self, _adapter, position):
        self._emit('seek-done', position)

    def _on_end(self, _adapter):
        self._emit('end-of-stream')

    def _on_error(self, _adapter, error, _details):
        # A load that fails may never report a state change.
        self._fresh = False
        self._emit('error', error)

    def _on_frame(self, _paintable):
        self._emit('frame')

    def _on_size(self, _paintable):
        self._emit('size')

    def _on_source_setup(self, _pipeline, source):
        # Runs on a GStreamer thread: set a property and touch nothing else.
        agent = self.user_agent
        if agent and source.find_property('user-agent') is not None:
            source.set_property('user-agent', agent)

    def _on_deep_element(self, _pipeline, _bin, element):
        # A GStreamer thread again: only set the property.
        agent = self.user_agent
        if agent and element.find_property('user-agent') is not None:
            element.set_property('user-agent', agent)

    def _on_bus_message(self, _bus, message):
        # GstPlay watches this bus from its own thread, so this handler
        # can run there: extract what is needed and hand the rest to the
        # main loop, like Showtime does.
        if GstPbutils.is_missing_plugin_message(message):
            GLib.idle_add(
                self._emit_missing,
                GstPbutils.missing_plugin_message_get_description(message),
                GstPbutils.missing_plugin_message_get_installer_detail(
                    message))

    def _emit_missing(self, description, detail):
        if not self._finished:
            self._emit('missing-plugin', description, detail)
        return False

    # Control

    @property
    def active(self):
        return not self.released and self.play is not None

    def _settled(self):
        """STOPPED is reported and nothing is in flight: no stop pending
        and no load whose first state change has not arrived."""
        return (self.state == GstPlay.PlayState.STOPPED
                and not self._stopping and not self._fresh)

    def load(self, uri):
        """Prepare *uri* and preroll it: ``pause()`` after ``set_uri``,
        because the stream only becomes prepared from the preroll. While a
        stop is in flight the load waits for its STOPPED."""
        if not self.active:
            return
        # Set now, so a message still queued from the previous media no
        # longer matches the URI a new stream checks against.
        self.uri = uri
        self._clear_frame()
        if self._stopping:
            self._pending_uri = uri
            self._pending_play = False
            return
        self._start_load(uri)

    def _start_load(self, uri):
        if self.released or self.play is None:
            return
        self.uri = uri
        self._ever_loaded = True
        self._fresh = True
        self._clear_frame()
        self.play.set_uri(uri)
        self.play.pause()
        if self._pending_play:
            self._pending_play = False
            self.play.play()

    # GstPlay queues its calls. One made while a stop is in flight would
    # run after it and start the pipeline again behind the STOPPED that
    # release() waits for; the teardown then meets a pipeline going to
    # PAUSED, whose streaming thread holds the playsink lock and waits for
    # the main thread, and the application hangs. So a stopping engine
    # passes nothing on; a start() is kept for the load that waits.

    def start(self):
        if not self.active:
            return
        if self._stopping:
            self._pending_play = self._pending_uri is not None
            return
        self._expect_state()
        self.play.play()

    def pause(self):
        if not self.active:
            return
        if self._stopping:
            self._pending_play = False
            return
        self._expect_state()
        self.play.pause()

    def _expect_state(self):
        """play() or pause() on a stopped engine that has a source (after
        the end of a clip) starts it again: it is not settled until that
        state change is reported."""
        if self._ever_loaded and self.state == GstPlay.PlayState.STOPPED:
            self._fresh = True

    def seek(self, position_ns):
        if self.active and not self._stopping:
            self.play.seek(position_ns)

    def set_audio(self, muted, volume):
        if self.active:
            self.play.set_mute(muted)
            self.play.set_volume(volume)

    def _request_stop(self):
        if self._stopping or self._settled():
            return
        self._stopping = True
        self.play.stop()

    def stop(self):
        """Stop the pipeline but keep the engine, for the next ``load``."""
        if not self.active:
            return
        self.owner = None
        self._pending_uri = None
        self._request_stop()
        if self._stopping and not self._stop_timeout:
            self._stop_timeout = GLib.timeout_add(
                STOP_TIMEOUT_MS, self._on_stop_timeout)

    def _clear_stop_timeout(self):
        if self._stop_timeout:
            GLib.source_remove(self._stop_timeout)
            self._stop_timeout = 0

    def _on_stop_timeout(self):
        # STOPPED never came: do not hold a waiting load forever.
        self._stop_timeout = 0
        self._stopping = False
        self._fresh = False
        if self._pending_uri is not None and not self.released:
            uri, self._pending_uri = self._pending_uri, None
            self._start_load(uri)
        return False

    # Deferred release

    def release(self):
        """Stop, wait for STOPPED, disconnect, and drop the references
        from an idle callback. Safe to call twice."""
        if self.released:
            return
        self.released = True
        self.owner = None
        self._pending_uri = None
        self._clear_stop_timeout()
        _releasing.add(self)
        if self._settled():
            self._finish('settled' if self._ever_loaded else 'never-loaded')
            return
        self._timeout = GLib.timeout_add(STOP_TIMEOUT_MS, self._on_timeout)
        self._request_stop()

    def _on_timeout(self):
        self._timeout = 0
        self._finish('timeout')
        return False

    def _finish(self, how, immediate=False):
        if self._finished:
            if immediate:
                self._drop(sync=True)
            return
        self._finished = True
        self.how = how
        if self._timeout:
            GLib.source_remove(self._timeout)
            self._timeout = 0
        self._clear_stop_timeout()
        self._disconnect_all()
        if immediate:
            self._drop(sync=True)
        else:
            GLib.idle_add(self._drop_idle)

    def _drop_idle(self):
        self._drop(sync=False)
        return False

    def _drop(self, sync=False):
        handlers, self._ua_handlers = self._ua_handlers, []
        for obj, handler_id in handlers:
            try:
                obj.disconnect(handler_id)
            except (TypeError, RuntimeError):
                pass
        # Hold the GStreamer refs in a list so clearing the attributes
        # does not unref yet. Leave _releasing before any unref so a
        # wait() pumping this idle can observe an empty set and return;
        # the actual unref runs on a later main-context idle (or sync
        # at quit), never on a helper thread.
        hold = [self.play, self.adapter, self.sink, self.paintable]
        self.play = self.adapter = self.sink = self.paintable = None
        with self._frame_lock:
            self._latest = None
        _releasing.discard(self)
        _all.discard(self)
        _queue_hold(hold, sync=sync)


def _begin_stop(engine):
    engine.released = True
    engine.owner = None
    engine._pending_uri = None
    engine._clear_stop_timeout()
    engine._request_stop()


def shutdown_all(timeout_s=1.0):
    """Stop every engine and wait (bounded) for STOPPED, turning the main
    context so the adapter can report it, then drop them all. Called from
    ``do_shutdown``: a playing GstPlay freed by interpreter teardown
    crashed 17 quits in 50.

    The sweep turns the main context, and Ctrl+Q does not close windows
    first, so a mapped window's inline player could build an engine
    meanwhile. While the sweep runs ``Engine()`` raises RuntimeError
    (``mediainline`` and ``mediaplayback`` catch it), and each pass reads
    ``_all`` afresh so an engine that got in anyway is stopped too."""
    global _shutting_down
    _shutting_down = True
    try:
        engines = []

        def adopt():
            for engine in list(_all):
                if engine.play is not None and engine not in engines:
                    engines.append(engine)
                    _begin_stop(engine)

        adopt()
        context = GLib.MainContext.default()
        deadline = time.monotonic() + timeout_s
        while time.monotonic() < deadline:
            adopt()
            # An engine that reports STOPPED finishes itself in _on_state.
            if all(e._finished or e._settled() for e in engines):
                break
            if not context.iteration(False):
                time.sleep(0.002)
        adopt()
        for engine in engines:
            engine._finish(
                'stopped' if engine._settled() else 'timeout',
                immediate=True)
        # Deferred drops may have left holds queued after leaving _all.
        _drain_pending_holds()
        gc.collect()
    finally:
        _shutting_down = False
