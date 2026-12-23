def test_cleared_answer_is_open(exam):
    sid = exam.create_session("s", "x")
    rid = exam.create_round(sid, 1, ["Q1"])
    exam.upsert_answer(rid, "Q1", {"item_answers": {"Box 1": "", "Box 2": ""}})
    stats = exam.get_round_stats(rid, ["Q1"])
    assert (stats["filled"], stats["open"]) == (0, 1)
