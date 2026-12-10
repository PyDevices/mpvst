# SPDX-FileCopyrightText: 2026 Brad Barnett
#
# SPDX-License-Identifier: MIT

"""The editor's lifecycle inside the engine process.

The bootstrap calls `start()` once and hands the returned `tick` to
`vstaudio.run()`, which calls it from the engine's housekeeping step - the
moment where there is no audio to render. Everything the editor costs is
inside that call.

Three things are deliberate here.

Nothing is built until the host actually opens the editor. An instance that is
never opened pays for an unmapped region and one `editor_open()` read per
housekeeping pass; no LVGL, no panel, no allocations.

The app never owns a timer that fires by itself. `multimer`'s `polling`
backend only advances when something pumps it, and `App.poll()` is what pumps
it, so LVGL's tick, its task handler and the display refresh all happen inside
this module's `tick()` and nowhere else. That is the whole reason the panel can
share a heap with an audio renderer without a callback landing mid-render.

A panel that raises is torn down rather than retried. The failure is recorded
for the view to render, and audio carries on: a broken editor must be visible,
not fatal, and not a source of repeated exceptions in the render loop.
"""

import sys

import vstaudio
import vstui

# The event the processor sends when the MIDI Channel parameter changes,
# matching MPVST_EVENT_MIDI_CHANNEL in src/protocol/include/mpvst/protocol.h.
EVENT_MIDI_CHANNEL = 10


def start(mapping_name, script_path=None):
    """Open the UI mapping. Returns an `Editor`, or None when there is none.

    A missing or unreadable mapping is not an error: the plug-in may not have
    been able to create one, and an instance without an editor still plays.
    """
    if not mapping_name or not vstui.open(mapping_name):
        return None
    return Editor(script_path)


