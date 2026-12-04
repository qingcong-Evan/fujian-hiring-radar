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
import socket
import ssl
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


# A vacancy announcement must be distinguished from forms, news and navigation.
NOT_VACANCY_RE = re.compile(
    r'申报表|申领表|申请表|报名表|登记表|比对表|汇总表|审批表|下载|填报|办事指南|'
    r'流动站$|管理办公室$|人才政策|引进政策|座谈|交流|调研|工作会|新闻|召开|举行|'
    r'人才工作动态|招聘工作总结|招聘结果|考试(?!招聘)|取消.{0,12}岗位|核减.{0,12}岗位|'
    r'调整.{0,30}(?:招聘计划|人才引进岗位)|关于公布|校内招聘|校内退休|招聘校内|离退休|附属医院|附属中学|'
    r'附属小学|附属幼儿园|实验幼儿园|资产经营有限公司|毕业生就业|校园招聘会')
VACANCY_RE = re.compile(r'招聘|招考|招录|诚聘|选聘|征聘|人才引进|引进.{0,15}人才|博士后.{0,15}(?:招收|招募)|招收.{0,15}博士后')
ANNOUNCEMENT_RE = re.compile(r'公告|方案|启事|简章|通告|招聘计划|招聘通知|招聘岗位|人才需求|诚聘|招聘信息|招聘工作人员|招聘教师|招聘科研助理|招聘博士后|人才引进|引进.{0,15}人才')
APPLICATION_RE = re.compile(r'报名(?:时间|方式|条件|要求|材料|截止|入口|流程)|应聘(?:方式|条件|要求|材料|流程)|申请(?:方式|条件|材料)|简历.{0,25}(?:投递|发送|邮箱)|(?:投递|发送).{0,25}简历|招聘岗位|招聘条件|招聘人数|岗位要求|任职要求|报名邮箱')
ARTICLE_SELECTORS = ('#vsb_content', '.v_news_content', '#wp_content', '.wp_articlecontent', '#articleContent', '#article_content', '.article-content', '.article_content', '.TRS_Editor', '.news-content', '.news_content', 'article', 'main')
ATTACHMENT_RE = re.compile(r'\.(?:pdf|docx?|xlsx?|zip|rar|pptx?)(?:$|\?)',re.I)


def canonical_title(title):
    title = re.sub(r'^\s*20\d{2}[-./年]\d{1,2}[-./月]\d{1,2}日?\s*', '', clean(title))
    title = re.sub(r'\s+20\d{2}[-./年]\d{1,2}[-./月]\d{1,2}日?$', '', title)
    title = re.sub(r'^转发(?:省人社厅|省教育厅|福建省人力资源和社会保障厅)?[《：:\s]*', '', title)
    return title.strip('《》')


def recruitment_title(title):
    title = canonical_title(title)
    extension = bool(re.search(r'延长报名|延长招聘|报名延期|调整报名时间|补充招聘|重新招聘', title))
    if not (8 <= len(title) <= 180) or NOT_VACANCY_RE.search(title):
        return False
    if EXCLUDE_RE.search(title) and not extension:
        return False
    if re.search(r'查看更多|Openings|Talent Recruitment|人才招聘网|招聘系统',title,re.I):
        return False
    return bool(VACANCY_RE.search(title) and (ANNOUNCEMENT_RE.search(title) or extension))


def valid_article_url(url):
    path = urlparse(url).path.lower()
    return bool(path.strip('/') and not ATTACHMENT_RE.search(url)
                and not re.search(r'/(?:index|main|list)(?:\.\w+)?/?$',path)
                and not re.search(r'/list/\d+(?:/\d+)?/?$',path))


def identify_school(title, source, names):
    if source['scope'] == 'school':
        # Reject obvious reposts of other monitored schools on broad sites.
        matching = [n for n in names if n in title]
        if matching and source['school'] not in matching:
            return None
        if source['school'] not in title and re.search(r'有限公司|集团公司|公司招聘', title):
            return None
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
    simplified = re.sub(r'[\s\W_]+','',canonical_title(title))
    return hashlib.sha256((school+'|'+simplified).encode('utf8')).hexdigest()[:24]


