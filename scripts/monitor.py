#!/usr/bin/env python3
from __future__ import annotations

import hashlib
import json
import os
import re
import sys
import time
from datetime import datetime, timedelta
from pathlib import Path
from urllib.parse import (
    urljoin, urlparse, urlunparse,
    parse_qsl, urlencode
)
from zoneinfo import ZoneInfo

import requests
from bs4 import BeautifulSoup
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry


ROOT = Path(__file__).resolve().parents[1]
CN_TZ = ZoneInfo('Asia/Shanghai')

DATE_RE = re.compile(
    r'(?<!\d)(20\d{2})\s*[年./-]\s*'
    r'(0?[1-9]|1[0-2])\s*[月./-]\s*'
    r'(3[01]|[12]\d|0?[1-9])\s*日?(?!\d)'
)

ROLE_RE = re.compile(
    r'招聘|招考|招录|诚聘|选聘|引进|博士后|'
    r'人才计划|征聘|人才需求|人才公告|岗位需求'
)

EXCLUDE_RE = re.compile(
    r'拟聘|拟录|公示|面试|笔试|资格审查|资格复审|'
    r'体检|考察|成绩|递补|录用名单|初审|通过名单|'
    r'考核安排|报名名单|名单公布|招聘会|校园招聘|'
    r'宣讲会|毕业生就业|双选会|推荐入选|岗位聘任|'
    r'聘任通知|评审结果|采购|中标|竞价|服务项目|'
    r'人才招聘服务|学生助理|勤工助学|专场招聘活动|'
    r'信息发布|求职招聘平台'
)

DEADLINE_CONTEXT = re.compile(
    r'报名时间|报名期限|报名截止|截止报名|'
    r'报名自|报名日期|简历投递截止|应聘截止'
)

SITE_URL = (
    'https://qingcong-evan.github.io/'
    'fujian-hiring-radar/'
)


def LOG(message):
    print(message, flush=True)


def load_json(path, default):
    try:
        return json.loads(
            Path(path).read_text(encoding='utf8')
        )
    except (FileNotFoundError, json.JSONDecodeError):
        return default


def write_json(path, value):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)

    temp = path.with_suffix(path.suffix + '.tmp')

    temp.write_text(
        json.dumps(
            value,
            ensure_ascii=False,
            indent=2
        ) + '\n',
        encoding='utf8'
    )

    temp.replace(path)


def clean(text):
    return re.sub(r'\s+', ' ', str(text)).strip()


def normalized_url(url):
    p = urlparse(url)

    if p.scheme not in ('https', 'http') or not p.hostname:
        return None

    qs = [
        (k, v)
        for k, v in parse_qsl(
            p.query,
            keep_blank_values=True
        )
        if k.lower() not in (
            'from',
            'ad_check',
            'utm_source',
            'utm_campaign',
            'utm_medium'
        )
    ]

    return urlunparse((
        p.scheme,
        p.netloc.lower(),
        re.sub('/+', '/', p.path),
        '',
        urlencode(qs),
        ''
    ))


def recruitment_title(title):
    title = clean(title)

    if not 10 <= len(title) <= 180:
        return False

    if not ROLE_RE.search(title):
        return False

    if EXCLUDE_RE.search(title):
        return False

    if title in (
        '人才招聘',
        '最新招聘',
        '招聘公告',
        '人员招聘',
        '人才引进',
        '招聘岗位'
    ):
        return False

    return True


def identify_school(title, source, names):
    if source['scope'] == 'school':
        return source['school']

    matching = [n for n in names if n in title]

    if matching:
        return max(matching, key=len)

    if re.search(
        r'福建省省属事业单位公开招聘工作人员方案',
        title
    ):
        return '省属事业单位统招（请查高校岗位表）'

    return None


def find_date(text):
    m = DATE_RE.search(str(text))

    if not m:
        return None

    try:
        return datetime(
            int(m[1]),
            int(m[2]),
            int(m[3])
        ).date().isoformat()
    except ValueError:
        return None


