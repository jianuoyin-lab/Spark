"""The desktop window stays local until the user starts an action."""
import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication

from mooner.models import SparkContact, SparkStatus
from mooner.spark import SparkRepository
from spark_standalone import desktop


def _app():
    return QApplication.instance() or QApplication([])


def test_opening_desktop_does_not_create_data_or_start_worker(monkeypatch, tmp_path):
    app = _app()
    root = tmp_path / "spark"
    monkeypatch.setattr(desktop, "chrome_available", lambda: True)
    monkeypatch.setattr(desktop, "_worker", lambda *_args: (_ for _ in ()).throw(AssertionError("worker started")))
    window = desktop.SparkWindow(root)
    assert window.summary.text() == "未加载好友"
    assert not root.exists()
    window.close()
    app.processEvents()


def test_list_checkbox_persists_and_successful_contact_is_skipped(monkeypatch, tmp_path):
    app = _app()
    root = tmp_path / "spark"
    repo = SparkRepository(root / "spark.sqlite3")
    repo.save_contacts([
        SparkContact("a", "Alpha", streak_days=3, selected=True),
        SparkContact("b", "Beta", streak_days=2),
    ])
    repo.record_result("a", "Alpha", SparkStatus.SUCCESS)
    monkeypatch.setattr(desktop, "chrome_available", lambda: True)
    window = desktop.SparkWindow(root)
    assert "今日已续 1" in window.summary.text()
    beta = next(item for item in window.contacts if item.conversation_key == "b")
    window._toggle_contact(beta, True)
    assert {item.conversation_key for item in repo.contacts() if item.selected} == {"a", "b"}
    assert [item.display_name for item in desktop.pending_contacts(window.contacts, repo)] == ["Beta"]
    assert window.select_all_button.text() == "清空"
    window._toggle_all()
    assert not [item for item in repo.contacts() if item.selected]
    window._toggle_all()
    assert {item.conversation_key for item in repo.contacts() if item.selected} == {"a", "b"}
    window.close()
    app.processEvents()


def test_refresh_keeps_selection_and_updates_visible_list(monkeypatch, tmp_path):
    app = _app()
    root = tmp_path / "spark"
    repo = SparkRepository(root / "spark.sqlite3")
    repo.save_contacts([SparkContact("a", "Alpha", streak_days=2, selected=True)])
    monkeypatch.setattr(desktop, "chrome_available", lambda: True)
    window = desktop.SparkWindow(root)
    window._finished("scan", 0, [{"event": "contacts", "contacts": [
        {"conversation_key": "a", "display_name": "Alpha", "streak_days": 4},
        {"conversation_key": "b", "display_name": "Beta", "streak_days": 1},
    ]}])
    assert {item.conversation_key for item in repo.contacts() if item.selected} == {"a"}
    assert window.summary.text() == "已选 1 / 2"
    window.close()
    app.processEvents()


def test_start_send_uses_cached_selection_without_scanning(monkeypatch, tmp_path):
    app = _app()
    root = tmp_path / "spark"
    repo = SparkRepository(root / "spark.sqlite3")
    repo.save_contacts([SparkContact("a", "Alpha", streak_days=2, selected=True)])
    monkeypatch.setattr(desktop, "chrome_available", lambda: True)
    window = desktop.SparkWindow(root)
    calls = []
    monkeypatch.setattr(window, "_run", lambda action, items=None: calls.append(action))
    monkeypatch.setattr(window, "_confirm_send", lambda: calls.append("confirm"))
    window.start_send()
    assert calls == ["confirm"]
    window.close()
    app.processEvents()


