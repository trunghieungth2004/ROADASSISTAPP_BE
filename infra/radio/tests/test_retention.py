import os
import tempfile
import unittest

from app.jobs import JobQueue
from app.retention import (
    archive_audio,
    directory_stats,
    prune_failed,
    prune_outbox,
    prune_recent,
    prune_retained_audio,
    prune_segments,
    retained_audio_stats,
)

NOW = 1_700_000_000.0


def write_file(directory, name, size, age_seconds):
    path = os.path.join(directory, name)
    with open(path, "wb") as handle:
        handle.write(b"x" * size)
    mtime = NOW - age_seconds
    os.utime(path, (mtime, mtime))
    return path


class RetentionTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)

    def test_removes_old_zero_byte_files_but_keeps_open_and_fresh(self):
        old_zero = write_file(self.directory.name, "old-zero.mp3", 0, 300)
        fresh_zero = write_file(
            self.directory.name,
            "fresh-zero.mp3",
            0,
            10,
        )
        data = write_file(self.directory.name, "data.mp3", 100, 300)
        opened = write_file(self.directory.name, "open.mp3", 0, 0)
        result = prune_segments(
            self.directory.name,
            zero_grace_seconds=60,
            active_grace_seconds=0,
            now=NOW,
        )
        self.assertEqual(result["deleted"], 1)
        self.assertFalse(os.path.exists(old_zero))
        self.assertTrue(os.path.exists(fresh_zero))
        self.assertTrue(os.path.exists(data))
        self.assertTrue(os.path.exists(opened))

    def test_keeps_queued_and_newest_files(self):
        queued = write_file(self.directory.name, "queued.mp3", 100, 400)
        write_file(self.directory.name, "old1.mp3", 100, 300)
        write_file(self.directory.name, "old2.mp3", 100, 200)
        write_file(self.directory.name, "newest.mp3", 100, 10)
        prune_segments(
            self.directory.name,
            max_files=1,
            zero_grace_seconds=60,
            active_grace_seconds=0,
            keep_paths={queued},
            now=NOW,
        )
        self.assertTrue(os.path.exists(queued))
        self.assertTrue(
            os.path.exists(os.path.join(self.directory.name, "newest.mp3"))
        )

    def test_prunes_oldest_segments_to_file_cap(self):
        paths = [
            write_file(self.directory.name, f"seg-{index}.mp3", 100, age)
            for index, age in enumerate([50, 40, 30, 20, 10])
        ]
        prune_segments(
            self.directory.name,
            max_files=2,
            zero_grace_seconds=60,
            active_grace_seconds=0,
            now=NOW,
        )
        remaining = sorted(
            name for name in os.listdir(self.directory.name)
            if name.endswith(".mp3")
        )
        self.assertEqual(remaining, ["seg-3.mp3", "seg-4.mp3"])
        self.assertFalse(os.path.exists(paths[0]))

    def test_prunes_oldest_segments_to_byte_cap(self):
        for index, age in enumerate([50, 40, 30, 20, 10]):
            write_file(
                self.directory.name,
                f"seg-{index}.mp3",
                100,
                age,
            )
        prune_segments(
            self.directory.name,
            max_bytes=250,
            zero_grace_seconds=60,
            active_grace_seconds=0,
            now=NOW,
        )
        remaining = [
            name for name in os.listdir(self.directory.name)
            if name.endswith(".mp3")
        ]
        self.assertEqual(len(remaining), 2)

    def test_prunes_failed_files_by_age(self):
        write_file(self.directory.name, "day1.mp3", 10, 86400)
        write_file(self.directory.name, "day5.mp3", 10, 5 * 86400)
        write_file(self.directory.name, "day8.mp3", 10, 8 * 86400)
        write_file(self.directory.name, "day10.mp3", 10, 10 * 86400)
        result = prune_failed(
            self.directory.name,
            max_age_days=7,
            now=NOW,
        )
        self.assertEqual(result["deleted"], 2)
        self.assertTrue(
            os.path.exists(os.path.join(self.directory.name, "day1.mp3"))
        )
        self.assertTrue(
            os.path.exists(os.path.join(self.directory.name, "day5.mp3"))
        )
        self.assertFalse(
            os.path.exists(os.path.join(self.directory.name, "day10.mp3"))
        )

    def test_prunes_failed_files_to_file_cap(self):
        for index, age in enumerate([4, 3, 2, 1]):
            write_file(
                self.directory.name,
                f"day{age}.mp3",
                10,
                age * 86400,
            )
        prune_failed(
            self.directory.name,
            max_files=2,
            now=NOW,
        )
        remaining = sorted(os.listdir(self.directory.name))
        self.assertEqual(remaining, ["day1.mp3", "day2.mp3"])

    def test_directory_stats(self):
        write_file(self.directory.name, "zero.mp3", 0, 100)
        write_file(self.directory.name, "data.mp3", 100, 50)
        write_file(self.directory.name, "other.mp3", 200, 10)
        stats = directory_stats(self.directory.name, now=NOW)
        self.assertEqual(stats["count"], 3)
        self.assertEqual(stats["bytes"], 300)
        self.assertEqual(stats["zeroBytes"], 1)
        self.assertEqual(stats["oldestAgeSeconds"], 100)

    def test_recent_audio_prunes_by_age(self):
        old = write_file(self.directory.name, "old.mp3", 100, 3600)
        fresh = write_file(self.directory.name, "fresh.mp3", 100, 60)
        result = prune_recent(
            self.directory.name,
            max_age_minutes=30,
            now=NOW,
        )
        self.assertEqual(result["deleted"], 1)
        self.assertFalse(os.path.exists(old))
        self.assertTrue(os.path.exists(fresh))

    def test_recent_audio_prunes_oldest_to_byte_cap(self):
        first = write_file(self.directory.name, "first.mp3", 100, 300)
        second = write_file(self.directory.name, "second.mp3", 100, 200)
        third = write_file(self.directory.name, "third.mp3", 100, 100)
        result = prune_recent(
            self.directory.name,
            max_age_minutes=30,
            max_bytes=200,
            now=NOW,
        )
        self.assertEqual(result["deleted"], 1)
        self.assertFalse(os.path.exists(first))
        self.assertTrue(os.path.exists(second))
        self.assertTrue(os.path.exists(third))

    def test_queue_active_paths(self):
        queue = JobQueue(os.path.join(self.directory.name, "queue.db"))
        first = os.path.join(self.directory.name, "first.mp3")
        second = os.path.join(self.directory.name, "second.mp3")
        write_file(self.directory.name, "first.mp3", 10, 0)
        write_file(self.directory.name, "second.mp3", 10, 0)
        queue.enqueue(first)
        queue.enqueue(second)
        claimed = queue.claim()
        self.assertIsNotNone(claimed)
        self.assertEqual(queue.active_paths(), {first, second})
        queue.complete(int(claimed["id"]))
        self.assertEqual(queue.active_paths(), {second})


    def test_prunes_outbox_by_age_and_file_cap(self):
        for name, age in (
            ("old.json", 8 * 86400),
            ("new1.json", 3600),
            ("new2.json", 1800),
            ("new3.json", 600),
        ):
            write_file(self.directory.name, name, 10, age)
        age_result = prune_outbox(
            self.directory.name,
            max_files=0,
            max_age_days=7,
            now=NOW,
        )
        self.assertEqual(age_result["deleted"], 1)
        self.assertFalse(
            os.path.exists(os.path.join(self.directory.name, "old.json"))
        )
        cap_result = prune_outbox(
            self.directory.name,
            max_files=2,
            max_age_days=0,
            now=NOW,
        )
        self.assertEqual(cap_result["deleted"], 1)
        self.assertEqual(
            sorted(os.listdir(self.directory.name)),
            ["new2.json", "new3.json"],
        )


    def test_archives_audio_into_source_directory(self):
        source = write_file(self.directory.name, "segment-20261221-010000.mp3", 128, 30)
        retained_dir = os.path.join(self.directory.name, "retained-audio")
        target = archive_audio(source, retained_dir, "voh3")
        self.assertIsNotNone(target)
        self.assertEqual(
            target,
            os.path.join(retained_dir, "voh3", "segment-20261221-010000.mp3"),
        )
        self.assertEqual(os.path.getsize(target), 128)
        self.assertEqual(
            os.path.getmtime(target),
            os.path.getmtime(source),
        )
        again = archive_audio(source, retained_dir, "voh3")
        self.assertEqual(again, target)
        stats = retained_audio_stats(retained_dir, now=NOW)
        self.assertEqual(stats["count"], 1)
        self.assertEqual(stats["bytes"], 128)
        self.assertEqual(stats["oldestAgeSeconds"], 30)

    def test_prunes_retained_audio_oldest_to_byte_cap_and_zero_clears(self):
        retained_dir = os.path.join(self.directory.name, "retained-audio")
        first = os.path.join(retained_dir, "voh3", "first.mp3")
        second = os.path.join(retained_dir, "vov91", "second.mp3")
        third = os.path.join(retained_dir, "vov91", "third.mp3")
        for path, age in ((first, 300), (second, 200), (third, 100)):
            os.makedirs(os.path.dirname(path), exist_ok=True)
            with open(path, "wb") as handle:
                handle.write(b"x" * 100)
            mtime = NOW - age
            os.utime(path, (mtime, mtime))
        result = prune_retained_audio(retained_dir, max_bytes=200)
        self.assertEqual(result["deleted"], 1)
        self.assertEqual(result["freedBytes"], 100)
        self.assertFalse(os.path.exists(first))
        self.assertTrue(os.path.exists(second))
        self.assertTrue(os.path.exists(third))
        stats = retained_audio_stats(retained_dir, now=NOW)
        self.assertEqual(stats["count"], 2)
        self.assertEqual(stats["bytes"], 200)
        self.assertEqual(stats["newestAgeSeconds"], 100)
        result = prune_retained_audio(retained_dir, max_bytes=0)
        self.assertEqual(result["deleted"], 2)
        self.assertEqual(retained_audio_stats(retained_dir)["count"], 0)
        self.assertFalse(os.path.exists(os.path.join(retained_dir, "voh3")))
        self.assertFalse(os.path.exists(os.path.join(retained_dir, "vov91")))

    def test_retained_prune_protects_kept_paths(self):
        retained_dir = os.path.join(self.directory.name, "retained-audio")
        path = os.path.join(retained_dir, "voh3", "keep.mp3")
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "wb") as handle:
            handle.write(b"audio")
        result = prune_retained_audio(
            retained_dir,
            max_bytes=0,
            keep_paths={path},
        )
        self.assertEqual(result["deleted"], 0)
        self.assertTrue(os.path.exists(path))


if __name__ == "__main__":
    unittest.main()
