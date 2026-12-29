"""Real Linux FFmpeg with generated silence. Speech output is scripted."""
import subprocess
from unittest import TestCase
from unittest.mock import Mock, patch

from test_whatsapp_media import OGG
from whatsapp_audio import (FixtureSpeech, InvalidAudio, MAX_INPUT, MAX_SECONDS,
                            decode_opus, transcribe_fixture)


class AudioTests(TestCase):
    def setUp(self):
        self.callback = Mock(return_value="عقار تجريبي")
        self.provider = FixtureSpeech(self.callback)

    def test_real_pcm_and_mock_arabic(self):
        pcm = decode_opus(OGG,"audio/ogg; codecs=opus")
        self.assertEqual(pcm, bytes(640))
        self.assertEqual(transcribe_fixture(OGG,"audio/ogg",self.provider),"عقار تجريبي")
        self.callback.assert_called_once_with(pcm,sample_rate=16000,language="ar")

    def test_closed_without_explicit_fixture(self):
        for provider in (None, self.callback):
            with self.assertRaises(RuntimeError):
                transcribe_fixture(OGG,"audio/ogg",provider)
        self.callback.assert_not_called()

    def test_broken_media_never_reaches_provider(self):
        for data in (b"",bytes(MAX_INPUT+1),OGG[:47],OGG[:-1],OGG+b"junk",
                     OGG+OGG,OGG[:-1]+bytes([OGG[-1]^1])):
            with self.assertRaises(InvalidAudio):
                transcribe_fixture(data,"audio/ogg",self.provider)
        with self.assertRaises(InvalidAudio):
            transcribe_fixture(OGG,"audio/mpeg",self.provider)
        self.callback.assert_not_called()

    def test_oversize_duration_without_truncation(self):
        encoded = subprocess.run(["/usr/bin/ffmpeg","-nostdin","-v","error","-f","lavfi",
            "-i","anullsrc=r=48000:cl=mono","-t",str(MAX_SECONDS+1),"-c:a","libopus",
            "-f","ogg","pipe:1"],check=True,capture_output=True,timeout=15).stdout
        self.assertLess(len(encoded),MAX_INPUT)
        with self.assertRaises(InvalidAudio):
            transcribe_fixture(encoded,"audio/ogg",self.provider)
        self.callback.assert_not_called()

    def test_real_child_timeout_and_output_limit(self):
        with patch("whatsapp_audio.TIMEOUT",0), self.assertRaises(TimeoutError):
            transcribe_fixture(OGG,"audio/ogg",self.provider)
        with patch("whatsapp_audio.MAX_PCM",638), self.assertRaises(InvalidAudio):
            transcribe_fixture(OGG,"audio/ogg",self.provider)
        self.callback.assert_not_called()

    def test_mock_output_rejected(self):
        for value in ("", "x"*4097, "x\0y"):
            self.callback.return_value = value
            with self.assertRaises(RuntimeError):
                transcribe_fixture(OGG,"audio/ogg",self.provider)
