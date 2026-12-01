#!/usr/bin/env python3
"""中科大高新地点学术报告常驻脚本（Microsoft Edge）。check 只读预览，start 正式运行。"""

import argparse
import base64
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from email.message import EmailMessage
import errno
import hashlib
from html import escape
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from importlib.util import find_spec
import json
import logging
import os
from pathlib import Path
import re
import signal
import smtplib
import sqlite3
import ssl
import subprocess
import sys
from tempfile import NamedTemporaryFile
from threading import Event
import time
import tomllib
import unicodedata
from urllib.parse import urlparse
from urllib.request import ProxyHandler, build_opener
import webbrowser


IS_WINDOWS = os.name == 'nt'
if IS_WINDOWS:
    import msvcrt
else:
    import fcntl


PORTAL = 'https://yjs1.ustc.edu.cn/gsapp/sys/yjsemaphome/portal/index.do?forceCas=1'
PORTAL_HOST = 'yjs1.ustc.edu.cn'
AUTH_HOST = 'id.ustc.edu.cn'
FRAME = '#iframeContent_xsbgglappustcxsbgxk'
UNSELECTED = 'wxbg-index-table'
SELECTED = 'yxbg-index-table'
BEIJING = timezone(timedelta(hours=8))
SCRIPT_DIR = Path(__file__).resolve().parent
USER_STATE_DIR = Path(os.environ.get('XDG_STATE_HOME') or Path.home() / '.local' / 'state') / 'ustc-report-slayer'
LEGACY_STATE_DIR = SCRIPT_DIR / 'state'
STATE_DIR = LEGACY_STATE_DIR if LEGACY_STATE_DIR.is_dir() else USER_STATE_DIR
CONFIG_PATH = SCRIPT_DIR / 'config.toml'
DEFAULT_INTERVAL = 60
DASHBOARD_PORT = 8765
DASHBOARD_LOCK = 'dashboard.lock'
STATUS_FILE = 'health.json'
STOP = Event()
WORKER_STOP_MARKER = None
LOG = logging.getLogger('ustc-report')
SMTP_HOST = 'smtp.qq.com'
SMTP_PORT = 465
LOCATION_PREFIXES = ('高新', '中国科学技术大学高新校区', '中国科大高新校区', '中科大高新校区',
                     '合肥高新区', '合肥市高新区', '合肥高新技术产业开发区', '合肥市高新技术产业开发区')

GRID_SNAPSHOT = r'''grid => {
    const visible = el => !!el && el.getClientRects().length > 0 &&
        getComputedStyle(el).visibility !== 'hidden';
    const headers = Array.from(grid.querySelectorAll('.jqx-grid-column-header'))
        .map(el => el.textContent.trim());
    const columns = ['报告编码', '地点', '报告时间', '选课截至时间']
        .map(label => headers.indexOf(label));
    if (columns.some(index => index < 0)) return null;
    const capacityColumn = headers.findIndex(label => label.normalize('NFKC').replace(/\s/g, '') === '容量/已选');
    const bodyRows = Array.from(grid.querySelectorAll(`#table${grid.id} tr[role="row"]`));
    const pinnedRows = new Map(Array.from(grid.querySelectorAll(`#pinnedtable${grid.id} tr[role="row"]`))
        .map(row => [row.id, row]));
    const rows = bodyRows.map(row => {
        const pinned = pinnedRows.get(row.id);
        const title = row.querySelector('a[id="viewBgWx"], a[id="viewBgYx"]');
        if (!title || !title.textContent.trim()) return null;
        const [code, place, starts, deadline] = columns.map(index => row.cells[index]?.textContent.trim() ?? '');
        const actions = Array.from(pinned?.querySelectorAll('a[id="selectBg"]') ?? [])
            .filter(el => visible(el) && el.textContent.trim() === '选课' &&
                !el.closest('[disabled], [aria-disabled="true"], .disabled'));
        const capacity = row.cells[capacityColumn]?.textContent.trim() ?? '';
        return { code, title: title.textContent.trim(), place, starts, deadline, row_id: row.id,
            available: actions.length === 1, capacity };
    }).filter(row => row !== null);
    const range = Array.from(grid.querySelectorAll('.bh-pager-num')).find(visible);
    return {rows, range: range?.innerText ?? ''};
}'''

# A jqx row ID denotes a screen position and may be reused while Playwright
# waits for the click. Inspect the same grid again when Edge delivers the event.
ARM_CLICK_GUARD = r'''(grid, expected) => {
    const snapshot = ''' + GRID_SNAPSHOT + r''';
    const state = {blocked: false};
    const guard = event => {
        const button = event.target.closest('a[id="selectBg"]');
        if (!button || !grid.contains(button)) return;
        window.removeEventListener('click', guard, true);
        const row = snapshot(grid)?.rows.find(r => r.row_id === expected.row_id);
        if (row?.available && row.code === expected.code && row.title === expected.title &&
            row.place === expected.place && row.capacity === expected.capacity &&
            row.deadline === expected.deadline && button.closest('tr')?.id === expected.row_id &&
            (expected.expires === null || Date.now() < expected.expires)) return;
        event.preventDefault();
        event.stopImmediatePropagation();
        state.blocked = true;
    };
    window.addEventListener('click', guard, true);
    state.finish = () => {
        window.removeEventListener('click', guard, true);
        return state.blocked;
    };
    return state;
}'''


@dataclass(frozen=True)
class Report:
    code: str
    title: str
    place: str
    starts: str
    deadline: str
    row_id: str = ''
    available: bool = False
    capacity: str = ''


def matching_location(place):
    normalized = re.sub(r'\s+', '', unicodedata.normalize('NFKC', place))
    return normalized.startswith(LOCATION_PREFIXES)


def deadline_time(value):
    try:
        parsed = datetime.fromisoformat(value)
        return parsed.astimezone(BEIJING) if parsed.tzinfo else parsed.replace(tzinfo=BEIJING)
    except ValueError:
        return None


def remaining_seats(value):
    counts = re.fullmatch(r'\s*([0-9]+)\s*/\s*([0-9]+)\s*', unicodedata.normalize('NFKC', value))
    if counts is None:
        return None
    capacity, selected = map(int, counts.groups())
    return max(0, capacity - selected)


def can_enroll(report, now):
    expiry = deadline_time(report.deadline)
    return (bool(report.code) and report.available and matching_location(report.place)
            and (remaining_seats(report.capacity) or 0) > 0 and (expiry is None or expiry > now))


def is_login_notice(text):
    return bool(re.search(r'请重新登[录入]|会话(?:已)?(?:超时|过期|失效)|登[录入](?:状态)?(?:已)?(?:超时|过期|失效)', text))


def is_confirmation(text):
    compact = re.sub(r'\s+', '', text)
    if any(word in compact for word in ('退课', '退选', '取消报名', '取消选课', '取消选择',
                                        '放弃', '验证码', '安全验证', '密码')):
        return False
    return bool(re.search(r'(?:是否|确认|确定)(?:要|要进行|要提交|提交|本次|该|此|进行)?'
                          r'(?:选课|报名|(?:选择|参加|选)(?:该|此|本|这)?[^？?。！!]{0,40}(?:报告|讲座))', compact))