def guess_date(anchor):
    for parent in list(anchor.parents)[:4]:
        if parent.name in ('li', 'tr', 'dd', 'dt'):
            s = clean(
                parent.get_text(' ', strip=True)
            )

            if len(s) < 300:
                date = find_date(s)

                if date:
                    return date

    nxt = anchor.find_next_sibling()

    if nxt:
        s = clean(nxt.get_text(' ', strip=True))

        if len(s) < 120:
            return find_date(s)

    return None


def category(title):
    if re.search(r'辅导员|思政辅导', title):
        return '辅导员'

    if re.search(r'博士后', title):
        return '博士后'

    if re.search(
        r'行政|管理岗|党政|管理人员|管理助理',
        title
    ):
        return '行政管理'

    if re.search(
        r'教辅|实验|工程技术|专业技术|技术人员',
        title
    ):
        return '教辅技术'

    if re.search(
        r'教师|教学|教授|师资|高层次|人才引进|'
        r'优秀人才|人才招聘|专任',
        title
    ):
        return '教师科研'

    return '其他招聘'


def notice_id(school, title):
    simplified = re.sub(r'[\s\W_]+', '', title)

    return hashlib.sha256(
        (school + '|' + simplified).encode('utf8')
    ).hexdigest()[:24]


def extract_deadline(article):
    text = clean(article)

    for m in DEADLINE_CONTEXT.finditer(text):
        segment = text[m.start():m.start() + 240]
        dates = DATE_RE.findall(segment)

        if dates:
            parsed = []

            for y, mo, d in dates:
                try:
                    parsed.append(
                        datetime(
                            int(y),
                            int(mo),
                            int(d)
                        ).date().isoformat()
                    )
                except ValueError:
                    pass

            if parsed:
                return max(parsed)

    return None


def parse_listing(html, base_url, source, school_names):
    soup = BeautifulSoup(html, 'html.parser')

    candidates = []
    seen = set()

    for a in soup.select('a[href]'):

        titles = [
            clean(a.get('title') or ''),
            clean(a.get_text(' ', strip=True))
        ]

        eligible_titles = [
            t for t in titles
            if recruitment_title(t)
        ]

        if not eligible_titles:
            continue

        title = max(eligible_titles, key=len)

        url = normalized_url(
            urljoin(base_url, a.get('href', ''))
        )

        if (
            not url
            or url == normalized_url(base_url)
            or url in seen
        ):
            continue

        source_domain = (
            urlparse(base_url).hostname or ''
        ).lower()

        target_domain = (
            urlparse(url).hostname or ''
        ).lower()

        if (
            target_domain != source_domain
            and not target_domain.endswith(
                '.' + source_domain
            )
        ):
            continue

        school = identify_school(
            title,
            source,
            school_names
        )

        if not school:
            continue

        seen.add(url)

        candidates.append({
            'id': notice_id(school, title),
            'school': school,
            'title': title,
            'url': url,
            'date': guess_date(a),
            'deadline': None,
            'category': category(title),
            'source_label': source['label'],
            'source_url': source['url'],
            'source_priority': source['priority'],
            'deadline_note': '截止时间请以公告正文为准'
        })

    return candidates


def session_with_retry():
    s = requests.Session()

    retry = Retry(
        total=2,
        connect=2,
        read=1,
        backoff_factor=0.8,
        status_forcelist=[
            429, 500, 502, 503, 504
        ]
    )

    s.mount(
        'https://',
        HTTPAdapter(max_retries=retry)
    )

    s.mount(
        'http://',
        HTTPAdapter(max_retries=retry)
    )

    s.headers.update({
        'User-Agent': (
            'Mozilla/5.0 '
            '(compatible; FujianRecruitmentRadar/1.0)'
        ),
        'Accept-Language': 'zh-CN,zh;q=0.9'
    })

    return s


