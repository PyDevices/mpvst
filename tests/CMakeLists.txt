# The minimal VST3 host the smoke tests and the script probes drive. Built
# first so mpvst_smoke_host exists by the time the add_test calls below
# reference it.
add_subdirectory(smoke_host)

# The Python that runs the test scripts. The repository's own .venv is
# searched first, for the same reason flake8 is found there below: these
# scripts import audiodsp, which is a dependency installed from PyPI (or as an
# editable install of a sibling checkout), and a distribution Python is
# usually externally managed and cannot have it installed into it.
#
# This used to fall to whatever python3 was on PATH, and worked only because
# The composer's harness.py put a sibling audiodsp checkout on sys.path itself. That
# hid which copy of audiodsp was under test -- it beat both the installed
# package and PYTHONPATH -- so the scripts now just import it.
find_program(MPVST_PYTHON
    NAMES python3 python
    HINTS "${CMAKE_SOURCE_DIR}/.venv/bin" "${CMAKE_SOURCE_DIR}/.venv/Scripts"
    NO_CMAKE_SYSTEM_PATH)
if(NOT MPVST_PYTHON)
    find_package(Python3 COMPONENTS Interpreter)
    set(MPVST_PYTHON "${Python3_EXECUTABLE}")
    message(STATUS "no .venv Python; falling back to ${MPVST_PYTHON}. The "
        "Python tests need omnipython-audiodsp installed into it.")
endif()

add_executable(mpvst_protocol_tests protocol_tests.cpp)
target_link_libraries(mpvst_protocol_tests PRIVATE mpvst_protocol)
target_compile_features(mpvst_protocol_tests PRIVATE cxx_std_17)

if(MSVC)
    target_compile_options(mpvst_protocol_tests PRIVATE /W4 /permissive-)
else()
    target_compile_options(mpvst_protocol_tests PRIVATE
        -Wall -Wextra -Wpedantic -Wconversion -Wsign-conversion)
endif()

add_test(NAME mpvst_protocol_tests COMMAND mpvst_protocol_tests)

# The editor's Windows present path, checked against GDI itself. The engine's
# framebuffer, the protocol and the render parity checks were all correct
# while the blit silently took the wrong 480 rows out of a 600-row buffer, so
# nothing but a real blit can cover this.
if(WIN32)
    add_executable(mpvst_gdi_blit_tests gdi_blit_tests.cpp)
    target_link_libraries(mpvst_gdi_blit_tests PRIVATE mpvst_protocol gdi32)
    target_compile_features(mpvst_gdi_blit_tests PRIVATE cxx_std_17)
    if(MSVC)
        target_compile_options(mpvst_gdi_blit_tests PRIVATE /W4 /permissive-)
    else()
        target_compile_options(mpvst_gdi_blit_tests PRIVATE
            -Wall -Wextra -Wpedantic -Wconversion -Wsign-conversion)
    endif()
    add_test(NAME mpvst_gdi_blit_tests COMMAND mpvst_gdi_blit_tests)
endif()

