"""抖音续火花的本地配置、Chrome 自动化和子进程协议。"""

from __future__ import annotations

import json
import os
import random
import re
import shutil
import sqlite3
import sys
import threading
import time
from collections import deque
from contextlib import contextmanager
from dataclasses import asdict
from datetime import date, datetime
from pathlib import Path
from typing import TextIO

from .models import SparkContact, SparkMessageTemplate, SparkStatus
from .worker_protocol import decode_command, emit_event, is_cancel


RISK_PHRASES = ("操作频繁", "安全验证", "验证码", "账号存在风险", "请完成验证")
LOGIN_PROMPT_PHRASES = (
    "登录后免费畅享高清视频",
    "扫码登录",
    "验证码登录",
    "密码登录",
    "请输入手机号",
)
CHAT_TEXT_HINTS = ("消息", "私信", "聊天")
CHAT_SHELL_SELECTORS = (
    "div[class*='conversationConversationListwrapper']",
    "div[class*='ConversationListwrapper']",
    "[data-e2e='conversation-item']",
    "[data-e2e='msg-input']",
    "[data-slate-editor='true'][contenteditable='true']",
    "a[href*='/chat']",
    "[data-e2e*='chat']",
    "[data-testid*='chat']",
    "textarea[placeholder*='消息']",
    "[contenteditable='true'][role='textbox']",
)
CHAT_URL = "https://www.douyin.com/chat"
SPARK_CONTACT_LIMIT = 25
NATIVE_SPARK_EMOJI = "续火花"
CONVERSATION_ITEM_SELECTOR = "[data-e2e='conversation-item']"
CONVERSATION_LIST_SELECTORS = (
    "div[class*='conversationConversationListwrapper']",
    "div[class*='ConversationListwrapper']",
)
ACTIVE_CONVERSATION_SELECTOR = "[data-e2e='conversation-item'][class*='curConversation']"
CHAT_HEADER_TITLE_SELECTORS = (
    "div[class$='RightPanelHeadertitle']",
    "[data-e2e='chat-title']",
    "header h1",
    "header h2",
    "header h3",
)

# 抖音聊天页没有可复用的会话 URL。当前页面把稳定的对端标识放在
# conversation-item 对应的 React props 中；只读取标识、标题和火花天数，
# 不读取聊天正文。取不到可靠标识的系统项会被跳过。
CONVERSATION_PAYLOAD_SCRIPT = r"""
element => {
    const fiberKey = Object.keys(element).find(key => key.startsWith('__reactFiber$'));
    let fiber = fiberKey ? element[fiberKey] : null;
    let conversation = null;
    for (let depth = 0; fiber && depth < 24; depth += 1, fiber = fiber.return) {
        const candidate = fiber.memoizedProps && fiber.memoizedProps.conversation;
        if (candidate && (candidate.toParticipantSecUserId || candidate._toParticipantSecUserId)) {
            conversation = candidate;
            break;
        }
    }
    const key = String(
        (conversation && (conversation.toParticipantSecUserId || conversation._toParticipantSecUserId)) || ''
    ).trim();
    const titleNode = element.querySelector("div[class$='ConversationItemtitle']");
    const streakNode = element.querySelector("div[class*='StreakstreakContainer']");
    const title = String(titleNode ? titleNode.innerText : '').trim();
    const streakText = String(streakNode ? streakNode.innerText : '').trim();
    return {key, title, streakText};
}
"""


def _chrome_candidates():
    return [
        shutil.which("chrome"),
        Path(os.environ.get("PROGRAMFILES", "")) / "Google/Chrome/Application/chrome.exe",
        Path(os.environ.get("PROGRAMFILES(X86)", "")) / "Google/Chrome/Application/chrome.exe",
        Path(os.environ.get("LOCALAPPDATA", "")) / "Google/Chrome/Application/chrome.exe",
    ]


def chrome_available() -> bool:
    return any(bool(item) and Path(item).is_file() for item in _chrome_candidates())


def spark_profile_in_use(profile: str | Path) -> bool:
    from .browser_profile import profile_busy
    return profile_busy(profile)


def parse_message_templates(text: str) -> list[SparkMessageTemplate]:
    unique: list[str] = []
    for line in text.splitlines():
        value = line.strip()
        if value and value not in unique:
            unique.append(value)
    return [SparkMessageTemplate(f"template-{index + 1}", value) for index, value in enumerate(unique)]