class Editor:
    def __init__(self, script_path):
        self._script_path = script_path
        self._app = None
        self._panel = None
        self._adapter = None
        self._pump = None
        self._failed = False
        self._was_open = False
        # What the last load of the script raised, or "" when it loaded. A
        # panel built later still has to show it.
        self._load_error = ""
        # The MIDI Channel step the host last reported, kept here and not in
        # the adapter because the host says it before any panel exists.
        self._channel = 0

    # ---- the engine's housekeeping step --------------------------------

    def tick(self):
        if self._failed:
            return
        if not vstui.editor_open():
            if self._was_open:
                self._on_close()
            return
        if not self._was_open:
            self._was_open = True
            self._on_open()
        try:
            if self._app is None:
                self._setup()
            if self._panel is None:
                self._build_panel()
            self._adapter.tick()
            # Pump the timer provider, not App.poll(). They look
            # interchangeable and are not: App.poll() drains every registered
            # device itself, and the host-event device is the one appdev.lvgl
            # drains through its own pump on the way to LVGL's indevs. Calling
            # poll() here consumed the clicks before LVGL ever saw them, which
            # is also why nothing does it on the desktop - appdev.lvgl.main()
            # calls app.stop_timer(), so the app's own service tick is gone by
            # the time any of this is wired and the pump is the only reader.
            self._pump()
        except Exception as exc:  # noqa: BLE001 - the panel must not be fatal
            self._fail(exc)

    def script_loaded(self, error=""):
        """The engine ran the script: `error` is "" when it loaded, else what
        it raised. The panel shows it from the engine light."""
        self._load_error = error or ""
        # Loading a script clears the engine's observers, and the host says
        # what the MIDI Channel is just after the load, panel or no panel.
        vstaudio.observe(self._observe)
        if self._adapter is not None:
            self._adapter.note_loaded(self._load_error)

    def script_reloaded(self, script_path=None, error=""):
        """The instance script was replaced. Rebuild the panel around it.

        Labels and the patch list come from the script, so a panel built for
        declarations the new script no longer makes would describe code that
        is no longer running. When they are unchanged, which is the usual
        edit-and-reload, the panel stays, so it can show the reload end:
        RELOAD's LED goes out and the engine light reports the result. Only
        the widgets are ever rebuilt: LVGL, the board and the app belong to
        the process, not to the script, and tearing them down would make a
        reload cost what the first open cost.
        """
        if script_path is not None:
            self._script_path = script_path
        adapter = self._adapter
        if (adapter is not None and self._panel is not None and
                not self._failed and adapter.describes_current_script()):
            self.script_loaded(error)
            return
        self._load_error = error or ""
        vstaudio.observe(self._observe)
        self._release_panel()
        # A panel that failed against the old script deserves a fresh try
        # against the new one - editing the script is how a user fixes it.
        self._failed = False

    def stop(self):
        try:
            vstaudio.observe(None)
        except Exception:
            pass
        self._release_panel()
        app = self._app
        self._app = None
        if app is None:
            return
        try:
            app.request_quit()
        except Exception:
            pass

    # ---- construction ---------------------------------------------------

    def _setup(self):
        from boarddev import env_set

        # Must be set before anything imports multimer: `polling` is the only
        # backend that never delivers a callback on its own.
        env_set("MULTIMER_BACKEND", "polling")

        import appdev

        import mpvst_board_config

        width, height = vstui.size()
        mpvst_board_config.configure(width, height)
        # Constructing the app before calling appdev.lvgl.start() is what makes
        # this board the active one: appdev.lvgl adopts `App.current()` and
        # only falls back to importing a module literally named board_config
        # when there is no app at all.
        self._app = appdev.App(mpvst_board_config)

        from appdev import lvgl
        lvgl.start()

        # The tested two-axis mapping: the axis parallel to the control
        # adjusts it, the perpendicular one steps between controls. Signs are
        # per-input-path facts; these are calibrated against the native deltas
        # the view packs into mpvst_ui_input, and tests/smoke_host pins them.
        lvgl.set_wheel_mapping(
            adjust_axis="h", adjust_sign=1, navigate=True, navigate_sign=-1
        )

        import multimer

        # In this process nothing fires by itself (there is no run() and no
        # host loop), so the editor's own tick pumps the timers. They arm at
        # once on every host, so there is nothing to arm by hand.
        self._pump = multimer.pump

    def _build_panel(self):
        import lvgl as lv

        from mpvst_panel import EngineAdapter, build

        lv.screen_active().clean()
        group = lv.group_get_default()
        if group is not None:
            group.remove_all_objs()
        self._adapter = EngineAdapter(vstui, self._script_path)
        self._adapter.note_loaded(self._load_error)
        self._adapter.channel = self._channel
        # The wheel mapping above moves focus with one wheel, so the panel
        # keeps its encoders in edit mode for the other.
        self._panel = build(self._adapter, group=group, two_wheels=True)
        vstui.error(vstui.ERROR_NONE)

    def _observe(self, event_type, channel, note_id, data0, value0, value1,
                 sample_position):
        """Mirror host-driven parameter state into the panel.

        This is why `vstaudio.observe` exists: `on_event` belongs to the
        script, and the panel must not displace it to find out that
        automation moved a macro.
        """
        if event_type == EVENT_MIDI_CHANNEL:
            self._channel = data0
            if self._adapter is not None:
                self._adapter.note_channel(data0)
            return
        adapter = self._adapter
        if adapter is None:
            return
        if event_type == vstaudio.EVENT_PARAMETER:
            adapter.note_parameter(data0, value0)
        elif event_type == vstaudio.EVENT_PROGRAM_CHANGE:
            adapter.note_program(data0)

    # ---- teardown --------------------------------------------------------

    def _on_open(self):
        """The host attached a view. Redraw everything, once.

        A view arrives with an empty copy of the frame and fills it from the
        dirty-rectangle ring, and rectangles only say what *changed* - so an
        editor reopened onto a panel nobody touched would have nothing to
        collect. The view has its own answer for that (it takes the whole
        framebuffer when it has no frame yet), and this is the other half:
        after a sidecar restart the framebuffer itself is freshly zeroed, and
        then only the engine can put the pixels back.
        """
        if self._panel is None:
            return  # nothing built yet; the first build paints everything
        try:
            import lvgl as lv

            lv.screen_active().invalidate()
        except Exception:
            pass

    def _on_close(self):
        """The host detached the view. Stop painting; keep the panel.

        Rebuilding LVGL on every open would make reopening an editor cost
        what opening the first one cost, and the panel's state is exactly the
        state the host is about to echo back anyway. What must not survive is
        an unfinished gesture: an automation write left open across a close
        would strand the host's lane.
        """
        self._was_open = False
        if self._adapter is not None:
            try:
                self._adapter.close_all()
            except Exception:
                pass

    def _fail(self, exc):
        self._failed = True
        sys.print_exception(exc)
        try:
            vstui.error(vstui.ERROR_PANEL_FAILED)
        except Exception:
            pass
        self._release_panel()

    def _release_panel(self):
        """Drop the widgets and the adapter, keeping LVGL and the app."""
        self._was_open = False
        if self._adapter is not None:
            try:
                self._adapter.close_all()
            except Exception:
                pass
        self._panel = None
        self._adapter = None