# These need a real MicroPython sidecar, which is staged on any platform that
# has one built.
if(TARGET mpvst-stage-micropython-engine)
    if(WIN32)
        set(mpvst_engine_name mpvst-engine.exe)
    else()
        set(mpvst_engine_name mpvst-engine)
    endif()
    # LVGL and the PyDevices integration are a permanent part of the engine,
    # not an option, so a build that quietly drops one has to fail here rather
    # than at the first editor open. appdev.lvgl is deliberately absent
    # from this list: importing it builds a display, which needs a board -
    # mpvst_editor_smoke covers it, through the real one.
    add_test(NAME mpvst_engine_modules COMMAND
        $<TARGET_FILE_DIR:MPVST>/${mpvst_engine_name}
        -c "import lvgl, vstaudio, vstui, displaydev, appdev, multimer, omnipython.events, applibs.ui.controls, audioinstruments.panel_view")

    # Each C module reports which source it was built from, and its
    # simpletest runs: vstui on its own in the engine, vstaudio as an
    # instrument script through the real processor.
    add_test(NAME mpvst_engine_revision COMMAND
        $<TARGET_FILE_DIR:MPVST>/${mpvst_engine_name}
        -c "import vstaudio, vstui; print(vstaudio.__revision__, vstui.__revision__); assert isinstance(vstaudio.__revision__, str) and vstaudio.__revision__ and isinstance(vstui.__revision__, str) and vstui.__revision__")
    add_test(NAME mpvst_vstui_simpletest COMMAND
        $<TARGET_FILE_DIR:MPVST>/${mpvst_engine_name}
        ${CMAKE_SOURCE_DIR}/usermods/vstui/examples/vstui_simpletest.py)
    set_tests_properties(mpvst_vstui_simpletest PROPERTIES
        PASS_REGULAR_EXPRESSION "editor surface attached: False")
    add_test(NAME mpvst_vstaudio_simpletest COMMAND mpvst_smoke_host
        $<TARGET_FILE_DIR:MPVST>/../..
        --instrument-script
        ${CMAKE_SOURCE_DIR}/usermods/vstaudio/examples/vstaudio_simpletest.py)
    set_tests_properties(mpvst_vstaudio_simpletest PROPERTIES TIMEOUT 120
        PASS_REGULAR_EXPRESSION "HOOK instrument.script OK")

    # The editor's panel follows a host's patch change: every encoder and LED
    # ring moves to the patch's macros, and nothing is sent back. The real
    # EngineAdapter and panel, on a display with no window.
    add_test(NAME mpvst_panel_follow COMMAND
        $<TARGET_FILE_DIR:MPVST>/${mpvst_engine_name}
        ${CMAKE_CURRENT_SOURCE_DIR}/panel_follow.py
        $<TARGET_FILE_DIR:MPVST>)

    # The panel's MIDI Channel control: a click publishes the next step, and
    # a channel from the host moves the control without publishing.
    add_test(NAME mpvst_panel_channel COMMAND
        $<TARGET_FILE_DIR:MPVST>/${mpvst_engine_name}
        ${CMAKE_CURRENT_SOURCE_DIR}/panel_channel.py
        $<TARGET_FILE_DIR:MPVST>)

    # The engine is prebuilt and every later build copies it in without asking
    # how old it is, so the suites below can certify a DSP core that is not the
    # one on disk. That is what mpvst#12 turned out to be: four days of drift
    # reading as one plug-in that would not import and two effects that
    # rendered silence. Refuse the engine once anything that goes into it --
    # audiodsp's C sources and build glue, or this repo's vstaudio/vstui --
    # has moved since it was built. It checks the engine the bundle stages
    # from, because build_mp.py's record (omnipython-build.json) sits beside
    # it; the staged copy carries none, and must not, since the record names
    # this machine's paths and would ship in the archive.
    add_test(NAME mpvst_engine_provenance COMMAND
        ${MPVST_PYTHON}
        ${CMAKE_SOURCE_DIR}/tools/engine-provenance.py check
        ${MPVST_MICROPYTHON_ENGINE})

    # docs/how-it-works/security.md promises the engine has no sockets, TLS or FFI. The
    # Windows engine for 0.3.0 and 0.3.1 could import socket anyway while
    # every test on Linux passed, so ask each port's engine: this
    # platform's must run and refuse all of them, and the other port's is
    # checked too wherever it can run (the .exe does under WSL).
    if(WIN32)
        set(mpvst_other_engine unix/vst3-engine/mpvst-engine)
    else()
        set(mpvst_other_engine windows/vst3-engine/mpvst-engine.exe)
    endif()
    set(mpvst_engine_dir "${MPVST_ENGINE_BUILDS}")
    add_test(NAME mpvst_engine_capabilities COMMAND
        ${MPVST_PYTHON}
        ${CMAKE_SOURCE_DIR}/tools/check-engine-capabilities.py
        ${MPVST_MICROPYTHON_ENGINE}
        --also ${mpvst_engine_dir}/${mpvst_other_engine})

    add_executable(mpvst_reload_tests reload_tests.cpp)
    target_link_libraries(mpvst_reload_tests PRIVATE mpvst_sidecar_transport)
    target_compile_features(mpvst_reload_tests PRIVATE cxx_std_17)
    if(MSVC)
        target_compile_options(mpvst_reload_tests PRIVATE /W4 /permissive-)
    else()
        target_compile_options(mpvst_reload_tests PRIVATE
            -Wall -Wextra -Wpedantic -Wconversion -Wsign-conversion)
    endif()
    add_dependencies(mpvst_reload_tests mpvst-stage-micropython-engine)
    add_test(NAME mpvst_reload_tests COMMAND mpvst_reload_tests
        $<TARGET_FILE_DIR:MPVST>/${mpvst_engine_name})
    # An engine whose host died must exit, not spin on the dead host's
    # shared memory. Linux only: the test finds the engine through /proc.
    if(CMAKE_SYSTEM_NAME STREQUAL "Linux")
        add_executable(mpvst_orphan_tests orphan_tests.cpp)
        target_link_libraries(mpvst_orphan_tests PRIVATE mpvst_sidecar_transport)
        target_compile_features(mpvst_orphan_tests PRIVATE cxx_std_17)
        target_compile_options(mpvst_orphan_tests PRIVATE
            -Wall -Wextra -Wpedantic -Wconversion -Wsign-conversion)
        add_dependencies(mpvst_orphan_tests mpvst-stage-micropython-engine)
        add_test(NAME mpvst_orphan_tests COMMAND mpvst_orphan_tests
            $<TARGET_FILE_DIR:MPVST>/${mpvst_engine_name})
        set_tests_properties(mpvst_orphan_tests PROPERTIES TIMEOUT 60)
        # Not a test: prints the host-to-engine round trip per block.
        add_executable(mpvst_roundtrip_bench roundtrip_bench.cpp)
        target_link_libraries(mpvst_roundtrip_bench PRIVATE mpvst_sidecar_transport)
        target_compile_features(mpvst_roundtrip_bench PRIVATE cxx_std_17)
        add_dependencies(mpvst_roundtrip_bench mpvst-stage-micropython-engine)
    endif()
    add_test(NAME mpvst_embedded_state_smoke COMMAND mpvst_smoke_host
        $<TARGET_FILE_DIR:MPVST>/../.. --expect-embedded-state)
    add_test(NAME mpvst_micropython_smoke COMMAND mpvst_smoke_host
        $<TARGET_FILE_DIR:MPVST>/../.. --expect-micropython)
    add_test(NAME mpvst_effect_audio_smoke COMMAND mpvst_smoke_host
        $<TARGET_FILE_DIR:MPVST>/../.. --expect-effect-audio)
    # A synced delay follows the host's tempo, mid-stream, in the block the
    # tempo changes in.
    add_test(NAME mpvst_tempo_follow_smoke COMMAND mpvst_smoke_host
        $<TARGET_FILE_DIR:MPVST>/../.. --expect-tempo-follow)
    add_test(NAME mpvst_patch_select_smoke COMMAND mpvst_smoke_host
        $<TARGET_FILE_DIR:MPVST>/../.. --expect-patch-select)
    # RELOAD sent as 1 then 0 inside one block still starts one reload.
    add_test(NAME mpvst_reload_pulse_smoke COMMAND mpvst_smoke_host
        $<TARGET_FILE_DIR:MPVST>/../.. --expect-reload-pulse)
    # MIDI Channel, All or one: the parameter layout, the controller mapping, which
    # notes reach the script and as which channel, and the saved choice.
    add_test(NAME mpvst_midi_channel_smoke COMMAND mpvst_smoke_host
        $<TARGET_FILE_DIR:MPVST>/../.. --expect-midi-channel)
    # The editor end to end: the controller learns the mapping, the engine
    # paints only while it is open, injected input reaches the panel, and the
    # gestures come back as parameter edits pointing the right way.
    add_test(NAME mpvst_editor_smoke COMMAND mpvst_smoke_host
        $<TARGET_FILE_DIR:MPVST>/../.. --expect-editor)
    set_tests_properties(mpvst_editor_smoke PROPERTIES TIMEOUT 300)

    # The one test that looks at the screen. It opens the real view in a real
    # window, photographs it through WM_PRINTCLIENT, and requires the result
    # to equal the engine's framebuffer pixel for pixel. Everything else in
    # this suite passed while the editor was painting the wrong 480 rows of a
    # 600-row buffer, because everything else stops short of the window.
    #
    # Needs a window station, so it reports a skip rather than a failure when
    # there is none.
    if(WIN32)
        add_test(NAME mpvst_editor_window COMMAND mpvst_smoke_host
            $<TARGET_FILE_DIR:MPVST>/../.. --capture-editor-window
            ${CMAKE_CURRENT_BINARY_DIR}/editor-window.ppm)
        set_tests_properties(mpvst_editor_window PROPERTIES TIMEOUT 300
            SKIP_RETURN_CODE 77)
    endif()
    # The scanner's output against the binary it describes. moduleinfotool
    # is built with the SDK, so this needs no tool of ours.
    if(TARGET moduleinfotool)
        add_test(NAME mpvst_moduleinfo_validate COMMAND ${CMAKE_COMMAND}
            -DMPVST_ENGINE=$<TARGET_FILE_DIR:MPVST>/${mpvst_engine_name}
            -DMPVST_BUNDLE_BIN=$<TARGET_FILE_DIR:MPVST>
            -DMPVST_BUNDLE=$<TARGET_FILE_DIR:MPVST>/../..
            -DMPVST_TOOL=$<TARGET_FILE:moduleinfotool>
            -P ${CMAKE_CURRENT_SOURCE_DIR}/validate_moduleinfo.cmake)
    else()
        message(STATUS "moduleinfotool not built; skipping the "
                       "mpvst_moduleinfo_validate test")
    endif()

    # Every class in the shared effects library, through the real sidecar.
    if(MPVST_PYTHON)
        add_test(NAME mpvst_effects_library COMMAND ${MPVST_PYTHON}
            ${CMAKE_SOURCE_DIR}/tools/test-effects-lib.py
            $<TARGET_FILE:mpvst_smoke_host>
            $<TARGET_FILE_DIR:MPVST>/../..)
        set_tests_properties(mpvst_effects_library PROPERTIES TIMEOUT 600)

        # Every plug-in the moduleinfo declares, instantiated through the
        # real factory: the class is registered from a file, the processor
        # builds its script from the same entry, and the sidecar imports the
        # library module named in it. Silence anywhere along that chain fails
        # here.
        add_test(NAME mpvst_named_plugins COMMAND mpvst_smoke_host
            $<TARGET_FILE_DIR:MPVST>/../.. --expect-all-named)
        set_tests_properties(mpvst_named_plugins PROPERTIES TIMEOUT 1800)
    endif()
