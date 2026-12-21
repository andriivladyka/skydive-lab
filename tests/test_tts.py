import shutil
import tempfile
import unittest
import wave
from pathlib import Path

from skydive_lab.tts import WORDS, Speech


class SpeechTests(unittest.TestCase):
    def test_word_bank_has_no_numbers_or_duplicates(self):
        self.assertEqual(len(WORDS), len(set(WORDS)))
        self.assertTrue(all(w.isalpha() and w.islower() for w in WORDS))

    def test_only_safe_text_is_accepted(self):
        for bad in ("", "Hello", "two words", "12345", "-v", "../x", "a"):
            self.assertFalse(Speech.valid(bad), bad)
        self.assertTrue(Speech.valid("lantern"))
        self.assertTrue(Speech.valid("42"))

    @unittest.skipUnless(shutil.which("say"), "macOS say not available")
    def test_renders_and_caches_a_wav(self):
        with tempfile.TemporaryDirectory() as d:
            speech = Speech(Path(d))
            path = speech.clip("42")
            with wave.open(str(path)) as w:
                self.assertGreater(w.getnframes() / w.getframerate(), 0.2)
            mtime = path.stat().st_mtime
            self.assertEqual(speech.clip("42").stat().st_mtime, mtime)  # served from cache
            with self.assertRaises(ValueError):
                speech.clip("rm -rf")


if __name__ == "__main__":
    unittest.main()