def test_search_filter_and_dynamic_cta_and_confirm_dialog(monkeypatch, tmp_path):
    app = _app()
    root = tmp_path / "spark"
    repo = SparkRepository(root / "spark.sqlite3")
    repo.save_contacts([
        SparkContact("a", "林晚星", streak_days=10, selected=True),
        SparkContact("b", "陈子昂", streak_days=5, selected=True),
        SparkContact("c", "周小满", streak_days=3, selected=False),
        SparkContact("d", "陆沉舟", streak_days=2, selected=False),
        SparkContact("e", "苏听雨", streak_days=1, selected=False),
    ])
    repo.record_result("a", "林晚星", SparkStatus.SUCCESS)
    monkeypatch.setattr(desktop, "chrome_available", lambda: True)
    window = desktop.SparkWindow(root)
    assert window.start_button.text() == "续火花 (1)"

    window.search_input.setText("陈")
    app.processEvents()
    visible_names = [row.contact.display_name for row in window._rows if not row.isHidden()]
    assert visible_names == ["陈子昂"]

    pending = desktop.pending_contacts(window.contacts, repo)
    dialog = desktop.ConfirmSendDialog(pending, window)
    assert dialog.custom_message() == ""
    assert dialog.confirm.isEnabled()
    dialog.text_tab.click()
    assert not dialog.confirm.isEnabled()
    dialog.message_input.setText("早安")
    assert dialog.confirm.isEnabled()
    assert dialog.custom_message() == "早安"
    dialog.emoji_tab.click()
    assert dialog.custom_message() == ""
    dialog.close()
    window.close()
    app.processEvents()


def test_capsule_preview_expand_remove_collapse_preserves_state(monkeypatch, tmp_path):
    app = _app()
    root = tmp_path / "spark"
    repo = SparkRepository(root / "spark.sqlite3")
    repo.save_contacts([
        SparkContact("a", "星河", streak_days=120, selected=True),
        SparkContact("b", "测试好友", streak_days=60, selected=True),
        SparkContact("c", "晨光", streak_days=30, selected=False),
    ])
    monkeypatch.setattr(desktop, "chrome_available", lambda: True)
    window = desktop.SparkWindow(root)
    window.show()
    app.processEvents()

    window._toggle_selected_preview()
    assert window.preview_overlay.is_open
    assert "已选 2 位" in window.preview_overlay.title_label.text()

    beta = next(c for c in window.contacts if c.conversation_key == "b")
    window._remove_from_preview(beta)
    assert {c.conversation_key for c in repo.contacts() if c.selected} == {"a"}
    assert "已选 1 位" in window.preview_overlay.title_label.text()

    window._close_preview()
    assert not window.preview_overlay.is_open
    assert {c.conversation_key for c in window.contacts if c.selected} == {"a"}
    window.close()
    app.processEvents()


def test_partial_failure_marks_failed_row_and_progress_updates_live(monkeypatch, tmp_path):
    app = _app()
    root = tmp_path / "spark"
    repo = SparkRepository(root / "spark.sqlite3")
    repo.save_contacts([
        SparkContact("a", "星河", streak_days=120, selected=True),
        SparkContact("b", "测试好友", streak_days=60, selected=True),
    ])
    monkeypatch.setattr(desktop, "chrome_available", lambda: True)
    window = desktop.SparkWindow(root)
    window._send_total = 2
    window._on_progress("send", {"event": "contact_started", "index": 0, "display_name": "星河"})
    assert window.start_button.text() == "停止 · 1/2"

    window._finished("send", 1, [
        {"event": "contact_result", "conversation_key": "a", "display_name": "星河", "status": "success", "error": ""},
        {"event": "contact_result", "conversation_key": "b", "display_name": "测试好友", "status": "failed", "error": "标题未匹配"},
    ])
    assert window._row_by_key["a"].state_label.text() == "已续"
    assert window._row_by_key["b"].state_label.text() == "失败"
    assert "标题未匹配" in window._row_by_key["b"].state_label.toolTip()
    assert window.start_button.text() == "重试失败 (1)"
    assert [c.display_name for c in desktop.pending_contacts(window.contacts, repo)] == ["测试好友"]

    # Completing the retry shows green confirmation state on the button
    window._finished("send", 0, [
        {"event": "contact_result", "conversation_key": "b", "display_name": "测试好友", "status": "success", "error": ""},
    ])
    assert window.start_button.text() == "已发送 1 位"
    window.close()
    app.processEvents()


