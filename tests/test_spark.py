import random
import json
from io import StringIO

import pytest

from mooner.models import SparkContact, SparkMessageTemplate, SparkStatus
from mooner.spark import NATIVE_SPARK_EMOJI, SPARK_CONTACT_LIMIT, SparkRepository, _authentication_state, _find_native_emoji_trigger, _find_native_spark_emoji_item, _find_single_input, _has_login, _is_proxy_connection_failure, _launch_chat_context, _login_prompt_visible, _scan_contacts, _select_conversation, _verify_title, _wait_for_authenticated_page, build_message_map, parse_message_templates, spark_worker_main


def test_template_parsing_deduplicates_and_message_map_is_bounded():
    templates = parse_message_templates("早上好\n\n早上好\n续火花")
    assert [item.text for item in templates] == ["早上好", "续火花"]
    contacts = [SparkContact(f"key-{index}", f"好友{index}", selected=True) for index in range(3)]
    mapping = build_message_map(contacts, templates, random.Random(1))
    assert len(mapping) == 3
    assert {item["message"] for item in mapping} <= {"早上好", "续火花"}


def test_message_map_rejects_empty_and_more_than_ten():
    with pytest.raises(ValueError):
        build_message_map([], [SparkMessageTemplate("1", "消息")])
    contacts = [SparkContact(str(index), str(index), selected=True) for index in range(SPARK_CONTACT_LIMIT + 1)]
    with pytest.raises(ValueError):
        build_message_map(contacts, [SparkMessageTemplate("1", "消息")])


def test_message_map_accepts_twenty_five_contacts():
    contacts = [SparkContact(str(index), str(index), selected=True) for index in range(SPARK_CONTACT_LIMIT)]
    mapping = build_message_map(contacts, [SparkMessageTemplate("1", "消息")])
    assert len(mapping) == 25


def test_message_map_accepts_native_spark_emoji_without_text():
    contact = SparkContact("one", "好友", selected=True)
    mapping = build_message_map([contact], [], native_emoji=NATIVE_SPARK_EMOJI)
    assert mapping[0]["message"] == ""
    assert mapping[0]["native_emoji"] == "续火花"


def test_message_map_rejects_any_other_native_emoji():
    contact = SparkContact("one", "好友", selected=True)
    with pytest.raises(ValueError, match="仅允许"):
        build_message_map([contact], [], native_emoji="比心")


def test_spark_repository_preserves_selection_and_daily_dedupe(tmp_path):
    repository = SparkRepository(tmp_path / "workspace.sqlite3")
    contact = SparkContact("route-1", "测试好友", "https://www.douyin.com/chat/a", streak_days=8, selected=True)
    repository.save_contacts([contact])
    assert repository.contacts()[0].selected is True
    assert not repository.sent_today("route-1")
    repository.record_result("route-1", "测试好友", SparkStatus.SUCCESS)
    assert repository.sent_today("route-1")
    repository.save_templates([SparkMessageTemplate("one", "续火花")])
    assert repository.templates()[0].text == "续火花"


def test_contact_snapshot_removes_stale_route_based_entries(tmp_path):
    repository = SparkRepository(tmp_path / "workspace.sqlite3")
    repository.save_contacts([SparkContact("https://www.douyin.com/chat/old", "旧联系人", streak_days=2)])
    repository.save_contacts([SparkContact("sec-user-new", "新联系人", streak_days=6)])
    assert [item.conversation_key for item in repository.contacts()] == ["sec-user-new"]


def test_contact_repository_hides_zero_streak_and_sorts_descending(tmp_path):
    repository = SparkRepository(tmp_path / "workspace.sqlite3")
    repository.save_contacts([
        SparkContact("none", "无火花", streak_days=0),
        SparkContact("three", "三天", streak_days=3),
        SparkContact("twelve", "十二天", streak_days=12),
        SparkContact("eight", "八天", streak_days=8),
    ])
    assert [(item.conversation_key, item.streak_days) for item in repository.contacts()] == [
        ("twelve", 12), ("eight", 8), ("three", 3),
    ]


