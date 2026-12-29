import base64
from datetime import date
import contextlib
import sys
import time
import html
import mimetypes
from functools import lru_cache
import json
import os
import random
import re
import threading
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import urlencode

import streamlit as st
from streamlit import runtime as st_runtime
from streamlit.runtime.scriptrunner import get_script_run_ctx
import streamlit.components.v1 as components

from db import ExamDB
from exam_parser import evaluate_answer
from exam_sources import load_exam_questions


APP_TITLE = "Practice Exam Trainer"
APP_ROOT = Path(__file__).resolve().parent

# Paths can be set through environment variables, so the app runs the same locally and in a container
# (mount a persistent volume and point EXAM_DB_PATH at it).
DEFAULT_DATA_ROOT = Path(os.environ.get("EXAM_DATA_ROOT") or APP_ROOT.parent).resolve()
DB_PATH = Path(os.environ.get("EXAM_DB_PATH") or APP_ROOT / "exam_app.db")


def _read_config_exam_slug() -> str:
    env_slug = os.environ.get("EXAM_SLUG")
    if env_slug:
        return env_slug.strip().lower()
    config_path = DEFAULT_DATA_ROOT / "config.json"
    if config_path.exists():
        cfg = json.loads(config_path.read_text(encoding="utf-8"))
        code = cfg.get("exam_code") or cfg.get("exam_path", "/exams/microsoft/dp-600").split("/")[-1]
        return re.sub(r"[^a-z0-9-]+", "-", code.strip().lower()).strip("-") or "dp-600"
    return "dp-600"


DEFAULT_EXAM_SLUG = _read_config_exam_slug()


@contextlib.contextmanager
def timed(label: str):
    if not os.environ.get("EXAM_TIMING"):
        yield
        return
    t = time.perf_counter()
    try:
        yield
    finally:
        print(f"[timing] {label} {(time.perf_counter() - t) * 1000:.1f}ms", file=sys.stdout, flush=True)


@lru_cache(maxsize=4)
def _silver_mtime(path: str) -> float:
    """The source file does not change while the app runs, so do not stat the network share on every rerun."""
    p = Path(path)
    return p.stat().st_mtime if p.exists() else 0


def _safe_index(options: List[str], value: str) -> Optional[int]:
    try:
        return options.index(value)
    except ValueError:
        return None


@lru_cache(maxsize=512)
def resolve_image(path_value: str) -> Optional[str]:
    """Image paths in the database were stored on Windows. Make them work on any OS and from any folder."""
    if not path_value:
        return None
    p = Path(str(path_value).replace("\\", "/"))
    if p.exists():
        return str(p)
    for candidate in (
        DEFAULT_DATA_ROOT / "brons" / "images" / p.name,
        DEFAULT_DATA_ROOT / "bronze" / "images" / p.name,
        DEFAULT_DATA_ROOT / p,
    ):
        if candidate.exists():
            return str(candidate)
    return None


@lru_cache(maxsize=1024)
def _image_data_uri_cached(resolved: str, mtime: float) -> str:
    """Encoded once per path and modification time, then served from memory."""
    mime = mimetypes.guess_type(resolved)[0] or "image/png"
    return f"data:{mime};base64," + base64.b64encode(Path(resolved).read_bytes()).decode("ascii")


def _image_data_uri(resolved: str) -> str:
    return _image_data_uri_cached(resolved, os.stat(resolved).st_mtime)


@st.cache_resource(show_spinner=False)
def warm_image_cache(data_root: str) -> threading.Thread:
    """Read all images from the network share once per process, in the background, so no page waits for it."""

    def load() -> None:
        for folder in ("brons", "bronze"):
            for path in sorted((Path(data_root) / folder / "images").glob("*")):
                try:
                    _image_data_uri(str(path))
                except OSError:
                    continue

    thread = threading.Thread(target=load, name="warm-images", daemon=True)
    thread.start()
    return thread


def show_image(path_value: str, **kwargs: Any) -> None:
    url = str(path_value)
    if url.startswith(("http://", "https://")):
        # A few questions still point at the source site instead of a downloaded file.
        st.markdown(
            f"<img src='{html.escape(url)}' alt='' style='max-width:100%;height:auto;display:block;margin:.4rem 0'>",
            unsafe_allow_html=True,
        )
        return
    with timed("show_image.resolve"):
        resolved = resolve_image(path_value)
    if resolved:
        # Inline data URI: no separate /media request, which broke behind the App Service login.
        with timed("show_image.encode"):
            uri = _image_data_uri(resolved)
        with timed(f"show_image.markdown({len(uri)//1024}KB)"):
            st.markdown(
                f"<img src='{uri}' alt='' style='max-width:100%;height:auto;display:block;margin:.4rem 0'>",
                unsafe_allow_html=True,
            )
    else:
        st.caption(f"Image not found: {Path(str(path_value).replace(chr(92), '/')).name}")


def load_questions_if_needed(db: ExamDB, data_root: str, exam_slug: str) -> Tuple[bool, str]:
    silver_path = Path(data_root).resolve() / "silver" / f"{exam_slug}_questions.json"
    if not silver_path.exists():
        # In a container without the silver file the question bank in the database is enough.
        if db.has_questions():
            return True, "Questions loaded from database."
        return False, f"No questions found for slug '{exam_slug}' under {data_root}."

    silver_mtime = str(silver_path.stat().st_mtime)
    if db.has_questions() and db.get_meta("silver_mtime") == silver_mtime:
        return True, "Questions already loaded from database."

    loaded = load_exam_questions(data_root, exam_slug)
    if not loaded:
        return False, f"No questions found for slug '{exam_slug}' under {data_root}."

    stored_slug = db.get_meta("exam_slug") or ""
    if db.has_questions() and stored_slug and stored_slug != exam_slug:
        db.replace_question_bank(loaded)
        msg = f"Switched to {exam_slug.upper()}: loaded {len(loaded)} questions (previous bank cleared)."
    elif db.has_questions():
        db.upsert_questions(loaded)
        msg = f"Refreshed question bank with {len(loaded)} questions."
    else:
        db.upsert_questions(loaded)
        msg = f"Loaded {len(loaded)} questions for {exam_slug}."

    db.set_meta("silver_mtime", silver_mtime)
    db.set_meta("exam_slug", exam_slug)
    return True, msg


def answer_state(answer_row: Dict[str, Any]) -> str:
    if not answer_row:
        return "open"
    payload = answer_row.get("answer") or {}
    if not any(_filled(v) for v in payload.values()):
        return "open"
    if answer_row.get("is_checked"):
        return "correct" if answer_row.get("is_correct") else "wrong"
    return "answered"


def _filled(value: Any) -> bool:
    if isinstance(value, dict):
        return any(bool(v) for v in value.values())
    return bool(value)


STATE_ICON = {"open": "○", "answered": "●", "correct": "✓", "wrong": "✕"}


# ---------------------------------------------------------------- styling