def extract_deadline(article, publication_date=None):
    """Extract the end of a registration window, not later qualification dates."""
    text = clean(article)
    year = int(publication_date[:4]) if publication_date else None
    for m in re.finditer(r'报名时间|报名期限|报名截止(?:时间)?|截止报名|报名日期|报名自|简历投递截止|应聘截止|报名至|报名截至|报名工作截至|申请截止|投递截止', text):
        segment = re.split(r'[。；;！!]|(?:资格审查|资格条件|考试时间|考核时间|面试时间|学历学位|年龄要求|报名方式)',text[m.end():m.end()+160],maxsplit=1)[0]
        dates=[]
        for d in re.finditer(r'(?:(20\d{2})\s*[年./-]\s*)?(\d{1,2})\s*[月./-]\s*(\d{1,2})\s*日?',segment):
            y = int(d[1]) if d[1] else (dates[-1].year if dates else year)
            if y is None:
                continue
            try:
                value = datetime(y,int(d[2]),int(d[3])).date()
                if not d[1] and dates and value < dates[-1] and dates[-1].month == 12 and value.month == 1:
                    value = value.replace(year=y+1)
                dates.append(value)
            except ValueError:
                continue
        # Do not interpret a single start date as the deadline.
        if dates and (len(dates)>1 or re.search(r'截止|截至|至|到|止|前',m[0]+segment)):
            return dates[-1].isoformat()
    return None


def detail_publication(soup, url):
    for tag in soup.select('meta[property="article:published_time"],meta[name="publishdate"],meta[name="PubDate"],meta[name="pubdate"],meta[name="datePublished"],time[datetime]'):
        raw = tag.get('content') or tag.get('datetime') or ''
        d = find_date(raw)
        if d:
            return d
    # Only explicitly labelled dates, not dates anywhere in the body.
    for node in soup.select('.article-info,.article_info,.news-info,.news_info,.wp_article_info,.pubtime,.publish-time,.date,.time,.art-tit p'):
        txt = clean(node.get_text(' ',strip=True))
        if len(txt) < 150 and (re.search(r'发布|发布时间|发布日期|时间|日期',txt) or node.get('class') in [['pubtime'],['publish-time']]):
            d = find_date(txt)
            if d:
                return d
    # Standard WebPlus and government CMS permalinks contain a publication date.
    path = urlparse(url).path
    m = re.search(r'/(20\d{2})/(\d{2})(\d{2})/c\d+a\d+/',path) or re.search(r'/t(20\d{2})(\d{2})(\d{2})_\d+\.htm',path)
    if m:
        return find_date('-'.join(m.groups()))
    return None


def verify_notice(session, n):
    """Only article detail pages with actual application/position evidence qualify."""
    try:
        html, actual = get_html(session,n['url'])
        if not same_site(n['url'],actual) or not valid_article_url(actual):
            return False
        soup = BeautifulSoup(html,'html.parser')
        headings_selector = 'h1,h2,.arti_title,.article-title,.news-title,.tit,.art-tit h3'
        body_selectors = ARTICLE_SELECTORS
        if urlparse(actual).hostname == 'join.fjtcm.edu.cn':
            headings_selector = '.ypzn_bt,' + headings_selector
            body_selectors = ('.ypzn_tznr',) + body_selectors
        headings = [clean(x.get_text(' ',strip=True)) for x in soup.select(headings_selector)]
        title = next((canonical_title(x) for x in headings if recruitment_title(x)),None)
        if not title:
            tag = soup.find('title')
            title = canonical_title(tag.get_text(' ',strip=True)) if tag else ''
            if not recruitment_title(title):
                return False
        # A different vacancy or a generic listing title is not verification.
        left = re.sub(r'[\W_]+','',canonical_title(n['title'])).rstrip('…')
        right = re.sub(r'[\W_]+','',title)
        if not left or not (left in right or right in left):
            return False
        body = next((x for sel in body_selectors for x in soup.select(sel) if len(x.get_text(' ',strip=True)) >= 80),None)
        if body is None:
            return False
        for el in body.select('script,style,nav,footer,header'):
            el.decompose()
        txt = clean(body.get_text(' ',strip=True))
        if not APPLICATION_RE.search(txt):
            return False
        pub = detail_publication(soup,actual)
        if pub:
            # For syndication use the earlier of explicit listing and article dates.
            n['date'] = min(pub,n['date']) if n.get('date') else pub
        n['deadline'] = extract_deadline(txt,n.get('date'))
        n['verified'] = True
        return True
    except (requests.RequestException,ValueError):
        return False


