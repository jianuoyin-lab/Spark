"""Spark sends only a selected list after preview confirmation."""
import json

from mooner.models import SparkContact, SparkStatus
from mooner.spark import SparkRepository
from spark_standalone import launch


def _input(monkeypatch, answers):
    responses = iter(answers)
    monkeypatch.setattr("builtins.input", lambda _prompt: next(responses))


def _no_worker(monkeypatch):
    monkeypatch.setattr(launch, "_worker", lambda *_a, **_k: (_ for _ in ()).throw(AssertionError("worker started")))
    monkeypatch.setattr(launch, "chrome_available", lambda: True)


def test_worker_keeps_local_failure_summary_after_exit(monkeypatch, tmp_path):
    def fake_worker(_profile, _source, sink, **_options):
        for event in (
            {"event": "contact_result", "status": "success", "display_name": "Alpha"},
            {"event": "contact_result", "status": "failed", "display_name": "Beta",
             "conversation_key": "private-id", "error": "未找到会话\nCall log: private trace"},
        ):
            sink.write(json.dumps(event) + "\n")
        return 0

    monkeypatch.setattr(launch, "spark_worker_main", fake_worker)
    received = []
    code, events = launch._worker("send", tmp_path / "chrome-profile", on_event=received.append)
    assert code == 0 and received == events
    log = json.loads((tmp_path / "send-failures.jsonl").read_text(encoding="utf-8"))
    assert log.keys() == {"time", "event", "friend", "reason"}
    assert log["friend"] == "Beta" and log["reason"] == "未找到会话"


def test_recovered_timeout_logged_as_pending_but_counted_only_as_success(monkeypatch, tmp_path, capsys):
    from threading import Event
    from mooner import spark

    def fake_worker(_profile, source, sink, *, cancelled):
        return spark._send_batch(None, json.loads(source.readline())["items"], cancelled, sink)

    attempts = []

    def send(_page, item, _cancelled):
        attempts.append(item["conversation_key"])
        if len(attempts) < 3:
            raise TimeoutError("Timeout 5000ms exceeded.\nCall log: private trace")

    monkeypatch.setattr(launch, "spark_worker_main", fake_worker)
    monkeypatch.setattr(spark, "_send_one", send)
    cancelled = Event()
    monkeypatch.setattr(cancelled, "wait", lambda _: False)
    items = [{"conversation_key": "a", "display_name": "Alpha", "message": "hello"}]
    code, events = launch._worker("send", tmp_path / "profile", items, cancelled=cancelled)
    assert code == 0 and attempts == ["a"] * 3
    log = json.loads((tmp_path / "send-failures.jsonl").read_text(encoding="utf-8"))
    assert log["event"] == "retry_pending" and log["reason"] == "Timeout 5000ms exceeded."
    launch._report(events)
    assert "成功 1 位，失败 0 位" in capsys.readouterr().out


def test_preview_and_empty_menu_do_not_touch_account(monkeypatch, tmp_path, capsys):
    root = tmp_path / "independent"
    monkeypatch.setenv("SPARK_DATA_ROOT", str(root))
    _no_worker(monkeypatch)
    assert launch.main(["--preview"]) == 0
    assert launch.main(["--dry-run"]) == 0
    _input(monkeypatch, ["", "q"])
    assert launch.main([]) == 0
    assert not root.exists()
    assert "待续名单为空" in capsys.readouterr().out


def test_cached_plan_opens_preview_without_scanning(monkeypatch, tmp_path, capsys):
    root = tmp_path / "independent"
    monkeypatch.setenv("SPARK_DATA_ROOT", str(root))
    repository = SparkRepository(root / "spark.sqlite3")
    repository.save_contacts([
        SparkContact("a", "Alpha", streak_days=2, selected=True),
        SparkContact("b", "Beta", streak_days=4, selected=False),
    ])
    _no_worker(monkeypatch)
    _input(monkeypatch, ["1", "n", "q"])
    assert launch.main([]) == 0
    output = capsys.readouterr().out
    assert "待续 1 位" in output
    assert "发送预览" in output


def test_no_edit_remove_and_reselect_renews_preview(monkeypatch, tmp_path, capsys):
    root = tmp_path / "independent"
    monkeypatch.setenv("SPARK_DATA_ROOT", str(root))
    repository = SparkRepository(root / "spark.sqlite3")
    repository.save_contacts([
        SparkContact("a", "Alpha", streak_days=2, selected=True),
        SparkContact("b", "Beta", streak_days=3, selected=True),
        SparkContact("c", "Gamma", streak_days=4),
    ])
    _no_worker(monkeypatch)
    _input(monkeypatch, ["2", "-2", "+1", "", "q"])
    assert launch.main([]) == 0
    assert [item.display_name for item in repository.contacts() if item.selected] == ["Gamma", "Alpha"]
    assert capsys.readouterr().out.count("联系人名单") >= 3


