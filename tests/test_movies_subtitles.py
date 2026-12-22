import tempfile
from pathlib import Path
import unittest
from unittest.mock import patch
import movies_subtitles as sub


class SubtitleTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.folder = self.root / "library" / "movies" / "Sintel (2010)"
        self.folder.mkdir(parents=True)
        self.video = self.folder / "Sintel (2010).webm"
        self.video.write_bytes(b"video")
    def make(self, suffix, data):
        p = self.video.with_suffix(suffix)
        p.write_bytes(data)
        return p
    def test_exact_match_language_and_no_paths(self):
        self.make(".eng.srt", b"1\r\n00:00:01,000 --> 00:00:02,000\r\nHello\r\n")
        self.make(".de-CH.vtt", b"WEBVTT\n\n00:00:01.000 --> 00:00:02.000\nHallo")
        (self.folder / "Sintel (2010) other.en.srt").write_bytes(b"x")
        (self.folder / "Sintel (2010).eng.forced.srt").write_bytes(b"x")
        tracks = sub.tracks(self.root, self.video)
        self.assertEqual([t["language"] for t in tracks], ["de-ch", "en"])
        self.assertEqual(tracks[0]["label"], "German (CH)")
        self.assertTrue(all(set(t) == {"id","language","label"} for t in tracks))
        self.assertTrue(all(sub.TRACK_ID.fullmatch(t["id"]) for t in tracks))
    def test_srt_conversion_and_vtt(self):
        self.make(".srt", b"\xef\xbb\xbf1\r\n00:00:01,000 --> 00:00:02,000\r\nHello\r\nWorld\r\n\r\n2\r\n00:01:01,001 --> 00:01:02,002\r\nTest")
        self.make(".de.vtt", b"WEBVTT\n\n00:00:01.000 --> 00:00:02.000\nHallo")
        tracks = {t["language"]:t["id"] for t in sub.tracks(self.root,self.video)}
        self.assertEqual(sub.vtt(self.root,self.video,tracks["und"]), "WEBVTT\n\n00:00:01.000 --> 00:00:02.000\nHello\nWorld\n\n00:01:01.001 --> 00:01:02.002\nTest\n")
        self.assertEqual(sub.vtt(self.root,self.video,tracks["de"]), "WEBVTT\n\n00:00:01.000 --> 00:00:02.000\nHallo")
        self.assertIsNone(sub.vtt(self.root,self.video,"../../other"))
    def test_symlink_and_escape(self):
        target = self.root/"secret"
        target.write_text("WEBVTT\n\nSecret")
        self.video.with_suffix(".en.vtt").symlink_to(target)
        self.assertEqual(sub.tracks(self.root,self.video),[])
        escaped = self.root.parent / self.root.name / "library" / ".." / "secret"
        self.assertEqual(sub.tracks(self.root,escaped),[])
        alias = self.root / "alias"
        alias.symlink_to(self.folder, target_is_directory=True)
        self.assertEqual(sub.tracks(self.root,alias/self.video.name),[])
        real = self.make(".de.vtt",b"WEBVTT\n")
        tid=sub.tracks(self.root,self.video)[0]["id"]
        real.unlink();real.symlink_to(target)
        self.assertIsNone(sub.vtt(self.root,self.video,tid))
    def test_video_is_symlink_or_outside_root(self):
        real = self.root/"actual.webm"
        real.write_bytes(b"x")
        self.video.unlink();self.video.symlink_to(real)
        self.make(".en.vtt",b"WEBVTT\n")
        self.assertEqual(sub.tracks(self.root,self.video),[])
        self.assertEqual(sub.tracks(self.folder,real),[])
    def test_bad_encoding_or_format(self):
        self.make(".en.vtt",b"<html></html>")
        self.make(".de.srt",b"1\ninvalid --> invalid\ntext")
        self.make(".fr.srt",b"\xff\xff")
        for t in sub.tracks(self.root,self.video):
            self.assertIsNone(sub.vtt(self.root,self.video,t["id"]))
    def test_bounds(self):
        self.make(".en.vtt",b"x"*(sub.MAX_SIZE+1))
        self.make(".fr.vtt",b"WEBVTT\n")
        self.make(".de.vtt",b"WEBVTT\n")
        self.make(".es.vtt",b"WEBVTT\n")
        with patch.object(sub,"MAX_TRACKS",2):
            tracks=sub.tracks(self.root,self.video)
        self.assertEqual(len(tracks),2)
        self.assertNotIn("en",[t["language"] for t in tracks])

if __name__ == "__main__":
    unittest.main()