def notice_outcome(text):
    compact = re.sub(r'\s+', '', text)
    if re.search(r'(?:选课|报名|操作)(?:未成功|失败)|(?:人数|名额|容量|报名)已满|无(?:剩余)?名额|名额不足|余量不足|'
                 r'已达(?:到)?.{0,20}上限|选课已截止|不(?:能|可)选课', compact):
        return 'rejected'
    if re.search(r'(?:选课|报名|选择报告|操作)成功|已经选过|已选过该报告|已经报名', compact):
        return 'success'
    return None


def worker_stopping():
    if WORKER_STOP_MARKER is not None and WORKER_STOP_MARKER.exists():
        STOP.set()
    return STOP.is_set()


class Ledger:
    def __init__(self, path):
        self.db = sqlite3.connect(path)
        self.db.execute('''CREATE TABLE IF NOT EXISTS reports (
            code TEXT PRIMARY KEY, title TEXT NOT NULL, place TEXT NOT NULL,
            starts TEXT NOT NULL, deadline TEXT NOT NULL, status TEXT NOT NULL,
            checked_at INTEGER NOT NULL)''')

    def set(self, report, status):
        with self.db:
            self.db.execute('''INSERT INTO reports VALUES (?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(code) DO UPDATE SET title=excluded.title, place=excluded.place,
                starts=excluded.starts, deadline=excluded.deadline,
                status=excluded.status, checked_at=excluded.checked_at''',
                (report.code, report.title, report.place, report.starts, report.deadline, status, int(time.time())))

    def may_attempt(self, report):
        record = self.db.execute('SELECT status, checked_at FROM reports WHERE code=?', (report.code,)).fetchone()
        return record is None or (record[0] == 'rejected' and time.time() - record[1] >= 300)

    def by_status(self, status, age=0):
        rows = self.db.execute('''SELECT code, title, place, starts, deadline FROM reports
            WHERE status=? AND checked_at<=? ORDER BY checked_at''', (status, int(time.time()) - age)).fetchall()
        return [Report(*row) for row in rows]


@contextmanager
def qq_smtp(config):
    with smtplib.SMTP_SSL(config.get('smtp_host', SMTP_HOST), config.get('smtp_port', SMTP_PORT),
                         timeout=15, context=ssl.create_default_context()) as server:
        server.login(config['sender'], config['authorization_code'])
        yield server


def send_mail(config, subject, content, report_code=None):
    message = EmailMessage()
    message['From'] = config['sender']
    message['To'] = config['recipient']
    message['Subject'] = subject
    if report_code:
        key = hashlib.sha256(f"{config['sender']}:{report_code}".encode()).hexdigest()[:32]
        message['Message-ID'] = f'<ustc-report-{key}@qq.com>'
    message.set_content(content)
    with qq_smtp(config) as server:
        server.send_message(message)


@contextmanager
def report_smtp_errors():
    try:
        yield
    except smtplib.SMTPAuthenticationError:
        raise SystemExit('SMTP 登录失败。请检查 config.toml 的发件邮箱、SMTP 服务状态和授权码。') from None
    except (smtplib.SMTPException, OSError) as error:
        raise SystemExit(f'SMTP 连接或发信失败（{type(error).__name__}）。请检查网络和 SMTP 设置。') from None


def send_pending(ledger, config):
    if config is None:
        return
    for report in ledger.by_status('confirmed'):
        try:
            title = ' '.join(report.title.split())
            send_mail(config, f'中科大学术报告选课成功 · {title}',
                      f'报告：{report.title}\n地点：{report.place}\n时间：{report.starts or "见选课页面"}\n'
                      f'已在研究生综合服务平台的「已选报告」核对。\n{PORTAL}\n', report.code)
        except (OSError, smtplib.SMTPException) as error:
            LOG.warning('QQ 邮箱发送失败，将稍后重试。%s', type(error).__name__)
            return
        ledger.set(report, 'sent')
        LOG.info('已寄出选课通知 · %s', report.title)


class PortalError(RuntimeError):
    pass


class PortalLoginRequired(PortalError):
    pass


class PortalDialogPending(PortalError):
    pass


def write_json(path, data):
    temporary = None
    try:
        with NamedTemporaryFile(mode='w', encoding='utf-8', dir=path.parent, delete=False) as file:
            temporary = Path(file.name)
            json.dump(data, file, ensure_ascii=False)
        for attempt in range(5):
            try:
                temporary.replace(path)
                return
            except PermissionError:
                if not IS_WINDOWS or attempt == 4:
                    raise
                # A concurrent reader on Windows can briefly deny a replace.
                time.sleep(0.05)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


class WorkerStatus:
    def __init__(self, directory, interval):
        self.path = directory / STATUS_FILE
        self.data = dict(pid=os.getpid(), interval=interval, started_at=time.time(), auth='unknown')

    def update(self, state=None, detail=None, **values):
        if state is not None:
            self.data.update(state=state, detail=detail)
        self.data.update(updated_at=time.time(), **values)
        write_json(self.path, self.data)