def send_telegram(new_notices):

    token = os.getenv(
        'TELEGRAM_BOT_TOKEN', ''
    ).strip()

    chat_id = os.getenv(
        'TELEGRAM_CHAT_ID', ''
    ).strip()

    if not token or not chat_id:
        LOG('Telegram not configured.')
        return 'not_configured'

    if not new_notices:
        return 'empty'

    messages = [
        f'福建公办高校新增招聘（{len(new_notices)}条）'
    ]

    for entry in new_notices:
        messages.append(
            f"\n{entry['school']}｜"
            f"{entry['category']}\n"
            f"{entry['title']}\n"
            f"发布日期：{entry['date'] or '未核实'}\n"
            f"报名截止：{entry['deadline'] or '需查原文'}\n"
            f"{entry['url']}"
        )

    messages.append(f'\n汇总网站：{SITE_URL}')

    endpoint = (
        'https://api.telegram.org/bot'
        + token
        + '/sendMessage'
    )

    try:
        chunks = []
        batch = ''

        for part in messages:

            if len(batch) + len(part) + 1 > 3800:
                if batch:
                    chunks.append(batch)

                batch = part
            else:
                batch += (
                    ('\n' if batch else '') + part
                )

        if batch:
            chunks.append(batch)

        for chunk in chunks:

            r = requests.post(
                endpoint,
                json={
                    'chat_id': chat_id,
                    'text': chunk,
                    'disable_web_page_preview': True
                },
                timeout=20
            )

            r.raise_for_status()

            if not r.json().get('ok'):
                return 'failed'

        LOG('Telegram push successful.')
        return 'sent'

    except (requests.RequestException, ValueError):
        LOG('Telegram delivery failed.')
        return 'failed'


def send_serverchan(new_notices):

    key = os.getenv(
        'SERVERCHAN_SENDKEY', ''
    ).strip()

    if not key:
        LOG('ServerChan not configured.')
        return 'not_configured'

    if not new_notices:
        return 'empty'

    title = (
        f'福建高校新增招聘'
        f'（{len(new_notices)}条）'
    )

    messages = []

    for entry in new_notices[:20]:

        messages.append(
            f"### {entry['school']}\n\n"
            f"**岗位类别：** "
            f"{entry['category']}\n\n"
            f"**公告标题：** "
            f"{entry['title']}\n\n"
            f"**发布日期：** "
            f"{entry['date'] or '未核实'}\n\n"
            f"**报名截止：** "
            f"{entry['deadline'] or '详见原文'}\n\n"
            f"[查看官方招聘公告]({entry['url']})"
            f"\n\n---\n\n"
        )

    if len(new_notices) > 20:
        messages.append(
            f"另有 {len(new_notices) - 20} 条招聘，"
            f"请查看汇总网站。\n\n"
        )

    messages.append(
        f'[查看全部招聘信息]({SITE_URL})'
    )

    try:

        response = requests.post(
            f'https://sctapi.ftqq.com/{key}.send',
            data={
                'title': title,
                'desp': '\n'.join(messages)
            },
            timeout=20
        )

        response.raise_for_status()

        if response.json().get('code') == 0:
            LOG('ServerChan push successful.')
            return 'sent'

        LOG('ServerChan API rejected the request.')
        return 'failed'

    except (requests.RequestException, ValueError):
        LOG('ServerChan delivery failed.')
        return 'failed'


def process_push_queue(
    previous_pending,
    new_alerts,
    sender
):
    pending_by_id = {
        n['id']: n
        for n in previous_pending + new_alerts
    }

    pending = list(pending_by_id.values())

    if not pending:
        return 'no_changes', []

    result = sender(pending)

    if result in (
        'sent',
        'not_configured',
        'empty'
    ):
        pending = []

    return result, pending


