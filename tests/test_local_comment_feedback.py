"""Local test buttons must report paint outcomes, independently of AI budgets."""
import time
from types import SimpleNamespace

import pytest

from shadowcommentator.app.main import ApplicationController
from shadowcommentator.contracts import Comment


def controller():
    app = ApplicationController.__new__(ApplicationController)
    app.pending_ui, app.pending_local = {}, {}
    app.sent, app.history, app.statuses, app.submissions = [], [], [], []
    app.runtime = SimpleNamespace(generation=7, send=lambda *args: app.sent.append(args))
    app.panel = SimpleNamespace(append_comment=lambda *args: app.history.append(args),
                                update_status=lambda status: app.statuses.append(status))
    location = {'placement_ok': True, 'target_monitor': 'TEST_SCREEN', 'standalone': True}
    app.overlay = SimpleNamespace(
        location_status=lambda: location,
        add_comment=lambda *args, **kwargs: app.submissions.append((args, kwargs)) or True)
    return app, location


def test_manual_test_only_enters_recent_list_after_paint_not_queue():
    app, location = controller()
    app.display_comment(Comment('合成测试', simulated=True))
    assert app.history == [] and app.sent == []
    trace = app.submissions[0][1]['trace_id']
    assert not app.submissions[0][1].get('start_visible', False)
    assert trace.startswith('local-') and trace in app.pending_local
    app.on_comment_visible(trace, time.monotonic(), location)
    assert app.history == [('合成测试', 'normal', True)]
    assert not app.pending_local and app.sent == []
    assert '已绘制' in app.statuses[-1]['test_overlay']
    app.on_comment_visible(trace, time.monotonic(), location)
    assert len(app.history) == 1


def test_rejected_test_has_specific_failure_and_never_records_success():
    app, location = controller()
    def reject(*args, **kwargs):
        app.on_comment_failed(kwargs['trace_id'], 'paused', location)
        return False
    app.overlay.add_comment = reject
    app.display_comment(Comment('不应显示', simulated=True))
    assert app.history == [] and app.sent == [] and not app.pending_local
    assert '滚动已暂停' in app.statuses[-1]['test_overlay']


def test_local_timeout_cancels_pending_trace_and_reports_failure(monkeypatch):
    app, location = controller()
    app.display_comment(Comment('绘制超时', simulated=True))
    trace = next(iter(app.pending_local))
    comment, deadline = app.pending_local[trace]
    app.pending_local[trace] = (comment, deadline - 4)
    cancellations = []
    app.overlay.active_count = 1
    app.overlay.cancel_trace = lambda *args: cancellations.append(args)
    app.overlay.native_status = {'exclude_from_capture': True}
    app.config = SimpleNamespace(capture_exclusion_verified=True)
    app.update_overlay_count()
    assert cancellations == [(trace, 'paint_timeout')]
    assert not app.pending_local and not app.history and not app.sent
    assert any('3秒内' in status.get('test_overlay', '') for status in app.statuses)


def test_failed_local_does_not_consume_or_cancel_automatic_pending():
    app, location = controller()
    app.pending_ui['automatic'] = (Comment('真实候选', trace_id='automatic'), 7)
    app.display_comment(Comment('本地模拟', simulated=True))
    app.on_comment_failed(next(iter(app.pending_local)), 'lanes_full', location)
    assert 'automatic' in app.pending_ui and not app.sent
    assert '轨道已满' in app.statuses[-1]['test_overlay']


def test_automatic_comment_still_waits_for_ack_and_sends_runtime_receipt():
    app, location = controller()
    location['standalone'] = False
    app.display_comment(Comment('真实候选', trace_id='automatic'))
    assert not app.history and not app.pending_local
    assert app.sent[0][0] == 'comment_submitted'
    app.on_comment_visible('automatic', time.monotonic(), location)
    assert app.history == [('真实候选', 'normal', False)]
    assert app.sent[-1][0] == 'comment_visible'


@pytest.mark.parametrize('style', ['normal', 'encourage', 'praise', 'roast', 'hint', 'surprise', 'knowledge'])
def test_styles_do_not_inject_color_or_center_entry_into_local_or_auto(style):
    app, location = controller()
    app.display_comment(Comment('手动同样右入', style=style, simulated=True))
    local_options = app.submissions[-1][1]
    location['standalone'] = False
    app.display_comment(Comment('自动同样右入', style=style, trace_id='auto-' + style))
    auto_options = app.submissions[-1][1]
    assert 'color' not in local_options and 'color' not in auto_options
    assert not local_options.get('start_visible', False)
    assert not auto_options.get('start_visible', False)


def test_position_button_waits_for_ack_without_inserting_fake_history():
    app, location = controller()
    traces = []
    app.overlay.add_position_test = lambda **kwargs: traces.append(kwargs['trace_id']) or True
    app.action('test_overlay_position', {})
    assert not app.history and not app.sent
    assert '等待绘制' in app.statuses[-1]['test_overlay']
    app.on_comment_visible(traces[0], time.monotonic(), location)
    assert not app.history and not app.pending_local
    assert '已绘制' in app.statuses[-1]['test_overlay']