CSS = """
<style>
@import url('https://fonts.googleapis.com/css2?family=Inter:wght@400;500;600;700&display=swap');
:root {
  --accent: #4f46e5; --accent-soft: rgba(79,70,229,.10);
  --ok: #059669; --ok-soft: rgba(5,150,105,.12);
  --bad: #dc2626; --bad-soft: rgba(220,38,38,.10);
  --warn: #d97706; --line: rgba(128,128,128,.22); --muted: rgba(128,128,128,.95);
}
html, body, [class*="css"], .stMarkdown, button, input, select, textarea {font-family: 'Inter', system-ui, sans-serif;}
[data-testid="stToolbar"], [data-testid="stDecoration"], #MainMenu, footer {display: none !important;}
header[data-testid="stHeader"] {background: transparent; height: 0;}
.block-container {max-width: 880px; padding-top: 1.4rem; padding-bottom: 7rem;}
h1, h2, h3 {letter-spacing: -0.01em;}

/* top bar */
.topbar {display:flex; align-items:center; justify-content:space-between; gap:.75rem; margin-bottom:.4rem;}
.brand {display:flex; align-items:center; gap:.6rem; font-weight:700; font-size:1.15rem;}
.brand .logo {width:34px; height:34px; border-radius:10px; background:linear-gradient(135deg,#6366f1,#8b5cf6);
  color:#fff; display:flex; align-items:center; justify-content:center; font-size:1rem;}
.exam-badge {font-size:.75rem; font-weight:600; padding:.2rem .6rem; border-radius:999px;
  background:var(--accent-soft); color:var(--accent);}

/* cards */
.card {border:1px solid var(--line); border-radius:14px; padding:1rem 1.1rem; margin-bottom:.7rem;}
.card .title {font-weight:600; font-size:1rem;}
.card .meta {color:var(--muted); font-size:.83rem; margin-top:.15rem;}
.hero {border:1px solid rgba(99,102,241,.35); background:linear-gradient(135deg,rgba(99,102,241,.10),rgba(139,92,246,.06));}
.bar {height:8px; border-radius:99px; background:rgba(128,128,128,.18); overflow:hidden; display:flex; margin-top:.6rem;}
.bar span {display:block; height:100%;}
.bar .c {background:var(--ok);} .bar .w {background:var(--bad);} .bar .a {background:#818cf8;}
.legend {display:flex; flex-wrap:wrap; gap:.4rem; margin-top:.55rem;}
.chip {font-size:.74rem; font-weight:600; padding:.15rem .55rem; border-radius:999px; border:1px solid var(--line);}
.chip.c {background:var(--ok-soft); color:var(--ok); border-color:transparent;}
.chip.w {background:var(--bad-soft); color:var(--bad); border-color:transparent;}
.chip.a {background:var(--accent-soft); color:var(--accent); border-color:transparent;}
.pill {display:inline-block; padding:.05rem .55rem; border-radius:999px; font-size:.72rem; font-weight:600;
  border:1px solid var(--line); margin-left:.35rem; vertical-align:middle;}
.pill.done {background:var(--ok-soft); color:var(--ok); border-color:transparent;}

/* breadcrumb and links */
.crumbs {display:flex; flex-wrap:wrap; align-items:center; gap:.4rem; font-size:.85rem; margin:0 0 .6rem; color:var(--muted);}
.crumbs a {color:var(--accent) !important; text-decoration:none !important; font-weight:600;}
.crumbs .sep {opacity:.5;}
a.plain {color:inherit !important; text-decoration:none !important;}
a.plain:hover {text-decoration:underline !important;}
.rlinks {display:flex; flex-wrap:wrap; gap:.4rem; margin:.3rem 0 .8rem;}
.rlinks a {flex:1 1 7rem; text-align:center; padding:.4rem .5rem; font-size:.85rem; border:1px solid var(--line);
  border-radius:10px; text-decoration:none !important; color:inherit !important;}
.rlinks a.cur {background:var(--accent); border-color:var(--accent); color:#fff !important;}

/* question */
.qhead {display:flex; align-items:center; gap:.5rem; flex-wrap:wrap; margin:.2rem 0 .6rem;}
.qnum {font-weight:700; font-size:1.05rem;}
.qtopic {font-size:.78rem; color:var(--muted);}
.qstate {font-size:.72rem; font-weight:600; padding:.12rem .5rem; border-radius:999px;}
.qstate.open {border:1px solid var(--line);} .qstate.answered {background:var(--accent-soft); color:var(--accent);}
.qstate.correct {background:var(--ok-soft); color:var(--ok);} .qstate.wrong {background:var(--bad-soft); color:var(--bad);}
.st-key-qcard {border:1px solid var(--line); border-radius:16px; padding:1.1rem 1.2rem;}
.st-key-qcard p, .st-key-qcard li {font-size:1rem; line-height:1.6;}

/* answer options as tappable cards */
.st-key-answers div[role="radiogroup"] {gap:.5rem; width:100%;}
.st-key-answers div[role="radiogroup"] > label {
  border:1px solid var(--line); border-radius:12px; padding:.7rem .9rem; width:100%; margin:0;
  transition:border-color .12s, background .12s;}
.st-key-answers div[role="radiogroup"] > label:hover {border-color:var(--accent); background:var(--accent-soft);}
.st-key-answers div[role="radiogroup"] > label:has(input:checked) {border-color:var(--accent); background:var(--accent-soft);}
.st-key-answers div[role="radiogroup"][aria-orientation="horizontal"] > label {width:auto; padding:.45rem .9rem;}
.st-key-answers [data-testid="stCheckbox"] label {
  border:1px solid var(--line); border-radius:12px; padding:.7rem .9rem; width:100%;}
.st-key-answers [data-testid="stCheckbox"] label:has(input:checked) {border-color:var(--accent); background:var(--accent-soft);}
.st-key-answers [data-testid="stCheckbox"] label:hover {border-color:var(--accent);}

/* result */
.result {border-radius:14px; padding:.85rem 1rem; font-weight:600; margin:.6rem 0;}
.result.ok {background:var(--ok-soft); color:var(--ok);} .result.bad {background:var(--bad-soft); color:var(--bad);}

/* check details */
.cd {display:flex; flex-direction:column; gap:.5rem; margin:.2rem 0;}
.cd-item {border:1px solid var(--line); border-left-width:4px; border-radius:10px; padding:.55rem .8rem; min-width:0;}
.cd-item.ok {border-left-color:var(--ok); background:var(--ok-soft);}
.cd-item.bad {border-left-color:var(--bad); background:var(--bad-soft);}
.cd-label {font-weight:700; line-height:1.4; overflow-wrap:anywhere;}
.cd-item.ok .cd-mark {color:var(--ok);} .cd-item.bad .cd-mark {color:var(--bad);}
.cd-mark {font-weight:800; margin-right:.4rem;}
.cd-opts {margin:.3rem 0 .4rem; font-size:.92rem; line-height:1.45;}
.cd-opt {padding-left:1.2rem; position:relative; overflow-wrap:anywhere;}
.cd-opt::before {content:'•'; position:absolute; left:.25rem; color:var(--muted);}
.cd-opt.right {color:var(--ok); font-weight:600;} .cd-opt.right::before {content:'✓'; left:0; color:var(--ok);}
.cd-opt.wrong {color:var(--bad); font-weight:600;} .cd-opt.wrong::before {content:'✕'; left:0; color:var(--bad);}
.cd-line {display:flex; gap:.5rem; margin-top:.2rem; font-size:.92rem; line-height:1.4;}
.cd-line .k {flex:0 0 7.2rem; color:var(--muted); font-size:.8rem; font-weight:600; padding-top:.1rem;}
.cd-line .v {flex:1 1 auto; min-width:0; overflow-wrap:anywhere;}
.cd-item.bad .cd-line.you .v {color:var(--bad); font-weight:600;}
.cd-line.right .v {color:var(--ok); font-weight:600;}
@media (max-width: 640px) {
  .cd-line {flex-direction:column; gap:0;}
  .cd-line .k {flex:none;}
}

/* sticky action bar */
.st-key-actionbar {position:fixed; bottom:0; left:0; right:0; z-index:999; padding:.7rem 1rem calc(.7rem + env(safe-area-inset-bottom));
  background:var(--bar-bg, rgba(255,255,255,.92)); backdrop-filter:blur(10px); border-top:1px solid var(--line);}
.st-key-actionbar > div {max-width:880px; margin:0 auto;}
@media (prefers-color-scheme: dark) {.st-key-actionbar {--bar-bg: rgba(14,17,23,.92);}}
.stButton > button, .stPopover button {border-radius:10px; font-weight:600; min-height:2.6rem;}

/* navigator grid */
.st-key-navgrid [data-testid="stHorizontalBlock"] {gap:.3rem;}
.st-key-navgrid .stButton > button {min-height:2.1rem; padding:0 .2rem; font-size:.8rem;}

.navlinks {display:flex; flex-wrap:wrap; gap:.3rem; margin:.4rem 0;}
.navlinks a {flex:1 1 calc(10% - .3rem); min-width:calc(10% - .3rem); text-align:center; padding:.35rem .1rem; font-size:.8rem;
  border:1px solid var(--line); border-radius:10px; text-decoration:none !important; color:inherit !important;}
.navlinks a.cur {background:var(--accent); border-color:var(--accent); color:#fff !important;}

button[kind="primary"], [data-testid="stBaseButton-primary"] {background:var(--accent) !important; border-color:var(--accent) !important; color:#fff !important;}
button[kind="primary"]:hover {filter:brightness(1.08);}
button[kind="primary"]:disabled {opacity:.4;}
[data-testid="stBaseButton-segmented_controlActive"] {background:var(--accent-soft) !important; color:var(--accent) !important; border-color:var(--accent) !important;}
[data-testid="stBaseButton-tertiary"] {padding-left:0;}
.st-key-answers [role="radiogroup"] label > div:first-child {background-color: transparent;}
.st-key-answers [role="radiogroup"] label:has(input:checked) > div:first-child {background-color: var(--accent) !important; border-color: var(--accent) !important;}
div[data-testid="stMetric"] {border:1px solid var(--line); border-radius:14px; padding:.7rem 1rem;}

/* A phone is too narrow for long dropdown values: wrap the options and repeat the chosen value in full. */
.st-key-answers .stElementContainer:has(.picked-full) {display:none;}
@media (max-width: 640px) {
  .st-key-answers .stElementContainer:has(.picked-full) {display:block;}
  .picked-full {font-size:.85rem; line-height:1.35; color:var(--muted); overflow-wrap:anywhere; margin:-.5rem 0 .35rem;}
  [data-testid="stSelectboxVirtualDropdown"] [role="option"] * {white-space:normal !important; font-size:.75rem; line-height:1.1;}
  .block-container {padding-left:.8rem; padding-right:.8rem; padding-top:.8rem;}
  .st-key-qcard {padding:.85rem .9rem;}
  .st-key-actionbar [data-testid="stHorizontalBlock"] {flex-wrap:nowrap !important; gap:.4rem;}
  .st-key-actionbar [data-testid="stColumn"] {min-width:0 !important; width:auto !important; flex:1 1 0 !important;}
  .st-key-actionbar {padding-left:.6rem; padding-right:.6rem;}
  .st-key-actionbar button {padding:0 .3rem !important; gap:.15rem; font-size:.85rem;}
  .st-key-actionbar button p, .st-key-actionbar button div {white-space:nowrap !important;}
  .st-key-actionbar [data-testid="stPopover"] button svg {display:none;}
  .navlinks a {flex:1 1 calc(16% - .3rem); min-width:calc(16% - .3rem);}
  .st-key-navgrid [data-testid="stHorizontalBlock"] {flex-wrap:wrap !important;}
  .st-key-navgrid [data-testid="stColumn"] {min-width:calc(16% - .3rem) !important; flex:1 1 calc(16% - .3rem) !important;}
}
</style>
"""