def main():

    now = datetime.now(CN_TZ)
    iso_now = now.isoformat(timespec='seconds')

    sources = load_json(
        ROOT / 'data/sources.json', []
    )

    schools = load_json(
        ROOT / 'data/schools.json', []
    )

    names = sorted(
        (x['name'] for x in schools),
        key=len,
        reverse=True
    )

    state = load_json(
        ROOT / 'data/monitor_state.json',
        {
            'initialized': False,
            'seen_ids': [],
            'last_checked': None
        }
    )

    old_notices = load_json(
        ROOT / 'docs/data/notices.json', []
    )

    old_map = {
        x['id']: x for x in old_notices
    }

    known = (
        set(state.get('seen_ids', []))
        | set(old_map)
    )

    current = []
    statuses = []
    session = session_with_retry()

    successes = 0

    previous_success = set(
        state.get('successful_source_ids', [])
    )

    source_last_success = dict(
        state.get('source_last_success', {})
    )

    source_of_notice = {}
    success_now = set()

    for source in sources:

        LOG(
            f"Checking {source['label']}: "
            f"{source['url']}"
        )

        try:

            response = session.get(
                source['url'],
                timeout=15
            )

            response.raise_for_status()

            if (
                not response.encoding
                or response.encoding.lower()
                in ('iso-8859-1', 'ascii')
            ):
                response.encoding = (
                    response.apparent_encoding
                )

            candidates = parse_listing(
                response.text,
                response.url,
                source,
                names
            )

            statuses.append({
                'id': source['id'],
                'label': source['label'],
                'school': source['school'],
                'url': source['url'],
                'ok': True,
                'found': len(candidates),
                'checked_at': iso_now
            })

            successes += 1
            current += candidates
            success_now.add(source['id'])

            for item in candidates:

                source_of_notice.setdefault(
                    item['id'], set()
                ).add(source['id'])

            LOG(
                f'  {len(candidates)} '
                'candidate recruitment announcements'
            )

        except (
            requests.RequestException,
            ValueError
        ) as exc:

            LOG('  failed: ' + str(exc)[:140])

            statuses.append({
                'id': source['id'],
                'label': source['label'],
                'school': source['school'],
                'url': source['url'],
                'ok': False,
                'found': 0,
                'checked_at': iso_now,
                'error': str(exc)[:160]
            })

        time.sleep(0.25)

    is_first = not state.get(
        'initialized', False
    )

    if not successes:

        LOG(
            'ALL SOURCES FAILED. '
            'Preserving previous records.'
        )

        telegram_result, telegram_pending = (
            process_push_queue(
                state.get('pending_alerts', []),
                [],
                send_telegram
            )
        )

        wechat_result, wechat_pending = (
            process_push_queue(
                state.get('wechat_pending', []),
                [],
                send_serverchan
            )
        )

        state['pending_alerts'] = telegram_pending
        state['wechat_pending'] = wechat_pending

        write_json(
            ROOT / 'data/monitor_state.json',
            state
        )

        write_json(
            ROOT / 'docs/data/status.json',
            {
                'checked_at': iso_now,
                'first_run_pending': is_first,
                'sources': statuses,
                'total_notices': len(old_notices),
                'new_count': 0,
                'successful_sources': 0,
                'configured_sources': len(sources),
                'all_failed': True,
                'telegram': telegram_result,
                'wechat': wechat_result
            }
        )

        return 0

    updates = {}

    for n in sorted(
        current,
        key=lambda x: x['source_priority'],
        reverse=True
    ):
        if n['id'] not in updates:
            updates[n['id']] = n

    incoming = [
        n for id_, n in updates.items()
        if id_ not in known
    ]

    alert = []

    if not is_first:

        last = state.get('last_checked')

        try:
            threshold = (
                datetime.fromisoformat(last).date()
                - timedelta(days=3)
            )
        except (ValueError, TypeError):
            threshold = (
                now.date() - timedelta(days=3)
            )

        for n in incoming:

            origins = source_of_notice.get(
                n['id'], set()
            )

            if not origins.intersection(
                previous_success
            ):
                continue

            historical_checks = []

            for sid in origins.intersection(
                previous_success
            ):

                try:
                    historical_checks.append(
                        datetime.fromisoformat(
                            source_last_success[sid]
                        ).date()
                    )
                except (
                    KeyError,
                    ValueError,
                    TypeError
                ):
                    pass

            if historical_checks:
                source_threshold = (
                    min(historical_checks)
                    - timedelta(days=2)
                )
            else:
                source_threshold = threshold

            try:
                pub_date = (
                    datetime.fromisoformat(
                        n['date']
                    ).date()
                    if n['date'] else None
                )

            except ValueError:
                pub_date = None

            if (
                pub_date is None
                or pub_date >= source_threshold
            ):
                alert.append(n)

    for n in incoming[:50]:

        try:

            response = session.get(
                n['url'],
                timeout=10
            )

            response.raise_for_status()

            if (
                not response.encoding
                or response.encoding.lower()
                in ('iso-8859-1', 'ascii')
            ):
                response.encoding = (
                    response.apparent_encoding
                )

            body = BeautifulSoup(
                response.text,
                'html.parser'
            )

            for el in body([
                'script',
                'style',
                'nav',
                'footer'
            ]):
                el.decompose()

            txt = body.get_text(
                ' ', strip=True
            )

            n['deadline'] = extract_deadline(txt)

        except requests.RequestException:
            pass

    incoming_map = {
        n['id']: n for n in incoming
    }

    alert = [
        incoming_map.get(n['id'], n)
        for n in alert
    ]

    for n in incoming:
        old_map[n['id']] = n

    incoming_ids = set(incoming_map)

    for id_, n in updates.items():

        if id_ not in old_map:
            old_map[id_] = n

        elif id_ not in incoming_ids:

            old = old_map[id_]

            for attr in ('date', 'deadline'):

                if (
                    not old.get(attr)
                    and n.get(attr)
                ):
                    old[attr] = n[attr]

    merged = sorted(
        old_map.values(),
        key=lambda n: (
            n.get('date') or '0000-00-00',
            n['title']
        ),
        reverse=True
    )[:2000]

    # Telegram 推送及独立重试队列

    telegram_pending = (
        [] if is_first
        else state.get('pending_alerts', [])
    )

    telegram_result, telegram_pending = (
        process_push_queue(
            telegram_pending,
            alert,
            send_telegram
        )
    )

    # 微信推送及独立重试队列

    wechat_pending = (
        [] if is_first
        else state.get('wechat_pending', [])
    )

    wechat_result, wechat_pending = (
        process_push_queue(
            wechat_pending,
            alert,
            send_serverchan
        )
    )

    for sid in success_now:
        source_last_success[sid] = iso_now

    state.update({
        'initialized': True,
        'last_checked': iso_now,
        'seen_ids': sorted(
            known | set(updates)
        ),
        'pending_alerts': telegram_pending,
        'wechat_pending': wechat_pending,
        'successful_source_ids': sorted(
            previous_success | success_now
        ),
        'source_last_success': source_last_success
    })

    status = {
        'checked_at': iso_now,
        'first_run_pending': False,
        'sources': statuses,
        'total_notices': len(merged),
        'new_count': len(alert),
        'successful_sources': successes,
        'configured_sources': len(sources),
        'telegram': telegram_result,
        'wechat': wechat_result,
        'alert_samples': [
            {
                'school': n['school'],
                'title': n['title'],
                'url': n['url']
            }
            for n in alert[:8]
        ]
    }

    write_json(
        ROOT / 'docs/data/notices.json',
        merged
    )

    write_json(
        ROOT / 'docs/data/schools.json',
        schools
    )

    write_json(
        ROOT / 'docs/data/sources.json',
        sources
    )

    write_json(
        ROOT / 'docs/data/status.json',
        status
    )

    write_json(
        ROOT / 'data/monitor_state.json',
        state
    )

    LOG(
        f'Complete. '
        f'{successes}/{len(sources)} sources, '
        f'{len(merged)} notices, '
        f'{len(incoming)} newly-seen, '
        f'{len(alert)} new alerts, '
        f'telegram={telegram_result}, '
        f'wechat={wechat_result}'
    )

    return 0


if __name__ == '__main__':
    sys.exit(main())