class BrowserPortal:
    def __init__(self, page, status=None):
        self.page = page
        self.frame = page.frame_locator(FRAME)
        self.status = status
        self.native_pending = False
        self.native_result = None
        self.expect_confirmation = False
        self.deferred_guard = None
        # Edge can close a native dialog through the user's own interaction.
        self.cdp = page.context.new_cdp_session(page)
        self.cdp.on('Page.javascriptDialogClosed', self.native_closed)
        self.cdp.send('Page.enable')
        page.on('dialog', self.native_dialog)

    def native_closed(self, _event):
        self.native_pending = False

    def native_dialog(self, dialog):
        result = notice_outcome(dialog.message)
        if is_login_notice(dialog.message):
            self.native_result = 'needs_login'
            dialog.dismiss()
        elif result and dialog.type in ('alert', 'confirm'):
            if self.native_result not in ('needs_login', 'rejected'):
                self.native_result = result
            dialog.dismiss()
        elif self.expect_confirmation and dialog.type == 'confirm' and is_confirmation(dialog.message):
            self.expect_confirmation = False
            dialog.accept()
        else:
            self.native_pending = True
            detail = '请在专用 Edge 窗口处理浏览器对话框，处理后自动继续。'
            LOG.info(detail)
            if self.status:
                self.status.update('needs_attention', detail)

    def check_native_dialog(self):
        if self.native_pending:
            raise PortalDialogPending('请在专用 Edge 窗口处理浏览器对话框。')
        if self.deferred_guard is not None:
            guard, self.deferred_guard = self.deferred_guard, None
            try:
                guard.evaluate('state => state.finish()')
            finally:
                guard.dispose()
        if self.native_result == 'needs_login':
            self.native_result = None
            raise PortalLoginRequired('网页提示需要重新登录。')

    def login_required(self):
        return any(urlparse(frame.url).hostname == AUTH_HOST for frame in self.page.frames)

    def ready(self):
        if urlparse(self.page.url).hostname != PORTAL_HOST:
            return False
        iframe = self.page.locator(FRAME)
        if not iframe.is_visible():
            shortcuts = self.page.get_by_text('学术报告选课', exact=True)
            for shortcut in shortcuts.all():
                if shortcut.is_visible():
                    shortcut.click(timeout=5_000)
                    break
        return iframe.is_visible() and self.frame.get_by_role('tab', name='未选报告', exact=True).is_visible()

    def grid(self, selected=False):
        return self.frame.locator(f'#{SELECTED if selected else UNSELECTED}')

    def snapshot(self, selected=False):
        grid = self.grid(selected)
        grid.wait_for(state='visible', timeout=12_000)
        grid.locator('.jqx-datatable-load:visible').wait_for(state='hidden', timeout=12_000)
        result = grid.evaluate(GRID_SNAPSHOT)
        if result is None:
            raise PortalError('报告表格的列名发生变化，已跳过本轮。')
        span = re.search(r'(\d+)\s*-\s*(\d+)\s*总记录数\s*(\d+)', result['range'])
        return [Report(**row) for row in result['rows']], tuple(map(int, span.groups())) if span else None

    def tab(self, selected):
        if not self.grid(selected).is_visible():
            self.frame.get_by_role('tab', name='已选报告' if selected else '未选报告', exact=True).click()
        self.grid(selected).wait_for(state='visible', timeout=12_000)

    def refresh(self, action, selected=False):
        def module_request(request):
            return (request.resource_type in ('xhr', 'fetch') and
                    urlparse(request.url).hostname == PORTAL_HOST and
                    '/xsbgglappustc/' in urlparse(request.frame.url).path)

        with self.page.expect_request_finished(module_request, timeout=15_000) as finished:
            action.click(timeout=8_000)
        received = finished.value.response()
        if received:
            headers = received.headers
            if received.status == 401 or urlparse(headers.get('location', '')).hostname == AUTH_HOST:
                raise PortalLoginRequired('学校要求重新登录。')
            if 'text/html' in headers.get('content-type', ''):
                body = received.text()
                if '统一身份认证' in body and any(marker in body for marker in ('cas/login', AUTH_HOST, 'normalLoginForm')):
                    raise PortalLoginRequired('学校返回了统一身份认证页面。')
            if 'application/json' in headers.get('content-type', ''):
                try:
                    payload = received.json()
                except ValueError:
                    payload = None
                if isinstance(payload, dict) and any(is_login_notice(str(payload.get(key, '')))
                                                     for key in ('message', 'msg', 'errorMessage')):
                    raise PortalLoginRequired('学校会话已失效。')
        if not received or not received.ok:
            raise PortalError('报告查询未完成，稍后重试。')
        self.grid(selected).locator('.jqx-datatable-load:visible').wait_for(state='hidden', timeout=12_000)
        if self.status:
            self.status.update(last_query_at=time.time())

    def search(self, title='', selected=False):
        self.tab(selected)
        form = self.frame.locator('#yxbg-index-filterQuery' if selected else '#wxbg-index-filterQuery')
        form.locator('input[placeholder*="报告题目(中文名)"]').fill(title)
        self.refresh(form.get_by_text('搜索', exact=True), selected)

    def sort_deadlines(self):
        header = self.grid().locator('.jqx-grid-column-header').filter(has_text='选课截至时间')
        desc = "h => h.querySelector('.sortasc').style.display === 'none' && " \
               "h.querySelector('.sortdesc').style.display === 'block'"
        for _ in range(3):
            if header.evaluate(desc):
                return
            self.refresh(header)
        if not header.evaluate(desc):
            raise PortalError('无法确认选课截止时间倒序，已跳过本轮。')

    def turn_page(self, flag, selected=False):
        button = self.grid(selected).locator(f'.bh-pager a[pager-flag="{flag}"]:visible')
        if button.count() != 1:
            raise PortalError('无法确认可用的翻页按钮，已跳过本轮。')
        self.refresh(button, selected)

    def scan(self):
        self.search()
        self.sort_deadlines()
        rows, span = self.snapshot()
        if span and span[0] > 1:
            self.turn_page('home')
            rows, span = self.snapshot()
        candidates = {}
        now = datetime.now(BEIJING)
        previous_deadline = None
        deadlines_descending = True
        while not worker_stopping():
            for report in rows:
                if can_enroll(report, now):
                    candidates[report.code] = report
            if not rows or not span or span[1] >= span[2]:
                return list(candidates.values())
            deadlines = [deadline_time(report.deadline) for report in rows]
            for deadline in deadlines:
                if deadline is None:
                    continue
                if previous_deadline is not None and deadline > previous_deadline:
                    deadlines_descending = False
                previous_deadline = deadline
            # Stop only after a complete expired page in the verified sort order.
            if (deadlines_descending and len(rows) == span[1] - span[0] + 1
                    and all(deadline is not None and deadline <= now for deadline in deadlines)):
                return list(candidates.values())
            self.turn_page('next')
            rows, next_span = self.snapshot()
            if not next_span or next_span[0] <= span[0]:
                raise PortalError('列表翻页未生效，已暂停本轮。')
            span = next_span
        return []

    def find_report(self, report, selected=False):
        self.search(report.title, selected)
        rows, span = self.snapshot(selected)
        if span and span[0] > 1:
            self.turn_page('home', selected)
            rows, span = self.snapshot(selected)
        while not worker_stopping():
            result = next((row for row in rows if row.code == report.code), None)
            if result or not span or span[1] >= span[2]:
                return result
            self.turn_page('next', selected)
            rows, next_span = self.snapshot(selected)
            if not next_span or next_span[0] <= span[0]:
                raise PortalError('同名报告翻页未生效。')
            span = next_span
        return None

    def dialogs(self):
        selector = ('dialog[open]:visible, [role="dialog"]:visible, [role="alertdialog"]:visible, '
                    '[aria-modal="true"]:visible, .bh-dialog:visible, '
                    '.bh-dialog-container:visible, .jqx-window:visible')
        dialogs = self.page.locator(selector).all()
        if self.page.locator(FRAME).is_visible():
            dialogs += self.frame.locator(selector).all()
        return dialogs

    def dialog_button(self, dialog, labels):
        accessible = dialog.get_by_role('button', name=labels)
        buttons = [button for button in accessible.all() if button.is_visible()]
        if not buttons:
            fallback = dialog.locator('button, a, [role="button"], .bh-btn').filter(has_text=labels)
            buttons = [button for button in fallback.all() if button.is_visible()]
        return buttons[0] if len(buttons) == 1 else None

    def dismiss_result_dialogs(self):
        outcome = None
        for dialog in reversed(self.dialogs()):
            if not dialog.is_visible():
                continue
            text = dialog.inner_text(timeout=2_000)
            if is_login_notice(text):
                raise PortalLoginRequired('网页提示需要重新登录。')
            current = notice_outcome(text)
            if current is None:
                continue
            outcome = 'rejected' if current == 'rejected' or outcome == 'rejected' else current
            if re.search(r'(?:是否|要不要|是否要).{0,8}(?:重试|重新选课|再次报名)', text):
                button = self.dialog_button(dialog, re.compile(r'^\s*(?:取消|否)\s*$'))
            else:
                button = self.dialog_button(dialog, re.compile(r'^\s*(?:确定|确认|知道了|我知道了|好的|好)\s*$'))
            if not button:
                button = self.dialog_button(dialog, re.compile(r'^\s*关闭\s*$'))
            if button:
                button.click(timeout=3_000)
        return outcome

    def require_clear_dialogs(self):
        self.check_native_dialog()
        if self.login_required():
            raise PortalLoginRequired('学校要求重新登录。')
        if self.dialogs():
            raise PortalDialogPending('有待处理的网页弹窗，请在专用 Edge 查看。处理后会自动继续。')

    def enroll(self, report, ledger):
        if not re.fullmatch(r'row\d+wxbg-index-table', report.row_id):
            raise PortalError('报告行标识发生变化。')
        self.require_clear_dialogs()
        candidates, _ = self.snapshot()
        current = next((row for row in candidates if (row.code, row.row_id, row.title) ==
                        (report.code, report.row_id, report.title)), None)
        if not current or not can_enroll(current, datetime.now(BEIJING)):
            return 'skipped'
        row = self.grid().locator(f'#pinnedtable{UNSELECTED} tr[id="{report.row_id}"]')
        action = row.locator('a[id="selectBg"]:visible').filter(has_text=re.compile(r'^\s*选课\s*$'))
        if action.count() != 1:
            raise PortalError('没有找到唯一的可用选课按钮。')
        if worker_stopping():
            return 'skipped'
        outcome = None
        self.native_result = None
        expiry = deadline_time(current.deadline)
        guard = self.grid().evaluate_handle(ARM_CLICK_GUARD, {
            'row_id': current.row_id, 'code': current.code, 'title': current.title, 'place': current.place,
            'capacity': current.capacity, 'deadline': current.deadline,
            'expires': expiry.timestamp() * 1000 if expiry else None,
        })
        self.expect_confirmation = True
        try:
            try:
                ledger.set(current, 'pending')
                action.click(timeout=8_000)
            finally:
                # A native dialog can suspend JS evaluation until the user acts.
                # Dispose the one-shot guard after the dialog, outside that wait.
                if not self.native_pending:
                    blocked = guard.evaluate('state => state.finish()')
                    guard.dispose()
                else:
                    self.deferred_guard = guard
                    blocked = False
            if blocked:
                with ledger.db:
                    ledger.db.execute("DELETE FROM reports WHERE code=? AND status='pending'", (current.code,))
                return 'skipped'
            finish_by = time.monotonic() + 8
            while time.monotonic() < finish_by and not worker_stopping():
                self.check_native_dialog()
                outcome = self.native_result or self.dismiss_result_dialogs()
                if outcome:
                    break
                for dialog in reversed(self.dialogs()):
                    text = dialog.inner_text(timeout=2_000)
                    if self.expect_confirmation and is_confirmation(text):
                        button = self.dialog_button(dialog, re.compile(r'^\s*(?:确定|确认|选课|报名|是)\s*$'))
                        if button:
                            self.expect_confirmation = False
                            button.click(timeout=3_000)
                            finish_by = time.monotonic() + 8
                            break
                    raise PortalDialogPending('请在专用 Edge 窗口处理选课弹窗，处理后会按报告编号核对。')
                if outcome is None:
                    self.page.wait_for_timeout(200)
        finally:
            self.expect_confirmation = False
        return outcome


