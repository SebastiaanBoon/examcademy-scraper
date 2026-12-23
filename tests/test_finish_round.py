import app


def _finish(db, sid, rid):
    app.submit_and_check_round(db, db.get_session(sid), {"id": rid}, db.get_round_questions(rid))


def test_round_numbers_are_not_skipped(exam):
    sid = exam.create_session("s", "x")
    first = exam.create_round(sid, 1, ["Q1"])
    _finish(exam, sid, first)
    assert exam.get_session(sid)["current_round"] == 1
    second, _ = exam.create_retry_round(sid, ["Q1"], "wrong-only")
    third, _ = exam.create_retry_round(sid, ["Q2"], "all")
    _finish(exam, sid, second)
    _finish(exam, sid, third)
    assert exam.create_retry_round(sid, ["Q1"], "all")[1] == 4


def test_session_stays_open_while_another_round_is_open(exam):
    sid = exam.create_session("s", "x")
    first = exam.create_round(sid, 1, ["Q1"])
    exam.create_retry_round(sid, ["Q2"], "all")
    exam.upsert_answer(first, "Q1", {"value": "A"})
    _finish(exam, sid, first)
    assert exam.get_session(sid)["status"] == "in_progress"