def test_scan_edit_preview_wrong_phrase_never_sends(monkeypatch, tmp_path, capsys):
    root = tmp_path / "independent"
    monkeypatch.setenv("SPARK_DATA_ROOT", str(root))
    monkeypatch.setattr(launch, "chrome_available", lambda: True)
    calls = []
    def fake_worker(action, _profile, items=None):
        calls.append((action, items))
        return 0, [{"event": "contacts", "contacts": [
            {"conversation_key": "a", "display_name": "Alpha", "streak_days": 3},
            {"conversation_key": "b", "display_name": "Beta", "streak_days": 5},
        ]}]
    monkeypatch.setattr(launch, "_worker", fake_worker)
    _input(monkeypatch, ["3", "2", "+1,2", "-1", "", "1", "t", "demo message", "no", "q"])
    assert launch.main([]) == 0
    assert [action for action, _ in calls] == ["scan"]
    assert [item.display_name for item in SparkRepository(root / "spark.sqlite3").contacts() if item.selected] == ["Beta"]
    assert "发送预览" in capsys.readouterr().out
    assert not (root / "chrome-profile").exists()


def test_preview_confirmation_sends_custom_text_with_mock(monkeypatch, tmp_path):
    root = tmp_path / "independent"
    monkeypatch.setenv("SPARK_DATA_ROOT", str(root))
    monkeypatch.setattr(launch, "chrome_available", lambda: True)
    calls = []
    def fake_worker(action, _profile, items=None):
        calls.append((action, items))
        if action == "scan":
            return 0, [{"event": "contacts", "contacts": [
                {"conversation_key": "a", "display_name": "Alpha", "streak_days": 3}
            ]}]
        return 0, [{"event": "contact_result", "conversation_key": "a",
                    "display_name": "Alpha", "status": "success"}]
    monkeypatch.setattr(launch, "_worker", fake_worker)
    _input(monkeypatch, ["3", "2", "+1", "", "1", "t", "demo message", "y", "q"])
    assert launch.main([]) == 0
    assert [action for action, _ in calls] == ["scan", "send"]
    assert calls[1][1][0]["message"] == "demo message"
    assert SparkRepository(root / "spark.sqlite3").sent_today("a")


def test_one_sends_cached_default_emoji_after_one_confirmation(monkeypatch, tmp_path):
    root = tmp_path / "independent"
    monkeypatch.setenv("SPARK_DATA_ROOT", str(root))
    repository = SparkRepository(root / "spark.sqlite3")
    repository.save_contacts([SparkContact("a", "Alpha", streak_days=2, selected=True)])
    monkeypatch.setattr(launch, "chrome_available", lambda: True)
    calls = []
    def fake_worker(action, _profile, items=None):
        calls.append((action, items))
        return 0, [{"event": "contact_result", "conversation_key": "a",
                    "display_name": "Alpha", "status": "success"}]
    monkeypatch.setattr(launch, "_worker", fake_worker)
    _input(monkeypatch, ["1", "y", "q"])
    assert launch.main([]) == 0
    assert [action for action, _ in calls] == ["send"]
    assert calls[0][1][0]["native_emoji"] == launch.NATIVE_SPARK_EMOJI


def test_retry_skips_successful_contacts_and_sends_pending_only(monkeypatch, tmp_path, capsys):
    repository = SparkRepository(tmp_path / "spark.sqlite3")
    repository.record_result("a", "Alpha", SparkStatus.SUCCESS)
    contacts = [
        SparkContact("a", "Alpha", streak_days=2, selected=True),
        SparkContact("b", "Beta", streak_days=3, selected=True),
    ]
    calls = []
    def fake_worker(action, _profile, items=None):
        calls.append((action, items))
        return 0, [{"event": "contact_result", "conversation_key": "b",
                    "display_name": "Beta", "status": "success"}]
    monkeypatch.setattr(launch, "_worker", fake_worker)
    _input(monkeypatch, ["y"])
    launch._send_menu(contacts, tmp_path / "chrome-profile", repository)
    assert len(calls) == 1 and calls[0][0] == "send"
    assert [item["display_name"] for item in calls[0][1]] == ["Beta"]
    assert "已跳过今天成功的 1 位好友" in capsys.readouterr().out
    assert repository.sent_today("b")
