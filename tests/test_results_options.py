from apprun import run_app
from conftest import make_question

import app


def test_results_show_each_option_on_its_own_line(exam):
    exam.upsert_questions([make_question("Q9", question_markdown="Pick one\n\nA yes B no",
                                         question_html="<p>Pick one</p><div class=\"mc-question\"><li>A yes</li></div>")])
    sid = exam.create_session("s", "x")
    rid = exam.create_round(sid, 1, ["Q9"])
    app.submit_and_check_round(exam, exam.get_session(sid), {"id": rid}, exam.get_round_questions(rid))
    texts = [m.value for m in run_app([f"res_{rid}_Q9"], session=sid, round=1).markdown]
    assert "- **A.** yes\n- **B.** no" in texts
    assert "<p>Pick one</p>" in texts
    assert not any("A yes B no" in t for t in texts)


def _results(exam, question, answer=None, opened=True):
    exam.upsert_questions([question])
    sid = exam.create_session("s", "x")
    rid = exam.create_round(sid, 1, [question["qcode"]])
    if answer:
        exam.upsert_answer(round_id=rid, qcode=question["qcode"], answer_payload=answer,
                           is_checked=False, is_correct=None, feedback="")
    app.submit_and_check_round(exam, exam.get_session(sid), {"id": rid}, exam.get_round_questions(rid))
    at = run_app([f"res_{rid}_{question['qcode']}"] if opened else [], session=sid, round=1)
    assert not at.exception
    return "\n".join(m.value for m in at.markdown)


def test_results_show_answer_and_explanation_of_a_correct_question(exam):
    q = make_question("Q9", correct_answer={"mode": "answer", "value": "A"})
    text = _results(exam, q, {"selected_option": "A"})
    assert "Your answer</span><span class='v'>A. yes<" in text
    assert "Correct answer" not in text
    assert "because" in text


def test_results_show_both_answers_of_a_wrong_question(exam):
    q = make_question("Q9", correct_answer={"mode": "answer", "value": "A"})
    text = _results(exam, q, {"selected_option": "B"})
    assert "Your answer</span><span class='v'>B. no<" in text
    assert "Correct answer</span><span class='v'>A. yes<" in text
    assert "because" in text


def test_results_show_the_correct_answer_of_an_open_question(exam):
    choice = _results(exam, make_question("Q8", correct_answer={"mode": "answer", "value": "AB"}))
    assert "Correct answer</span><span class='v'>A. yes<br>B. no<" in choice
    items = {"mode": "items", "items": [{"label": "Box 1", "value": "Blob"}]}
    hotspot = _results(exam, make_question("Q9", qtype="HOTSPOT", options=[], correct_answer=items))
    assert "Correct answer</span><span class='v'>Blob<" in hotspot


def test_results_show_all_choices_of_a_dropdown_question(exam):
    items = {"mode": "items", "items": [{"label": "Storage", "value": "Blob"}]}
    q = make_question("Q9", qtype="HOTSPOT", options=[], correct_answer=items,
                      dropdown_groups={"Storage": ["Blob", "Files", "Queue"]})
    text = _results(exam, q, {"item_answers": {"Storage": "Files"}})
    assert "cd-opt right'>Blob<" in text
    assert "cd-opt wrong'>Files<" in text
    assert "cd-opt'>Queue<" in text


def test_results_show_all_values_of_a_drag_and_drop_question(exam):
    items = {"mode": "items", "items": [{"label": "Box 1", "value": "Blob"}]}
    q = make_question("Q9", qtype="DRAGDROP", options=[], correct_answer=items, available_values=["Blob", "Files"])
    text = _results(exam, q)
    assert "cd-opt'>Blob<" in text and "cd-opt'>Files<" in text


def test_closed_results_do_not_send_their_content(exam):
    text = _results(exam, make_question("Q9"), {"selected_option": "A"}, opened=False)
    assert "because" not in text


def test_open_all_and_close_all_only_touch_the_shown_questions(exam):
    right = {"mode": "answer", "value": "A"}
    exam.upsert_questions([make_question(c, correct_answer=right, explanation=f"because {c}") for c in ("Q7", "Q8", "Q9")])
    sid = exam.create_session("s", "x")
    rid = exam.create_round(sid, 1, ["Q7", "Q8", "Q9"])
    exam.upsert_answer(round_id=rid, qcode="Q7", answer_payload={"selected_option": "A"},
                       is_checked=False, is_correct=None, feedback="")
    app.submit_and_check_round(exam, exam.get_session(sid), {"id": rid}, exam.get_round_questions(rid))

    def opened(at):
        assert not at.exception
        text = "\n".join(m.value for m in at.markdown)
        return [c for c in ("Q7", "Q8", "Q9") if f"because {c}" in text]

    at = run_app(session=sid, round=1)
    assert opened(at) == []
    assert opened(at.button(key=f"res_open_{rid}").click().run()) == ["Q8", "Q9"]
    assert opened(at.button(key=f"res_close_{rid}").click().run()) == []


def test_warm_image_cache_reads_every_image(tmp_path):
    folder = tmp_path / "brons" / "images"
    folder.mkdir(parents=True)
    (folder / "a.png").write_bytes(b"x")
    app._image_data_uri_cached.cache_clear()
    app.warm_image_cache(str(tmp_path)).join(10)
    assert app._image_data_uri_cached.cache_info().currsize == 1


def test_send_queue_of_the_connection_is_raised(monkeypatch):
    """The fields are private to Streamlit, so an upgrade that renames them has to fail here."""
    import asyncio
    from types import SimpleNamespace

    from streamlit.runtime.runtime import Runtime
    from streamlit.web.server.starlette.starlette_websocket import StarletteSessionClient

    async def limit():
        client = StarletteSessionClient(SimpleNamespace(headers={}, cookies={}, client=None))
        manager = SimpleNamespace(get_session_info=lambda _id: SimpleNamespace(client=client))
        monkeypatch.setattr(app, "get_script_run_ctx", lambda: SimpleNamespace(session_id="s"))
        monkeypatch.setattr(app.st_runtime, "exists", lambda: True)
        monkeypatch.setattr(app.st_runtime, "get_instance", lambda: SimpleNamespace(_session_mgr=manager))
        app.allow_long_send_queue()
        size = client._send_queue.maxsize
        await client.aclose()
        return size

    assert "_session_mgr" in Runtime.__init__.__code__.co_names
    assert asyncio.run(limit()) == 20000