def check_pending(portal, ledger, *, notify=True):
    for report in ledger.by_status('pending', 60):
        if worker_stopping():
            return
        if portal.find_report(report, selected=True):
            ledger.set(report, 'confirmed' if notify else 'confirmed_no_mail')
            LOG.info('已选记录核对成功 · %s', report.title)
        else:
            ledger.set(report, 'pending')


def run_cycle(portal, ledger, config):
    portal.dismiss_result_dialogs()
    portal.require_clear_dialogs()
    check_pending(portal, ledger, notify=config is not None)
    candidates = portal.scan()
    if portal.status:
        portal.status.update(auth='valid', last_scan_at=time.time(), matches=len(candidates))
    for candidate in candidates:
        if worker_stopping():
            break
        if not ledger.may_attempt(candidate):
            continue
        report = portal.find_report(candidate)
        if not report or not can_enroll(report, datetime.now(BEIJING)):
            continue
        outcome = portal.enroll(report, ledger)
        if outcome == 'skipped':
            continue
        if outcome == 'rejected':
            ledger.set(report, 'rejected')
            LOG.info('网页暂未接受选课，五分钟后可重新尝试 · %s', report.title)
            portal.require_clear_dialogs()
            continue
        portal.require_clear_dialogs()
        if portal.find_report(report, selected=True):
            ledger.set(report, 'confirmed' if config is not None else 'confirmed_no_mail')
            LOG.info('选课成功 · %s · %s', report.title, report.place)
            send_pending(ledger, config)
        else:
            LOG.warning('选课结果待核对 · %s', report.title)


def wait_for_browser(page, seconds):
    deadline = time.monotonic() + seconds
    while not worker_stopping() and not page.is_closed():
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return
        # The synchronous Playwright client must keep dispatching navigation events during login.
        page.wait_for_timeout(min(remaining, 1) * 1000)


def open_edge(playwright, directory):
    from playwright.sync_api import Error
    try:
        return playwright.chromium.launch_persistent_context(
            str(directory / 'edge-profile'), channel="msedge", headless=False,
            locale='zh-CN', timezone_id='Asia/Shanghai', accept_downloads=False,
        )
    except Error as error:
        raise SystemExit(f'无法启动专用 Edge。请确认已安装 Microsoft Edge 稳定版，'
                         f'且该专用配置目录可写、未被占用。\n{error}') from None