def recent_alert(n, today, earliest):
    if not n.get('verified') or not n.get('date'):
        return False
    try:
        published = datetime.fromisoformat(n['date']).date()
        deadline = datetime.fromisoformat(n['deadline']).date() if n.get('deadline') else None
    except (ValueError,TypeError):
        return False
    return max(earliest,today-timedelta(days=3)) <= published <= today and (deadline is None or deadline >= today)


def parse_listing(html, base_url, source, school_names):
    soup = BeautifulSoup(html, 'html.parser')
    candidates = []
    seen = set()
    for a in soup.select('a[href]'):
        heading = a.select_one('h2,h3,h4')
        if heading is None:
            parent = a.parent
            heading = parent if parent.name in ('h2', 'h3', 'h4') else None
        titles = [a.get('title'), heading.get_text(' ', strip=True) if heading else None,
                  a.get_text(' ', strip=True)]
        title = next((canonical_title(t) for t in titles if t and recruitment_title(t)), None)
        if not title:
            continue
        url = normalized_url(urljoin(base_url, a.get('href', '').strip()))
        if not url or not valid_article_url(url) or url == normalized_url(base_url) or url in seen: continue
        # Prevent external student job boards and advertising links from being treated as sources.
        if not same_site(base_url,url):
            if not allowed_source_site(source,url):
                continue
            if source['scope'] == 'school' and source['school'] not in title:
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


NAV_RE = re.compile(r'^(?:人事处(?:[（(]教师工作部[）)])?|组织人事处|人事人才|人事招聘|教师工作部|人才工作办公室|人才招聘|人才引进|招聘信息|招聘公告|招聘岗位|最新招聘|公开招聘|通知公告|人事信息|招聘任免|人才招聘网|人才招聘系统|高层次人才招聘|高层次人才引进|师资招聘|人事招聘|组织机构|机构设置)(?:[（(].*?[）)])?$')


def discover_links(html, base):
    results = []
    for a in BeautifulSoup(html, 'html.parser').select('a[href]'):
        title = clean(a.get_text(' ', strip=True) or a.get('title') or '')
        url = normalized_url(urljoin(base, a.get('href','').strip()))
        if not url or not same_site(base, url) or not NAV_RE.fullmatch(title):
            continue
        if url != normalized_url(base) and url not in results:
            results.append(url)
    return sorted(results,key=lambda u: (not bool(re.search(r'zp|rc|rsc|rsxx|recruit|job',urlparse(u).path,re.I)),u))[:12]


def network_error(exc):
    """Retain specific cause before truncating long urllib3 messages."""
    msg = str(exc)
    low = msg.lower()
    response = getattr(exc, 'response', None)
    code = response.status_code if response is not None else None
    if code is not None:
        kind = 'http_blocked' if code in (401,403,420,429,451) else 'http_missing' if code in (404,410) else 'http_gateway' if code in (502,503,504) else 'http_error'
    elif re.search(r'\b(?:502|503|504) error responses',low):
        kind = 'http_gateway'
    elif 'unexpected redirect' in low:
        kind = 'redirect'
    elif isinstance(exc, requests.exceptions.SSLError) or 'ssl' in low and ('handshake' in low or 'certificate' in low):
        kind = 'tls'
    elif any(x in low for x in ('nameresolutionerror','getaddrinfo','name or service not known','temporary failure in name resolution','failed to resolve')):
        kind = 'dns'
    elif 'remotedisconnected' in low or 'remote end closed' in low or 'connection reset' in low:
        kind = 'reset'
    elif isinstance(exc, requests.exceptions.Timeout) or 'timed out' in low or 'timeout' in low:
        kind = 'timeout'
    elif isinstance(exc, requests.exceptions.ConnectionError):
        kind = 'connect'
    else:
        kind = 'other'
    msg = re.sub(r'(https?://)[^/\s@]+@',r'\1[redacted]@',msg)
    return {'kind':kind,'http_status':code,'message':msg[:700]}


