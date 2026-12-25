from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

ENGINE_SOURCE = Path(__file__).parents[1] / "skills" / "super-speech" / "engine"

import timeline_storage as timeline_storage_module
from speechicle_identity import SpeechicleFilename
from timeline_storage import TimelinePaths, TimelineStorage


def prepared_storage(tmp_path: Path) -> TimelineStorage:
    storage = TimelineStorage(TimelinePaths(tmp_path), "af_bella")
    storage.prepare(SimpleNamespace(held=True))
    return storage


def test_prepare_requires_the_engine_owner_lock(tmp_path: Path) -> None:
    storage = TimelineStorage(TimelinePaths(tmp_path), "af_bella")

    with pytest.raises(RuntimeError, match="held engine instance lock"):
        storage.prepare(SimpleNamespace(held=False))


@pytest.mark.parametrize(
    ("second_sequence", "second_public_id", "error"),
    [
        (2, f"sp_{'a' * 32}", "duplicate speech public ID"),
        (1, f"sp_{'b' * 32}", "duplicate live speech sequence"),
    ],
)
def test_canonical_inventory_rejects_duplicate_ids_and_sequences(
    tmp_path: Path,
    second_sequence: int,
    second_public_id: str,
    error: str,
) -> None:
    paths = TimelinePaths(tmp_path)
    paths.queue.mkdir()
    paths.history.mkdir()
    paths.failed.mkdir()
    first = SpeechicleFilename(1, f"sp_{'a' * 32}", "af_heart")
    second = SpeechicleFilename(second_sequence, second_public_id, "bm_fable")
    (paths.queue / first.render()).write_text("First", encoding="utf-8")
    (paths.history / second.render()).write_text("Second", encoding="utf-8")

    with pytest.raises(RuntimeError, match=error):
        TimelineStorage(paths, "af_bella").canonical_inventory()