class FakeItem:
    def __init__(self, text="", href="", visible=True, payload=None, metrics=None, attrs=None, mapping=None, text_matches=None):
        self.text = text
        self.href = href
        self.visible = visible
        self.payload = payload
        self.metrics = metrics
        self.attrs = attrs or {}
        self.mapping = mapping or {}
        self.text_matches = text_matches or {}
        self.scroll_top = 0
        self.clicked = False

    def is_visible(self):
        return self.visible

    def get_attribute(self, name):
        return self.attrs.get(name, self.href if name == "href" else None)

    def inner_text(self, timeout=0):
        return self.text

    def evaluate(self, _expression, argument=None):
        if argument is not None:
            self.scroll_top = int(argument)
            return None
        if self.payload is not None:
            return self.payload
        return self.metrics

    def click(self):
        self.clicked = True

    def locator(self, selector):
        return FakeLocator(self.mapping.get(selector, []))

    def get_by_text(self, text, exact=False):
        return FakeLocator(self.text_matches.get((text, exact), []))


class FakeLocator:
    def __init__(self, items):
        self.items = items

    def count(self):
        return len(self.items)

    def nth(self, index):
        return self.items[index]


class FakePage:
    def __init__(self, mapping):
        self.mapping = mapping

    def locator(self, selector):
        return FakeLocator(self.mapping.get(selector, []))

    def wait_for_timeout(self, _milliseconds):
        return None


class FakeCookieContext:
    def __init__(self, names):
        self.names = names

    def cookies(self, _url):
        return [{"name": name} for name in self.names]


def test_login_requires_cookie_and_authenticated_chat_page():
    context = FakeCookieContext({"sessionid"})
    login_page = FakePage({"body": [FakeItem("登录后免费畅享高清视频\n扫码登录")]})
    chat_page = FakePage({"body": [FakeItem("消息\n好友列表")]})

    assert _login_prompt_visible(login_page)
    assert not _has_login(context, login_page)
    assert _has_login(context, chat_page)
    assert not _has_login(FakeCookieContext(set()), chat_page)


def test_login_accepts_new_conversation_list_without_text_hints():
    list_box = FakeItem(metrics={"clientHeight": 800, "scrollHeight": 800})
    page = FakePage({
        "body": [FakeItem("个人中心")],
        "div[class*='conversationConversationListwrapper']": [list_box],
        "[data-e2e='conversation-item']": [FakeItem()],
    })
    context = FakeCookieContext({"sessionid", "sessionid_ss"})
    assert _authentication_state(context, page) == "ready"
    assert _has_login(context, page)


def test_login_prompt_wins_over_stale_cookie_and_chat_markup():
    page = FakePage({
        "body": [FakeItem("登录后免费畅享高清视频\n扫码登录")],
        "div[class*='conversationConversationListwrapper']": [FakeItem()],
    })
    context = FakeCookieContext({"sessionid"})
    assert _authentication_state(context, page) == "login_prompt"
    assert not _has_login(context, page)


def test_missing_cookie_rejects_visible_chat_shell():
    page = FakePage({
        "body": [FakeItem("个人中心")],
        "[data-e2e='conversation-item']": [FakeItem()],
    })
    assert _authentication_state(FakeCookieContext(set()), page) == "no_session"


def test_delayed_chat_shell_becomes_ready_before_timeout():
    class DelayedChatPage(FakePage):
        def wait_for_timeout(self, _milliseconds):
            self.mapping["[data-e2e='conversation-item']"] = [FakeItem()]

    page = DelayedChatPage({"body": [FakeItem("个人中心")]})
    assert _wait_for_authenticated_page(FakeCookieContext({"sessionid"}), page, 0.1)


def test_contact_scan_scrolls_virtual_list_and_requires_stable_ids():
    list_box = FakeItem(metrics={"clientHeight": 800, "scrollHeight": 800})
    page = FakePage({
        "div[class*='conversationConversationListwrapper']": [list_box],
        "[data-e2e='conversation-item']": [
            FakeItem(payload={"key": "sec-user-a", "title": "好友甲", "streakText": "火花 8 天"}),
            FakeItem(payload={"key": "sec-user-a", "title": "好友甲", "streakText": "火花 8 天"}),
            FakeItem(payload={"key": "sec-user-b", "title": "好友乙", "streakText": "火花 12 天 · 23 小时内续火"}),
            FakeItem(payload={"key": "sec-user-c", "title": "好友丙", "streakText": "火花 3 天"}),
            FakeItem(payload={"key": "sec-user-none", "title": "无火花好友", "streakText": ""}),
            FakeItem(payload={"key": "", "title": "系统消息", "streakText": ""}),
            FakeItem(visible=False, payload={"key": "sec-user-hidden", "title": "隐藏好友", "streakText": "火花 99 天"}),
        ],
    })
    contacts = _scan_contacts(page)
    assert [(item["display_name"], item["streak_days"]) for item in contacts] == [
        ("好友乙", 12), ("好友甲", 8), ("好友丙", 3),
    ]
    assert contacts[1]["conversation_key"] == "sec-user-a"
    assert contacts[1]["route"] == ""
    assert list_box.scroll_top == 0