def probe_network(url, timeout=4):
    """Direct DNS/TCP/verified TLS probe; does not send application data."""
    parsed=urlparse(url)
    host=parsed.hostname
    port=parsed.port or (443 if parsed.scheme=='https' else 80)
    out={'host':host,'port':port,'route':'direct','dns':'not_run','tcp':'not_run','tls':'not_run'}
    if not host:
        return out
    try:
        addresses=socket.getaddrinfo(host,port,type=socket.SOCK_STREAM)
        out['dns']='ok'
        out['address_count']=len({a[4][0] for a in addresses})
    except OSError as exc:
        out.update(dns='failed',detail=str(exc)[:250])
        return out
    try:
        with socket.create_connection((host,port),timeout=timeout) as sock:
            out['tcp']='ok'
            if parsed.scheme=='https':
                try:
                    with ssl.create_default_context().wrap_socket(sock,server_hostname=host) as secured:
                        out['tls']='ok'
                        out['tls_version']=secured.version()
                except OSError as exc:
                    out.update(tls='failed',detail=str(exc)[:250])
    except OSError as exc:
        if out['tcp']!='ok':
            out.update(tcp='failed',detail=str(exc)[:250])
    return out


def allowed_source_site(source, url):
    host = (urlparse(url).hostname or '').lower()
    return (same_site(source['url'], url)
            or any(host == domain or host.endswith('.' + domain)
                   for domain in source.get('official_domains', [])))


def get_html(session, url):
    r = session.get(url, timeout=(8, 15))
    r.raise_for_status()
    if not r.encoding or r.encoding.lower() in ('iso-8859-1','ascii'):
        r.encoding = r.apparent_encoding
    return r.text, r.url


def scan_source(session, source, names):
    queue = [(source['url'], 0)]
    visited = set(); notices = {}; errors = []; good_pages = []; discovered = []
    while queue and len(visited) < 8:
        url, depth = queue.pop(0)
        if url in visited:
            continue
        visited.add(url)
        try:
            html, actual = get_html(session, url)
            if not allowed_source_site(source, actual):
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
            errors.append({'url':url,**network_error(exc)})
        time.sleep(.15)
    return list(notices.values()), good_pages, errors, discovered


