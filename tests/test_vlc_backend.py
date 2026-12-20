"""VLC backend unit checks (streaming.vlc_backend), no playback.

Guards:
- VLC URL with spaces: the MRL must be QUrl FullyEncoded; plain toString()
  turns %20 back into spaces and VLC rejects the http URL.
- VLC log-callback deadlock: libVLC's log must go to a file (log_set_file),
  never a Python callback (log_set), which deadlocked the app when Qt moved
  or resized VLC's window while a VLC thread waited for the GIL.
- Hardware-decoding failure in the log switches to software and reopens.
- A released player ignores calls (touching freed libVLC objects crashes).
- Audio-retry blackout: VLC logs "failed to create audio output" on its way
  to a working output (HEVC MKV with AC3/TrueHD), and the player reopened the
  whole media a second in (black, then playing again as if restarted). It may
  reopen only when video plays and no audio buffers do.
Skips when libVLC isn't found (vendor/vlc or an installed VLC).
"""

import unittest
from pathlib import Path

import helpers
from helpers.qt import assert_no_audio_env, qt_app
from PySide6.QtCore import QObject, QUrl

from nyaatorrent.streaming import vlc_backend


def setUpModule():
    if not vlc_backend.vlc_available():
        raise unittest.SkipTest(f"libVLC not available: {vlc_backend._load_error}")
    assert_no_audio_env()  # dummy audio output; never mute VLC in tests
    qt_app()


class VlcBackend(unittest.TestCase):
    def setUp(self):
        self.vlc = vlc_backend.vlc_module()
        self.log_set_calls = []
        orig = self.vlc.Instance.log_set

        def spy(inst, *a, **k):
            self.log_set_calls.append(a)
            return orig(inst, *a, **k)

        self.vlc.Instance.log_set = spy
        self.addCleanup(setattr, self.vlc.Instance, "log_set", orig)
        self.parent = QObject()
        self.player = vlc_backend.VlcMediaPlayer(self.parent, [])
        self.addCleanup(self.player.release)

    def test_url_with_spaces_is_fully_encoded(self):
        seen = []
        inst = self.player._instance
        orig = inst.media_new
        inst.media_new = lambda mrl, *a: (seen.append(mrl), orig(mrl, *a))[1]
        url = QUrl("http://127.0.0.1:9/tok/Show - 01 [1080p].mkv")
        self.assertIn(" ", url.toString())  # what the old code sent to VLC
        self.player.setSource(url)
        self.assertEqual(len(seen), 1)
        self.assertNotIn(" ", seen[0])
        self.assertIn("Show%20-%2001", seen[0])

    def test_log_goes_to_a_file_not_a_python_callback(self):
        self.assertIsNotNone(self.player._log, "VLC log file not opened")
        path = self.player._log._path
        self.assertTrue(path.exists())
        self.assertIn(helpers.TEMP, path.parents)  # isolated temp
        self.player.setSource(QUrl.fromLocalFile(str(helpers.TEMP / "missing.mkv")))
        self.player.release()
        self.assertEqual(self.log_set_calls, [], "a Python log callback was set")
        self.assertFalse(Path(path).exists(), "log file left behind")

    def test_hardware_failure_switches_to_software(self):
        saved = vlc_backend._software_decoding
        self.addCleanup(setattr, vlc_backend, "_software_decoding", saved)
        reopened = []
        self.player._reopen = lambda: reopened.append(True)
        self.player._software = False
        self.player.setSource(QUrl.fromLocalFile(str(helpers.TEMP / "x.mkv")))
        self.player._on_log(vlc_backend._HW_FAILED + b" (d3d11va)")
        self.assertTrue(self.player._software)
        self.assertEqual(reopened, [True])
        self.player._on_log(vlc_backend._HW_FAILED)  # only once
        self.assertEqual(reopened, [True])

    def test_released_player_ignores_calls(self):
        self.player.release()
        self.player.release()
        self.player.setSource(QUrl("http://127.0.0.1:9/x.mkv"))
        self.player.setPlaybackRate(1.0)
        self.player._on_log(vlc_backend._HW_FAILED)


class AudioRetryDecision(unittest.TestCase):
    decide = staticmethod(vlc_backend.audio_retry_decision)

    def test_waits_while_no_video_is_shown(self):
        self.assertEqual(self.decide((0, 0), None, 5), ("wait", None))

    def test_first_check_with_video_only_records(self):
        # Even with audio played already: the counts are for the whole media
        self.assertEqual(self.decide((25, 40), None, 5), ("wait", (25, 40)))

    def test_audio_still_playing_means_no_reopen(self):
        self.assertEqual(self.decide((50, 80), (25, 40), 4)[0], "ok")

    def test_audio_lost_mid_episode_reopens(self):
        # Headphones unplugged: buffers played before, none since
        self.assertEqual(self.decide((50, 40), (25, 40), 4)[0], "reopen")

    def test_silent_from_the_start_reopens(self):
        self.assertEqual(self.decide((50, 0), (25, 0), 4)[0], "reopen")

    def test_stalled_video_waits(self):
        self.assertEqual(self.decide((25, 0), (25, 0), 4), ("wait", (25, 0)))

    def test_gives_up_without_stats_or_checks(self):
        self.assertEqual(self.decide(None, None, 5)[0], "give_up")
        self.assertEqual(self.decide((0, 0), None, 0)[0], "give_up")


if __name__ == "__main__":
    unittest.main()