def test_auto_retry_progress_counts_only_final_result(monkeypatch, tmp_path):
    app = _app()
    root = tmp_path / "spark"
    repo = SparkRepository(root / "spark.sqlite3")
    repo.save_contacts([SparkContact("a", "星河", streak_days=120, selected=True)])
    monkeypatch.setattr(desktop, "chrome_available", lambda: True)
    window = desktop.SparkWindow(root)
    window._send_total = 1
    target = {"index": 0, "conversation_key": "a", "display_name": "星河"}
    window._on_progress("send", dict(target, event="retry_pending", error="timeout"))
    assert window._row_by_key["a"].state_label.text() == "待重试"
    assert "自动重试" in window._status_override[0]
    assert window._send_done == 0 and not window._failed_reasons
    window._on_progress("send", dict(target, event="contact_started", retrying=True))
    assert window._row_by_key["a"].state_label.text() == "重试中"
    assert window.start_button.text() == "停止 · 重试中"
    result = dict(target, event="contact_result", retrying=True, status="success")
    window._on_progress("send", result)
    assert window._send_done == 1 and window._row_by_key["a"].state_label.text() == "已续"
    window._finished("send", 0, [result])
    assert "自动重试成功 1 位" in window._status_override[0]
    assert not desktop.pending_contacts(window.contacts, repo)
    window.close()
    app.processEvents()


def test_filters_keep_hidden_selection_and_scope_confirmation(monkeypatch, tmp_path):
    app = _app()
    repo = SparkRepository(tmp_path / "spark.sqlite3")
    repo.save_contacts([SparkContact(k, k, streak_days=9-i, selected=k!="c") for i,k in enumerate("abcd")])
    repo.record_result("a", "a", SparkStatus.SUCCESS)
    window = desktop.SparkWindow(tmp_path)
    window._failed_reasons["b"] = "timeout"
    window._show_contacts()
    window.list_filter.set_index(1)
    assert window.select_all_button._partial
    assert [c.display_name for c in window._visible_contacts()] == ["b", "c", "d"]
    window.search_input.setText("c")
    window._toggle_all()
    assert all(c.selected for c in repo.contacts())
    window._toggle_all()
    assert [c.display_name for c in repo.contacts() if c.selected] == ["a", "b", "d"]
    window.search_input.setText("")
    window.list_filter.set_index(2)
    assert window.start_button.text() == "重试失败 (1)"
    sent = []
    monkeypatch.setattr(desktop.ConfirmSendDialog, "exec", lambda _: desktop.QDialog.DialogCode.Accepted)
    monkeypatch.setattr(window, "_run", lambda action, items: sent.extend(items))
    window.start_send()
    assert [item["conversation_key"] for item in sent] == ["b"]
    window._finished("send", 1, [{"event": "cancelled"}])
    window.list_filter.set_index(0)
    assert len(window._visible_contacts()) == 4
    window.close()
    app.processEvents()


def test_effects_are_click_through_and_stop_when_idle(tmp_path, monkeypatch):
    from PySide6.QtCore import QPointF
    from spark_standalone import effects
    app = _app()
    window = desktop.SparkWindow(tmp_path)
    window.show()
    app.processEvents()
    fx = window.fx
    monkeypatch.setattr(effects, "animations_enabled", lambda: True)
    for kind in ("launch", "spark", "rewind", "clock", "confirm", "remove", "fail", "scroll",
                 "clear", "min", "max", "close", "fold", "stack", "type", "alert", "brake", "portal"):
        fx.play(kind, window.login_button, end=QPointF(10, 1))
    assert fx.clock.isActive()
    for cue in fx.cues:
        cue.start -= 0.2
    assert not window.grab().isNull()
    assert window.childAt(fx.bounds(window.login_button).center().toPoint()) is window.login_button
    for cue in fx.cues:
        cue.start -= 2
    fx._tick()
    assert not fx.clock.isActive() and fx.isHidden()
    window.close()
    app.processEvents()


def test_reduced_motion_env_disables_animation_durations(monkeypatch):
    monkeypatch.setenv("SPARK_REDUCED_MOTION", "1")
    assert not desktop.animations_enabled()
    assert desktop.anim_ms(220) == 0