def browser_loop(directory, interval, preview=False, status=None, mail=None, dashboard_port=None):
    try:
        from playwright.sync_api import Error, sync_playwright
    except ImportError:
        raise SystemExit('请使用 ./start.sh 安装 Playwright。') from None
    config = None
    mail_warning = None
    if not preview:
        try:
            config = load_config(directory, mail)
        except SystemExit as error:
            if dashboard_port is None:
                raise
            mail_warning = str(error)
            LOG.warning('本次扫描关闭邮件通知。%s', mail_warning)
        if status:
            status.update(mail_configured=config is not None, mail_warning=mail_warning)
    ledger = None if preview else Ledger(directory / 'reports.sqlite3')
    with sync_playwright() as playwright:
        context = open_edge(playwright, directory)
        context.set_default_timeout(8_000)
        try:
            page = context.pages[0] if context.pages else context.new_page()
            portal = BrowserPortal(page, status)
            if dashboard_port is not None:
                dashboard_page = context.new_page()
                dashboard_page.goto(dashboard_url(dashboard_port), wait_until='domcontentloaded', timeout=10_000)
                page.bring_to_front()
            needs_portal = True
            waiting = False
            while not worker_stopping():
                if page.is_closed():
                    raise SystemExit('专用浏览器已关闭。重新运行 start 或 run 可恢复。')
                try:
                    portal.check_native_dialog()
                    if needs_portal:
                        page.goto(PORTAL, wait_until='domcontentloaded', timeout=30_000)
                        needs_portal = False
                        if dashboard_port is not None and status:
                            status.update(pages_open=True)
                    if config:
                        send_pending(ledger, config)
                    login_required = portal.login_required()
                    if login_required or not portal.ready():
                        if status:
                            if login_required:
                                status.update('needs_login', '请在专用 Edge 窗口完成学校登录及验证。', auth='required')
                            else:
                                status.update('waiting', '正在等待学术报告选课页面加载。', auth='unknown')
                        if not waiting:
                            LOG.info('等待登录或打开学术报告选课，请查看专用浏览器。')
                            if urlparse(page.url).hostname == PORTAL_HOST and login_required:
                                needs_portal = True
                        waiting = True
                        wait_for_browser(page, 4)
                        continue
                    waiting = False
                    if preview:
                        if status:
                            status.update('scanning', '正在只读预览未选报告。', auth='valid')
                        portal.require_clear_dialogs()
                        reports = portal.scan()
                        if status:
                            status.update(last_scan_at=time.time(), matches=len(reports))
                        if not reports:
                            LOG.info('当前没有符合地点条件且可选的报告。')
                        for report in reports:
                            print(f'{report.starts or "时间见网页"}  {report.place}  {report.title}')
                        return
                    if status:
                        status.update('scanning', '正在查询未选报告和处理匹配场次。')
                    run_cycle(portal, ledger, config)
                    if status:
                        status.update('running', '本轮扫描完成，等待下一轮。')
                except (Error, PortalError) as error:
                    if isinstance(error, PortalError):
                        LOG.warning('%s', error)
                    else:
                        LOG.warning('网页操作未完成，将稍后重试。%s', type(error).__name__)
                    if isinstance(error, PortalLoginRequired) or portal.login_required():
                        if status:
                            status.update('needs_login', '学校登录已失效。请在专用 Edge 窗口重新登录。', auth='required')
                        needs_portal = urlparse(page.url).hostname == PORTAL_HOST
                    elif isinstance(error, PortalDialogPending) or portal.native_pending:
                        if status:
                            status.update('needs_attention', '请在专用 Edge 窗口处理弹窗，处理后自动继续。')
                    elif preview:
                        raise SystemExit(f'预览失败：{error}') from None
                    elif status:
                        detail = str(error) if isinstance(error, PortalError) else '网页查询未完成，将自动重试。'
                        status.update('error', detail, auth='unknown')
                wait_for_browser(page, interval)
        finally:
            context.close()
            if ledger is not None:
                ledger.db.close()


def mail_address(value, label):
    address = value.strip() if isinstance(value, str) else ''
    if not re.fullmatch(r"[A-Za-z0-9.!#$%&'*+/=?^_`{|}~-]+@(?:[A-Za-z0-9-]+\.)+[A-Za-z0-9-]+", address):
        raise ValueError(f'请输入完整的{label}，例如 name@qq.com。')
    return address


def mail_authorization_code(value):
    code = re.sub(r'\s+', '', value) if isinstance(value, str) else ''
    if not re.fullmatch(r'[A-Za-z0-9]{16}', code):
        raise ValueError('请仅粘贴 QQ 邮箱网页生成的 16 位 SMTP 授权码。')
    return code


class MailCredentialError(RuntimeError):
    pass


def running_in_wsl():
    return sys.platform == 'linux' and (
        'microsoft' in os.uname().release.casefold()
        or bool(os.environ.get('WSL_DISTRO_NAME') or os.environ.get('WSL_INTEROP'))
    )


def linux_keyring(directory, sender):
    # Keep the profile identifier used by existing Linux mail configurations.
    profile = hashlib.sha256(os.fsencode(directory.resolve())).hexdigest()
    attributes = ['service', 'ustc-academic-reports', 'profile', profile, 'account', sender]
    try:
        result = subprocess.run(['secret-tool', 'lookup', *attributes],
                                stdin=subprocess.DEVNULL, capture_output=True, timeout=20)
    except FileNotFoundError:
        raise MailCredentialError('缺少 secret-tool。请安装 libsecret-tools 或发行版提供的对应软件包。') from None
    except (OSError, subprocess.SubprocessError):
        raise MailCredentialError('无法访问 Linux 钥匙串。请在同一桌面用户会话中解锁钥匙串后重试。') from None
    if not result.stdout and not result.stderr:
        raise MailCredentialError('钥匙串中没有此邮箱的授权码。请检查 config.toml 的邮件设置。')
    if result.returncode:
        raise MailCredentialError('钥匙串操作失败。请确认 Secret Service 正在运行、钥匙串已解锁，然后重试。')
    return result.stdout.decode('ascii', errors='replace')


def mac_keychain(sender):
    try:
        result = subprocess.run(
            ['/usr/bin/security', 'find-generic-password', '-s', 'ustc-academic-reports', '-a', sender, '-w'],
            stdin=subprocess.DEVNULL, capture_output=True, check=True, timeout=20,
        )
    except (OSError, subprocess.SubprocessError):
        raise MailCredentialError('无法读取 macOS 钥匙串。请解锁登录钥匙串并检查 ustc-academic-reports 条目。') from None
    return result.stdout.decode('ascii', errors='replace')


def windows_dpapi(value):
    command = ("$ErrorActionPreference='Stop'; Add-Type -AssemblyName System.Security; "
               "$data=[Convert]::FromBase64String([Console]::In.ReadToEnd()); "
               "$value=[Security.Cryptography.ProtectedData]::Unprotect("
               "$data,$null,[Security.Cryptography.DataProtectionScope]::CurrentUser); "
               "[Console]::Out.Write([Convert]::ToBase64String($value))")
    try:
        helper = '/mnt/c/Windows/System32/WindowsPowerShell/v1.0/powershell.exe'
        result = subprocess.run([helper, '-NoProfile', '-NonInteractive', '-Command', command],
                                input=base64.b64encode(value), capture_output=True, timeout=20, check=True)
        return base64.b64decode(result.stdout.strip(), validate=True)
    except (OSError, subprocess.SubprocessError, ValueError):
        raise MailCredentialError('无法通过 WSL 读取当前 Windows 用户的 DPAPI 邮箱配置。') from None


@dataclass(frozen=True)
class Settings:
    directory: Path
    interval: int
    port: int
    mail: dict | None


