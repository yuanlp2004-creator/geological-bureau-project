import sqlite3

import pytest

from backend.db import Database
from backend.modules.acquisition import AcquisitionService


@pytest.mark.parametrize("next_band", [True, False], ids=["next-band", "retest"])
def test_second_angle_audit_failure_rolls_back_the_entire_draft_group(tmp_path, next_band):
    database = Database(tmp_path / "drafts.sqlite3")
    database.initialize()
    service = AcquisitionService(database)
    source = []
    for index, angle in enumerate((17, 4)):
        task = service.create_task(
            {"task_kind": "evaporation", "name": "双角度", "sample_name": "原谱带",
             "ccd_indices": [0], "burn_frame_count": 2, "dark_frame_count": 0, "pre_excitation_seconds": 0},
            capture_turn={"group": "original", "turn_index": index, "angle_deg": angle, "multiple": True},
        )
        source.append(task["id"])
    for index, task_id in enumerate(source):
        service.start(task_id)
        service.step(task_id)
        if index == 1 and not next_band:
            assert service.stop(task_id)["status"] == "stopped"
        else:
            assert service.step(task_id)["status"] == "completed"

    def copy_group():
        return service.next_band(source[1], "新谱带") if next_band else service.retest(source[1])

    origin = "previous_band_task_id" if next_band else "retest_source_task_id"
    with database.write() as db:
        db.execute(
            "CREATE TRIGGER reject_second_angle BEFORE INSERT ON audit_events "
            f"WHEN NEW.action='acquisition.task.create' AND json_extract(NEW.details_json,'$.{origin}')={source[1]} "
            "BEGIN SELECT RAISE(ABORT, 'second angle audit failure'); END"
        )
    with database.read() as db:
        before = list(db.iterdump())
    with pytest.raises(sqlite3.IntegrityError, match="second angle audit failure"):
        copy_group()
    with database.read() as db:
        assert list(db.iterdump()) == before

    with database.write() as db:
        db.execute("DROP TRIGGER reject_second_angle")
    draft = copy_group()
    turns = draft["capture_turns"]
    assert [(turn["angle_deg"], turn["status"]) for turn in turns] == [(17, "draft"), (4, "draft")]
    assert draft["capture_turn"]["group"] != "original"
    assert len(service.list_tasks()) == 4
    assert not service.capture_is_active()
    for turn in turns:
        new_task = service.get_task(turn["id"])
        assert new_task["sample_name"] == ("新谱带" if next_band else "原谱带")
        assert not new_task["samples"] and not service.frames(turn["id"], evidence=True)