endif()

# The same instrument scripts against the audiodsp CPython wheel directly
# (no compiled engine needed) -- fast enough to run on every configure.
if(MPVST_PYTHON)
    add_test(NAME mpvst_instruments_library COMMAND ${MPVST_PYTHON}
        ${CMAKE_SOURCE_DIR}/tools/test-instruments-lib.py)
    # The sweep runs the soundtrack composer's offline harness, which loads the
    # adapters from an installed bundle the way a user's would. Point it at the
    # one this build just produced, so the test measures what was built rather
    # than whatever happens to be installed on the machine.
    set_tests_properties(mpvst_instruments_library PROPERTIES TIMEOUT 300
        ENVIRONMENT
        "MPVST_BUNDLE=$<TARGET_FILE_DIR:MPVST>/../..")

    # The panel's view of the engine across a reload: not ready from the
    # press until the script has loaded, an error when it raised, cleared by
    # the next good load. Stand-ins for the engine modules, so no engine.
    add_test(NAME mpvst_panel_reload COMMAND ${MPVST_PYTHON}
        ${CMAKE_CURRENT_SOURCE_DIR}/panel_reload.py)
    set_tests_properties(mpvst_panel_reload PROPERTIES TIMEOUT 60)

    # Defect linting for the Python half of the repository - the tools, the
    # instrument and effect scripts, the composition modules. Configured in
    # .flake8 to pyflakes-level checks only, so it reports bugs rather than
    # layout. The ctest suite is the gate, in CI and locally.
    #
    # The repository's own .venv is searched first, because a distribution
    # Python is usually externally managed and cannot have flake8 installed
    # into it. Skipped rather than failed when there is none - it is a lint,
    # not a build dependency.
    find_program(MPVST_FLAKE8 flake8 HINTS "${CMAKE_SOURCE_DIR}/.venv/bin")
    if(MPVST_FLAKE8)
        add_test(NAME mpvst_lint COMMAND ${MPVST_FLAKE8}
            WORKING_DIRECTORY ${CMAKE_SOURCE_DIR})
    else()
        message(STATUS "flake8 not found (try .venv/bin/pip install flake8); "
                       "skipping the mpvst_lint test")
    endif()