def read_settings(path, default_directory=None):
    default_directory = default_directory if default_directory is not None else path.parent / 'state'
    try:
        with path.open('rb') as file:
            data = tomllib.load(file)
    except FileNotFoundError:
        return Settings(default_directory, DEFAULT_INTERVAL, DASHBOARD_PORT, None)
    except (OSError, ValueError) as error:
        raise SystemExit(f'无法读取 {path.name}。{error}') from None

    scanner = data.get('scanner', {})
    dashboard = data.get('dashboard', {})
    mail = data.get('mail', {})
    if 'email' in data or 'smtp_code' in data:
        email = data.get('email', '')
        default_host = SMTP_HOST
        if isinstance(email, str) and '@' in email:
            domain = email.strip().rsplit('@', 1)[1].lower()
            if domain not in ('qq.com', 'foxmail.com'):
                default_host = ''
        mail = dict(sender=email, recipient=email, authorization_code=data.get('smtp_code', ''),
                    smtp_host=data.get('smtp_host', default_host), smtp_port=data.get('smtp_port', SMTP_PORT))
    if not all(isinstance(section, dict) for section in (scanner, dashboard, mail)):
        raise SystemExit('config.toml 中的 scanner、dashboard 和 mail 应使用 TOML 表。')
    interval = data.get('scan_interval_seconds', scanner.get('interval_seconds', DEFAULT_INTERVAL))
    if type(interval) is not int or interval < 10:
        raise SystemExit('config.toml 中的扫描间隔应为至少 10 秒的整数，请检查 scan_interval_seconds。')
    port = dashboard.get('port', DASHBOARD_PORT)
    if type(port) is not int or not 1 <= port <= 65535:
        raise SystemExit('config.toml 中的 dashboard.port 应为 1 到 65535 的整数。')
    directory = scanner.get('state_dir', str(default_directory))
    if not isinstance(directory, str) or not directory.strip():
        raise SystemExit('config.toml 中的 scanner.state_dir 应为目录路径。')
    directory = (path.parent / Path(directory).expanduser()).resolve()
    return Settings(directory, interval, port, mail)


def read_legacy_mail(directory):
    try:
        config = json.loads((directory / 'mail.json').read_text(encoding='utf-8'))
    except FileNotFoundError:
        return {}
    if not isinstance(config, dict):
        raise ValueError('旧版 mail.json 格式不正确。')
    return config


def ensure_config(path, directory):
    if path.exists():
        return
    try:
        legacy = read_legacy_mail(directory)
        email = legacy.get('sender', '') if legacy.get('recipient') else ''
        email = json.dumps(email if isinstance(email, str) else '', ensure_ascii=False)
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        with NamedTemporaryFile('w', encoding='utf-8', dir=path.parent, delete=False) as file:
            temporary = Path(file.name)
            file.write(f'''# QQ 邮箱地址，同时用于发件和收件。留空时关闭邮件通知。
email = {email}
# QQ 邮箱 SMTP 授权码。可留空以读取已有的系统凭据。
smtp_code = ""
# 每轮扫描结束后的等待时间，单位为秒。
scan_interval_seconds = {DEFAULT_INTERVAL}
''')
        try:
            os.link(temporary, path)
        except FileExistsError:
            pass
        finally:
            temporary.unlink(missing_ok=True)
    except (OSError, ValueError) as error:
        raise SystemExit(f'无法创建 {path}。{error}') from None


def stored_authorization_code(directory, sender, legacy):
    if sys.platform == 'darwin':
        return mac_keychain(sender)
    protected = legacy.get('authorization_code_dpapi')
    if running_in_wsl() and legacy.get('authorization_code_keyring') is not True:
        if legacy.get('sender') != sender or not isinstance(protected, str):
            raise MailCredentialError('当前发件邮箱没有旧版 DPAPI 配置。请填写 config.toml 的授权码。')
        return windows_dpapi(base64.b64decode(protected, validate=True)).decode('ascii')
    if isinstance(protected, str) and sys.platform == 'linux':
        raise MailCredentialError('旧版邮箱配置使用 Windows DPAPI。请填写当前 Linux 的 config.toml。')
    return linux_keyring(directory, sender)


def load_config(directory, mail=None):
    try:
        config = read_legacy_mail(directory) if mail is None else mail
        sender = config.get('sender', '')
        recipient = config.get('recipient', '')
        if not isinstance(sender, str) or not isinstance(recipient, str):
            raise ValueError('发件邮箱和收件邮箱应使用字符串。')
        if not sender.strip() or not recipient.strip():
            return None
        sender = mail_address(sender, '发件邮箱地址')
        recipient = mail_address(recipient, '收件邮箱地址')
        host = config.get('smtp_host', SMTP_HOST)
        port = config.get('smtp_port', SMTP_PORT)
        if not isinstance(host, str) or not host or re.search(r'\s', host):
            raise ValueError('请填写有效的 smtp_host。使用非 QQ 邮箱时需要填写服务商的 SMTP 主机。')
        if type(port) is not int or not 1 <= port <= 65535:
            raise ValueError('smtp_port 应为 1 到 65535 的整数。')
        code = config.get('authorization_code', '') if mail is not None else ''
        if not isinstance(code, str):
            raise ValueError('邮件授权码应使用字符串。')
        if not code.strip():
            if host.lower() != SMTP_HOST:
                raise ValueError('自定义 SMTP 主机需要在 config.toml 中填写授权码。')
            legacy = config if mail is None else {}
            if mail is not None and running_in_wsl():
                legacy = read_legacy_mail(directory)
            code = stored_authorization_code(directory, sender, legacy)
        code = mail_authorization_code(code) if host.lower() == SMTP_HOST else code.rstrip('\r\n')
        if not code.strip():
            raise ValueError('SMTP 授权码为空。')
        return dict(sender=sender, recipient=recipient, authorization_code=code, smtp_host=host, smtp_port=port)
    except MailCredentialError as error:
        raise SystemExit(str(error)) from None
    except OSError:
        raise SystemExit('无法读取当前用户的邮箱配置，请检查 config.toml。') from None
    except ValueError as error:
        raise SystemExit(f'{error} 请检查 config.toml。') from None


def try_process_lock(lock, *, reader=False):
    try:
        if IS_WINDOWS:
            lock.seek(0)
            msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            kind = fcntl.LOCK_SH if reader else fcntl.LOCK_EX
            fcntl.flock(lock, kind | fcntl.LOCK_NB)
    except OSError as error:
        if error.errno in (errno.EACCES, errno.EAGAIN, errno.EDEADLK):
            return False
        raise
    return True


def release_process_lock(lock):
    if IS_WINDOWS:
        lock.seek(0)
        msvcrt.locking(lock.fileno(), msvcrt.LK_UNLCK, 1)
    else:
        fcntl.flock(lock, fcntl.LOCK_UN)


def stop_marker(directory, lock_name, pid):
    return directory / f'{lock_name}.{pid}.stop'