def test_title_verification_is_exact_and_fails_closed():
    page = FakePage({"div[class$='RightPanelHeadertitle']": [FakeItem("好友甲")]})
    _verify_title(page, "好友甲")
    with pytest.raises(RuntimeError, match="聊天标题"):
        _verify_title(page, "好友乙", 0)


def test_title_verification_waits_for_async_header_switch():
    class DelayedTitlePage(FakePage):
        def wait_for_timeout(self, _milliseconds):
            self.mapping["div[class$='RightPanelHeadertitle']"] = [FakeItem("好友乙")]

    page = DelayedTitlePage({"div[class$='RightPanelHeadertitle']": [FakeItem("上一位好友")]})
    _verify_title(page, "好友乙", 0.1)


def test_new_chat_controls_are_selected_uniquely():
    editor = FakeItem()
    emoji_trigger = FakeItem()
    page = FakePage({
        "[data-e2e='msg-input'] [data-slate-editor='true'][contenteditable='true']": [editor],
        "[data-e2e='msg-input'] div[class*='messageMsgInputinputAction'] > svg:nth-of-type(1)": [emoji_trigger],
    })
    assert _find_single_input(page) is editor
    assert _find_native_emoji_trigger(page) is emoji_trigger


def test_native_spark_item_requires_exact_unique_official_label():
    parent = FakeItem(attrs={"class": "emojiEmojiItememojiItem"})
    label = FakeItem(text="续火花", mapping={"xpath=..": [parent]})
    dialog = FakeItem(text_matches={("续火花", True): [label]})
    page = FakePage({"[role='dialog']:visible": [dialog]})
    assert _find_native_spark_emoji_item(page) is parent

    duplicate_dialog = FakeItem(text_matches={("续火花", True): [label, label]})
    with pytest.raises(RuntimeError, match="多个"):
        _find_native_spark_emoji_item(FakePage({"[role='dialog']:visible": [duplicate_dialog]}))


def test_contact_selection_matches_stable_id_and_header():
    list_box = FakeItem(metrics={"clientHeight": 800, "scrollHeight": 800})
    target = FakeItem(payload={"key": "sec-user-a", "title": "好友甲", "streakText": ""})
    page = FakePage({
        "div[class*='conversationConversationListwrapper']": [list_box],
        "[data-e2e='conversation-item']": [target],
        "[data-e2e='conversation-item'][class*='curConversation']": [target],
        "div[class$='RightPanelHeadertitle']": [FakeItem("好友甲")],
    })
    _select_conversation(page, "sec-user-a", "好友甲", type("Cancel", (), {"is_set": lambda self: False})())
    assert target.clicked


def test_send_waits_for_conversation_rows_after_shell_loads():
    from threading import Event

    from mooner.spark import _wait_for_send_list

    target = FakeItem(payload={"key": "sec-user-a", "title": "好友甲"})

    class DelayedListPage(FakePage):
        def wait_for_timeout(self, _milliseconds):
            self.mapping["[data-e2e='conversation-item']"] = [target]

    page = DelayedListPage({"div[class*='conversationConversationListwrapper']": [FakeItem()]})
    _wait_for_send_list(page, Event())
    assert not target.clicked

    cancelled = Event()
    cancelled.set()
    with pytest.raises(RuntimeError, match="CANCELLED"):
        _wait_for_send_list(page, cancelled)


