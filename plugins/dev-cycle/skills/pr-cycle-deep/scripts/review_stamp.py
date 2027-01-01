"""將 R1 raw 綁定到模型實際使用的輸入快照。"""

import fcntl
import hashlib
import json
import os
import shutil
import sys
from pathlib import Path

INPUTS = ("diff.patch", "prompt-r1.md")


def digest(path: Path) -> str:
    result = hashlib.sha256()
    with path.open("rb") as source:
        for block in iter(lambda: source.read(65536), b""):
            result.update(block)
    return result.hexdigest()


def snapshot(folder: Path) -> None:
    for name in INPUTS:
        shutil.copyfile(folder.parent / name, folder / name)
    hashes = {name: digest(folder / name) for name in INPUTS}
    (folder / "inputs.json").write_text(json.dumps(hashes), encoding="utf-8")


def publish(raw: Path) -> None:
    folder = raw.parent
    review = folder.parent
    hashes = json.loads((folder / "inputs.json").read_text(encoding="utf-8"))
    hashes[raw.name] = digest(raw)
    stamp = folder / f"{raw.name}.stamp"
    # 同時完成的兩輪不能交錯發佈 raw 和戳記。只鎖住兩次 rename 之間的短區間。
    descriptor = os.open(review, os.O_RDONLY)
    try:
        fcntl.flock(descriptor, fcntl.LOCK_EX)
        published = review / raw.name
        published_stamp = review / stamp.name
        # 若另一輪剛完成，保留其 raw 供戳記發佈失敗時復原。
        previous = folder / "previous-raw"
        if published.is_file():
            os.link(published, previous)
        raw.replace(published)
        try:
            stamp.write_text(json.dumps(hashes), encoding="utf-8")
            stamp.replace(published_stamp)
        except OSError:
            # 仍持有發佈鎖，將本次 raw 交回 EXIT trap 存成 .failed。
            published.replace(raw)
            if previous.exists():
                previous.replace(published)
            raise
    finally:
        os.close(descriptor)


def verify(raw: Path) -> None:
    review = raw.parent.parent
    # 萃取只讀已驗證的私有副本，避免檢查後正式檔被另一輪替換。
    shutil.copyfile(review / raw.name, raw)
    hashes = {name: digest(review / name) for name in INPUTS}
    hashes[raw.name] = digest(raw)
    stamp = review / f"{raw.name}.stamp"
    if json.loads(stamp.read_text(encoding="utf-8")) != hashes:
        raise ValueError("戳記與輸入或 raw 不符")


if __name__ == "__main__":
    try:
        {"snapshot": snapshot, "publish": publish, "verify": verify}[sys.argv[1]](Path(sys.argv[2]))
    except (OSError, ValueError) as error:
        sys.exit(f"[FAIL] R1 快照或戳記處理失敗（{error}），請重跑 Stage 1")
