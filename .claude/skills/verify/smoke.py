"""equipment-inspection の動作確認（verify スキルの自動部分）

アプリの写しを一時フォルダに作り、空いているポートで起動して、主な操作を通す。
本番のフォルダ・設定・記録には触れない（前後で変わっていないことも確かめる）。

使い方（アプリのフォルダで）:
    .venv\\Scripts\\python.exe .claude\\skills\\verify\\smoke.py
終了コード: 全部通れば 0、1つでも失敗すれば 1
"""
import hashlib
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from datetime import date
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8")

ROOT = Path(__file__).resolve().parents[3]
FAILS = []


def check(name, ok, detail=""):
    print(("OK   " if ok else "NG   ") + name + (f"  ({detail})" if detail and not ok else ""))
    if not ok:
        FAILS.append(name)


def find_python():
    for base in [ROOT, *ROOT.parents]:
        p = base / ".venv" / "Scripts" / "python.exe"
        if p.exists():
            return p
    return Path(sys.executable)


def production_dir():
    # worktree の中で動かしたときは、本体のフォルダが本番
    parts = ROOT.parts
    if ".claude" in parts and "worktrees" in parts:
        return Path(*parts[:parts.index(".claude")])
    return ROOT


def fingerprint(base: Path):
    """本番の設定・記録・キーの中身の指紋（確認の前後で比べる）"""
    h = hashlib.sha1()
    for name in ("config.json", "admin_key.txt"):
        p = base / name
        h.update(name.encode() + (p.read_bytes() if p.exists() else b"-"))
    results = base / "results"
    if results.exists():
        for p in sorted(results.rglob("*")):
            if p.is_file():
                h.update(str(p.relative_to(results)).encode() + p.read_bytes())
    return h.hexdigest()


def copy_app(dst: Path):
    names = subprocess.run(["git", "-C", str(ROOT), "ls-files", "-z"],
                           capture_output=True, check=True).stdout.decode("utf-8").split("\0")
    for n in filter(None, names):
        src = ROOT / n
        if src.is_file():
            (dst / n).parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src, dst / n)


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def call(port, path, method="GET", body=None, headers=None):
    req = urllib.request.Request(f"http://127.0.0.1:{port}{path}", method=method,
                                 data=None if body is None else json.dumps(body).encode("utf-8"),
                                 headers={"Content-Type": "application/json", **(headers or {})})
    try:
        with urllib.request.urlopen(req, timeout=60) as r:
            return r.status, r.read()
    except urllib.error.HTTPError as e:
        return e.code, e.read()


def main():
    prod = production_dir()
    before = fingerprint(prod)
    work = Path(tempfile.mkdtemp(prefix="ei_verify_"))
    app_dir = work / "app"
    copy_app(app_dir)
    port = free_port()
    (app_dir / "config.json").write_text(json.dumps({
        "save_directory": str(work / "results"),
        "server": {"host": "127.0.0.1", "port": port},
        "signage": {"folder_path": str(work / "signage")},
        "document_categories": {"button_count": 1,
                                "categories": [{"label": "資料", "folder": str(work / "docs")}]},
    }, ensure_ascii=False), encoding="utf-8")
    (work / "docs").mkdir()
    (work / "signage").mkdir()

    proc = subprocess.Popen([str(find_python()), "app.py"], cwd=app_dir,
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                            stdin=subprocess.DEVNULL)
    try:
        version = None
        for _ in range(60):
            try:
                st, b = call(port, "/api/health")
                if st == 200:
                    version = json.loads(b).get("version")
                    break
            except OSError:
                pass
            time.sleep(0.5)
        app_src = (app_dir / "app.py").read_text(encoding="utf-8")
        check("起動して /api/health が版を返す", version is not None and f'APP_VERSION = "{version}"' in app_src,
              f"version={version}")
        if version is None:
            return

        for page in ("/", "/inspection", "/documents", "/webview", "/signage.html"):
            st, _ = call(port, page)
            check(f"画面 {page} が開く", st == 200, f"status={st}")

        today = date.today()
        rec = {"inspection_type": "月例", "inspection_date": today.isoformat(),
               "category_major": "天井クレーン", "category_minor": "天井クレーン1号機",
               "inspector_name": "確認用", "department": "", "general_remark": "",
               "display_year": today.year, "display_month": today.month,
               "results": [{"equipment_name": "天井クレーン", "inspection_item": "確認用の項目",
                            "result": "✓", "remark": ""}]}
        st, b = call(port, "/api/results", "POST", rec)
        saved = list((work / "results").rglob("inspection_monthly_*.json"))
        check("点検を保存できる（一時フォルダに保存される）", st == 200 and len(saved) == 1, f"status={st} {b[:120]!r}")

        st, _ = call(port, "/api/results", "POST", rec)
        check("同じ内容の送り直しは成功になる", st == 200, f"status={st}")

        changed = json.loads(json.dumps(rec))
        changed["results"][0]["result"] = "×"
        st, _ = call(port, "/api/results", "POST", changed)
        check("保存済みの点検は上書きできない（サーバーPCからでも409）", st == 409, f"status={st}")
        content = json.loads(saved[0].read_text(encoding="utf-8")) if saved else []
        check("上書きを断ったあと、記録は最初の内容のまま",
              len(content) == 1 and content[0]["results"][0]["result"] == "✓")

        bad = dict(rec, results="こわれた記録")
        st, _ = call(port, "/api/results", "POST", bad)
        check("形の壊れた記録は断る（400）", st == 400, f"status={st}")

        st, _ = call(port, "/api/results", "POST", dict(rec, inspection_date="2000-01-01"),
                     {"Origin": "http://example.invalid"})
        check("別のサイトからの書き込みは断る（403）", st == 403, f"status={st}")

        st, b = call(port, "/api/config")
        full = json.loads(b) if st == 200 else {}
        check("サーバーPCからは設定がすべて見える", "save_directory" in full and not full.get("restricted"))

        other = {"Host": f"other-terminal.invalid:{port}"}
        st, b = call(port, "/api/config", headers=other)
        pub = json.loads(b) if st == 200 else {}
        hidden = (pub.get("restricted") is True and "save_directory" not in pub and "server" not in pub
                  and "folder_path" not in pub.get("signage", {}) and str(work) not in b.decode("utf-8"))
        check("ほかの端末にはフォルダの場所を返さない", st == 200 and hidden, b[:200].decode("utf-8", "replace"))

        key = (app_dir / "admin_key.txt").read_text(encoding="utf-8").strip()
        st, b = call(port, "/api/config", headers={**other, "X-Admin-Key": key})
        check("管理者キーを入れればフォルダの場所が見える",
              st == 200 and "save_directory" in json.loads(b or b"{}"))
        st, _ = call(port, "/api/config", "POST", {"cycle_start_day": 24}, headers=other)
        check("ほかの端末からはキーなしで設定を変えられない（401）", st == 401, f"status={st}")

        st, b = call(port, f"/api/pdf?display_year={today.year}&display_month={today.month}")
        check("月次PDFを作れる", st == 200 and b[:5] == b"%PDF-", f"status={st}")
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            proc.kill()
        check("本番の設定・記録・管理者キーが変わっていない", fingerprint(prod) == before)
        print(f"（一時フォルダ: {work}）")

    print("結果:", "すべて合格" if not FAILS else f"{len(FAILS)}件 不合格")


if __name__ == "__main__":
    main()
    sys.exit(1 if FAILS else 0)
