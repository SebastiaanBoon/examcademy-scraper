from apprun import run_app
from conftest import make_question

import app


def test_results_show_each_option_on_its_own_line(exam):
    exam.upsert_questions([make_question("Q9", question_markdown="Pick one\n\nA yes B no",
                                         question_html="<p>Pick one</p><div class=\"mc-question\"><li>A yes</li></div>")])
    sid = exam.create_session("s", "x")
    rid = exam.create_round(sid, 1, ["Q9"])
    app.submit_and_check_round(exam, exam.get_session(sid), {"id": rid}, exam.get_round_questions(rid))
    texts = [m.value for m in run_app(session=sid, round=1).markdown]
    assert "- **A.** yes\n- **B.** no" in texts
    assert "<p>Pick one</p>" in texts
    assert not any("A yes B no" in t for t in texts)


def _results(exam, question, answer=None):
    exam.upsert_questions([question])
    sid = exam.create_session("s", "x")
    rid = exam.create_round(sid, 1, [question["qcode"]])
    if answer:
        exam.upsert_answer(round_id=rid, qcode=question["qcode"], answer_payload=answer,
                           is_checked=False, is_correct=None, feedback="")
    app.submit_and_check_round(exam, exam.get_session(sid), {"id": rid}, exam.get_round_questions(rid))
    at = run_app(session=sid, round=1)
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