def build_message_map(
    contacts: list[SparkContact],
    templates: list[SparkMessageTemplate],
    rng: random.Random | None = None,
    native_emoji: str = "",
) -> list[dict]:
    enabled = [item for item in templates if item.enabled and item.text.strip()]
    emoji = native_emoji.strip()
    if emoji and emoji != NATIVE_SPARK_EMOJI:
        raise ValueError("仅允许抖音内置「续火花」表情")
    if not enabled and not emoji:
        raise ValueError("请选择抖音内置续火花表情或填写文字模板")
    selected = [item for item in contacts if item.selected]
    if not selected:
        raise ValueError("至少选择一位好友")
    if len(selected) > SPARK_CONTACT_LIMIT:
        raise ValueError(f"每次最多选择 {SPARK_CONTACT_LIMIT} 位好友")
    chooser = rng or random.SystemRandom()
    return [
        {
            "conversation_key": item.conversation_key,
            "display_name": item.display_name,
            "route": item.route,
            "message": chooser.choice(enabled).text if enabled else "",
            "native_emoji": emoji,
        }
        for item in selected
    ]


class SparkRepository:
    def __init__(self, path: str | Path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self._connect() as connection:
            connection.execute("""
                CREATE TABLE IF NOT EXISTS spark_contacts (
                    conversation_key TEXT PRIMARY KEY,
                    display_name TEXT NOT NULL,
                    route TEXT NOT NULL DEFAULT '',
                    avatar_url TEXT NOT NULL DEFAULT '',
                    streak_days INTEGER NOT NULL DEFAULT 0,
                    selected INTEGER NOT NULL DEFAULT 0,
                    updated_at TEXT NOT NULL DEFAULT ''
                )
            """)
            connection.execute("""
                CREATE TABLE IF NOT EXISTS spark_templates (
                    template_id TEXT PRIMARY KEY,
                    text TEXT NOT NULL,
                    enabled INTEGER NOT NULL DEFAULT 1,
                    position INTEGER NOT NULL DEFAULT 0
                )
            """)
            connection.execute("""
                CREATE TABLE IF NOT EXISTS spark_daily_runs (
                    run_date TEXT NOT NULL,
                    conversation_key TEXT NOT NULL,
                    display_name TEXT NOT NULL DEFAULT '',
                    status TEXT NOT NULL,
                    sent_at TEXT NOT NULL DEFAULT '',
                    PRIMARY KEY(run_date, conversation_key)
                )
            """)

    @contextmanager
    def _connect(self):
        connection = sqlite3.connect(self.path)
        connection.row_factory = sqlite3.Row
        try:
            with connection:
                yield connection
        finally:
            connection.close()

    def contacts(self) -> list[SparkContact]:
        with self._connect() as connection:
            rows = connection.execute(
                """SELECT * FROM spark_contacts
                   WHERE streak_days > 0
                   ORDER BY streak_days DESC, display_name COLLATE NOCASE, conversation_key"""
            ).fetchall()
        return [SparkContact(row["conversation_key"], row["display_name"], row["route"], row["avatar_url"], int(row["streak_days"]), bool(row["selected"])) for row in rows]

    def save_contacts(self, contacts: list[SparkContact]) -> None:
        now = datetime.now().isoformat(timespec="seconds")
        with self._connect() as connection:
            # 好友列表是一次完整快照。先清除旧版按 URL 保存的联系人，避免
            # 页面升级后它们重新出现在列表中并在执行时无法按稳定 ID 定位。
            connection.execute("DELETE FROM spark_contacts")
            connection.executemany("""
                INSERT INTO spark_contacts VALUES (?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(conversation_key) DO UPDATE SET
                    display_name=excluded.display_name, route=excluded.route,
                    avatar_url=excluded.avatar_url, streak_days=excluded.streak_days,
                    selected=excluded.selected, updated_at=excluded.updated_at
            """, [(item.conversation_key, item.display_name, item.route, item.avatar_url, item.streak_days, int(item.selected), now) for item in contacts])

    def templates(self) -> list[SparkMessageTemplate]:
        with self._connect() as connection:
            rows = connection.execute("SELECT * FROM spark_templates ORDER BY position").fetchall()
        if not rows:
            return [SparkMessageTemplate("template-1", "续火花啦 ✨")]
        return [SparkMessageTemplate(row["template_id"], row["text"], bool(row["enabled"])) for row in rows]

    def save_templates(self, templates: list[SparkMessageTemplate]) -> None:
        with self._connect() as connection:
            connection.execute("DELETE FROM spark_templates")
            connection.executemany("INSERT INTO spark_templates VALUES (?, ?, ?, ?)", [(item.template_id, item.text, int(item.enabled), index) for index, item in enumerate(templates)])

    def sent_today(self, conversation_key: str) -> bool:
        with self._connect() as connection:
            row = connection.execute("SELECT status FROM spark_daily_runs WHERE run_date=? AND conversation_key=?", (date.today().isoformat(), conversation_key)).fetchone()
        return bool(row and row["status"] == SparkStatus.SUCCESS.value)

    def sent_today_keys(self) -> set[str]:
        with self._connect() as connection:
            rows = connection.execute(
                "SELECT conversation_key FROM spark_daily_runs WHERE run_date=? AND status=?",
                (date.today().isoformat(), SparkStatus.SUCCESS.value),
            ).fetchall()
        return {row["conversation_key"] for row in rows}

    def record_result(self, conversation_key: str, display_name: str, status: SparkStatus) -> None:
        with self._connect() as connection:
            connection.execute("INSERT OR REPLACE INTO spark_daily_runs VALUES (?, ?, ?, ?, ?)", (date.today().isoformat(), conversation_key, display_name, status.value, datetime.now().isoformat(timespec="seconds")))


def _write_event(stream: TextIO, event: str, **data) -> None:
    # NDJSON 跨越 Windows GUI 子进程边界时只输出 ASCII，避免系统代码页
    # 把中文破坏成乱码；接收端 json.loads 后仍会得到原始 Unicode 文本。
    emit_event(stream, event, **data)


def _is_proxy_connection_failure(error: BaseException | str) -> bool:
    return "ERR_PROXY_CONNECTION_FAILED" in str(error).upper()


def _launch_chat_context(playwright, profile_path: Path, output_stream: TextIO):
    """先遵循系统代理；代理失效时仅为 Mooner 专用 Chrome 回退直连。"""
    direct = False
    for _attempt in range(2):
        arguments = ["--no-proxy-server"] if direct else None
        context = playwright.chromium.launch_persistent_context(
            str(profile_path), channel="chrome", headless=False, no_viewport=True, args=arguments,
        )
        page = context.pages[0] if context.pages else context.new_page()
        try:
            page.goto(CHAT_URL, wait_until="commit", timeout=20_000)
            return context, page
        except Exception as exc:
            try:
                context.close()
            except Exception:
                pass
            if not direct and _is_proxy_connection_failure(exc):
                direct = True
                _write_event(output_stream, "proxy_bypassed", message="系统代理连接失败，已为专用 Chrome 自动切换直连")
                continue
            raise
    raise RuntimeError("无法打开抖音聊天页面")


def _cancel_reader(stream: TextIO, cancelled: threading.Event) -> None:
    for line in stream:
        if is_cancel(decode_command(line)):
            cancelled.set()
            return


def _has_session_cookie(context) -> bool:
    try:
        names = {cookie.get("name", "") for cookie in context.cookies("https://www.douyin.com")}
        return bool(names & {"sessionid", "sessionid_ss"})
    except Exception:
        return False


def _page_body_text(page, timeout: int = 1500) -> str:
    try:
        body = page.locator("body")
        if body.count() < 1:
            return ""
        return body.nth(0).inner_text(timeout=timeout)
    except Exception:
        return ""


def _login_prompt_visible(page) -> bool:
    body = _page_body_text(page)
    return any(phrase in body for phrase in LOGIN_PROMPT_PHRASES)


def _chat_shell_visible(page) -> bool:
    body = _page_body_text(page)
    if any(phrase in body for phrase in LOGIN_PROMPT_PHRASES):
        return False
    for selector in CHAT_SHELL_SELECTORS:
        try:
            locator = page.locator(selector)
            for index in range(min(locator.count(), 8)):
                if locator.nth(index).is_visible():
                    return True
        except Exception:
            continue
    return bool(body and any(hint in body for hint in CHAT_TEXT_HINTS))


def _authentication_state(context, page) -> str:
    """返回登录判定阶段；登录框优先于可能残留的旧 Cookie。"""
    if _login_prompt_visible(page):
        return "login_prompt"
    if not _has_session_cookie(context):
        return "no_session"
    if _chat_shell_visible(page):
        return "ready"
    return "loading"


def _has_login(context, page) -> bool:
    """Cookie 只能作为前置条件；页面必须已经离开登录框并加载聊天壳。"""
    return _authentication_state(context, page) == "ready"


def _wait_for_authenticated_page(context, page, timeout_seconds: float = 12.0, *, cancelled=None) -> bool:
    """容忍聊天壳延迟加载，但登录框连续出现时快速失败。"""
    deadline = time.monotonic() + timeout_seconds
    while time.monotonic() < deadline:
        if cancelled is not None and cancelled.is_set():
            raise RuntimeError("CANCELLED")
        state = _authentication_state(context, page)
        if state == "ready":
            return True
        if state in {"login_prompt", "no_session"}:
            return False
        page.wait_for_timeout(500)
    return False


def _risk_text(page) -> str:
    body = _page_body_text(page)
    return next((phrase for phrase in RISK_PHRASES if phrase in body), "")


def _find_conversation_list(page):
    for selector in CONVERSATION_LIST_SELECTORS:
        locator = page.locator(selector)
        if locator.count() == 1:
            return locator.nth(0)
    raise RuntimeError("未找到唯一的好友列表，抖音聊天页面结构可能已变化")


def _set_list_scroll(list_box, top: int) -> None:
    list_box.evaluate("(element, value) => { element.scrollTop = value; }", int(top))


def _visible_contact_payloads(page) -> list[tuple[object, dict]]:
    items = page.locator(CONVERSATION_ITEM_SELECTOR)
    payloads: list[tuple[object, dict]] = []
    for index in range(min(items.count(), 100)):
        item = items.nth(index)
        try:
            if not item.is_visible():
                continue
            raw = item.evaluate(CONVERSATION_PAYLOAD_SCRIPT)
        except Exception:
            continue
        if isinstance(raw, dict):
            payloads.append((item, raw))
    return payloads


def _wait_for_send_list(page, cancelled: threading.Event, timeout_seconds: float = 12.0) -> None:
    """Wait for actual conversation rows, which can arrive after the chat shell."""
    deadline = time.monotonic() + timeout_seconds
    while True:
        if cancelled.is_set():
            raise RuntimeError("CANCELLED")
        try:
            _find_conversation_list(page)
        except RuntimeError:
            pass
        else:
            if any(raw.get("key") for _, raw in _visible_contact_payloads(page)):
                return
        if time.monotonic() >= deadline:
            raise RuntimeError("抖音聊天已打开，但未加载可识别的好友列表。请检查聊天页后重试")
        page.wait_for_timeout(350)


def _streak_days(text: str) -> int:
    match = re.search(r"(\d+)\s*天", text)
    if match is None:
        match = re.search(r"\d+", text)
    return int(match.group(1) if match.lastindex else match.group(0)) if match else 0


def _walk_conversation_list(page, list_box, visitor, cancelled: threading.Event | None = None) -> bool:
    """遍历虚拟列表，并等待滚动到底后出现的下一批懒加载会话。"""
    top = 0
    stable_bottom_rounds = 0
    for _round in range(200):
        if cancelled is not None and cancelled.is_set():
            raise RuntimeError("CANCELLED")
        _set_list_scroll(list_box, top)
        page.wait_for_timeout(280)
        for item, raw in _visible_contact_payloads(page):
            if visitor(item, raw):
                return True

        metrics = list_box.evaluate(
            "element => ({clientHeight: element.clientHeight, scrollHeight: element.scrollHeight})"
        )
        client_height = max(1, int((metrics or {}).get("clientHeight") or 1))
        scroll_height = max(client_height, int((metrics or {}).get("scrollHeight") or client_height))
        maximum = max(0, scroll_height - client_height)
        step = max(134, client_height // 2)

        if top >= maximum - 2:
            page.wait_for_timeout(550)
            refreshed = list_box.evaluate(
                "element => ({clientHeight: element.clientHeight, scrollHeight: element.scrollHeight})"
            )
            refreshed_height = max(
                client_height,
                int((refreshed or {}).get("scrollHeight") or client_height),
            )
            if refreshed_height > scroll_height:
                scroll_height = refreshed_height
                maximum = max(0, scroll_height - client_height)
                stable_bottom_rounds = 0
            else:
                stable_bottom_rounds += 1
                if stable_bottom_rounds >= 2:
                    return False
        else:
            stable_bottom_rounds = 0
        top = min(maximum, top + step)
    raise RuntimeError("好友列表滚动次数超过安全上限")


def _scan_contacts(page, cancelled: threading.Event | None = None) -> list[dict]:
    list_box = _find_conversation_list(page)
    contacts: dict[str, dict] = {}

    def collect(_item, raw: dict) -> bool:
        key = str(raw.get("key") or "").strip()
        name = str(raw.get("title") or "").strip()
        streak_days = _streak_days(str(raw.get("streakText") or ""))
        if key and name and name not in {"消息", "聊天", "私信"} and streak_days > 0:
            candidate = {
                "conversation_key": key,
                "display_name": name[:80],
                "route": "",
                "avatar_url": "",
                "streak_days": streak_days,
            }
            previous = contacts.get(key)
            if previous is None or streak_days > previous["streak_days"]:
                contacts[key] = candidate
        return False

    try:
        _walk_conversation_list(page, list_box, collect, cancelled)
    finally:
        try:
            _set_list_scroll(list_box, 0)
        except Exception:
            pass
    return sorted(
        contacts.values(),
        key=lambda item: (-item["streak_days"], item["display_name"].casefold(), item["conversation_key"]),
    )


def _select_conversation(page, conversation_key: str, expected_name: str, cancelled: threading.Event) -> None:
    if not conversation_key:
        raise RuntimeError("联系人缺少可靠标识")
    list_box = _find_conversation_list(page)

    def select(item, raw: dict) -> bool:
        if str(raw.get("key") or "") != conversation_key:
            return False
        item.click()
        page.wait_for_timeout(900)
        active = page.locator(ACTIVE_CONVERSATION_SELECTOR)
        if active.count() != 1:
            raise RuntimeError("无法确认当前只选中了一位好友")
        active_payload = active.nth(0).evaluate(CONVERSATION_PAYLOAD_SCRIPT)
        if str((active_payload or {}).get("key") or "") != conversation_key:
            raise RuntimeError("好友标识校验失败，为避免错发已停止")
        _verify_title(page, expected_name)
        return True

    if not _walk_conversation_list(page, list_box, select, cancelled):
        raise RuntimeError("好友已不在当前聊天列表中，请刷新好友后重试")


def _find_single_input(page):
    selectors = (
        "[data-e2e='msg-input'] [data-slate-editor='true'][contenteditable='true']",
        "[data-e2e='msg-input'] [contenteditable='true']",
        "[data-e2e='chat-input'][contenteditable='true']",
        "div[data-slate-editor='true'][contenteditable='true']",
        "div[contenteditable='true'][role='textbox']",
        "textarea[placeholder*='消息']",
    )
    for selector in selectors:
        locator = page.locator(selector)
        visible = [locator.nth(index) for index in range(min(locator.count(), 8)) if locator.nth(index).is_visible()]
        if len(visible) == 1:
            return visible[0]
    raise RuntimeError("未找到唯一且可见的消息输入框，页面结构可能已变化")


def _visible_chat_titles(page) -> list[str]:
    seen: list[str] = []
    for selector in CHAT_HEADER_TITLE_SELECTORS:
        locator = page.locator(selector)
        for index in range(min(locator.count(), 12)):
            item = locator.nth(index)
            try:
                if item.is_visible():
                    seen.append(item.inner_text(timeout=500).strip())
            except Exception:
                pass
    return seen


def _verify_title(page, expected: str, timeout_seconds: float = 5.0) -> None:
    """等待右侧标题完成异步切换；始终保持完全一致匹配。"""
    deadline = time.monotonic() + max(0.0, timeout_seconds)
    while True:
        if expected in _visible_chat_titles(page):
            return
        if time.monotonic() >= deadline:
            break
        page.wait_for_timeout(250)
    raise RuntimeError("聊天标题在等待 5 秒后仍未匹配，为避免错发已停止")


def _find_native_emoji_trigger(page):
    """查找抖音原生表情面板入口；不接触图片上传控件。"""
    semantic_selectors = (
        "[data-e2e='msg-input'] [data-e2e='emoji-button']",
        "[data-e2e='msg-input'] [aria-label*='表情']",
        "[data-e2e='msg-input'] [title*='表情']",
    )
    for selector in semantic_selectors:
        locator = page.locator(selector)
        visible = [locator.nth(index) for index in range(min(locator.count(), 8)) if locator.nth(index).is_visible()]
        if len(visible) == 1:
            return visible[0]

    # 2026-08 的新版聊天页未给按钮提供 aria-label；表情按钮是操作栏的
    # 第一个直系 SVG。点击后仍必须通过唯一的“续火花”条目二次校验。
    locator = page.locator(
        "[data-e2e='msg-input'] div[class*='messageMsgInputinputAction'] > svg:nth-of-type(1)"
    )
    visible = [locator.nth(index) for index in range(min(locator.count(), 4)) if locator.nth(index).is_visible()]
    if len(visible) == 1:
        return visible[0]
    raise RuntimeError("未找到唯一的抖音表情面板入口，页面结构可能已变化")


def _find_native_spark_emoji_item(page):
    """仅返回可见弹窗中精确名为“续火花”的官方表情项。"""
    dialogs = page.locator("[role='dialog']:visible")
    matches = []
    for index in range(min(dialogs.count(), 6)):
        dialog = dialogs.nth(index)
        try:
            if not dialog.is_visible():
                continue
            labels = dialog.get_by_text(NATIVE_SPARK_EMOJI, exact=True)
            for label_index in range(min(labels.count(), 4)):
                label = labels.nth(label_index)
                if not label.is_visible():
                    continue
                item = label.locator("xpath=..")
                if item.count() != 1 or not item.nth(0).is_visible():
                    continue
                class_name = str(item.nth(0).get_attribute("class") or "")
                if "emojiEmojiItememojiItem" in class_name and "emojiItemDesc" not in class_name:
                    matches.append(item.nth(0))
        except Exception:
            continue
    if len(matches) == 1:
        return matches[0]
    if len(matches) > 1:
        raise RuntimeError("检测到多个“续火花”表情，为避免错发已停止")
    return None


def _open_native_emoji_panel(page):
    existing = _find_native_spark_emoji_item(page)
    if existing is not None:
        return existing
    _find_native_emoji_trigger(page).click()
    deadline = time.monotonic() + 3.0
    while time.monotonic() < deadline:
        item = _find_native_spark_emoji_item(page)
        if item is not None:
            return item
        page.wait_for_timeout(150)
    raise RuntimeError("抖音表情面板已打开，但未找到唯一的官方“续火花”表情")


def _message_tail_signature(page) -> tuple[int, str]:
    """只比较消息节点结构，不读取或记录聊天正文。"""
    selectors = (
        "[data-e2e='msg-item-content']",
        "[data-e2e='message-item']",
        "div[class*='messageItem'][data-index]",
    )
    for selector in selectors:
        locator = page.locator(selector)
        count = locator.count()
        if count:
            try:
                tail = locator.nth(count - 1).evaluate(
                    "element => element.outerHTML.replace(/>[^<>]*</g, '><')"
                )
            except Exception:
                tail = ""
            return count, str(tail or "")
    return 0, ""


def _native_spark_panel_visible(page) -> bool:
    return _find_native_spark_emoji_item(page) is not None


@contextmanager
def _after_submit():
    """提交动作开始后，浏览器异常也可能意味着消息已经发出。"""
    try:
        yield
    except Exception as exc:
        if str(exc).startswith(("RISK:", "UNCERTAIN:")):
            raise
        raise RuntimeError(f"UNCERTAIN:已尝试发送，结果未知，未自动重试（{exc}）") from exc


def _send_native_spark_emoji(page, cancelled: threading.Event) -> None:
    """点击官方续火花一次；点击后的任何不确定状态都禁止自动重试。"""
    before = _message_tail_signature(page)
    item = _open_native_emoji_panel(page)
    if cancelled.is_set():
        raise RuntimeError("CANCELLED")
    with _after_submit():
        item.click()
        deadline = time.monotonic() + 4.0
        while time.monotonic() < deadline:
            page.wait_for_timeout(200)
            risk = _risk_text(page)
            if risk:
                raise RuntimeError(f"RISK:{risk}")
            after = _message_tail_signature(page)
            if not _native_spark_panel_visible(page) and after != before and after[0] > 0:
                return
        raise RuntimeError("UNCERTAIN:已点击抖音内置续火花表情，但无法确认发送结果，未自动重试")


def _send_one(page, item: dict, cancelled: threading.Event) -> None:
    _select_conversation(
        page,
        str(item.get("conversation_key") or ""),
        str(item.get("display_name") or ""),
        cancelled,
    )
    risk = _risk_text(page)
    if risk:
        raise RuntimeError(f"RISK:{risk}")
    if cancelled.is_set():
        raise RuntimeError("CANCELLED")
    native_emoji = str(item.get("native_emoji") or "").strip()
    message = str(item.get("message") or "").strip()
    if native_emoji:
        _send_native_spark_emoji(page, cancelled)
        return
    if not message:
        raise RuntimeError("消息内容为空")
    editor = _find_single_input(page)
    editor.click()
    try:
        editor.fill(message)
    except Exception:
        page.keyboard.insert_text(message)
    if cancelled.is_set():
        raise RuntimeError("CANCELLED")
    current = (editor.input_value() if editor.evaluate("el => 'value' in el") else editor.inner_text()).strip()
    if current != message:
        raise RuntimeError("输入内容校验失败")
    if cancelled.is_set():
        raise RuntimeError("CANCELLED")
    with _after_submit():
        editor.press("Enter")
        page.wait_for_timeout(1200)
        risk = _risk_text(page)
        if risk:
            raise RuntimeError(f"RISK:{risk}")
        remaining = (editor.input_value() if editor.evaluate("el => 'value' in el") else editor.inner_text()).strip()
        if remaining:
            raise RuntimeError("发送后输入框未清空")


def _send_batch(page, items: list[dict], cancelled: threading.Event, output: TextIO) -> int:
    queue = deque((index, False) for index in range(len(items)))
    while queue and not cancelled.is_set():
        index, retrying = queue.popleft()
        item = items[index]
        target = dict(index=index, conversation_key=item.get("conversation_key"),
                      display_name=item.get("display_name"), retrying=retrying)
        _write_event(output, "contact_started", **target)
        # 保留首轮短暂等待。仍未提交的好友排到队尾，只补试一次。
        for attempt in range(1 if retrying else 2):
            if cancelled.is_set():
                break
            try:
                _send_one(page, item, cancelled)
            except Exception as exc:
                reason = str(exc) or type(exc).__name__
                if reason.startswith("RISK:"):
                    _write_event(output, "rate_limited", message=reason.removeprefix("RISK:"), index=index)
                    return 1
                if reason == "CANCELLED":
                    cancelled.set()
                    break
                if not retrying and not reason.startswith("UNCERTAIN:") and not cancelled.is_set():
                    if attempt == 0:
                        cancelled.wait(0.9)
                        continue
                    queue.append((index, True))
                    _write_event(output, "retry_pending", error=reason, **target)
                    break
                _write_event(output, "contact_result", status="failed", error=reason, **target)
            else:
                _write_event(output, "contact_result", status="success", error="", **target)
            break
        if queue and not cancelled.is_set():
            delay = random.randint(6, 12)
            _write_event(output, "waiting", seconds=delay)
            cancelled.wait(delay)
    if cancelled.is_set():
        _write_event(output, "cancelled", message="任务已取消")
        return 1
    _write_event(output, "complete")
    return 0


def spark_worker_main(profile: str | Path, input_stream: TextIO | None = None, output_stream: TextIO | None = None, *,
                      cancelled: threading.Event | None = None) -> int:
    input_stream = input_stream or sys.stdin
    output_stream = output_stream or sys.stdout
    first = input_stream.readline()
    try:
        request = json.loads(first)
    except (json.JSONDecodeError, TypeError):
        _write_event(output_stream, "error", message="子进程没有收到有效任务")
        return 2
    if not isinstance(request, dict):
        _write_event(output_stream, "error", message="子进程任务必须是 JSON 对象")
        return 2
    action = request.get("action")
    if action not in {"login", "scan", "send"}:
        _write_event(output_stream, "error", message="子进程任务缺少有效 action")
        return 2
    if action == "send" and not isinstance(request.get("items"), list):
        _write_event(output_stream, "error", message="发送任务缺少有效 items")
        return 2
    if action == "send":
        for item in request["items"]:
            if not isinstance(item, dict):
                _write_event(output_stream, "error", message="发送项目格式无效")
                return 2
            if str(item.get("expression_path") or "").strip():
                _write_event(output_stream, "error", message="旧版图片表情任务已停用，请在界面重新确认任务")
                return 2
            native_emoji = str(item.get("native_emoji") or "").strip()
            message = str(item.get("message") or "").strip()
            if not native_emoji and not message:
                _write_event(output_stream, "error", message="发送项目没有内容")
                return 2
            if native_emoji and native_emoji != NATIVE_SPARK_EMOJI:
                _write_event(output_stream, "error", message="发送项目包含未授权的原生表情")
                return 2
    if cancelled is None:
        cancelled = threading.Event()
        threading.Thread(target=_cancel_reader, args=(input_stream, cancelled), daemon=True).start()
    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        _write_event(output_stream, "error", message="未安装 Playwright，续火花功能不可用")
        return 3
    profile_path = Path(profile).resolve()
    from .browser_profile import own_profile, ProfileBusyError
    try:
        if cancelled.is_set():
            raise RuntimeError("CANCELLED")
        with own_profile(profile_path):
            with sync_playwright() as playwright:
                context, page = _launch_chat_context(playwright, profile_path, output_stream)
                page.set_default_timeout(5_000)
                if cancelled.is_set():
                    context.close()
                    raise RuntimeError("CANCELLED")
                if action == "login":
                    _write_event(output_stream, "login_waiting", message="请在 Chrome 中完成抖音登录")
                    deadline = time.monotonic() + 300
                    component_loading_since: float | None = None
                    while time.monotonic() < deadline and not cancelled.wait(1):
                        active_page = next(
                            (candidate for candidate in reversed(context.pages) if "douyin.com" in candidate.url),
                            page,
                        )
                        state = _authentication_state(context, active_page)
                        if state == "ready":
                            _write_event(output_stream, "login_ready", message="登录状态已保存")
                            context.close()
                            return 0
                        if state == "loading":
                            component_loading_since = component_loading_since or time.monotonic()
                            if time.monotonic() - component_loading_since >= 20:
                                _write_event(
                                    output_stream,
                                    "error",
                                    message="登录已完成，但抖音聊天组件加载超时，请检查网络后重试",
                                )
                                context.close()
                                return 1
                        else:
                            component_loading_since = None
                    context.close()
                    _write_event(output_stream, "cancelled" if cancelled.is_set() else "error", message="登录已取消" if cancelled.is_set() else "等待登录超时")
                    return 1
                try:
                    authenticated = _wait_for_authenticated_page(context, page, cancelled=cancelled)
                except Exception:
                    context.close()
                    raise
                if not authenticated:
                    state = _authentication_state(context, page)
                    context.close()
                    if state == "login_prompt":
                        _write_event(
                            output_stream,
                            "login_required",
                            message="Chrome 页面仍显示登录窗口，请完成登录并等待窗口提示成功",
                        )
                    elif state == "no_session":
                        _write_event(output_stream, "login_required", message="抖音登录状态已失效，请重新登录")
                    else:
                        _write_event(
                            output_stream,
                            "error",
                            message="登录状态有效，但抖音聊天组件加载超时，请检查网络后重试",
                        )
                    return 1
                if action == "scan":
                    _write_event(output_stream, "scan_stage", stage="loading", progress=0.35, message="正在加载好友列表…")
                    # 聊天外壳会先出现，联系人数据随后分批注入虚拟列表；过早扫描
                    # 只能拿到首批约一半会话。本机真实页面约 8 秒后列表才完整。
                    for _ in range(12):
                        if cancelled.is_set():
                            context.close()
                            raise RuntimeError("CANCELLED")
                        page.wait_for_timeout(500)
                    _write_event(output_stream, "scan_stage", stage="scanning", progress=0.72, message="正在读取火花天数…")
                    try:
                        contacts = _scan_contacts(page, cancelled)
                    except Exception:
                        context.close()
                        raise
                    if not contacts:
                        raise RuntimeError("没有读取到带可靠标识的联系人，页面结构可能已变化")
                    _write_event(output_stream, "contacts", contacts=contacts)
                    context.close()
                    return 0
                try:
                    items = request["items"]
                    if items:
                        _wait_for_send_list(page, cancelled)
                    return _send_batch(page, items, cancelled, output_stream)
                finally:
                    context.close()
    except ProfileBusyError as exc:
        _write_event(output_stream, "error", message=str(exc))
        return 1
    except Exception as exc:
        if str(exc) == "CANCELLED":
            _write_event(output_stream, "cancelled", message="任务已取消")
        else:
            _write_event(output_stream, "error", message=str(exc))
        return 1