def test_frameless_window_and_smooth_progress_bar_real_updates(monkeypatch, tmp_path):
    from PySide6.QtCore import Qt

    app = _app()
    root = tmp_path / "spark"
    repo = SparkRepository(root / "spark.sqlite3")
    repo.save_contacts([
        SparkContact("a", "星河", streak_days=120, selected=True),
        SparkContact("b", "测试好友", streak_days=60, selected=True),
    ])
    monkeypatch.setattr(desktop, "chrome_available", lambda: True)
    window = desktop.SparkWindow(root)
    assert bool(window.windowFlags() & Qt.WindowType.FramelessWindowHint)
    assert not window.progress_bar.isVisible()

    # Scan stages advance smooth progress bar from real events only
    window.progress_bar.start_progress(0.10)
    window._on_progress("scan", {"event": "scan_stage", "stage": "loading", "progress": 0.35, "message": "正在加载好友列表…"})
    assert window.progress_bar.current_value == 0.35
    window._on_progress("scan", {"event": "scan_stage", "stage": "scanning", "progress": 0.72, "message": "正在读取火花天数…"})
    assert window.progress_bar.current_value == 0.72

    # Send events advance real ratio
    window._send_total = 2
    window._send_done = 0
    window._on_progress("send", {"event": "contact_result", "conversation_key": "a", "display_name": "星河", "status": "success"})
    assert window.progress_bar.current_value == 0.5
    window._on_progress("send", {"event": "contact_result", "conversation_key": "b", "display_name": "测试好友", "status": "success"})
    assert window.progress_bar.current_value == 1.0
    window.close()
    app.processEvents()


def test_spring_driver_interruptibility_and_reduced_motion(monkeypatch):
    from spark_standalone import motion_widgets

    _app()
    monkeypatch.setattr(motion_widgets, "animations_enabled", lambda: True)
    driver = motion_widgets.SpringDriver(0.0, stiffness=320.0, damping=24.0)
    driver.animate_to(1.0, impulse=1.0)
    assert driver._timer.isActive()

    # Step several ticks partway toward 1.0
    for _ in range(6):
        driver._last_ts -= 0.016
        driver._step()
    mid_val = driver.value
    mid_vel = driver.velocity
    assert 0.05 < mid_val < 1.0
    assert mid_vel > 0.0

    # Interrupt mid-flight and reverse to 0.0 — must preserve position without snapping
    driver.animate_to(0.0)
    assert driver.value == mid_val
    # Simulate stepping with deterministic time deltas until settled
    for _ in range(240):
        if not driver._timer.isActive():
            break
        driver._last_ts -= 0.016
        driver._step()
    assert driver.value == 0.0
    assert not driver._timer.isActive()

    # Under reduced motion, animate_to snaps immediately
    monkeypatch.setattr(motion_widgets, "animations_enabled", lambda: False)
    driver.animate_to(1.0)
    assert driver.value == 1.0
    assert not driver._timer.isActive()