@contextmanager
def exclusive_runner(directory, lock_name='process.lock'):
    with (directory / lock_name).open('a+b', buffering=0) as lock:
        if not try_process_lock(lock):
            raise SystemExit('已有进程持有此任务的运行锁。')
        pid = os.getpid()
        marker = stop_marker(directory, lock_name, pid) if IS_WINDOWS else None
        try:
            if marker is not None:
                marker.unlink(missing_ok=True)
            # Windows locks byte zero. Keep the published PID in the unlocked region.
            offset = 1 if IS_WINDOWS else 0
            lock.truncate(offset)
            lock.write(str(pid).encode('ascii'))
            yield marker
        finally:
            if marker is not None:
                marker.unlink(missing_ok=True)
            release_process_lock(lock)


def active_pid(directory, lock_name='process.lock'):
    try:
        mode = 'r+b' if IS_WINDOWS else 'rb'
        with (directory / lock_name).open(mode, buffering=0) as lock:
            if try_process_lock(lock, reader=True):
                release_process_lock(lock)
            else:
                lock.seek(1 if IS_WINDOWS else 0)
                raw_pid = lock.read().strip()
                return int(raw_pid) if raw_pid.isdigit() else 0
    except FileNotFoundError:
        pass
    return None


def request_process_stop(directory, lock_name, pid):
    if IS_WINDOWS:
        stop_marker(directory, lock_name, pid).touch(exist_ok=True)
    else:
        os.kill(pid, signal.SIGTERM)


def read_worker_status(directory):
    try:
        saved = json.loads((directory / STATUS_FILE).read_text(encoding='utf-8'))
    except (FileNotFoundError, json.JSONDecodeError):
        saved = {}
    pid = active_pid(directory)
    if pid is None:
        return dict(saved, pid=None, auth='unknown', state='stopped', detail='选课进程当前已停止。')
    if not pid or saved.get('pid') != pid:
        return dict(pid=pid or None, auth='unknown', state='starting', detail='等待选课进程上报状态。')
    if time.time() - saved.get('updated_at', 0) > max(90, saved.get('interval', DEFAULT_INTERVAL) + 60):
        return dict(saved, auth='unknown', state='stale', detail='进程仍在，但一段时间没有上报进度。请查看专用浏览器和日志。')
    return saved


STATUS_LABELS = {
    'running': ('运行正常', 'green'), 'scanning': ('正在扫描', 'green'),
    'needs_login': ('需要重新登录', 'amber'), 'waiting': ('等待页面加载', 'amber'),
    'starting': ('正在启动', 'amber'), 'error': ('查询异常，等待重试', 'amber'),
    'needs_attention': ('待处理网页弹窗', 'amber'),
    'stale': ('长时间没有进度', 'red'), 'stopped': ('选课进程已停止', 'gray'),
}


def dashboard_html(status):
    label, color = STATUS_LABELS.get(status['state'], STATUS_LABELS['starting'])
    auth = {'valid': '已登录', 'required': '需要本人验证', 'unknown': '待确认'}[status.get('auth', 'unknown')]
    detail = escape(status.get('detail') or '')

    def clock(key):
        value = status.get(key)
        return datetime.fromtimestamp(value, BEIJING).strftime('%m-%d %H:%M:%S') if value else '—'

    return f'''<!doctype html><html lang="zh-CN"><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1"><meta http-equiv="refresh" content="5">
<title>学术报告 · 运行状态</title><style>
*{{box-sizing:border-box}}body{{margin:0;background:#f4f6f9;color:#182330;font:16px/1.55 system-ui,sans-serif}}
main{{max-width:760px;margin:9vh auto;padding:0 22px}}h1{{font-size:clamp(25px,5vw,37px);margin:0 0 26px}}
section{{padding:26px;background:white;border:1px solid #dae1eb;border-radius:16px}}
.flag{{display:inline-block;padding:5px 13px;border-radius:30px;font-weight:700}}
.green{{color:#08573d;background:#d9f5e7}}.amber{{color:#754700;background:#fff0cd}}
.red{{color:#8b2424;background:#fee7e7}}.gray{{color:#3f4a56;background:#ebeff3}}
dl{{display:grid;grid-template-columns:repeat(2,1fr);gap:0 22px;margin:22px 0 0}}
dl div{{border-top:1px solid #e4e8ee;padding:15px 0}}dt,footer{{font-size:14px;color:#526173}}
dd{{margin:4px 0 0;font-weight:650;font-variant-numeric:tabular-nums}}footer{{margin-top:16px}}
@media(max-width:470px){{dl{{grid-template-columns:1fr}}main{{margin:5vh auto}}}}
</style><main><h1>学术报告运行状态</h1><section>
<div class="flag {color}">{label}</div><p>{detail}</p><dl>
<div><dt>学校认证</dt><dd>{auth}</dd></div>
<div><dt>选课进程 PID</dt><dd>{status.get('pid') or '—'}</dd></div>
<div><dt>最近完成扫描</dt><dd>{clock('last_scan_at')}</dd></div>
<div><dt>最近扫描匹配场次</dt><dd>{status.get('matches', '—')}</dd></div>
<div><dt>最近成功查询学校页面</dt><dd>{clock('last_query_at')}</dd></div>
<div><dt>最近进度更新</dt><dd>{clock('updated_at')}</dd></div>
<div><dt>轮询间隔</dt><dd>{status.get('interval', '—')} 秒</dd></div>
</dl></section><footer>北京时间 · 每 5 秒刷新</footer></main></html>'''


def serve_dashboard(directory, port):
    class DashboardHandler(BaseHTTPRequestHandler):
        def do_GET(self):
            host = self.headers.get('Host', '').lower()
            if host not in (f'127.0.0.1:{port}', f'localhost:{port}'):
                self.send_error(421)
                return
            path = urlparse(self.path).path
            if path not in ('/', '/status.json'):
                self.send_error(404)
                return
            status = read_worker_status(directory)
            if path == '/status.json':
                value = json.dumps(status, ensure_ascii=False)
                content_type = 'application/json'
            else:
                value = dashboard_html(status)
                content_type = 'text/html'
            body = value.encode('utf-8')
            self.send_response(200)
            self.send_header('Content-Type', f'{content_type}; charset=utf-8')
            self.send_header('Content-Length', str(len(body)))
            self.send_header('Cache-Control', 'no-store')
            self.send_header('Content-Security-Policy', "default-src 'none'; style-src 'unsafe-inline'; frame-ancestors 'none'; base-uri 'none'")
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args):
            pass

    with ThreadingHTTPServer(('127.0.0.1', port), DashboardHandler) as server:
        with exclusive_runner(directory, DASHBOARD_LOCK) as marker:
            if marker is None:
                server.serve_forever()
            else:
                server.timeout = 0.5
                while not marker.exists():
                    server.handle_request()


