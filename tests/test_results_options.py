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
