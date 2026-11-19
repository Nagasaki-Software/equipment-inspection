"""古い版のフォルダから、点検記録・設定などを、新しい版のフォルダへ写す（データ引き継ぎ.bat から呼ぶ）。

古いフォルダの中身は変えない（読むだけ）。
標準ライブラリだけで動く（初回セットアップの前でも使えるように）。
"""
import json
import shutil
import sys
import urllib.request
from datetime import datetime
from pathlib import Path

APP_TITLE = "設備点検システム"
DEFAULT_PORT = 5000
SAMPLE_DIR = "見本データ"
# 古いフォルダがこのアプリか見分けるもの（全部あること）
APP_MARKERS = ["app.py", "forms_layout.py", "data/equipment_master.csv"]
# 新しいフォルダで先に起動して作られていたら、上書きしてよいか聞くもの
NEW_RECORDS = ["config.json", "results", "forms"]
# いつも写すもの（無ければ飛ばす）。.venv・logs・.browser・__pycache__ は写さない
FIXED = ["config.json", "admin_key.txt", "data", "results", "forms", "signage_pdfs", "backups"]


class MigrateError(Exception):
    pass


def _load_config(folder):
    try:
        cfg = json.loads((Path(folder) / "config.json").read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return {}
    return cfg if isinstance(cfg, dict) else {}


def app_is_running(folder):
    """そのフォルダの config.json のポート（無ければ 5000）で、このアプリが返事をするか。"""
    port = DEFAULT_PORT
    server = _load_config(folder).get("server")
    if isinstance(server, dict) and str(server.get("port", "")).isdigit():
        port = int(server["port"])
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/health", timeout=2) as r:
            data = json.loads(r.read().decode("utf-8"))
            return isinstance(data, dict) and data.get("status") == "ok" and "version" in data
    except (OSError, ValueError):
        return False


def config_paths(old):
    """古い config.json に書かれた、記録・様式・サイネージ・文書のフォルダの場所の一覧。"""
    cfg = _load_config(old)
    out = [cfg.get("save_directory"), cfg.get("forms_directory")]
    signage = cfg.get("signage")
    if isinstance(signage, dict):
        out.append(signage.get("folder_path"))
    docs = cfg.get("document_categories")
    if isinstance(docs, dict) and isinstance(docs.get("categories"), list):
        out += [c.get("folder") for c in docs["categories"] if isinstance(c, dict)]
    return [p.strip() for p in out if isinstance(p, str) and p.strip()]


def _copy(src, dst):
    if src.is_dir():
        shutil.copytree(src, dst, dirs_exist_ok=True)
    else:
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src, dst)


def _count(path):
    return sum(1 for p in path.rglob("*") if p.is_file()) if path.is_dir() else 1


def _has_records(path):
    return path.is_file() or (path.is_dir() and any(p.is_file() for p in path.rglob("*")))


def migrate(old, new, overwrite=False, is_running=app_is_running):
    """写した内容を、画面に出す行のリストで返す。写せないときは MigrateError（何も写さない）。"""
    old, new = Path(old), Path(new)
    if not old.is_dir():
        raise MigrateError(f"古いフォルダが見つかりません: {old}")
    if old.resolve() == new.resolve():
        raise MigrateError("古いフォルダに、この新しいフォルダが指定されています。古い版のフォルダを指定してください")
    if not all((old / m).exists() for m in APP_MARKERS):
        raise MigrateError(f"設備点検システムのフォルダではないようです（{'・'.join(APP_MARKERS)} がありません）: {old}")
    if is_running(old):
        raise MigrateError("アプリが動いています。黒い窓を閉じるか Ctrl + C を押して止めてから、もう一度実行してください")
    existing = [rel for rel in NEW_RECORDS if _has_records(new / rel)]
    if existing and not overwrite:
        raise MigrateError(f"新しいフォルダには、すでに記録や設定があります（{'・'.join(existing)}）。新しいフォルダで一度起動したためです")

    report = []

    # 新しいフォルダの記録・設定を上書きするときは、消さずに見本データへ移しておく
    if existing:
        keep = new / SAMPLE_DIR / f"上書き前_{datetime.now().strftime('%Y%m%d_%H%M%S')}"
        keep.mkdir(parents=True, exist_ok=True)
        for rel in existing:
            shutil.move(str(new / rel), str(keep / rel))
        report.append(f"新しいフォルダの {'・'.join(existing)} は {keep.relative_to(new)} へ移しました")

    # 写すものを決める（設定で変えたフォルダも。アプリの外の場所は写さない）
    targets, seen = [], set()
    old_root = old.resolve()
    for rel in FIXED + config_paths(old):
        p = Path(rel)
        if p.is_absolute() or p.drive or str(rel).startswith(("\\\\", "//")):
            report.append(f"そのまま使います（写しません）: {rel}")
            if p.is_absolute() and (p.resolve() == old_root or old_root in p.resolve().parents):
                report.append("  ↑ 古いフォルダの中を指しています。古いフォルダの名前を変える前に、設定画面でこの場所を直してください")
            continue
        src = (old / p).resolve()
        if src != old_root and old_root not in src.parents:
            report.append(f"アプリのフォルダの外なので写しません: {rel}")
            continue
        key = src.relative_to(old_root)
        if key in seen or any(s in key.parents for s in seen):
            continue
        seen.add(key)
        targets.append(key)

    for key in targets:
        src = old_root / key
        if not src.exists():
            continue
        _copy(src, new / key)
        n = _count(src)
        report.append(f"写しました: {key}" + (f"（ファイル {n} 個）" if src.is_dir() else ""))
    return report


def main(argv):
    new = Path(__file__).resolve().parent
    print("============================================")
    print(f" {APP_TITLE} データ引き継ぎ")
    print("============================================")
    print(f"新しい版のフォルダ: {new}")
    print()
    raw = argv[1] if len(argv) > 1 else input("古い版のフォルダの場所を入れて Enter を押してください（フォルダをこの窓へドラッグしても入ります）\n> ")
    old = Path(raw.strip().strip('"'))
    overwrite = False
    while True:
        try:
            report = migrate(old, new, overwrite=overwrite)
            break
        except MigrateError as e:
            print()
            print("[止めました] " + str(e))
            if "すでに記録" in str(e) and not overwrite:
                ans = input("古いフォルダの内容で上書きしますか？（新しいフォルダの記録や設定は「見本データ」に残します） y / n > ")
                if ans.strip().lower() == "y":
                    overwrite = True
                    continue
            print("何も写していません。")
            return 1
    print()
    for line in report:
        print("  " + line)
    print()
    print("引き継ぎが終わりました。古いフォルダはそのまま残っています。")
    print("次に「初回セットアップ.bat」、そのあと「起動.bat」を実行してください。")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
