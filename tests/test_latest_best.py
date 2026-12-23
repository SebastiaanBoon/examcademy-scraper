from apprun import page_text, run_app


def test_open_round_does_not_count_as_latest_or_best(exam):
    sid = exam.create_session("s", "x")
    rid = exam.create_round(sid, 1, ["Q1", "Q2"])
    exam.upsert_answer(rid, "Q1", {"value": "A"}, is_checked=True, is_correct=True)
    exam.complete_round(rid)
    exam.create_retry_round(sid, ["Q2"], "wrong-only")

    metrics = {m.label: m.value for m in run_app(session=sid).metric}
    assert (metrics["Latest"], metrics["Best"]) == ("50%", "50%")
    assert "latest 1/2 (50%) · best 50%" in page_text(run_app())