ROUND_TYPE_LABELS = {"all": "All questions", "wrong-only": "Wrong only", "retry": "Retry", "retry-all": "Repeat round"}


def progress_bar_html(stats: Dict[str, int], total: int) -> str:
    if not total:
        return ""
    c = 100 * stats.get("correct", 0) / total
    w = 100 * stats.get("wrong", 0) / total
    answered_unchecked = max(stats.get("filled", 0) - stats.get("correct", 0) - stats.get("wrong", 0), 0)
    a = 100 * answered_unchecked / total
    return (
        f"<div class='bar'><span class='c' style='width:{c:.2f}%'></span>"
        f"<span class='w' style='width:{w:.2f}%'></span><span class='a' style='width:{a:.2f}%'></span></div>"
    )


def chips_html(stats: Dict[str, int], total: int) -> str:
    return (
        "<div class='legend'>"
        f"<span class='chip'>{stats.get('filled', 0)}/{total} answered</span>"
        f"<span class='chip c'>✓ {stats.get('correct', 0)}</span>"
        f"<span class='chip w'>✕ {stats.get('wrong', 0)}</span>"
        f"<span class='chip'>{stats.get('open', 0)} open</span>"
        "</div>"
    )


def _normalized(payload: Dict[str, Any]) -> str:
    """Compare answers regardless of the order in which options were ticked."""
    def norm(v: Any) -> Any:
        if isinstance(v, list):
            return sorted(str(x) for x in v)
        if isinstance(v, dict):
            return {k: norm(x) for k, x in v.items()}
        return v
    return json.dumps(norm(payload or {}), sort_keys=True)


# ---------------------------------------------------------------- routing
# The address bar is the route. Home has no parameters, ?session=N is one session, ?session=N&round=M is one round
# (M is the round number inside the session) and &q=K is the question position inside an open round.

def _int_param(name: str) -> Optional[int]:
    value = str(st.query_params.get(name, ""))
    return int(value) if value.isdigit() else None


def href(**params: Any) -> str:
    clean = {k: v for k, v in params.items() if v is not None}
    return "?" + urlencode(clean) if clean else "?"


def nav_to(**params: Any) -> None:
    """Move to another route. Used as a button callback and before a rerun."""
    st.query_params.from_dict({k: str(v) for k, v in params.items() if v is not None})


def resolve_route(db: ExamDB) -> Tuple[Optional[Dict[str, Any]], Optional[Dict[str, Any]]]:
    """Read the route from the URL: (session, round). Invalid parameters fall back to the nearest valid parent."""
    qp = st.query_params
    legacy = _int_param("ronde")  # old links: ?ronde=<global round id>&q=<position>
    if legacy is not None and "session" not in qp:
        r = db.get_round_by_id(legacy)
        want = {"session": str(r["session_id"]), "round": str(r["round_number"])} if r else {}
        if r and qp.get("q"):
            want["q"] = str(qp.get("q"))
        st.query_params.from_dict(want)
    sid = _int_param("session")
    session = db.get_session(sid) if sid is not None else None
    rno = _int_param("round")
    round_row = db.get_round(int(session["id"]), rno) if session and rno is not None else None
    return session, round_row


def sync_url(session: Optional[Dict[str, Any]], round_row: Optional[Dict[str, Any]], q: Optional[int]) -> None:
    """Make the address bar match what is shown. Only writes when it differs, so it does not loop."""
    want: Dict[str, str] = {}
    if session:
        want["session"] = str(session["id"])
        if round_row:
            want["round"] = str(round_row["round_number"])
            if q:
                want["q"] = str(q)
    if dict(st.query_params) != want:
        st.query_params.from_dict(want)


def breadcrumb_html(session: Optional[Dict[str, Any]] = None, round_no: Optional[int] = None) -> str:
    parts = ["<a href='?' target='_self'>All sessions</a>"]
    if session:
        label = f"Session {session['id']}"
        parts.append(f"<a href='{href(session=session['id'])}' target='_self'>{label}</a>" if round_no else f"<span>{label}</span>")
    if round_no:
        parts.append(f"<span>Round {round_no}</span>")
    return "<div class='crumbs'>" + "<span class='sep'>›</span>".join(parts) + "</div>"