def test_stop_during_send_keeps_success_and_skips_remaining_contacts(monkeypatch, tmp_path):
    from contextlib import nullcontext
    from threading import Event
    from types import SimpleNamespace

    from playwright import sync_api

    from mooner import browser_profile, spark
    from spark_standalone.launch import _worker

    cancelled = Event()
    sent = []
    closed = []
    context = SimpleNamespace(close=lambda: closed.append(True))
    page = SimpleNamespace(set_default_timeout=lambda _: None)
    monkeypatch.setattr(browser_profile, "own_profile", lambda _: nullcontext())
    monkeypatch.setattr(sync_api, "sync_playwright", lambda: nullcontext())
    monkeypatch.setattr(spark, "_launch_chat_context", lambda *_: (context, page))
    monkeypatch.setattr(spark, "_wait_for_authenticated_page", lambda *_, **__: True)
    monkeypatch.setattr(spark, "_wait_for_send_list", lambda *_: None)
    monkeypatch.setattr(spark, "_send_one", lambda _, item, __: sent.append(item["conversation_key"]))

    def on_event(event):
        if event["event"] == "waiting":
            cancelled.set()

    items = [{"conversation_key": key, "display_name": key, "native_emoji": NATIVE_SPARK_EMOJI}
             for key in ("first", "second")]
    code, events = _worker("send", tmp_path, items, on_event, cancelled=cancelled)
    assert code == 1
    assert sent == ["first"] and closed == [True]
    assert [event["status"] for event in events if event["event"] == "contact_result"] == ["success"]
    assert events[-1]["event"] == "cancelled"


def _simulate_batch(monkeypatch, names, send, stop_on_delay=False):
    from threading import Event
    from mooner import spark

    cancelled = Event()
    delays = []

    def wait(delay):
        delays.append(delay)
        if stop_on_delay and delay >= 6:
            cancelled.set()
        return cancelled.is_set()

    monkeypatch.setattr(cancelled, "wait", wait)
    monkeypatch.setattr(spark, "_send_one", lambda _, item, __: send(item["conversation_key"]))
    items = [{"conversation_key": key, "display_name": key} for key in names]
    output = StringIO()
    code = spark._send_batch(None, items, cancelled, output)
    events = [json.loads(line) for line in output.getvalue().splitlines()]
    return code, events, delays


def test_timeout_retries_at_end_once_without_double_counting(monkeypatch):
    attempts = []

    def send(key):
        attempts.append(key)
        if key == "a" and attempts.count(key) <= 2 or key == "b":
            raise TimeoutError(": Timeout 5000ms exceeded.")

    code, events, delays = _simulate_batch(monkeypatch, ["a", "b", "c"], send)
    assert code == 0 and events[-1]["event"] == "complete"
    assert attempts == ["a", "a", "b", "b", "c", "a", "b"]
    assert len([d for d in delays if 6 <= d <= 12]) == 4
    assert [e["display_name"] for e in events if e["event"] == "retry_pending"] == ["a", "b"]
    results = [(e["display_name"], e["status"], e["retrying"]) for e in events if e["event"] == "contact_result"]
    assert results == [("c", "success", False), ("a", "success", True), ("b", "failed", True)]


def test_stop_during_only_contact_retry_delay(monkeypatch):
    attempts = []

    def send(key):
        attempts.append(key)
        raise TimeoutError("timeout")

    code, events, delays = _simulate_batch(monkeypatch, ["a"], send, stop_on_delay=True)
    assert code == 1 and events[-1]["event"] == "cancelled"
    assert attempts == ["a", "a"] and 6 <= delays[-1] <= 12
    assert not any(e["event"] == "contact_result" for e in events)


def test_rate_limit_aborts_queued_retries(monkeypatch):
    attempts = []

    def send(key):
        attempts.append(key)
        raise RuntimeError("RISK:操作频繁" if key == "b" else "timeout")

    code, events, _ = _simulate_batch(monkeypatch, ["a", "b", "c"], send)
    assert code == 1 and events[-1]["event"] == "rate_limited"
    assert attempts == ["a", "a", "b"]


