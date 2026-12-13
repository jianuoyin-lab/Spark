"""续火花命令行入口。"""
from __future__ import annotations

import argparse
import io
import json
import os
from datetime import datetime
from pathlib import Path

from mooner.models import SparkContact, SparkMessageTemplate, SparkStatus
from mooner.spark import NATIVE_SPARK_EMOJI, SPARK_CONTACT_LIMIT, SparkRepository, build_message_map, chrome_available, spark_worker_main


def data_root() -> Path:
    isolated = os.environ.get("SPARK_DATA_ROOT") or os.environ.get("SPARK_STANDALONE_ROOT")
    if isolated:
        return Path(isolated).expanduser().resolve()
    local = Path(os.environ.get("LOCALAPPDATA") or (Path.home() / "AppData" / "Local"))
    return local / "Spark"


class _EventSink(io.StringIO):
    def __init__(self, on_event=None):
        super().__init__()
        self._on_event = on_event
        self._buf = ""

    def write(self, s: str) -> int:
        written = super().write(s)
        if self._on_event is not None:
            self._buf += s
            while "\n" in self._buf:
                line, self._buf = self._buf.split("\n", 1)
                if line.strip():
                    self._on_event(json.loads(line))
        return written


def _record_send_failure(path: Path, event: dict) -> None:
    kind = event.get("event")
    if kind == "retry_pending" or (kind == "contact_result" and event.get("status") == "failed"):
        reason = event.get("error")
    elif kind in {"error", "login_required", "rate_limited"}:
        reason = event.get("message")
    else:
        return
    # Playwright may attach an action trace. Keep the error summary only.
    lines = str(reason or "原因未知").strip().splitlines()
    entry = {
        "time": datetime.now().astimezone().isoformat(timespec="seconds"),
        "event": kind,
        "friend": str(event.get("display_name") or "")[:80],
        "reason": (lines[0] if lines else "原因未知")[:500],
    }
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a", encoding="utf-8") as file:
            file.write(json.dumps(entry, ensure_ascii=False) + "\n")
    except OSError:
        # Diagnostics should not interrupt sending or result reporting.
        pass


def _worker(action: str, profile: Path, items: list[dict] | None = None, on_event=None, *, cancelled=None) -> tuple[int, list[dict]]:
    request = {"action": action}
    if items is not None:
        request["items"] = items
    source = io.StringIO(json.dumps(request, ensure_ascii=True) + "\n")
    def report(event: dict) -> None:
        if action == "send":
            _record_send_failure(profile.parent / "send-failures.jsonl", event)
        if on_event is not None:
            on_event(event)

    sink = _EventSink(report)
    code = spark_worker_main(profile, source, sink, cancelled=cancelled)
    events = [json.loads(line) for line in sink.getvalue().splitlines() if line.strip()]
    return code, events


def _report(events: list[dict]) -> None:
    successes = 0
    failures = []
    for event in events:
        name = event.get("event")
        if name == "contacts":
            print(f"读取到 {len(event.get('contacts') or [])} 位联系人。")
        elif name == "contact_result":
            if event.get("status") == "success":
                successes += 1
            else:
                detail = str(event.get("error") or "未返回原因").strip()
                failures.append(f"{event.get('display_name') or '联系人'}（{detail[:160]}）")
        elif name in {"error", "login_required", "rate_limited", "login_ready", "cancelled"}:
            print(str(event.get("message") or name))
    if successes or failures:
        print(f"结果：成功 {successes} 位，失败 {len(failures)} 位。")
        for failure in failures:
            print(f"  失败：{failure}")


def _contact_rows(raw: list[dict]) -> list[SparkContact]:
    rows = []
    for item in raw:
        key = str(item.get("conversation_key") or "").strip()
        name = str(item.get("display_name") or "").strip()
        if key and name:
            rows.append(SparkContact(key, name, streak_days=max(0, int(item.get("streak_days") or 0))))
    return rows


def _show_plan(contacts: list[SparkContact], path: Path) -> None:
    chosen = [item for item in contacts if item.selected]
    if not chosen:
        print(f"\n待续名单为空；本地有 {len(contacts)} 位联系人。选 2 查看/编辑。")
        return
    sent_keys = SparkRepository(path).sent_today_keys() if path.exists() else set()
    done = sum(item.conversation_key in sent_keys for item in chosen)
    print(f"\n待续 {len(chosen)} 位，今天已成功 {done} 位，待处理 {len(chosen) - done} 位。选 2 查看名单。")


def _choose(contacts: list[SparkContact], answer: str) -> list[SparkContact]:
    parts = [part.strip() for part in answer.split(",")]
    if not parts or len(parts) > SPARK_CONTACT_LIMIT or any(not part.isdecimal() for part in parts):
        return []
    indices = [int(part) for part in parts]
    if len(indices) != len(set(indices)) or any(index < 1 or index > len(contacts) for index in indices):
        return []
    return [contacts[index - 1] for index in indices]


def _edit_plan(contacts: list[SparkContact], path: Path) -> None:
    if not contacts:
        print("没有本地联系人。选 3 更新状态，或选 4 登录。")
        return
    while True:
        print("\n联系人名单（[x] 表示待续）：")
        for index, item in enumerate(contacts, 1):
            print(f"  {index}. {'[x]' if item.selected else '[ ]'} {item.display_name}  连续 {item.streak_days} 天")
        answer = input("输入编号切换（如 1,3）；a 全选；n 清空；回车返回：").strip().lower()
        if not answer or answer == "q":
            return
        if answer in {"a", "n"}:
            for item in contacts:
                item.selected = answer == "a"
        else:
            action = answer[0] if answer[0] in "+-" else "toggle"
            chosen = _choose(contacts, answer[1:] if action != "toggle" else answer)
            if not chosen:
                print("编号无效，名单未更改。")
                continue
            for item in chosen:
                item.selected = not item.selected if action == "toggle" else action == "+"
        SparkRepository(path).save_contacts(contacts)