def main():
    now = datetime.now(CN_TZ)
    iso_now = now.isoformat(timespec='seconds')
    sources = load_json(ROOT/'data/sources.json',[])
    schools = load_json(ROOT/'data/schools.json',[])
    names = sorted((x['name'] for x in schools),key=len,reverse=True)
    state = json.loads((ROOT/'data/monitor_state.json').read_text(encoding='utf8'))
    old_notices = json.loads((ROOT/'docs/data/notices.json').read_text(encoding='utf8'))
    old_map = {x['id']:x for x in old_notices}
    known = set(state.get('seen_ids',[])) | set(old_map) | {notice_id(x['school'],x['title']) for x in old_notices}
    known_urls = {normalized_url(x['url']) for x in old_notices}
    current=[]; statuses=[]; session=session_with_retry()
    successes=0
    previous_success = set(state.get('successful_source_ids', []))
    source_last_success = dict(state.get('source_last_success', {}))
    source_of_notice = {}
    success_now = set()
    probe_cache = {}
    for source in sources:
        LOG(f"Checking {source['label']}: {source['url']}")
        candidates, pages, errors, discovered = scan_source(session, source, names)
        ok = bool(pages)
        health = 'found' if candidates else ('zero_review' if ok else 'failed')
        diagnosis = None
        if not ok and errors:
            target = errors[0]['url']
            parsed = urlparse(target)
            key = (parsed.scheme,parsed.hostname,parsed.port)
            if errors[0]['kind'] in ('dns','connect','timeout','tls','reset','http_gateway'):
                if key not in probe_cache:
                    probe_cache[key] = probe_network(target)
                diagnosis = probe_cache[key]
        statuses.append({'id':source['id'],'label':source['label'],'school':source['school'],
                         'url':source['url'],'ok':ok,'found':len(candidates),'checked_at':iso_now,
                         'health':health,'pages_checked':len(pages),'discovered':discovered[:8],
                         'error':'; '.join(e['message'] for e in errors)[:1200],
                         'error_kind':errors[0]['kind'] if errors and not ok else None,
                         'errors':errors[:8],'network_probe':diagnosis})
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
                   'configured_sources':len(sources),'execution_node':os.getenv('RADAR_NODE','github-actions'),'all_failed':True})
        return 0

    # Prefer a direct school notice, and keep an older record stable if no improvements.
    updates = {}
    for n in sorted(current,key=lambda x:x['source_priority'],reverse=True):
        if n['id'] not in updates: updates[n['id']]=n
    incoming = [n for id_,n in updates.items() if id_ not in known and normalized_url(n['url']) not in known_urls]
    # Detail verification is mandatory. Failed/unverified candidates are not marked seen;
    # subsequent runs can retry them. Prioritise recent dated candidates.
    incoming.sort(key=lambda n:n.get('date') or '',reverse=True)
    unverified_count = len(incoming)
    incoming = [n for n in incoming[:60] if verify_notice(session,n)]
    # First run: create a baseline but do not alert on historic notices.
    is_first = not state.get('initialized',False)
    alert = []
    if not is_first:
        last = state.get('last_checked')
        try: threshold = datetime.fromisoformat(last).date() - timedelta(days=3)
        except (ValueError,TypeError): threshold = now.date()-timedelta(days=3)
        for n in incoming:
            origins = source_of_notice.get(n['id'], set())
            # A source's first successful scan is a baseline, never an alert.
            if not origins.intersection(previous_success):
                continue
            historical_checks=[]
            for sid in origins.intersection(previous_success):
                try: historical_checks.append(datetime.fromisoformat(source_last_success[sid]).date())
                except (KeyError, ValueError, TypeError): pass
            source_threshold = max(historical_checks)-timedelta(days=1) if historical_checks else threshold
            if recent_alert(n,now.date(),source_threshold):
                alert.append(n)
    # Retain previously seen announcements even if not on the first page any more.
    for n in incoming:old_map[n['id']]=n
    merged = sorted(old_map.values(),key=lambda n:(n.get('date') or '0000-00-00',n['title']),reverse=True)

    # Retain unnotified alerts across Telegram outages through pending_alerts.
    pending = [] if is_first else state.get('pending_alerts',[])
    pending_by_id = {n['id']:n for n in pending+alert if recruitment_title(n['title']) and recent_alert(n,now.date(),now.date()-timedelta(days=3))}
    pending = list(pending_by_id.values())
    push_result = send_telegram(pending) if pending else 'no_changes'
    if push_result in ('sent','not_configured'): pending=[]

    wechat_pending = {n['id']:n for n in ([] if is_first else state.get('wechat_pending',[])) + alert if recruitment_title(n['title']) and recent_alert(n,now.date(),now.date()-timedelta(days=3))}
    wechat_result = send_serverchan(list(wechat_pending.values())) if wechat_pending else 'no_changes'
    if wechat_result in ('sent','not_configured','empty'):
        wechat_pending = {}
    state['wechat_pending'] = list(wechat_pending.values())

    # An accessible source without candidates remains visible for review on Pages.
    # Notify only after two consecutive runs with no accessible source for a school.
    health_counts = state.get('health_counts', {})
    alerted = set(state.get('health_alerted_schools', []))
    school_failures = {}
    reachable_schools = set()
    problems = []
    for z in statuses:
        sid = z['id']
        if z['ok']:
            health_counts[sid] = 0
            reachable_schools.add(z['school'])
        else:
            school_failures.setdefault(z['school'], []).append(z)
            health_counts[sid] = health_counts.get(sid, 0) + 1
    alerted.difference_update(reachable_schools)
    for school, failures in school_failures.items():
        if school not in reachable_schools and school not in alerted:
            if all(health_counts[z['id']] >= 2 for z in failures):
                problems.append(failures[0])
    if problems:
        result = serverchan('招聘监测异常提醒', '\n\n'.join(f"- {z['school']}：监测入口访问失败 [入口]({z['url']})" for z in problems))
        if result == 'sent':
            alerted.update(z['school'] for z in problems)
    state['health_counts'] = health_counts
    state['health_alerted_schools'] = sorted(alerted)

    for sid in success_now:
        source_last_success[sid] = iso_now
    state.update({'initialized':True,'last_checked':iso_now,
                  'seen_ids':sorted(known | {n['id'] for n in incoming}), 'pending_alerts':pending,
                  'successful_source_ids':sorted(previous_success | success_now),
                  'source_last_success':source_last_success})
    status = {'checked_at':iso_now,'first_run_pending':False,'sources':statuses,
              'total_notices':len(merged),'new_count':len(alert),'successful_sources':successes,
              'detail_candidates':unverified_count,'detail_checked':min(60,unverified_count),
              'detail_verified':len(incoming),
              'configured_sources':len(sources),'execution_node':os.getenv('RADAR_NODE','github-actions'),'telegram':push_result,'wechat':wechat_result,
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