@pytest.mark.parametrize("native", [True, False])
def test_timeout_after_submit_never_repeats(monkeypatch, native):
    from threading import Event
    from unittest.mock import Mock
    from mooner import spark

    page = Mock()
    page.wait_for_timeout.side_effect = TimeoutError("lost after submit")
    editor = Mock()
    editor.input_value.return_value = "hello"
    emoji = Mock()
    monkeypatch.setattr(spark, "_select_conversation", lambda *_: None)
    monkeypatch.setattr(spark, "_risk_text", lambda _: "")
    monkeypatch.setattr(spark, "_find_single_input", lambda _: editor)
    monkeypatch.setattr(spark, "_message_tail_signature", lambda _: (1, ""))
    monkeypatch.setattr(spark, "_open_native_emoji_panel", lambda _: emoji)
    item = {"native_emoji": NATIVE_SPARK_EMOJI} if native else {"message": "hello"}
    output = StringIO()
    cancelled = Event()
    monkeypatch.setattr(cancelled, "wait", lambda _: pytest.fail("unexpected retry"))
    spark._send_batch(page, [item], cancelled, output)
    events = [json.loads(line) for line in output.getvalue().splitlines()]
    assert [e["event"] for e in events] == ["contact_started", "contact_result", "complete"]
    assert events[1]["status"] == "failed" and events[1]["error"].startswith("UNCERTAIN:")
    assert (emoji.click if native else editor.press).call_count == 1


def test_worker_rejects_invalid_protocol_without_browser(tmp_path):
    output = StringIO()
    code = spark_worker_main(tmp_path / "profile", StringIO("{bad\n"), output)
    assert code == 2
    assert '"event": "error"' in output.getvalue()


def test_worker_rejects_missing_action_without_browser(tmp_path):
    output = StringIO()
    code = spark_worker_main(tmp_path / "profile", StringIO('{"bad": true}\n'), output)
    assert code == 2
    assert "action" in output.getvalue()
    assert not (tmp_path / "profile").exists()


def test_worker_rejects_legacy_expression_file_without_browser(tmp_path):
    expression = tmp_path / "private.png"
    expression.write_bytes(b"not-an-authorized-asset")
    request = {
        "action": "send",
        "items": [{"display_name": "好友", "route": "https://www.douyin.com/chat/a", "expression_path": str(expression)}],
    }
    output = StringIO()
    code = spark_worker_main(tmp_path / "profile", StringIO(json.dumps(request) + "\n"), output)
    assert code == 2
    assert "旧版图片表情任务已停用" in json.loads(output.getvalue())["message"]
    assert not (tmp_path / "profile").exists()


def test_worker_rejects_non_spark_native_emoji_without_browser(tmp_path):
    request = {
        "action": "send",
        "items": [{"display_name": "好友", "conversation_key": "one", "native_emoji": "比心"}],
    }
    output = StringIO()
    code = spark_worker_main(tmp_path / "profile", StringIO(json.dumps(request) + "\n"), output)
    assert code == 2
    assert "未授权的原生表情" in json.loads(output.getvalue())["message"]
    assert not (tmp_path / "profile").exists()


class FakeGotoPage:
    def __init__(self, error=""):
        self.error = error
        self.visits = []

    def goto(self, url, **options):
        self.visits.append((url, options))
        if self.error:
            raise RuntimeError(self.error)


class FakeBrowserContext:
    def __init__(self, page):
        self.pages = [page]
        self.closed = False

    def close(self):
        self.closed = True


class FakeChromium:
    def __init__(self, contexts):
        self.contexts = contexts
        self.calls = []

    def launch_persistent_context(self, profile, **options):
        self.calls.append((profile, options))
        return self.contexts[len(self.calls) - 1]


def test_proxy_failure_retries_dedicated_chrome_with_direct_connection(tmp_path):
    failed = FakeBrowserContext(FakeGotoPage("net::ERR_PROXY_CONNECTION_FAILED"))
    direct = FakeBrowserContext(FakeGotoPage())
    chromium = FakeChromium([failed, direct])
    playwright = type("FakePlaywright", (), {"chromium": chromium})()
    output = StringIO()
    context, page = _launch_chat_context(playwright, tmp_path / "profile", output)
    assert _is_proxy_connection_failure("NET::err_proxy_connection_failed")
    assert failed.closed
    assert context is direct and page is direct.pages[0]
    assert chromium.calls[0][1]["args"] is None
    assert chromium.calls[0][1]["channel"] == "chrome"
    assert chromium.calls[1][1]["args"] == ["--no-proxy-server"]
    assert "proxy_bypassed" in output.getvalue()