def test_differentiated_motion_controls_and_empty_search_and_waves(monkeypatch, tmp_path):
    from spark_standalone import motion_widgets

    app = _app()
    root = tmp_path / "spark"
    repo = SparkRepository(root / "spark.sqlite3")
    repo.save_contacts([
        SparkContact("a", "林晚星", streak_days=10, selected=False),
        SparkContact("b", "陈子昂", streak_days=5, selected=False),
        SparkContact("c", "周小满", streak_days=3, selected=False),
    ])
    monkeypatch.setattr(desktop, "chrome_available", lambda: True)
    window = desktop.SparkWindow(root)

    # SelectAllButton toggles semantic mode cleanly
    assert window.select_all_button.text() == "全选"
    window._toggle_all()
    assert window.select_all_button.text() == "清空"
    assert all(c.selected for c in window.contacts)

    # Empty search shows calm "无匹配好友" state and clears cleanly
    window.search_input.setText("不存在的昵称XYZ")
    app.processEvents()
    assert window._no_match_label is not None
    assert not window._no_match_label.isHidden()
    window.search_input.setText("")
    app.processEvents()
    assert window._no_match_label.isHidden()

    # RefreshButton spinning and coasting stop (under active animations)
    monkeypatch.setattr(motion_widgets, "animations_enabled", lambda: True)
    window.refresh_button.set_spinning(True)
    assert window.refresh_button._spinning
    assert window.refresh_button._spin_anim.state() == window.refresh_button._spin_anim.State.Running
    window.refresh_button._on_angle(145.0)
    window.refresh_button.set_spinning(False)
    assert not window.refresh_button._spinning
    assert window.refresh_button._wind_anim.state() == window.refresh_button._wind_anim.State.Running
    assert window.refresh_button._wind_anim.startValue() == 145.0
    assert window.refresh_button._wind_anim.endValue() == 360.0

    # LoginButton waiting breathing pulse
    window.login_button.set_waiting(True)
    assert window.login_button._waiting
    window.login_button.set_waiting(False)
    assert not window.login_button._waiting

    # SendActionButton 4 semantic states
    window.start_button.set_busy_shimmer(True)
    window.start_button.setText("发送中 1/3")
    assert window.start_button._busy_mode
    window.start_button.set_busy_shimmer(False)
    window.start_button.set_count_label("重试失败", 1, retry=True)
    assert window.start_button._retry_mode
    window.start_button.set_success_state(True, "已发送 3 位")
    assert window.start_button._success_mode
    assert not window.start_button._retry_mode
    window.start_button.set_success_state(False)
    assert not window.start_button._success_mode

    # DialogActionButton distinct roles
    cancel_btn = motion_widgets.DialogActionButton("取消", role="cancel")
    confirm_btn = motion_widgets.DialogActionButton("发送", role="confirm")
    assert cancel_btn.role == "cancel"
    assert confirm_btn.role == "confirm"

    # Single-row toggle cancels pending waves without error
    window._toggle_all()
    window._toggle_contact(window.contacts[0], True, window._rows[0])
    assert window.contacts[0].selected

    window.close()
    app.processEvents()


def test_nchittest_resize_edges_dpi_and_multimonitor():
    from spark_standalone import motion_widgets as mw

    # Normal monitor, 150% DPI (border = 8px)
    left, top, right, bottom, border = 100, 100, 620, 700, 8
    # Interior list area must ALWAYS return None (client area, never resize cursor)
    assert mw.hit_test_resize_edges(108, 108, left, top, right, bottom, border) is None
    assert mw.hit_test_resize_edges(360, 400, left, top, right, bottom, border) is None
    assert mw.hit_test_resize_edges(611, 400, left, top, right, bottom, border) is None
    # Exact edges and corners
    assert mw.hit_test_resize_edges(100, 300, left, top, right, bottom, border) == mw.HTLEFT
    assert mw.hit_test_resize_edges(619, 300, left, top, right, bottom, border) == mw.HTRIGHT
    assert mw.hit_test_resize_edges(300, 100, left, top, right, bottom, border) == mw.HTTOP
    assert mw.hit_test_resize_edges(300, 699, left, top, right, bottom, border) == mw.HTBOTTOM
    assert mw.hit_test_resize_edges(102, 102, left, top, right, bottom, border) == mw.HTTOPLEFT
    assert mw.hit_test_resize_edges(618, 102, left, top, right, bottom, border) == mw.HTTOPRIGHT
    assert mw.hit_test_resize_edges(102, 698, left, top, right, bottom, border) == mw.HTBOTTOMLEFT
    assert mw.hit_test_resize_edges(618, 698, left, top, right, bottom, border) == mw.HTBOTTOMRIGHT

    # Secondary monitor on left with negative physical coordinates
    assert mw.hit_test_resize_edges(-1920, -400, -1920, -600, -1400, 0, 6) == mw.HTLEFT
    assert mw.hit_test_resize_edges(-1660, -300, -1920, -600, -1400, 0, 6) is None