def test_reserve_uses_only_the_counter_after_preparation(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    storage = prepared_storage(tmp_path)
    list_speech_files = storage._speech_files

    def reject_archive_scan(directory: Path) -> list[Path]:
        if directory in {storage.paths.history, storage.paths.failed}:
            raise AssertionError("steady-state reserve scanned archived storage")
        return list_speech_files(directory)

    monkeypatch.setattr(storage, "_speech_files", reject_archive_scan)
    monkeypatch.setattr(
        storage,
        "canonical_inventory",
        lambda: (_ for _ in ()).throw(
            AssertionError("steady-state reserve rebuilt the inventory")
        ),
    )
    monkeypatch.setattr(
        timeline_storage_module,
        "plan_embed_public_ids",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(
            AssertionError("steady-state reserve ran upgrade planning")
        ),
    )

    queued = storage.reserve("af_heart", None, "Hello")

    assert queued.read_text(encoding="utf-8") == "Hello"
    assert SpeechicleFilename.parse(queued.name).sequence == 1


def test_metadata_follows_one_id_through_voice_history_and_delete(
    tmp_path: Path,
) -> None:
    storage = prepared_storage(tmp_path)
    inbox = tmp_path / "agent-inbox.jsonl"
    queued = storage.reserve(
        "af_heart",
        None,
        "Hello",
        "Codex UI task",
        str(inbox),
    )
    speechicle_id = storage.public_id(queued)

    changed = storage.replace_queue_voice(queued, "bm_fable")
    assert storage.metadata(speechicle_id) == timeline_storage_module.SpeechicleMetadata(
        source="Codex UI task",
        inbox=str(inbox),
    )

    assert storage.archive_many([changed])
    assert storage.history_snapshot(50)[1] == [
        {
            "id": speechicle_id,
            "text": "Hello",
            "voice": "bm_fable",
            "source": "Codex UI task",
            "inbox": str(inbox),
        }
    ]

    assert storage.delete_history(speechicle_id) is not None
    assert storage.metadata(speechicle_id) == timeline_storage_module.SpeechicleMetadata()


def test_archive_updates_a_warm_history_view_without_rescanning(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    storage = prepared_storage(tmp_path)
    earlier = storage.reserve("af_heart", None, "Earlier")
    assert storage.archive_many([earlier])
    assert storage.history_snapshot(50)[1][0]["text"] == "Earlier"
    newest = storage.reserve("bm_fable", None, "Newest")

    monkeypatch.setattr(
        storage,
        "history_files",
        lambda: (_ for _ in ()).throw(
            AssertionError("steady-state archive scanned all History files")
        ),
    )

    assert storage.archive_many([newest])
    count, items = storage.history_snapshot(50)

    assert count == 2
    assert [item["text"] for item in items] == ["Newest", "Earlier"]


def test_missing_speechicle_errors_use_the_public_id(tmp_path: Path) -> None:
    storage = prepared_storage(tmp_path)
    public_id = f"sp_{'a' * 32}"
    filename = SpeechicleFilename(1, public_id, "af_heart").render()

    for voice in ("af_heart", "bm_fable"):
        with pytest.raises(ValueError) as queue_error:
            storage.replace_queue_voice(storage.paths.queue / filename, voice)
        assert str(queue_error.value) == (
            f"Speechicle not found in Current or Waiting: {public_id}"
        )
    with pytest.raises(ValueError) as history_error:
        storage.promote_history(storage.paths.history / filename)

    assert str(history_error.value) == f"Speechicle not found in History: {public_id}"


def test_version_one_source_metadata_remains_readable(tmp_path: Path) -> None:
    storage = prepared_storage(tmp_path)
    queued = storage.reserve("af_heart", None, "Hello")
    speechicle_id = storage.public_id(queued)
    (storage.paths.sources / f"{speechicle_id}.json").write_text(
        json.dumps({"version": 1, "source": "Older agent"}),
        encoding="utf-8",
    )

    assert storage.metadata(speechicle_id) == timeline_storage_module.SpeechicleMetadata(
        source="Older agent"
    )


def test_reserve_rejects_invalid_source_metadata(tmp_path: Path) -> None:
    storage = prepared_storage(tmp_path)

    with pytest.raises(ValueError, match="invalid source label"):
        storage.reserve("af_heart", None, "Hello", "first line\nsecond line")

    with pytest.raises(ValueError, match="invalid inbox path"):
        storage.reserve("af_heart", None, "Hello", inbox="first line\nsecond line")


def test_counter_gap_after_failed_file_publish_is_never_reused(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    storage = prepared_storage(tmp_path)
    real_replace = timeline_storage_module.os.replace
    failed_once = False

    def fail_first_speech_publish(source: Path, target: Path) -> None:
        nonlocal failed_once
        if Path(target).suffix == ".txt" and not failed_once:
            failed_once = True
            raise PermissionError("simulated publish failure")
        real_replace(source, target)

    monkeypatch.setattr(timeline_storage_module.os, "replace", fail_first_speech_publish)

    with pytest.raises(PermissionError, match="simulated publish failure"):
        storage.reserve("af_heart", None, "Lost before publish")
    assert not list(storage.paths.queue.glob("*.txt"))
    assert not list(storage.paths.queue.glob("*.tmp"))

    queued = storage.reserve("af_heart", None, "Next")

    filename = SpeechicleFilename.parse(queued.name)
    assert filename.sequence == 2
    assert filename.public_id.endswith("0000000000000002")
    assert list(storage.paths.queue.glob("*.txt")) == [queued]


def test_committed_queue_publish_survives_a_reported_replace_error(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    storage = prepared_storage(tmp_path)
    real_replace = timeline_storage_module.os.replace
    reported_once = False

    def commit_then_report_error(source: Path, target: Path) -> None:
        nonlocal reported_once
        real_replace(source, target)
        if Path(target).suffix == ".txt" and not reported_once:
            reported_once = True
            raise PermissionError("simulated late publish error")

    monkeypatch.setattr(
        timeline_storage_module.os, "replace", commit_then_report_error
    )

    queued = storage.reserve("af_heart", None, "Published once")

    assert queued.read_text(encoding="utf-8") == "Published once"
    assert list(storage.paths.queue.glob("*.txt")) == [queued]
    assert not list(storage.paths.queue.glob("*.tmp"))


def test_prepare_rejects_an_exhausted_sequence_space(tmp_path: Path) -> None:
    paths = TimelinePaths(tmp_path)
    paths.queue.mkdir()
    paths.history.mkdir()
    paths.failed.mkdir()
    exhausted = SpeechicleFilename(
        0xFFFFFFFFFFFFFFFF,
        "sp_ffffffffffffffffffffffffffffffff",
        "af_heart",
        None,
    )
    (paths.history / exhausted.render()).write_text("Last", encoding="utf-8")
    storage = TimelineStorage(paths, "af_bella")

    with pytest.raises(RuntimeError, match="speech sequence counter is exhausted"):
        storage.prepare(SimpleNamespace(held=True))

    assert not paths.sequence_counter.exists()


def test_pending_upgrade_blocks_steady_state_reserve(tmp_path: Path) -> None:
    storage = prepared_storage(tmp_path)
    before = storage.paths.sequence_counter.read_bytes()
    storage.paths.intent.write_text(
        json.dumps({"version": 3, "operation": "embed_public_ids"}),
        encoding="utf-8",
    )

    with pytest.raises(RuntimeError, match="requires an engine restart"):
        storage.reserve("af_heart", None, "Wait for recovery")

    assert storage.paths.sequence_counter.read_bytes() == before
    assert not list(storage.paths.queue.glob("*.txt"))


def test_resident_archive_survives_concurrent_enqueue_with_large_history(
    tmp_path: Path,
) -> None:
    cli_storage = prepared_storage(tmp_path)
    resident_storage = TimelineStorage(TimelinePaths(tmp_path), "af_bella")
    current = cli_storage.reserve("af_heart", None, "Current")
    for sequence in range(10_000, 12_000):
        archived = cli_storage.paths.history / (
            f"{sequence}-sp_{sequence:032x}-af_heart-say.txt"
        )
        archived.write_text(f"History {sequence}", encoding="utf-8")

    entered = tmp_path / "child-entered"
    release = tmp_path / "release-child"
    child_code = f"""
import json
import os
import time
from pathlib import Path
from timeline_storage import TimelinePaths, TimelineStorage

root = Path({str(tmp_path)!r})
entered = Path({str(entered)!r})
release = Path({str(release)!r})
storage = TimelineStorage(TimelinePaths(root), "af_bella")
write_counter = storage._write_sequence_counter

def hold_after_counter_advance(namespace, next_sequence):
    write_counter(namespace, next_sequence)
    entered.write_text("ready", encoding="utf-8")
    deadline = time.monotonic() + 10
    while not release.exists():
        if time.monotonic() >= deadline:
            raise RuntimeError("parent did not release child")
        time.sleep(0.01)

storage._write_sequence_counter = hold_after_counter_advance
queued = storage.reserve("af_heart", None, "Next")
print(json.dumps({{"pid": os.getpid(), "path": str(queued)}}))
"""
    environment = {**os.environ, "PYTHONPATH": str(ENGINE_SOURCE)}
    child = subprocess.Popen(
        [sys.executable, "-c", child_code],
        text=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        env=environment,
    )
    deadline = time.monotonic() + 5
    while not entered.exists() and child.poll() is None and time.monotonic() < deadline:
        time.sleep(0.01)
    assert entered.exists()

    archive_results: list[bool] = []

    def finish_current() -> None:
        archive_results.append(resident_storage.archive(current))

    finisher = threading.Thread(target=finish_current)
    finisher.start()
    assert finisher.is_alive()
    release.write_text("go", encoding="utf-8")
    stdout, stderr = child.communicate(timeout=10)
    finisher.join(10)

    assert child.returncode == 0, stderr
    assert not finisher.is_alive()
    child_result = json.loads(stdout)
    assert child_result["pid"] != os.getpid()
    enqueued = Path(child_result["path"])
    assert archive_results == [True]
    assert not current.exists()
    assert enqueued.exists()
    assert (resident_storage.paths.history / current.name).exists()
    assert len(list(resident_storage.paths.history.glob("*.txt"))) == 2_001


def test_external_reserve_has_a_finite_timeline_lock_wait(tmp_path: Path) -> None:
    storage = prepared_storage(tmp_path)
    child_code = f"""
from pathlib import Path
import timeline_storage as module
from timeline_storage import TimelinePaths, TimelineStorage

storage = TimelineStorage(TimelinePaths(Path({str(tmp_path)!r})), "af_bella")
times = iter((0.0, 11.0))
module.time.monotonic = lambda: next(times, 11.0)
try:
    storage.reserve("af_heart", None, "Blocked")
except RuntimeError as error:
    print(error)
else:
    raise AssertionError("reserve waited without a time limit")
"""
    environment = {**os.environ, "PYTHONPATH": str(ENGINE_SOURCE)}

    with storage.mutation(timeout=None):
        child = subprocess.run(
            [sys.executable, "-c", child_code],
            text=True,
            capture_output=True,
            timeout=5,
            env=environment,
            check=False,
        )

    assert child.returncode == 0, child.stderr
    assert "timed out waiting for the speech timeline lock" in child.stdout
    assert not list(storage.paths.queue.glob("*.txt"))


def test_a_row_is_read_once_and_only_a_complete_one_is_remembered(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    storage = prepared_storage(tmp_path)
    path = storage.reserve("af_heart", None, "Hello", "Codex")
    read_text = Path.read_text
    locked = True
    reads: list[Path] = []

    def count_reads(target: Path, *args, **kwargs) -> str:
        reads.append(target)
        if locked and target.parent == storage.paths.sources:
            raise PermissionError("locked")
        return read_text(target, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", count_reads)
    expected = {"id": storage.public_id(path), "text": "Hello", "voice": "af_heart"}
    assert storage.row(path) == (expected, False)

    locked = False
    row, complete = storage.row(path)
    assert (row, complete) == ({**expected, "source": "Codex"}, True)
    row["text"] = "A caller may change its copy"
    reads.clear()
    assert storage.row(path) == ({**expected, "source": "Codex"}, True)
    assert not reads


def test_rows_that_left_the_screen_are_forgotten(tmp_path: Path) -> None:
    storage = prepared_storage(tmp_path)
    storage.history_snapshot(2)
    for number in range(5):
        path = storage.reserve("af_heart", None, f"Reply {number}")
        storage.row(path)
        assert storage.archive(path)

    _, shown = storage.history_snapshot(2)
    assert [item["text"] for item in shown] == ["Reply 4", "Reply 3"]
    assert {row["text"] for row in storage._rows.values()} == {"Reply 4", "Reply 3"}


def test_a_finished_move_succeeds_when_the_queue_cannot_be_listed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    storage = prepared_storage(tmp_path)
    path = storage.reserve("af_heart", None, "Reply")
    storage.history_snapshot(2)
    execute_plan = storage._execute_plan

    def then_block_the_queue(plan) -> None:
        execute_plan(plan)

        def blocked(_directory: Path) -> list[Path]:
            raise PermissionError("busy")

        monkeypatch.setattr(storage, "_speech_files", blocked)

    monkeypatch.setattr(storage, "_execute_plan", then_block_the_queue)

    assert storage.archive(path)
    assert not path.exists()
    assert not storage._rows