def open_round_of(rounds: List[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    """The newest round that is still in progress."""
    open_rounds = [r for r in rounds if r["status"] != "completed"]
    return max(open_rounds, key=lambda r: r["round_number"]) if open_rounds else None


def start_retry(db: ExamDB, session_id: int, qcodes: List[str], round_type: str) -> None:
    if not qcodes:
        st.warning("There are no questions to retry.")
        return
    _round_id, round_no = db.create_retry_round(session_id, qcodes, round_type)
    nav_to(session=session_id, round=round_no)
    st.rerun()


def stats_from_summary(r: Dict[str, Any]) -> Dict[str, int]:
    return {"filled": r["answered"], "correct": r["correct"], "wrong": r["wrong"], "open": r["total"] - r["answered"]}


# ---------------------------------------------------------------- question rendering

def render_question_text(question: Dict[str, Any]) -> None:
    if question.get("question_html"):
        # Drop the hidden answer block completely, otherwise the answer letter shows up under the question.
        clean_html = re.sub(r'<div class="answer-reveal".*', "", question["question_html"], flags=re.DOTALL)
        # The scrape lists the answer options in the question html as well. The options are shown as buttons below,
        # so drop that list (it also marks the correct option) when the question has options of its own.
        if question.get("options"):
            clean_html = re.sub(r'<div class="mc-question">.*?</div>', "", clean_html, flags=re.DOTALL)
        clean_html = re.sub(r"<img[^>]*>", "", clean_html)
        clean_html = re.sub(r"<button[^>]*>\s*Hide Answer\s*</button>", "", clean_html, flags=re.IGNORECASE)
        clean_html = re.sub(r"<[^>]+>\s*Answer:\s*</[^>]+>", "", clean_html, flags=re.IGNORECASE)
        clean_html = re.sub(r"\bAnswer:\s*", "", clean_html, flags=re.IGNORECASE)
        st.markdown(clean_html, unsafe_allow_html=True)
    elif question.get("question_markdown"):
        clean_md = re.sub(r"\bHide Answer\b", "", question["question_markdown"], flags=re.IGNORECASE)
        clean_md = re.sub(r"\bAnswer:\s*", "", clean_md, flags=re.IGNORECASE)
        st.markdown(clean_md)
    else:
        for line in question.get("question_text", "").split("\n"):
            if line.strip():
                st.markdown(line)


def render_question_display(question: Dict[str, Any], idx: int, n: int, state: str) -> None:
    topic = question.get("topic", "")
    label = {"open": "Open", "answered": "Answered", "correct": "Correct", "wrong": "Wrong"}[state]
    st.markdown(
        f"<div class='qhead'><span class='qnum'>Question {idx + 1}<span style='opacity:.5;font-weight:500'> / {n}</span></span>"
        f"<span class='qstate {state}'>{label}</span>"
        f"<span class='qtopic'>{html.escape(str(question.get('question_number') or question.get('qcode', '')))}"
        f"{' · ' + html.escape(topic) if topic else ''}</span></div>",
        unsafe_allow_html=True,
    )

    if question.get("case_study"):
        with st.expander("Case study", icon=":material/description:", expanded=False):
            st.markdown(question["case_study"], unsafe_allow_html=True)
    elif question.get("case_missing"):
        st.caption("Case study not available in the source")

    render_question_text(question)
    render_question_images(question)


def render_question_images(question: Dict[str, Any]) -> None:
    question_images = question.get("images_question") or []
    options = question.get("options") or []
    n_image_opts = sum(1 for o in options if str(o.get("text", "")).strip().startswith("!["))
    body_images = question_images[: len(question_images) - n_image_opts] if n_image_opts else question_images
    for img_path in body_images:
        show_image(img_path, width="stretch")


def show_full_choice(value: Optional[str]) -> None:
    """The closed dropdown cuts long values off, so repeat them below it (visible on narrow screens only)."""
    if value and len(value) > 30:
        st.markdown(f"<div class='picked-full'>{html.escape(value)}</div>", unsafe_allow_html=True)


def render_answer_editor(
    question: Dict[str, Any], existing_answer: Dict[str, Any], key_prefix: str, shuffle_seed: Optional[str] = None
) -> Dict[str, Any]:
    payload = existing_answer.get("answer", {}) if existing_answer else {}

    options = list(question.get("options", []))
    dropdown_groups = dict(question.get("dropdown_groups", {}))
    statements = question.get("statements", [])
    available_values = list(question.get("available_values", []))
    qtype = question.get("qtype", "UNKNOWN")

    # Shuffle the answer choices with a fixed seed per round and question, so the order stays put on rerun.
    # Keys (A, B, C) stay with their text, so checking and explanations keep working.
    rng = random.Random(shuffle_seed) if shuffle_seed else None
    option_images: Dict[str, str] = {}
    if rng:
        q_images = question.get("images_question") or []
        if options and all(str(o.get("text", "")).strip().startswith("![") for o in options):
            option_images = dict(zip([o["key"] for o in options], q_images[len(q_images) - len(options):]))
        rng.shuffle(options)
        dropdown_groups = {label: rng.sample(list(choices), len(choices)) for label, choices in dropdown_groups.items()}
        rng.shuffle(available_values)

    out: Dict[str, Any] = {}

    if dropdown_groups:
        st.caption("Select an option for each dropdown")
        item_answers = payload.get("item_answers", {})
        for idx, (label, choices) in enumerate(dropdown_groups.items(), start=1):
            clean_label = label.replace(" — ", ": ")
            chosen = st.selectbox(
                clean_label,
                options=list(choices),
                index=_safe_index(list(choices), item_answers.get(label, "")),
                placeholder="Choose...",
                key=f"{key_prefix}_dd2_{idx}",
            )
            show_full_choice(chosen)
            out.setdefault("item_answers", {})[label] = chosen or ""

    elif available_values and question.get("correct_answer", {}).get("mode") == "items":
        item_answers = payload.get("item_answers", {})
        st.caption("Select a value for each position")
        blanks = question.get("correct_answer", {}).get("items", [])
        for idx, item in enumerate(blanks, start=1):
            label = item.get("label") or f"Item {idx}"
            chosen = st.selectbox(
                f"**{label}**",
                options=available_values,
                index=_safe_index(available_values, item_answers.get(label, "")),
                placeholder="Choose...",
                key=f"{key_prefix}_blank2_{idx}",
            )
            show_full_choice(chosen)
            out.setdefault("item_answers", {})[label] = chosen or ""

    elif statements:
        item_answers = payload.get("item_answers", {})
        st.caption("Answer each statement")
        for idx, statement in enumerate(statements, start=1):
            label = statement.replace(" YES / NO", "").strip()
            chosen = st.radio(
                label,
                options=["Yes", "No"],
                index=_safe_index(["Yes", "No"], item_answers.get(label, "")),
                horizontal=True,
                key=f"{key_prefix}_yn2_{idx}",
            )
            out.setdefault("item_answers", {})[label] = chosen or ""

    elif qtype == "MULTI" or question.get("select_count", 1) > 1:
        if options:
            count = question.get("select_count", 1)
            st.caption(f"Select {count} options" if count and count > 1 else "Select one or more options")
            default_selected = set(payload.get("selected_options", []))
            selected: List[str] = []
            for o in options:
                if st.checkbox(f"**{o['key']}.** {o['text']}", value=o["key"] in default_selected, key=f"{key_prefix}_mc_{o['key']}"):
                    selected.append(o["key"])
            key_to_text = {o["key"]: o["text"] for o in options}
            out["selected_options"] = selected
            out["selected_option_texts"] = [key_to_text.get(s, "") for s in selected]

    elif options:
        st.caption("Select one option")
        keys = [o["key"] for o in options]
        key_to_text = {o["key"]: o["text"] for o in options}
        default_key = payload.get("selected_option", "")
        image_opts = all(str(o.get("text", "")).strip().startswith("![") for o in options)

        if image_opts:
            if option_images:
                opt_images = [option_images[o["key"]] for o in options]
            else:
                q_images = question.get("images_question") or []
                opt_images = q_images[len(q_images) - len(options):]
            cols = st.columns(2)
            for i, (o, img_path) in enumerate(zip(options, opt_images)):
                with cols[i % 2]:
                    st.markdown(f"**{o['key']}.**")
                    show_image(img_path, width="stretch")
            selected = st.radio(
                "Your choice", keys, index=_safe_index(keys, default_key), horizontal=True,
                key=f"{key_prefix}_single2", label_visibility="collapsed",
            )
        else:
            selected = st.radio(
                "Options", keys, index=_safe_index(keys, default_key),
                format_func=lambda x: f"{x}.  {key_to_text.get(x, '')}",
                key=f"{key_prefix}_single2", label_visibility="collapsed",
            )
        out["selected_option"] = selected or ""
        out["selected_option_text"] = key_to_text.get(selected or "", "")

    else:
        out["text_answer"] = st.text_area(
            "Your answer", value=payload.get("text_answer", ""), key=f"{key_prefix}_txt",
            placeholder="Type your answer...", height=100,
        )

    return out


def submit_and_check_round(
    db: ExamDB, session: Dict[str, Any], round_row: Dict[str, Any], round_questions: List[Dict[str, Any]]
) -> Tuple[int, int, List[str]]:
    round_id = int(round_row["id"])
    answers = db.get_round_answers(round_id)
    total = len(round_questions)
    correct_count = 0
    failed_qcodes: List[str] = []
    checked: List[Dict[str, Any]] = []

    for q in round_questions:
        qcode = q["qcode"]
        current = answers.get(qcode, {"answer": {}})
        result = evaluate_answer(q, current.get("answer") or {})
        is_correct = bool(result["is_correct"])
        if is_correct:
            correct_count += 1
        else:
            failed_qcodes.append(qcode)
        checked.append({
            "qcode": qcode, "answer_payload": current.get("answer") or {},
            "is_checked": True, "is_correct": is_correct, "feedback": result.get("feedback", ""),
        })

    db.upsert_answers(round_id, checked)
    db.complete_round(round_id)

    # current_round moves when a round is actually created (create_retry_round), otherwise numbers get skipped.
    session_id = int(session["id"])
    if failed_qcodes:
        if session["retry_mode"] == "auto":
            db.create_retry_round(session_id, failed_qcodes, "retry")
    elif all(r["status"] == "completed" for r in db.list_rounds(session_id)):
        db.complete_session(session_id)

    return correct_count, total, failed_qcodes


# ---------------------------------------------------------------- pages

def round_label(r: Dict[str, Any]) -> str:
    return (
        f"#{r['session_id']} {r['session_name']} · Round {r['round_number']} · "
        f"{r['created_at'][:10]} · {r['correct']}/{r['total']} ({r['pct']}%)"
    )


def _go_to_question(idx: int) -> None:
    st.session_state["question_idx"] = idx


def score_text(r: Dict[str, Any]) -> str:
    return f"{r['correct']}/{r['total']} ({r['pct']}%)"


def render_topbar(exam_slug: str) -> None:
    st.markdown(
        f"<div class='topbar'><div class='brand'><div class='logo'>✓</div>Exam Trainer</div>"
        f"<span class='exam-badge'>{exam_slug.upper()}</span></div>",
        unsafe_allow_html=True,
    )


def render_new_session_form(db: ExamDB, exam_slug: str, source_ref: str) -> None:
    name = st.text_input("Name", value=f"{exam_slug.upper()} · {st.session_state.get('_today', '')}".strip(" ·"),
                         key="new_session_name")
    start_mode = st.segmented_control("Questions", ["All questions", "Only wrong answers"],
                                      default="All questions", key="new_session_mode")

    source_round = None
    if start_mode == "Only wrong answers":
        done = db.get_round_summaries(with_wrong_only=True)
        if not done:
            st.warning("No round with checked wrong answers yet.")
        else:
            labels = [round_label(r) for r in done]
            choice = st.selectbox("From round", labels, index=0, key="wrong_source_round")
            source_round = done[labels.index(choice)]
            wrong_n = len(db.get_round_wrong_qcodes(source_round["round_id"]))
            st.caption(f"{wrong_n} wrong question(s) in this round." if wrong_n else "This round had no wrong answers.")

    shuffle_options = st.toggle("Shuffle answer options", value=True, key="new_session_shuffle")

    if st.button("Start session", type="primary", key="create_session_btn", width="stretch"):
        if start_mode == "Only wrong answers":
            start_qcodes = db.get_round_wrong_qcodes(source_round["round_id"]) if source_round else None
            round_type = "wrong-only"
        else:
            start_qcodes = db.get_cached_question_codes()
            round_type = "all"
        if start_qcodes is None:
            st.warning("Pick a source round first.")
        elif not start_qcodes:
            st.success("No wrong answers in the chosen round. Nothing to practice.")
        else:
            session_id = db.create_session(name=name, source_docx=source_ref, shuffle_options=shuffle_options)
            db.create_round(session_id=session_id, round_number=1, qcodes=start_qcodes, round_type=round_type)
            st.session_state["question_idx"] = 0
            nav_to(session=session_id, round=1)
            st.rerun()


# ---------------------------------------------------------------- home: all sessions

def render_home(db: ExamDB, exam_slug: str, source_ref: str) -> None:
    render_topbar(exam_slug)
    sessions = db.get_session_summaries()
    rounds = db.get_round_summaries()

    with st.popover("New session", icon=":material/add:", width="stretch"):
        render_new_session_form(db, exam_slug, source_ref)

    if not sessions:
        st.info("No sessions yet. Start your first session above.")
        return

    done = [r for r in rounds if r["status"] == "completed"]
    avg = round(sum(r["pct"] for r in done) / len(done)) if done else 0
    best = max((r["pct"] for r in done), default=0)
    m = st.columns(4)
    m[0].metric("Sessions", len(sessions))
    m[1].metric("Rounds done", f"{len(done)} / {len(rounds)}")
    m[2].metric("Average", f"{avg}%")
    m[3].metric("Best", f"{best}%")
    if done:
        with st.expander("Score per completed round", icon=":material/bar_chart:"):
            chart = [{"Round": f"#{r['session_id']}.{r['round_number']}", "Score %": r["pct"]} for r in reversed(done)]
            st.bar_chart(chart, x="Round", y="Score %", height=220)

    st.markdown("##### Sessions")
    activity = db.get_session_activity()
    ordered = sorted(sessions, key=lambda s: (activity.get(int(s["id"]), ""), int(s["id"])), reverse=True)
    for i, s in enumerate(ordered):
        latest = s["latest"]
        open_round = open_round_of(s["rounds"])
        done_cls = " done" if s["status"] == "completed" else ""
        state = "Done" if s["status"] == "completed" else "In progress"
        score = f"latest {score_text(latest)} · best {s['best_pct']}%" if latest else "no finished round"
        if open_round:
            body = progress_bar_html(stats_from_summary(open_round), open_round["total"]) + chips_html(
                stats_from_summary(open_round), open_round["total"])
            where = f"Round {open_round['round_number']} open"
        else:
            body = "<div class='meta'>No round open, choose how to continue.</div>" if s["status"] != "completed" else ""
            where = "all rounds finished"
        hero = " hero" if i == 0 else ""
        st.markdown(
            f"<div class='card{hero}'><div class='title'><a class='plain' href='{href(session=s['id'])}' target='_self'>"
            f"#{s['id']} {html.escape(s['name'])}</a><span class='pill{done_cls}'>{state}</span></div>"
            f"<div class='meta'>{s['created_at'][:10]} · {len(s['rounds'])} round(s) · {where} · {score}</div>{body}</div>",
            unsafe_allow_html=True,
        )
        c1, c2 = st.columns(2)
        if open_round:
            c1.button("Continue", key=f"home_continue_{s['id']}", on_click=nav_to,
                      kwargs={"session": s["id"], "round": open_round["round_number"]},
                      width="stretch", type="primary" if i == 0 else "secondary")
        c2.button("All rounds", key=f"home_open_{s['id']}", on_click=nav_to, kwargs={"session": s["id"]},
                  width="stretch", type="primary" if i == 0 and not open_round else "secondary")


# ---------------------------------------------------------------- session: all rounds

def render_round_actions(db: ExamDB, session_id: int, r: Dict[str, Any], key: str) -> None:
    """Retry buttons for one finished round. A retry becomes a new round at the end of the session."""
    wrong_n = r["total"] - r["correct"]
    c1, c2 = st.columns(2)
    if wrong_n > 0 and c1.button(f"Retry wrong only ({wrong_n})", key=f"{key}_wrong", width="stretch", type="primary"):
        start_retry(db, session_id, db.get_round_wrong_qcodes(int(r["round_id"])), "wrong-only")
    if c2.button(f"Retry all ({r['total']})", key=f"{key}_all", width="stretch"):
        start_retry(db, session_id, db.get_round_qcodes(int(r["round_id"])), "retry-all")


def render_session_page(db: ExamDB, session: Dict[str, Any]) -> None:
    sid = int(session["id"])
    st.markdown(breadcrumb_html(session), unsafe_allow_html=True)
    rounds = sorted(db.get_round_summaries(session_id=sid), key=lambda r: r["round_number"], reverse=True)
    open_round = open_round_of(rounds)
    state = "Done" if session["status"] == "completed" else "In progress"
    st.markdown(f"### #{sid} {html.escape(session['name'])}", unsafe_allow_html=True)
    st.caption(f"{state} · started {session['created_at'][:10]} · {len(rounds)} round(s)")

    if not rounds:
        st.info("This session has no rounds yet.")
    else:
        done = [r for r in rounds if r["status"] == "completed"]
        m = st.columns(3)
        m[0].metric("Rounds done", f"{len(done)} / {len(rounds)}")
        m[1].metric("Latest", f"{done[0]['pct']}%" if done else "-")
        m[2].metric("Best", f"{max(r['pct'] for r in done)}%" if done else "-")

    if open_round:
        st.button(f"Continue round {open_round['round_number']}", key="session_continue", type="primary", width="stretch",
                  on_click=nav_to, kwargs={"session": sid, "round": open_round["round_number"]})
    if st.button("New round with all questions", key="session_new_all", width="stretch"):
        start_retry(db, sid, db.get_cached_question_codes(), "all")

    for r in rounds:
        is_open = r["status"] != "completed"
        rtype = ROUND_TYPE_LABELS.get(r["round_type"], r["round_type"])
        pill = "<span class='pill'>Open</span>" if is_open else "<span class='pill done'>Done</span>"
        link = href(session=sid, round=r["round_number"])
        if is_open:
            detail = f"{r['answered']}/{r['total']} answered · {score_text(r)} so far"
            body = progress_bar_html(stats_from_summary(r), r["total"])
        else:
            detail = f"score {score_text(r)}"
            body = progress_bar_html({"correct": r["correct"], "wrong": r["total"] - r["correct"]}, r["total"])
        st.markdown(
            f"<div class='card{' hero' if is_open else ''}'><div class='title'>"
            f"<a class='plain' href='{link}' target='_self'>Round {r['round_number']}</a>{pill}</div>"
            f"<div class='meta'>{html.escape(str(rtype))} · {r['created_at'][:10]} · {detail}</div>{body}</div>",
            unsafe_allow_html=True,
        )
        key = f"sess_r{r['round_id']}"
        st.button("Continue" if is_open else "Open results", key=f"{key}_open", on_click=nav_to,
                  kwargs={"session": sid, "round": r["round_number"]}, width="stretch")
        if not is_open:
            render_round_actions(db, sid, r, key)


# ---------------------------------------------------------------- round: results of a finished round

def allow_long_send_queue(size: int = 20000) -> None:
    """Streamlit silently stops sending to a browser that has 500 messages waiting, and the page then hangs.

    Opening all questions with their images passes that limit, so raise it for this connection.
    """
    ctx = get_script_run_ctx()
    if ctx is None or not st_runtime.exists():
        return
    manager = getattr(st_runtime.get_instance(), "_session_mgr", None)
    info = manager and manager.get_session_info(ctx.session_id)
    queue = getattr(info and info.client, "_send_queue", None)
    if queue is not None:
        queue._maxsize = max(queue._maxsize, size)


def render_round_results(db: ExamDB, session: Dict[str, Any], round_row: Dict[str, Any]) -> None:
    allow_long_send_queue()
    sid = int(session["id"])
    rid = int(round_row["id"])
    st.markdown(breadcrumb_html(session, int(round_row["round_number"])), unsafe_allow_html=True)
    rounds = sorted(db.get_round_summaries(session_id=sid), key=lambda r: r["round_number"])
    r = next(x for x in rounds if int(x["round_id"]) == rid)
    rtype = ROUND_TYPE_LABELS.get(r["round_type"], r["round_type"])

    st.markdown(f"### Round {r['round_number']} completed")
    st.caption(f"#{sid} {session['name']} · {rtype} · {r['created_at'][:10]}")
    m = st.columns(3)
    m[0].metric("Score", f"{r['correct']}/{r['total']}")
    m[1].metric("Percent", f"{r['pct']}%")
    m[2].metric("Wrong", r["total"] - r["correct"])
    if r["total"] - r["correct"] == 0:
        st.success("All correct!")
    render_round_actions(db, sid, r, f"res_r{rid}")

    links = "".join(
        f"<a class='{'cur' if int(x['round_id']) == rid else ''}' href='{href(session=sid, round=x['round_number'])}' target='_self'>"
        f"Round {x['round_number']}<br><small>{x['correct']}/{x['total']} · {x['pct']}%</small></a>"
        for x in rounds
    )
    st.markdown("##### Rounds in this session")
    st.markdown(f"<div class='rlinks'>{links}</div>", unsafe_allow_html=True)

    st.markdown("##### Results per question")
    questions = db.get_round_questions(rid)
    answers = db.get_round_answers(rid)
    wrong = set(db.get_round_wrong_qcodes(rid))
    default = "Wrong" if wrong else "All"
    shown = st.segmented_control("Show", ["All", "Wrong", "Correct"], default=default, key=f"res_filter_{rid}",
                                 label_visibility="collapsed") or "All"
    rows = []
    for i, q in enumerate(questions, 1):
        state = "wrong" if q["qcode"] in wrong else "correct"
        if shown == "All" or shown.lower() == state:
            rows.append((i, q, state))
    if rows:
        keys = [result_key(rid, q["qcode"]) for _, q, _ in rows]
        left, right = st.columns(2)
        left.button(f"Open all ({len(rows)})", key=f"res_open_{rid}", icon=":material/unfold_more:", width="stretch",
                    on_click=set_results_open, args=(keys, True))
        right.button("Close all", key=f"res_close_{rid}", icon=":material/unfold_less:", width="stretch",
                     on_click=set_results_open, args=(keys, False))
    for i, q, state in rows:
        render_result_question(rid, i, q, answers.get(q["qcode"], {}), state)


def result_key(rid: int, qcode: str) -> str:
    return f"res_{rid}_{qcode}"


def set_results_open(keys: List[str], is_open: bool) -> None:
    for key in keys:
        st.session_state[key] = is_open


@st.fragment
def render_result_question(rid: int, i: int, q: Dict[str, Any], answer: Dict[str, Any], state: str) -> None:
    """One question on the results page. Opening it reruns only this fragment, and the content is sent when it opens."""
    topic = q.get("topic") or ""
    label = f"{STATE_ICON[state]} {i}. {q.get('question_number') or q['qcode']}{' · ' + topic if topic else ''}"
    box = st.expander(label, key=result_key(rid, q["qcode"]), on_change="rerun")
    with box:
        if not box.open:
            st.caption("Loading...")  # an expander without content cannot be opened
            return
        render_question_text(q)
        texts = [(o["key"], str(o["text"])) for o in q.get("options") or []]
        if texts and not any(t.strip().startswith("![") for _, t in texts):
            st.markdown("\n".join(f"- **{key}.** {t}" for key, t in texts))
        render_question_images(q)
        payload = answer.get("answer") or {}
        feedback = answer.get("feedback") or ""
        if not any(_filled(v) for v in payload.values()):
            st.caption("Not answered.")
            # Nothing was filled in, so the stored feedback does not hold the correct answer.
            payload = {"item_answers": {}}
            feedback = evaluate_answer(q, payload).get("feedback", "")
        render_check_details(q, payload, feedback, with_choices=True)
        render_solution(q)


# ---------------------------------------------------------------- round: practice

def render_round_page(db: ExamDB, session: Dict[str, Any], round_row: Dict[str, Any]) -> None:
    if round_row.get("status") == "completed":
        render_round_results(db, session, round_row)
    else:
        render_active_round(db, session, round_row)


def choice_details_html(question: Dict[str, Any], payload: Dict[str, Any]) -> str:
    """Your answer and the correct answer of a multiple choice question, with the option text behind the letter."""
    texts = {str(o["key"]).upper(): str(o["text"]).strip() for o in question.get("options") or []}
    correct = question.get("correct_answer") or {}
    expected = str(correct.get("value") or "").strip().upper()
    if not texts or correct.get("mode") != "answer" or not re.fullmatch(r"[A-F](?:[\s,/]*[A-F])*", expected):
        return ""
    picked = payload.get("selected_options") or [payload.get("selected_option") or payload.get("text_answer") or ""]

    def names(keys: str) -> str:
        found = sorted(set(re.findall(r"[A-F]", keys.upper())))
        return "\n".join(k if texts.get(k, "").startswith("![") or not texts.get(k) else f"{k}. {texts[k]}" for k in found)

    you, right = names(" ".join(picked)), names(expected)
    return details_html([{"ok": you == right, "label": "", "actual": you, "expected": right}])


def _label_key(label: str) -> str:
    return re.sub(r"\W+", " ", label).strip().lower()


def item_choices(question: Dict[str, Any]) -> Dict[str, List[str]]:
    """The values you could pick per part of a dropdown or yes/no question."""
    groups = question.get("dropdown_groups") or {}
    if groups:
        return {label: [str(c) for c in choices] for label, choices in groups.items()}
    return {s.replace(" YES / NO", "").strip(): ["Yes", "No"] for s in question.get("statements") or []}


def render_choice_list(title: str, choices: List[str]) -> None:
    rows = "".join(f"<div class='cd-opt'>{html.escape(c)}</div>" for c in choices)
    st.markdown(f"<div class='cd-opts'><b>{html.escape(title.rstrip(': '))}</b>{rows}</div>", unsafe_allow_html=True)


def render_check_details(
    question: Dict[str, Any], payload: Dict[str, Any], feedback: str, with_choices: bool = False
) -> None:
    choices: Dict[str, List[str]] = {}
    if with_choices:
        choices = item_choices(question)
        if not choices and question.get("available_values"):  # one list shared by all parts
            render_choice_list("Options", [str(v) for v in question["available_values"]])
        shown = {_label_key(it["label"]) for it in parse_feedback(feedback)}
        for label, values in choices.items():
            if _label_key(label) not in shown:
                render_choice_list(label, values)
    details = choice_details_html(question, payload) or check_details_html(feedback, choices)
    if details:
        st.markdown(details, unsafe_allow_html=True)
    elif feedback:
        st.markdown(feedback)


def render_solution(question: Dict[str, Any], with_images: bool = True) -> None:
    """The answer images and the explanation, the same on the question page and on the results page."""
    for img_path in (question.get("images_answer") or []) if with_images else []:
        show_image(img_path, width="stretch")
    if question.get("explanation"):
        with st.container(border=True):
            st.markdown("**Explanation**")
            st.markdown(question["explanation"])


def check_details_html(feedback: str, choices: Optional[Dict[str, List[str]]] = None) -> str:
    """Turn the stored check feedback into one block per item (label, options, your answer, correct answer)."""
    items = parse_feedback(feedback)
    by_label = {_label_key(label): values for label, values in (choices or {}).items()}
    for it in items:
        it["choices"] = by_label.get(_label_key(it["label"]), [])
    return details_html(items) if items else ""


def parse_feedback(feedback: str) -> List[Dict[str, Any]]:
    """The items in the stored check feedback, or nothing when the format is unknown."""
    items: List[Dict[str, Any]] = []
    for raw in (feedback or "").splitlines():
        if not raw.strip():
            continue
        parts = raw.split("\t")
        if len(parts) == 4 and parts[0] in ("✓", "✗"):
            items.append({"ok": parts[0] == "✓", "label": parts[1], "actual": parts[2], "expected": parts[3]})
            continue
        m = re.match(r"^\s+Expected: (.*)$", raw)
        if m and items and not items[-1]["ok"]:  # older format: expected value on its own line
            items[-1]["expected"] = m.group(1)
            continue
        m = re.match(r"^([✓✗]) (.*?):{1,2} (.*)$", raw)
        if m:  # older format: "✓ Label:: value"
            items.append({"ok": m.group(1) == "✓", "label": m.group(2), "actual": m.group(3), "expected": ""})
            continue
        m = re.match(r"^Expected: (.*?)(?: \(any order\))?(?:\. Got: (.*))?$", raw)
        if m:  # multiple choice
            items.append({"ok": False, "label": "", "actual": m.group(2) or "", "expected": m.group(1), "no_actual": m.group(2) is None})
            continue
        return []  # unknown format: caller falls back to plain text
    return items


def details_html(items: List[Dict[str, Any]]) -> str:
    esc = html.escape

    def line(cls: str, key: str, val: str) -> str:
        shown = esc(val).replace("\n", "<br>")
        return f"<div class='cd-line {cls}'><span class='k'>{key}</span><span class='v'>{shown}</span></div>"

    out = []
    for it in items:
        you = it["actual"] if it["actual"] and it["actual"] != "(empty)" else "-"
        head = ""
        if it["label"]:
            head = (f"<div class='cd-label'><span class='cd-mark'>{'✓' if it['ok'] else '✗'}</span>"
                    f"{esc(it['label'].rstrip(': '))}</div>")
        right = it["actual"] if it["ok"] else it["expected"]
        opts = "".join(
            f"<div class='cd-opt{' right' if c == right else ' wrong' if c == it['actual'] else ''}'>{esc(c)}</div>"
            for c in it.get("choices") or []
        )
        if opts:
            head += f"<div class='cd-opts'>{opts}</div>"
        body = "" if it.get("no_actual") else line("you", "Your answer", you)
        if not it["ok"] and it["expected"]:
            body += line("right", "Correct answer", it["expected"])
        out.append(f"<div class='cd-item {'ok' if it['ok'] else 'bad'}'>{head}{body}</div>")
    return f"<div class='cd'>{''.join(out)}</div>"


def render_active_round(db: ExamDB, session: Dict[str, Any], round_row: Dict[str, Any]) -> None:
    round_id = int(round_row["id"])
    qcodes = db.get_round_qcodes(round_id)
    answers = db.get_round_answers(round_id)
    n = len(qcodes)
    if n == 0:
        st.info("This round has no questions.")
        return

    if st.session_state.get("_idx_round_id") != round_id:
        st.session_state["_idx_round_id"] = round_id
        # A link with &q=<position> opens that question, otherwise resume at the first open question.
        q_param = _int_param("q")
        if q_param is not None and 1 <= q_param <= n:
            st.session_state["question_idx"] = q_param - 1
        else:
            first_open = next((i for i, qc in enumerate(qcodes) if answer_state(answers.get(qc, {})) == "open"), 0)
            st.session_state["question_idx"] = first_open

    idx = min(max(int(st.session_state.get("question_idx", 0)), 0), n - 1)
    st.session_state["question_idx"] = idx
    q = db.get_question(qcodes[idx])
    existing_answer = answers.get(q["qcode"], {})

    # Every URL change is a history entry. Adding q right after opening a round made the back button
    # return to the same question forever, so q is only added from the next interaction on.
    just_opened = st.session_state.get("_entered_route") and "q" not in st.query_params
    st.session_state["_url_q"] = None if just_opened else idx + 1

    # Header
    st.markdown(breadcrumb_html(session, int(round_row["round_number"])), unsafe_allow_html=True)
    rtype = ROUND_TYPE_LABELS.get(round_row.get("round_type") or "", "")
    st.markdown(
        f"<div style='font-size:.82rem;opacity:.75;margin-bottom:.3rem'>#{session['id']} {html.escape(session['name'])}"
        f"{' · ' + rtype if rtype else ''}</div>",
        unsafe_allow_html=True,
    )

    stats = db.get_round_stats(round_id, qcodes)
    st.markdown(progress_bar_html(stats, n) + chips_html(stats, n), unsafe_allow_html=True)

    _t_nav = time.perf_counter()
    with st.expander(f"Question overview  ·  {idx + 1} of {n}", icon=":material/grid_view:"):
        f1, f2 = st.columns([3, 2], vertical_alignment="center")
        nav_filter = f1.segmented_control("Show", ["All", "Open", "Wrong", "Answered"], default="All",
                                          key="nav_filter", label_visibility="collapsed")
        next_open = next((i for i in list(range(idx + 1, n)) + list(range(0, idx))
                          if answer_state(answers.get(qcodes[i], {})) == "open"), None)
        if next_open is not None:
            f2.button("Next open question", on_click=_go_to_question, args=(next_open,), width="stretch")
        wanted = {"All": None, "Open": {"open"}, "Wrong": {"wrong"}, "Answered": {"answered", "correct", "wrong"}}[nav_filter or "All"]
        visible = [i for i, qc in enumerate(qcodes) if wanted is None or answer_state(answers.get(qc, {})) in wanted]
        # One markdown block with links instead of hundreds of Streamlit buttons: a link is a URL
        # (?session=<id>&round=<number>&q=<position>), so it can be opened, refreshed and shared.
        links = "".join(
            f"<a class='{'cur' if i == idx else ''}' href='{href(session=session['id'], round=round_row['round_number'], q=i + 1)}' target='_self'>"
            f"{STATE_ICON[answer_state(answers.get(qcodes[i], {}))]} {i + 1}</a>"
            for i in visible
        )
        st.markdown(f"<div class='navlinks'>{links or 'Nothing here.'}</div>", unsafe_allow_html=True)

    if os.environ.get("EXAM_TIMING"):
        print(f"[timing] render.nav_overview {(time.perf_counter() - _t_nav) * 1000:.1f}ms", flush=True)
    # Question
    with timed("render.question_display"):
        with st.container(key="qcard"):
            render_question_display(q, idx, n, answer_state(existing_answer))

    st.markdown("<div id='your-answer'></div>", unsafe_allow_html=True)
    shuffle_seed = f"{round_id}_{q['qcode']}" if session.get("shuffle_options") else None
    with timed("render.answer_editor"), st.container(key="answers"):
        answer_payload = render_answer_editor(
            q, existing_answer, key_prefix=f"r{round_id}_{q['qcode']}", shuffle_seed=shuffle_seed
        )

    # Autosave: every change is stored right away, so nothing is lost when you move on or close the app.
    stored_payload = (existing_answer or {}).get("answer") or {}
    has_value = any(_filled(v) for v in answer_payload.values())
    if _normalized(answer_payload) != _normalized(stored_payload) and (has_value or existing_answer):
        db.upsert_answer(round_id=round_id, qcode=q["qcode"], answer_payload=answer_payload,
                         is_checked=False, is_correct=None, feedback="")
        existing_answer = db.get_answer(round_id, q["qcode"]) or {}

    # Result after checking
    if existing_answer and existing_answer.get("is_checked"):
        if existing_answer.get("is_correct"):
            st.markdown("<div class='result ok'>✓ Correct</div>", unsafe_allow_html=True)
        else:
            st.markdown("<div class='result bad'>✕ Not correct</div>", unsafe_allow_html=True)
        if existing_answer.get("feedback"):
            with st.expander("Check details", expanded=not existing_answer.get("is_correct")):
                render_check_details(q, existing_answer.get("answer") or {}, existing_answer["feedback"])
        render_solution(q)

    # Sticky action bar
    with st.container(key="actionbar"):
        c_prev, c_check, c_next, c_submit = st.columns([1, 1.3, 1, 1])
        c_prev.button("Prev", icon=":material/chevron_left:", width="stretch",
                      on_click=_go_to_question, args=((idx - 1) % n,))
        if c_check.button("Check", icon=":material/check:", width="stretch", type="primary",
                          disabled=not has_value):
            result = evaluate_answer(q, answer_payload)
            db.upsert_answer(round_id=round_id, qcode=q["qcode"], answer_payload=answer_payload, is_checked=True,
                             is_correct=bool(result["is_correct"]), feedback=result.get("feedback", ""))
            st.rerun()
        c_next.button("Next", icon=":material/chevron_right:", width="stretch",
                      on_click=_go_to_question, args=((idx + 1) % n,))
        with c_submit.popover("Finish", icon=":material/flag:", width="stretch"):
            st.markdown(f"**Finish round {round_row['round_number']}?**")
            st.caption(f"{stats['open']} question(s) still open count as wrong. Wrong answers go to a new round.")
            if st.button("Finish and score", type="primary", width="stretch", key="submit_round"):
                submit_and_check_round(db, session, round_row, db.get_round_questions(round_id))
                st.rerun()


# ---------------------------------------------------------------- main

@st.cache_resource
def get_db(path: str) -> ExamDB:
    """Create and migrate the database once per process, not on every rerun."""
    return ExamDB(path)


def main() -> None:
    with timed("script.total"):
        _main()


def _main() -> None:
    st.set_page_config(page_title=APP_TITLE, page_icon="🧠", layout="centered", initial_sidebar_state="collapsed")
    st.markdown(CSS, unsafe_allow_html=True)

    db = get_db(str(DB_PATH))
    data_root = str(DEFAULT_DATA_ROOT)
    exam_slug = DEFAULT_EXAM_SLUG
    silver_path = DEFAULT_DATA_ROOT / "silver" / f"{exam_slug}_questions.json"
    source_ref = str(silver_path)

    file_mtime = _silver_mtime(str(silver_path))
    cache_key = (data_root, exam_slug, file_mtime)
    if st.session_state.get("_questions_cache_key") != cache_key:
        ready, msg = load_questions_if_needed(db, data_root, exam_slug)
        st.session_state["_questions_cache_key"] = cache_key
        st.session_state["_questions_ready"] = ready
        st.session_state["_questions_msg"] = msg
    else:
        ready = st.session_state["_questions_ready"]
        msg = st.session_state["_questions_msg"]

    if not ready:
        st.error(msg)
        st.stop()

    warm_image_cache(data_root)

    session, round_row = resolve_route(db)
    route = (session and session["id"], round_row and round_row["id"])
    st.session_state["_entered_route"] = st.session_state.get("_shown_route") != route
    st.session_state["_shown_route"] = route
    st.session_state["_today"] = date.today().isoformat()
    st.session_state["_url_q"] = None

    # Streamlit does not rerun on the browser's back button, so reload the page to apply the URL it went back to.
    components.html(
        "<script>const w=window.parent;if(!w.__examPop){w.__examPop=true;"
        "w.addEventListener('popstate',()=>w.location.reload());}</script>",
        height=0,
    )

    if session and round_row:
        render_round_page(db, session, round_row)
    elif session:
        render_session_page(db, session)
    else:
        render_home(db, exam_slug, source_ref)

    sync_url(session, round_row, st.session_state.get("_url_q"))


if __name__ == "__main__":
    main()