def test_send_busy_allows_scroll_search_live_updates_blocks_mutation_and_keeps_scroll(monkeypatch, tmp_path):
    import threading
    import time
    from PySide6.QtCore import QPoint, QPointF, Qt
    from PySide6.QtGui import QMouseEvent, QWheelEvent

    app = _app()
    root = tmp_path / "spark"
    repo = SparkRepository(root / "spark.sqlite3")
    contacts = [
        SparkContact(f"k{i}", f"好友{i:02d}", streak_days=100 - i, selected=(i < 15))
        for i in range(25)
    ]
    repo.save_contacts(contacts)
    monkeypatch.setattr(desktop, "chrome_available", lambda: True)

    step1 = threading.Event()
    finish_gate = threading.Event()

    def mock_worker(action, profile, items, on_event=None):
        assert action == "send"
        events = []
        for idx, item in enumerate(items[:3]):
            ev_start = {"event": "contact_started", "index": idx, "display_name": item["display_name"]}
            if on_event:
                on_event(ev_start)
            status = "failed" if idx == 1 else "success"
            ev_res = {
                "event": "contact_result",
                "conversation_key": item["conversation_key"],
                "display_name": item["display_name"],
                "status": status,
                "error": "模拟发送超时" if status == "failed" else "",
            }
            events.append(ev_res)
            if on_event:
                on_event(ev_res)
            if idx == 0:
                step1.set()
                finish_gate.wait(timeout=3.0)
        return (1, events)

    monkeypatch.setattr(desktop, "_worker", mock_worker)

    window = desktop.SparkWindow(root)
    window.show()
    app.processEvents()

    items = [
        {"conversation_key": c.conversation_key, "display_name": c.display_name, "message": "", "native_emoji": "[续火花]"}
        for c in contacts[:3]
    ]
    window._run("send", items)
    assert step1.wait(timeout=3.0)
    app.processEvents()

    # 1. During send: scroll area & search remain enabled, cursor is normal ArrowCursor (never resize cursor)
    assert window.scroll.isEnabled()
    assert window.search_input.isEnabled()
    assert window.cursor().shape() == Qt.CursorShape.ArrowCursor
    assert all(row.isEnabled() for row in window._rows)
    assert all(row._selection_locked for row in window._rows)
    assert all(row.cursor().shape() == Qt.CursorShape.ArrowCursor for row in window._rows)

    # 2. ContactRow must NOT swallow wheel events, and QScrollArea viewport scrolls smoothly during send
    vbar = window.scroll.verticalScrollBar()
    assert vbar.maximum() > 100
    assert vbar.value() == 0
    target_row = window._rows[2]
    row_wheel = QWheelEvent(
        QPointF(80, 20),
        target_row.mapToGlobal(QPointF(80, 20)),
        QPoint(0, 0),
        QPoint(0, -240),
        Qt.MouseButton.NoButton,
        Qt.KeyboardModifier.NoModifier,
        Qt.ScrollPhase.NoScrollPhase,
        False,
    )
    app.sendEvent(target_row, row_wheel)
    assert not row_wheel.isAccepted()

    vp = window.scroll.viewport()
    vp_wheel = QWheelEvent(
        QPointF(80, 120),
        vp.mapToGlobal(QPointF(80, 120)),
        QPoint(0, 0),
        QPoint(0, -240),
        Qt.MouseButton.NoButton,
        Qt.KeyboardModifier.NoModifier,
        Qt.ScrollPhase.NoScrollPhase,
        False,
    )
    app.sendEvent(vp, vp_wheel)
    app.processEvents()
    assert vbar.value() > 0

    # 3. Clicking a row or toggling all during send must NOT mutate the selection list
    before_selected = [c.selected for c in window.contacts]
    click = QMouseEvent(
        QMouseEvent.Type.MouseButtonPress,
        QPointF(40, 20),
        target_row.mapToGlobal(QPointF(40, 20)),
        Qt.MouseButton.LeftButton,
        Qt.MouseButton.LeftButton,
        Qt.KeyboardModifier.NoModifier,
    )
    app.sendEvent(target_row, click)
    window._toggle_all()
    app.processEvents()
    assert [c.selected for c in window.contacts] == before_selected

    # 4. Searching works during send and clearing restores full list
    window.search_input.setText("好友20")
    app.processEvents()
    visible = [r.contact.display_name for r in window._rows if not r.isHidden()]
    assert visible == ["好友20"]
    window.search_input.setText("")
    app.processEvents()

    # 5. Window resize works during send, and scroll position is preserved across live updates & completion
    window.resize(560, 520)
    app.processEvents()
    vbar.setValue(180)
    app.processEvents()
    mid_scroll = vbar.value()
    assert mid_scroll > 0

    finish_gate.set()
    deadline = time.monotonic() + 3.0
    while window.task is not None and time.monotonic() < deadline:
        app.processEvents()
        time.sleep(0.01)
    app.processEvents()

    # Scroll position stayed untouched through live updates AND send completion
    assert vbar.value() == mid_scroll
    assert window._row_by_key["k0"].state_label.text() == "已续"
    assert window._row_by_key["k1"].state_label.text() == "失败"
    assert window._row_by_key["k2"].state_label.text() == "已续"

    # Controls and row cursors recovered cleanly after completion
    assert not window._busy
    assert not window._selection_locked
    assert window.refresh_button.isEnabled()
    assert window.login_button.isEnabled()
    assert window.cursor().shape() == Qt.CursorShape.ArrowCursor
    assert all(row.cursor().shape() == Qt.CursorShape.PointingHandCursor for row in window._rows)

    window.close()
    app.processEvents()