def _send_menu(contacts: list[SparkContact], profile: Path, repository: SparkRepository) -> None:
    if not contacts:
        print("请先手动刷新联系人。")
        return
    pending = [item for item in contacts if not repository.sent_today(item.conversation_key)]
    if not pending:
        print("名单中的好友今天都已续火花。")
        return
    if len(pending) != len(contacts):
        print(f"已跳过今天成功的 {len(contacts) - len(pending)} 位好友。")
    message, emoji = "", NATIVE_SPARK_EMOJI
    while True:
        templates = [SparkMessageTemplate("manual", message)] if message else []
        try:
            items = build_message_map(pending, templates, native_emoji=emoji)
        except ValueError as exc:
            print(f"已取消：{exc}")
            return
        print("\n发送预览：")
        for item in items:
            print(f"  {item['display_name']} ← {item['message'] or item['native_emoji']}")
        answer = input(f"发送给以上 {len(items)} 位？[y/N]（t 自填文字）：").strip().lower()
        if answer == "t":
            message = input("输入文字：").strip()
            if not message or len(message) > 500:
                print("已取消：文字为空或超过 500 字。")
                return
            emoji = ""
            continue
        if answer != "y":
            print("已取消，未发消息。")
            return
        break
    code, events = _worker("send", profile, items)
    _report(events)
    for event in events:
        if event.get("event") == "contact_result" and event.get("status") == "success":
            repository.record_result(str(event.get("conversation_key") or ""),
                                     str(event.get("display_name") or ""), SparkStatus.SUCCESS)
    failed = any(event.get("event") == "contact_result" and event.get("status") != "success" for event in events)
    if code != 0 or failed:
        print("还有未成功的好友；选 1 可重试。")


def _refresh_contacts(contacts: list[SparkContact], profile: Path, path: Path) -> list[SparkContact] | None:
    code, events = _worker("scan", profile)
    _report(events)
    if code != 0:
        return None
    raw = next((event.get("contacts") for event in events if event.get("event") == "contacts"), None)
    if raw is None:
        print("未取得联系人列表。")
        return None
    scanned = _contact_rows(raw)
    if not scanned:
        print("未读取到联系人，名单保持原样。")
        return []
    selected_keys = {item.conversation_key for item in contacts if item.selected}
    for item in scanned:
        item.selected = item.conversation_key in selected_keys
    SparkRepository(path).save_contacts(scanned)
    return scanned


def menu() -> int:
    root = data_root()
    path = root / "spark.sqlite3"
    contacts = SparkRepository(path).contacts() if path.exists() else []
    print("续火花")
    if not chrome_available():
        print("未找到 Chrome；登录和续火花需要安装 Chrome。")
    while True:
        _show_plan(contacts, path)
        print("1 允许续火花  2 查看/编辑列表  3 更新状态  4 手动登录  0 退出")
        choice = input("选择（回车查看名单）：").strip().lower()
        if choice == "0" or choice == "q":
            return 0
        if choice == "4":
            code, events = _worker("login", root / "chrome-profile")
            _report(events)
            print("登录流程结束。" if code == 0 else "登录流程未完成。")
        elif choice == "3":
            refreshed = _refresh_contacts(contacts, root / "chrome-profile", path)
            if refreshed:
                contacts = refreshed
        elif choice == "1":
            if not any(item.selected for item in contacts):
                print("待续名单为空，未发送。")
            else:
                chosen = [item for item in contacts if item.selected]
                _send_menu(chosen, root / "chrome-profile", SparkRepository(path))
        elif choice == "2" or not choice:
            _edit_plan(contacts, path)
        else:
            print("无效选择。")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="续火花命令行入口")
    parser.add_argument("--preview", action="store_true", help="只检查入口，不打开账号或创建数据")
    parser.add_argument("--dry-run", action="store_true", help="演示预览，不打开账号或发送")
    parser.add_argument("--self-check", action="store_true", help="离线检查打包依赖，不打开账号")
    args = parser.parse_args(argv)
    if args.self_check:
        from playwright.sync_api import sync_playwright  # noqa: F401
        from playwright._impl._driver import compute_driver_executable
        from PySide6.QtCore import QLockFile  # noqa: F401
        driver, _ = compute_driver_executable()
        if not Path(driver).is_file():
            print("Playwright driver 缺失。")
            return 3
        print("依赖检查通过；未访问账号。")
        return 0
    if args.preview:
        print("续火花：预览模式；未访问账号、未发送、未创建数据。")
        return 0
    if args.dry_run:
        demo = [SparkContact("demo-only", "演示联系人", streak_days=3, selected=True)]
        print("演示预览：", build_message_map(demo, [], native_emoji=NATIVE_SPARK_EMOJI)[0]["display_name"])
        print("dry-run；未访问账号、未发送、未创建数据。")
        return 0
    try:
        return menu()
    except (KeyboardInterrupt, EOFError):
        print("\n已退出，未开始新操作。")
        return 0


if __name__ == "__main__":
    raise SystemExit(main())