def spawn_background(directory, command, lock_name, log_name):
    stdout_path = directory / log_name
    launch_options = ({'creationflags': subprocess.DETACHED_PROCESS} if IS_WINDOWS else
                      {'start_new_session': True})
    with stdout_path.open('ab') as output:
        process = subprocess.Popen(
            [sys.executable, '-X', 'utf8', str(Path(__file__).resolve()), command],
            stdin=subprocess.DEVNULL,
            stdout=output, stderr=subprocess.STDOUT, **launch_options,
        )
    for _ in range(25):
        if process.poll() is not None:
            raise SystemExit(f'后台进程启动失败，请查看 {stdout_path}')
        owner = active_pid(directory, lock_name)
        # The Windows venv launcher can start a second process that owns the lock.
        if owner and (IS_WINDOWS or owner == process.pid):
            return owner
        time.sleep(0.2)
    raise SystemExit(f'尚未确认进程启动，请查看 {stdout_path}')


def dashboard_url(port):
    return f'http://127.0.0.1:{port}/'


def start_dashboard(settings):
    directory = settings.directory
    pid = active_pid(directory, DASHBOARD_LOCK)
    if pid is None:
        pid = spawn_background(directory, 'dashboard', DASHBOARD_LOCK, 'dashboard.log')
    if not pid:
        raise SystemExit('状态页正在初始化，请稍后重试。')
    try:
        with build_opener(ProxyHandler({})).open(dashboard_url(settings.port) + 'status.json', timeout=3) as response:
            payload = json.load(response)
            if not isinstance(payload, dict) or 'state' not in payload or 'detail' not in payload:
                raise ValueError('unexpected status response')
    except (OSError, ValueError):
        raise SystemExit(f'状态页端口 {settings.port} 未响应，请检查 {directory / "dashboard.log"}。') from None
    return pid


def report_mail_startup(settings, status):
    mail_enabled = status.get('mail_configured')
    warning = status.get('mail_warning')
    if mail_enabled is None:
        try:
            mail_enabled = load_config(settings.directory, settings.mail) is not None
        except SystemExit as error:
            warning = str(error)
    if mail_enabled:
        print('服务已启动，已配置邮箱和 SMTP。')
    else:
        print(f'服务已启动。可在 {CONFIG_PATH} 配置邮箱和 SMTP。')
        if warning:
            print(f'邮件通知未启用。{warning}')


def start_services(settings):
    directory = settings.directory
    if find_spec('playwright') is None:
        raise SystemExit('请使用 ./start.sh 安装 Playwright。')
    start_dashboard(settings)
    pid = active_pid(directory)
    if pid == 0:
        raise SystemExit('扫描正在初始化，请稍后重试。')
    if pid:
        status = read_worker_status(directory)
        if not status.get('pages_open') and not webbrowser.open_new_tab(dashboard_url(settings.port)):
            print(f'可在浏览器打开状态页 {dashboard_url(settings.port)}')
        print(f'扫描已在运行（PID {pid}）。状态页 {dashboard_url(settings.port)}')
    else:
        pid = spawn_background(directory, 'run-tabs', 'process.lock', 'resident.log')
        deadline = time.monotonic() + 50
        while True:
            status = read_worker_status(directory)
            if status.get('pid') != pid:
                raise SystemExit(f'扫描退出，请查看 {directory / "resident.log"}。')
            if status.get('pages_open'):
                break
            if time.monotonic() >= deadline:
                raise SystemExit(f'扫描进程已启动，网页仍在打开。请查看 {directory / "resident.log"}。')
            time.sleep(0.25)
        print(f'已在 Edge 打开选课页和状态页 {dashboard_url(settings.port)}（扫描 PID {pid}）。')
    report_mail_startup(settings, status)


def stop_services(directory):
    locks = ('process.lock', DASHBOARD_LOCK)
    deadline = time.monotonic() + 60
    requested = set()
    while True:
        services = [(lock, active_pid(directory, lock)) for lock in locks]
        if all(pid is None for _, pid in services):
            print('扫描与状态页服务均已停止。')
            return
        for lock, pid in services:
            if pid and (lock, pid) not in requested:
                try:
                    request_process_stop(directory, lock, pid)
                except ProcessLookupError:
                    pass
                requested.add((lock, pid))
        if time.monotonic() >= deadline:
            raise SystemExit('扫描或状态页仍在退出。请稍后用 ./start.sh status 查看。')
        time.sleep(0.25)


def main():
    global WORKER_STOP_MARKER
    parser = argparse.ArgumentParser(description=__doc__, epilog=f'运行参数和邮件设置见 {CONFIG_PATH}。')
    parser.add_argument('command', choices=('test-mail', 'check', 'run', 'start', 'status', 'stop', 'stop-all',
                                            'dashboard', 'dashboard-start', 'dashboard-stop', 'run-tabs'))
    args = parser.parse_args()
    if args.command == 'start':
        ensure_config(CONFIG_PATH, STATE_DIR)
    settings = read_settings(CONFIG_PATH, STATE_DIR)
    directory = settings.directory
    if args.command == 'stop-all':
        stop_services(directory)
        return
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    logging.Formatter.converter = staticmethod(lambda timestamp: datetime.fromtimestamp(timestamp, BEIJING).timetuple())
    logging.basicConfig(level=logging.INFO, format='%(asctime)s %(message)s', datefmt='%Y-%m-%d %H:%M:%S')
    if args.command == 'test-mail':
        config = load_config(directory, settings.mail)
        if config is None:
            print('邮件通知未启用。')
        else:
            with report_smtp_errors():
                    send_mail(config, '中科大学术报告通知测试', '邮箱通知已配置，可接收选课成功邮件。')
            print('测试邮件已交给 SMTP 服务。')
    elif args.command in ('check', 'run', 'run-tabs'):
        signal.signal(signal.SIGTERM, lambda *_args: STOP.set())
        signal.signal(signal.SIGINT, lambda *_args: STOP.set())
        with exclusive_runner(directory) as marker:
            WORKER_STOP_MARKER = marker
            preview = args.command == 'check'
            status = WorkerStatus(directory, settings.interval)
            status.update('starting', '正在启动只读预览。' if preview else '正在启动选课浏览器。')
            try:
                browser_loop(directory, settings.interval, preview=preview, status=status, mail=settings.mail,
                             dashboard_port=settings.port if args.command == 'run-tabs' else None)
            finally:
                status.update('stopped', '只读预览已退出。' if preview else '选课进程已退出。', auth='unknown')
    elif args.command == 'start':
        start_services(settings)
    elif args.command == 'dashboard':
        serve_dashboard(directory, settings.port)
    elif args.command == 'dashboard-start':
        start_dashboard(settings)
        print(f'状态页已启动，访问 {dashboard_url(settings.port)}')
    elif args.command == 'dashboard-stop':
        pid = active_pid(directory, DASHBOARD_LOCK)
        if pid:
            request_process_stop(directory, DASHBOARD_LOCK, pid)
            print('已请求状态页服务停止。')
        else:
            print('状态页服务当前未运行。')
    else:
        pid = active_pid(directory)
        if not pid:
            print('扫描任务当前未运行。')
        elif args.command == 'stop':
            request_process_stop(directory, 'process.lock', pid)
            print('已请求后台进程停止。')
        else:
            print(f'扫描任务运行中（PID {pid}）。日志：{directory / "resident.log"}')


if __name__ == '__main__':
    main()