def test_abnormal_task_exit_restores_controls_and_cursor(monkeypatch, tmp_path):
    import time
    from PySide6.QtCore import Qt

    app = _app()
    root = tmp_path / "spark"
    repo = SparkRepository(root / "spark.sqlite3")
    repo.save_contacts([SparkContact("a", "星河", streak_days=120, selected=True)])
    monkeypatch.setattr(desktop, "chrome_available", lambda: True)

    def crashing_worker(*_args, **_kwargs):
        raise RuntimeError("模拟后台异常")

    monkeypatch.setattr(desktop, "_worker", crashing_worker)

    window = desktop.SparkWindow(root)
    window._run("send", [{"conversation_key": "a", "display_name": "星河", "message": "", "native_emoji": "[续火花]"}])
    deadline = time.monotonic() + 3.0
    while window.task is not None and time.monotonic() < deadline:
        app.processEvents()
        time.sleep(0.01)
    app.processEvents()

    assert not window._busy
    assert not window._selection_locked
    assert window.refresh_button.isEnabled()
    assert window.login_button.isEnabled()
    assert window.scroll.isEnabled()
    assert window.cursor().shape() == Qt.CursorShape.ArrowCursor
    assert window._rows[0].cursor().shape() == Qt.CursorShape.PointingHandCursor

    # Also test abnormal _clear_task() when _finished() never ran and an override cursor was left behind
    window._set_busy(True, "send", "发送中", "发送中 0/1")
    app.setOverrideCursor(Qt.CursorShape.WaitCursor)
    window._clear_task()
    assert not window._busy
    assert not window._selection_locked
    assert app.overrideCursor() is None
    assert window.refresh_button.isEnabled()
    assert window._rows[0].cursor().shape() == Qt.CursorShape.PointingHandCursor

    window.close()
    app.processEvents()


def test_close_during_send_cancels_worker_and_exits(monkeypatch, tmp_path):
    import threading
    import time

    app = _app()
    started = threading.Event()
    stopped = threading.Event()

    def worker(action, profile, items, *, cancelled):
        started.set()
        if cancelled.wait(2):
            stopped.set()
        return 1, [{"event": "cancelled", "message": "任务已取消"}]

    monkeypatch.setattr(desktop, "_worker", worker)
    window = desktop.SparkWindow(tmp_path)
    window.show()
    window._run("send", [{"conversation_key": "a"}])
    assert started.wait(2)
    assert window.start_button.isEnabled()
    window.close()
    deadline = time.monotonic() + 3
    while window.isVisible() and time.monotonic() < deadline:
        app.processEvents()
        time.sleep(0.01)
    assert stopped.is_set()
    assert window.task is None
    assert not window.isVisible()
