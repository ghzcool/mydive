"""Source-level checks for the redesigned Android companion UI."""

from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
ANDROID = ROOT / "android" / "app" / "src" / "main"


def _read(relative: str) -> str:
    return (ANDROID / relative).read_text(encoding="utf-8")


def test_android_companion_main_screen_and_separate_screens():
    layout = _read("res/layout/activity_main.xml")
    # Main screen: desktop-style indicator and child-session dots above the big round talk button.
    assert "com.mydive.companion.IndicatorView" in layout
    assert "com.mydive.companion.ChildDotsView" in layout
    assert 'android:id="@+id/ptt_button"' in layout
    assert 'android:background="@drawable/bg_talk_button"' in layout
    assert 'android:id="@+id/transcript_text"' in layout
    assert 'android:id="@+id/answer_text"' in layout
    assert 'android:id="@+id/transcript_scroll"' in layout
    assert 'android:id="@+id/answer_scroll"' in layout
    assert 'android:id="@+id/answer_stop_button"' in layout
    assert 'android:id="@+id/answer_replay_button"' in layout
    # Main screen fits one screen (no outer ScrollView); request/answer scroll inside their cards.
    main_start = layout.index('android:id="@+id/main_screen"')
    main_end = layout.index('android:id="@+id/journal_screen"')
    main_xml = layout[main_start:main_end]
    # Only the two in-card text scrolls; the main screen itself is not scrollable.
    assert main_xml.count("<ScrollView") == 2
    # Journal, child sessions and extra controls live on their own screens.
    for screen in ("journal_screen", "children_screen", "more_screen"):
        assert f'android:id="@+id/{screen}"' in layout
        assert 'android:visibility="gone"' in layout
    for nav in ("nav_journal_button", "nav_children_button", "nav_more_button"):
        assert f'android:id="@+id/{nav}"' in layout
    # Existing core controls were kept, moved to the "More" screen.
    for control in ("pause_button", "cancel_button", "compact_button", "clear_button", "unpair_button"):
        assert f'android:id="@+id/{control}"' in layout
    assert 'android:id="@+id/text_input"' in layout
    assert 'android:id="@+id/scan_button"' in layout
    assert 'android:id="@+id/pairing_uri_input"' in layout


def test_android_companion_indicator_dots_and_replay_implementation():
    strings = _read("res/values/strings.xml")
    assert "Говорить" in strings
    assert "Повторить" in strings
    assert "Журнал сессии" in strings
    assert "Дочерние сессии" in strings

    main = _read("java/com/mydive/companion/MainActivity.java")
    assert "IndicatorView" in main and "ChildDotsView" in main
    assert 'showScreen("journal")' in main
    assert 'showScreen("children")' in main
    assert 'showScreen("more")' in main
    assert "replayLast()" in main
    assert "stopPlayback()" in main
    assert "beginUtterance" in main and "endUtterance" in main
    assert 'sendControl("cancel")' in main
    assert 'sendControl("toggle_pause")' in main
    assert 'sendControl("compact_context")' in main
    assert 'sendControl("clear_context")' in main
    assert "sendVoice" in main and "sendCommand" in main
    assert "addJournal" in main

    indicator = _read("java/com/mydive/companion/IndicatorView.java")
    assert "class IndicatorView" in indicator
    assert "setState(" in indicator and "setActions(" in indicator
    assert "setWaitProgress(" in indicator and "setContextRatio(" in indicator

    dots = _read("java/com/mydive/companion/ChildDotsView.java")
    assert "class ChildDotsView" in dots and "sessions" in dots

    speech = _read("java/com/mydive/companion/SpeechPlayer.java")
    assert "beginUtterance" in speech
    assert "endUtterance" in speech
    assert "hasReplayAudio" in speech
    assert "replayLast" in speech
    assert "stopPlayback" in speech
