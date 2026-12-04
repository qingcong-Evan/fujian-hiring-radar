#!/usr/bin/env python3
"""Monitor official Fujian public university recruitment columns.

- Conservative candidate filtering (no private schools, no campus job fairs)
- First successful run baselines without notifying of historic postings
- Incremental URL/title dedup and immutable previous data during outages
- Optional Telegram push; dry-run/offline sample tests possible
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import urljoin, urlparse, urlunparse, parse_qsl, urlencode
from zoneinfo import ZoneInfo

import requests
from bs4 import BeautifulSoup
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

ROOT = Path(__file__).resolve().parents[1]
CN_TZ = ZoneInfo('Asia/Shanghai')
DATE_RE = re.compile(r'(?<!\d)(20\d{2})\s*[年./-]\s*(0?[1-9]|1[0-2])\s*[月./-]\s*(3[01]|[12]\d|0?[1-9])\s*日?(?!\d)')
ROLE_RE = re.compile(r'招聘|招考|招录|诚聘|选聘|引进|博士后|人才计划|征聘|人才需求|人才公告|岗位需求')
EXCLUDE_RE = re.compile(
    r'拟聘|拟录|公示|面试|笔试|资格审查|资格复审|体检|考察|成绩|递补|录用名单|'
    r'初审|通过名单|考核安排|报名名单|名单公布|招聘会|校园招聘|宣讲会|毕业生就业|双选会|'
    r'推荐入选|岗位聘任|聘任通知|评审结果|采购|中标|竞价|服务项目|人才招聘服务|'
    r'学生助理|勤工助学|专场招聘活动|信息发布|求职招聘平台')
DEADLINE_CONTEXT = re.compile(r'(报名时间|报名期限|报名截止|截止报名|报名自|报名日期|简历投递截止|应聘截止)')
LOG = lambda msg: print(msg, flush=True)


def load_json(path, default):
    try:
        return json.loads(Path(path).read_text(encoding='utf8'))
    except (FileNotFoundError, json.JSONDecodeError):
        return default


def write_json(path, value):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_suffix(path.suffix + '.tmp')
    temp.write_text(json.dumps(value, ensure_ascii=False, indent=2) + '\n', encoding='utf8')
    temp.replace(path)


def clean(text):
    return re.sub(r'\s+', ' ', str(text)).strip()


def normalized_url(url):
    p = urlparse(url)
    if p.scheme not in ('https', 'http') or not p.hostname:
        return None
    # Tracking querystring keys are stripped; site-specific id parameters remain.
    qs = [(k,v) for k,v in parse_qsl(p.query, keep_blank_values=True)
          if k.lower() not in ('from','ad_check','utm_source','utm_campaign','utm_medium')]
    return urlunparse((p.scheme, p.netloc.lower(), re.sub('/+', '/', p.path), '', urlencode(qs), ''))


def recruitment_title(title):
    title = clean(title)
    extension = bool(re.search(r'延长报名|延长招聘|报名延期|调整报名时间|补充招聘|重新招聘', title))
    if not (8 <= len(title) <= 180) or not ROLE_RE.search(title) or (EXCLUDE_RE.search(title) and not extension):
        return False
    if title in ('人才招聘', '最新招聘', '招聘公告', '人员招聘', '人才引进', '招聘岗位'):
        return False
    return True


def identify_school(title, source, names):
    if source['scope'] == 'school':
        return source['school']
    aliases = {'闽江学院':'闽江大学','福州职业技术学院':'福州职业技术大学','闽江师专':'闽江师范高等专科学校'}
    matching = [n for n in names if n in title]
    matching += [new for old,new in aliases.items() if old in title and new in names]
    if matching:
        return max(matching, key=len)
    if re.search(r'福建省省属事业单位公开招聘工作人员方案', title):
        return '省属事业单位统招（请查高校岗位表）'
    return None


def find_date(text):
    m = DATE_RE.search(str(text))
    if not m:
        return None
    try:
        return datetime(int(m[1]), int(m[2]), int(m[3])).date().isoformat()
    except ValueError:
        return None


def guess_date(anchor):
    # Nearby row/list item is more reliable than the entire page.
    for parent in list(anchor.parents)[:4]:
        if parent.name in ('li','tr','dd','dt'):
            s = clean(parent.get_text(' ', strip=True))
            if len(s) < 300:
                return find_date(s)
    nxt = anchor.find_next_sibling()
    if nxt:
        s = clean(nxt.get_text(' ',strip=True))
        if len(s) < 120:
            return find_date(s)
    return None


def category(title):
    if re.search(r'辅导员|思政辅导', title):return '辅导员'
    if re.search(r'博士后', title):return '博士后'
    if re.search(r'行政|管理岗|党政|管理人员|管理助理', title):return '行政管理'
    if re.search(r'教辅|实验|工程技术|专业技术|技术人员', title):return '教辅技术'
    if re.search(r'教师|教学|教授|师资|高层次|人才引进|优秀人才|人才招聘|专任', title):return '教师科研'
    return '其他招聘'


def notice_id(school, title):
    # The same official text syndicated by the university and province is one notice.
    simplified = re.sub(r'[\s\W_]+','',title)
    return hashlib.sha256((school+'|'+simplified).encode('utf8')).hexdigest()[:24]


def extract_deadline(article):
    """Only extract a date near a registration deadline context, not qualification dates.

    This is a hint, not a legally reliable deadline determination.
    """
    text = clean(article)
    for m in DEADLINE_CONTEXT.finditer(text):
        segment = text[m.start():m.start()+240]
        dates = DATE_RE.findall(segment)
        if dates:
            parsed=[]
            for y,mo,d in dates:
                try: parsed.append(datetime(int(y),int(mo),int(d)).date().isoformat())
                except ValueError: pass
            if parsed:
                return max(parsed)
    return None


def parse_listing(html, base_url, source, school_names):
    soup = BeautifulSoup(html, 'html.parser')
    candidates = []
    seen = set()
    for a in soup.select('a[href]'):
        titles = [clean(a.get('title') or ''), clean(a.get_text(' ',strip=True))]
        eligible_titles = [t for t in titles if recruitment_title(t)]
        if not eligible_titles: continue
        title = max(eligible_titles, key=len)
        url = normalized_url(urljoin(base_url, a.get('href', '')))
        if not url or url == normalized_url(base_url) or url in seen: continue
        # Prevent external student job boards and advertising links from being treated as sources.
        source_domain = (urlparse(base_url).hostname or '').lower()
        target_domain = (urlparse(url).hostname or '').lower()
        if target_domain != source_domain and not target_domain.endswith('.'+source_domain) and not same_site(base_url,url):
            continue
        school = identify_school(title, source, school_names)
        if not school: continue
        seen.add(url)
        candidates.append({
            'id':notice_id(school,title),'school':school,'title':title,'url':url,
            'date':guess_date(a),'deadline':None,'category':category(title),
            'source_label':source['label'],'source_url':source['url'],
            'source_priority':source['priority'],
            'deadline_note':'截止时间请以公告正文为准',
        })
    return candidates


def session_with_retry():
    s = requests.Session()
    retry = Retry(total=2, connect=2, read=1, backoff_factor=.8,
                  status_forcelist=[429,500,502,503,504])
    s.mount('https://', HTTPAdapter(max_retries=retry))
    s.mount('http://', HTTPAdapter(max_retries=retry))
    s.headers.update({'User-Agent': 'Mozilla/5.0 (compatible; FujianRecruitmentRadar/1.0; public recruitment monitor)',
                      'Accept-Language':'zh-CN,zh;q=0.9'})
    return s


def send_telegram(new_notices):
    token = os.getenv('TELEGRAM_BOT_TOKEN','').strip()
    chat_id = os.getenv('TELEGRAM_CHAT_ID','').strip()
    if not (token and chat_id):
        LOG('Telegram credentials not configured; no site push sent.')
        return 'not_configured'
    if not new_notices: return 'empty'
    messages = [f'📣 福建公办高校新增招聘（{len(new_notices)} 条）']
    for entry in new_notices[:15]:
        messages.append(f"\n• {entry['school']}｜{entry['category']}\n{entry['title']}\n"
                        f"发布日期：{entry['date'] or '未核实'}｜报名截止：{entry['deadline'] or '需查原文'}\n{entry['url']}")
    if len(new_notices)>15:messages.append(f'\n另有 {len(new_notices)-15} 条，请查看汇总网站。')
    text = '\n'.join(messages)
    endpoint = 'https://api.telegram.org/bot'+token+'/sendMessage'
    try:
        # Telegram messages have a 4096-char limit. Chunk at row boundaries.
        batch = ''; chunks=[]
        for part in messages:
            if len(batch)+len(part)+1>3800:
                chunks.append(batch); batch=part
            else: batch += ('\n' if batch else '')+part
        if batch:chunks.append(batch)
        for chunk in chunks:
            r = requests.post(endpoint, json={'chat_id':chat_id,'text':chunk,
                                             'disable_web_page_preview':True},timeout=15)
            r.raise_for_status()
            if not r.json().get('ok'):raise ValueError('Telegram returned ok=false')
        return 'sent'
    except Exception as exc:
        LOG('Telegram delivery failed: '+str(exc).replace(token,'[token]'))
        return 'failed'


def serverchan(title, body):
    key = os.getenv('SERVERCHAN_SENDKEY', '').strip()
    if not key:
        return 'not_configured'
    try:
        r = requests.post(f'https://sctapi.ftqq.com/{key}.send',
                          data={'title': title, 'desp': body}, timeout=20)
        r.raise_for_status()
        return 'sent' if r.json().get('code') == 0 else 'failed'
    except (requests.RequestException, ValueError):
        LOG('WeChat delivery failed; credentials redacted.')
        return 'failed'


def send_serverchan(notices):
    if not notices:
        return 'empty'
    messages = []
    for n in notices[:20]:
        messages.append(f"### {n['school']} · {n['category']}\n\n{n['title']}\n\n发布日期：{n.get('date') or '未核实'}；截止：{n.get('deadline') or '详见原文'}\n\n[官方公告]({n['url']})")
    messages.append('[查看全部公告](https://qingcong-evan.github.io/fujian-hiring-radar/)')
    return serverchan(f'福建高校新增招聘（{len(notices)}条）', '\n\n---\n\n'.join(messages))


def domain_root(url):
    host = (urlparse(url).hostname or '').lower()
    parts = host.split('.')
    if len(parts) >= 3 and '.'.join(parts[-2:]) in ('edu.cn','gov.cn','com.cn','org.cn','net.cn'):
        return '.'.join(parts[-3:])
    return '.'.join(parts[-2:])


def same_site(a, b):
    return bool(domain_root(a)) and domain_root(a) == domain_root(b)


NAV_RE = re.compile(r'^(?:人事处|组织人事处|教师工作部|人才工作办公室|人才招聘|人才引进|招聘信息|招聘公告|招聘岗位|最新招聘|公开招聘|通知公告|人事信息|招聘任免|人才招聘网|人才招聘系统|高层次人才招聘|高层次人才引进|师资招聘|人事招聘|组织机构|机构设置)(?:[（(].*?[）)])?$')


def discover_links(html, base):
    results = []
    for a in BeautifulSoup(html, 'html.parser').select('a[href]'):
        title = clean(a.get_text(' ', strip=True) or a.get('title') or '')
        url = normalized_url(urljoin(base, a.get('href','')))
        if not url or not same_site(base, url) or not NAV_RE.fullmatch(title):
            continue
        if url != normalized_url(base) and url not in results:
            results.append(url)
    return results[:8]


def get_html(session, url):
    r = session.get(url, timeout=(8, 15))
    r.raise_for_status()
    if not r.encoding or r.encoding.lower() in ('iso-8859-1','ascii'):
        r.encoding = r.apparent_encoding
    return r.text, r.url


def scan_source(session, source, names):
    queue = [(source['url'], 0)]
    visited = set(); notices = {}; errors = []; good_pages = []; discovered = []
    while queue and len(visited) < 6:
        url, depth = queue.pop(0)
        if url in visited:
            continue
        visited.add(url)
        try:
            html, actual = get_html(session, url)
            if not same_site(source['url'], actual):
                raise ValueError('Unexpected redirect outside configured domain')
            good_pages.append(actual)
            items = parse_listing(html, actual, source, names)
            # On broad homepages, avoid unrelated external recruitment announcements.
            if depth == 0 and source.get('entry_kind') in ('seed','reported') and urlparse(url).path in ('','/'):
                items = [n for n in items if source['school'] in n['title']]
            for n in items:
                notices[n['id']] = n
            if source.get('discover') and depth < 2:
                for link in discover_links(html, actual):
                    if link not in visited and all(link != q[0] for q in queue):
                        queue.append((link, depth+1))
                        discovered.append(link)
        except (requests.RequestException, ValueError) as exc:
            errors.append(str(exc)[:160])
        time.sleep(.15)
    return list(notices.values()), good_pages, errors, discovered


def main():
    now = datetime.now(CN_TZ)
    iso_now = now.isoformat(timespec='seconds')
    sources = load_json(ROOT/'data/sources.json',[])
    schools = load_json(ROOT/'data/schools.json',[])
    names = sorted((x['name'] for x in schools),key=len,reverse=True)
    state = load_json(ROOT/'data/monitor_state.json',{'initialized':False,'seen_ids':[],'last_checked':None})
    old_notices = load_json(ROOT/'docs/data/notices.json',[])
    old_map = {x['id']:x for x in old_notices}
    known = set(state.get('seen_ids',[])) | set(old_map)
    current=[]; statuses=[]; session=session_with_retry()
    successes=0
    previous_success = set(state.get('successful_source_ids', []))
    source_last_success = dict(state.get('source_last_success', {}))
    source_of_notice = {}
    success_now = set()
    for source in sources:
        LOG(f"Checking {source['label']}: {source['url']}")
        candidates, pages, errors, discovered = scan_source(session, source, names)
        ok = bool(pages)
        health = 'found' if candidates else ('zero_review' if ok else 'failed')
        statuses.append({'id':source['id'],'label':source['label'],'school':source['school'],
                         'url':source['url'],'ok':ok,'found':len(candidates),'checked_at':iso_now,
                         'health':health,'pages_checked':len(pages),'discovered':discovered[:8],
                         'error':'; '.join(errors)[:300]})
        if ok:
            successes+=1; current+=candidates
            # Zero candidates are not sufficient evidence that the parser works.
            if candidates:
                success_now.add(source['id'])
            for item in candidates:
                source_of_notice.setdefault(item['id'], set()).add(source['id'])
        LOG(f'  {health}: {len(candidates)} candidates; {len(pages)} pages')
        time.sleep(.25)  # Respect modest access frequency.

    if not successes:
        LOG('ALL SOURCES FAILED. Preserve previous snapshot and baseline state.')
        write_json(ROOT/'docs/data/status.json',{'checked_at':iso_now,
                   'first_run_pending':not state.get('initialized',False),'sources':statuses,
                   'total_notices':len(old_notices),'new_count':0,'successful_sources':0,
                   'configured_sources':len(sources),'all_failed':True})
        return 0

    # Prefer a direct school notice, and keep an older record stable if no improvements.
    updates = {}
    for n in sorted(current,key=lambda x:x['source_priority'],reverse=True):
        if n['id'] not in updates: updates[n['id']]=n
    incoming = [n for id_,n in updates.items() if id_ not in known]
    # First run: create a baseline but do not alert on historic notices.
    is_first = not state.get('initialized',False)
    alert = []
    if not is_first:
        last = state.get('last_checked')
        try: threshold = datetime.fromisoformat(last).date() - timedelta(days=3)
        except (ValueError,TypeError): threshold = now.date()-timedelta(days=3)
        for n in incoming:
            origins = source_of_notice.get(n['id'], set())
            # A source recovering for the first time should establish its own baseline.
            if not origins.intersection(previous_success):
                # Newly configured sources: alert only if a publication date is recent and explicit.
                try:
                    if n.get('date') and datetime.fromisoformat(n['date']).date() >= now.date()-timedelta(days=2):
                        alert.append(n)
                except ValueError:
                    pass
                continue
            historical_checks=[]
            for sid in origins.intersection(previous_success):
                try: historical_checks.append(datetime.fromisoformat(source_last_success[sid]).date())
                except (KeyError, ValueError, TypeError): pass
            source_threshold = min(historical_checks)-timedelta(days=2) if historical_checks else threshold
            try: pub_date = datetime.fromisoformat(n['date']).date() if n['date'] else None
            except ValueError: pub_date = None
            if pub_date is None or pub_date >= source_threshold:
                alert.append(n)
    # Fetch details for new notices only, to find a deadline hint.
    for n in incoming[:50]:
        try:
            response = session.get(n['url'],timeout=10)
            response.raise_for_status()
            if not response.encoding or response.encoding.lower() in ('iso-8859-1','ascii'):
                response.encoding=response.apparent_encoding
            body = BeautifulSoup(response.text,'html.parser')
            for el in body(['script','style','nav','footer']):el.decompose()
            txt = body.get_text(' ',strip=True)
            n['deadline']=extract_deadline(txt)
            # Do not guess publication dates from article text; may contain attachments/history.
        except requests.RequestException:pass
    alert = [next((m for m in incoming if m['id']==n['id']),n) for n in alert]
    # Retain previously seen announcements even if not on the first page any more.
    for n in incoming:old_map[n['id']]=n
    # Refresh only missing data for existing notices; preserve source priority.
    for id_,n in updates.items():
        if id_ not in old_map: old_map[id_]=n
        elif id_ not in {x['id'] for x in incoming}:
            old = old_map[id_]
            for attr in ('date','deadline'):
                if not old.get(attr) and n.get(attr):old[attr]=n[attr]
    merged = sorted(old_map.values(),key=lambda n:(n.get('date') or '0000-00-00',n['title']),reverse=True)
    merged = merged[:2000]

    # Retain unnotified alerts across Telegram outages through pending_alerts.
    pending = [] if is_first else state.get('pending_alerts',[])
    pending_by_id = {n['id']:n for n in pending+alert}
    pending = list(pending_by_id.values())
    push_result = send_telegram(pending) if pending else 'no_changes'
    if push_result in ('sent','not_configured'): pending=[]

    wechat_pending = {n['id']:n for n in ([] if is_first else state.get('wechat_pending',[])) + alert}
    wechat_result = send_serverchan(list(wechat_pending.values())) if wechat_pending else 'no_changes'
    if wechat_result in ('sent','not_configured','empty'):
        wechat_pending = {}
    state['wechat_pending'] = list(wechat_pending.values())

    # Notify once when a source has two consecutive failed/zero-candidate runs.
    health_counts = state.get('health_counts', {})
    alerted = set(state.get('health_alerted', []))
    problems = []
    for z in statuses:
        sid = z['id']
        if z['health'] == 'found':
            health_counts[sid] = 0; alerted.discard(sid)
        else:
            health_counts[sid] = health_counts.get(sid, 0) + 1
            if health_counts[sid] >= 2 and sid not in alerted:
                problems.append(z)
    if problems:
        result = serverchan('招聘监测异常提醒', '\n\n'.join(f"- {z['label']}：{'访问失败' if not z['ok'] else '未识别到公告，需核验'} [入口]({z['url']})" for z in problems))
        if result == 'sent':
            alerted.update(z['id'] for z in problems)
    state['health_counts'] = health_counts
    state['health_alerted'] = sorted(alerted)

    for sid in success_now:
        source_last_success[sid] = iso_now
    state.update({'initialized':True,'last_checked':iso_now,
                  'seen_ids':sorted(known | set(updates)), 'pending_alerts':pending,
                  'successful_source_ids':sorted(previous_success | success_now),
                  'source_last_success':source_last_success})
    status = {'checked_at':iso_now,'first_run_pending':False,'sources':statuses,
              'total_notices':len(merged),'new_count':len(alert),'successful_sources':successes,
              'configured_sources':len(sources),'telegram':push_result,'wechat':wechat_result,
              'alert_samples':[{'school':n['school'],'title':n['title'],'url':n['url']} for n in alert[:8]]}
    write_json(ROOT/'docs/data/notices.json',merged)
    write_json(ROOT/'docs/data/schools.json',schools)
    write_json(ROOT/'docs/data/sources.json',sources)
    write_json(ROOT/'docs/data/status.json',status)
    write_json(ROOT/'data/monitor_state.json',state)
    LOG(f'Complete. {successes}/{len(sources)} sources, {len(merged)} notices, '
        f'{len(incoming)} newly-seen, {len(alert)} new alerts, telegram={push_result}')
    return 0


if __name__=='__main__':sys.exit(main())