endif()

# Fuzz targets. The portable driver runs on every toolchain as an ordinary
# test; MPVST_ENABLE_LIBFUZZER builds the same entry points for clang's
# coverage-guided engine instead.
add_executable(mpvst_fuzz_driver fuzz/fuzz_targets.cpp fuzz/fuzz_driver.cpp)
target_link_libraries(mpvst_fuzz_driver PRIVATE mpvst_protocol)
target_compile_features(mpvst_fuzz_driver PRIVATE cxx_std_17)

if(MSVC)
    target_compile_options(mpvst_fuzz_driver PRIVATE /W4 /permissive-)
else()
    target_compile_options(mpvst_fuzz_driver PRIVATE
        -Wall -Wextra -Wpedantic -Wconversion -Wsign-conversion)
endif()

add_test(NAME mpvst_fuzz_smoke COMMAND mpvst_fuzz_driver 20000
    ${CMAKE_CURRENT_SOURCE_DIR}/fuzz/corpus)

option(MPVST_ENABLE_LIBFUZZER "Build coverage-guided fuzz targets (clang only)" OFF)
if(MPVST_ENABLE_LIBFUZZER)
    foreach(target mapping state)
        string(TOUPPER ${target} target_upper)
        add_executable(mpvst_fuzz_${target} fuzz/fuzz_targets.cpp)
        target_link_libraries(mpvst_fuzz_${target} PRIVATE mpvst_protocol)
        target_compile_features(mpvst_fuzz_${target} PRIVATE cxx_std_17)
        target_compile_definitions(mpvst_fuzz_${target}
            PRIVATE MPVST_LIBFUZZER_${target_upper})
        target_compile_options(mpvst_fuzz_${target}
            PRIVATE -fsanitize=fuzzer,address,undefined)
        target_link_options(mpvst_fuzz_${target}
            PRIVATE -fsanitize=fuzzer,address,undefined)
    endforeach()
endif()
