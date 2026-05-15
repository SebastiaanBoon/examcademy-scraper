"""
Switch to a different exam — or refresh the current one.

Usage:
    python switch_exam.py az-305
    python switch_exam.py az-305   # same exam → still wipes and refreshes

Always deletes brons/ and silver/ so no stale images or JSON bleed through.
"""
import json
import re
import shutil
import sys
from pathlib import Path

CONFIG_PATH = Path("config.json")


def main():
    if len(sys.argv) != 2:
        print("Usage: python switch_exam.py <exam-code>  (e.g. az-305)")
        sys.exit(1)

    raw = sys.argv[1].strip().lower()
    exam_code = re.sub(r"[^a-z0-9-]+", "-", raw).strip("-")
    if not exam_code:
        print(f"Invalid exam code: {sys.argv[1]!r}")
        sys.exit(1)

    cfg = json.loads(CONFIG_PATH.read_text(encoding="utf-8")) if CONFIG_PATH.exists() else {}
    old_code = cfg.get("exam_code", "")
    cfg["exam_code"] = exam_code
    CONFIG_PATH.write_text(json.dumps(cfg, indent=2), encoding="utf-8")

    if old_code == exam_code:
        print(f"config.json: {exam_code!r} (same exam, refreshing)")
    else:
        print(f"config.json: {old_code!r} -> {exam_code!r}")

    for folder in ("brons", "silver"):
        p = Path(folder)
        if p.exists():
            shutil.rmtree(p)
        p.mkdir()
        print(f"Cleared {folder}/")

    print("\nNext steps:")
    print("  python scraper.py")
    print("  python pipeline.py")
    print("  /analyze-exam-images   (in Claude Code)")
    print("  python preload_db.py")
    print('  cd "Practice Exam" && streamlit run app.py')


if __name__ == "__main__":
    main()
