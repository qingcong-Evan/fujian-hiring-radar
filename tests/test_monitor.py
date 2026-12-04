import json
import sys
import unittest
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'scripts'))
from monitor import (parse_listing, recruitment_title, identify_school,extract_deadline,
                     normalized_url,notice_id,category)

class RadarTests(unittest.TestCase):
    def setUp(self):
        self.source={'id':'fzu','label':'福州大学 · 最新招聘',
                     'url':'https://rsc.fzu.edu.cn/xiaowai/zxzp.htm',
                     'priority':100,'school':'福州大学','scope':'school'}
        self.names=['福州大学','厦门大学']

    def test_expected_notices_only(self):
        page='''<ul>
        <li><a href="info/123.htm">2026年福州大学公开招聘行政管理岗位工作人员公告</a><span>2026-12-04</span></li>
        <li><a href="info/124.htm">2026年福州大学公开招聘工作人员拟聘人员公示</a><span>2026-12-03</span></li>
        <li><a href="info/125.htm">福州大学2027届毕业生大型校园招聘会公告</a><span>2026-11-29</span></li>
        <li><a href="info/126.htm">福州大学2026年博士后科研岗位招聘启事</a><span>2026-12-01</span></li>
        <li><a href="https://example.com/foreign">2026年福州大学公开招聘工作人员公告</a></li>
        </ul>'''
        arr=parse_listing(page,self.source['url'],self.source,self.names)
        self.assertEqual(len(arr),2)
        self.assertEqual(arr[0]['date'],'2026-12-04')
        self.assertEqual(arr[0]['category'],'行政管理')
        self.assertEqual(arr[1]['category'],'博士后')
        self.assertTrue(arr[0]['url'].startswith('https://rsc.fzu.edu.cn/'))

    def test_gov_requires_school_or_program(self):
        src={**self.source,'scope':'province','school':'省级招聘汇总'}
        self.assertIsNone(identify_school('2026年福建省药监局公开招聘公告',src,self.names))
        self.assertEqual(identify_school('2026年厦门大学招聘公告',src,self.names),'厦门大学')
        self.assertIn('统招',identify_school('2026年福建省省属事业单位公开招聘工作人员方案二',src,self.names))
        self.assertIsNone(identify_school('福州市仓山区文化旅游投资集团有限公司招聘简章',self.source,self.names))

    def test_listing_uses_heading_instead_of_preview_and_date(self):
        page = '''<li><a href="info/1005/8032.htm"><h3>2026年龙岩学院公开招聘高层次人才方案</h3>
        <p>后续资格审查和面试安排见公告正文。</p><span>2026-03-10</span></a></li>'''
        source = {**self.source, 'school': '龙岩学院', 'url': 'https://rsc.lyun.edu.cn/rczp.htm'}
        notices = parse_listing(page, source['url'], source, ['龙岩学院'])
        self.assertEqual([(n['title'], n['date']) for n in notices],
                         [('2026年龙岩学院公开招聘高层次人才方案', '2026-03-10')])

    def test_cross_domain_repost_needs_official_host_and_matching_school(self):
        page = '''<ul>
        <li><a href="https://rst.fujian.gov.cn/a.htm">福州大学公开招聘工作人员公告 2026-12-04</a></li>
        <li><a href="https://rst.fujian.gov.cn/b.htm">省直单位公开招聘工作人员公告</a></li>
        <li><a href="https://other.fujian.gov.cn/c.htm">福州大学公开招聘工作人员公告</a></li>
        </ul>'''
        source = {**self.source, 'official_domains': ['rst.fujian.gov.cn']}
        notices = parse_listing(page, source['url'], source, self.names)
        self.assertEqual([(n['url'], n['title']) for n in notices],
                         [('https://rst.fujian.gov.cn/a.htm', '福州大学公开招聘工作人员公告')])

    def test_deadline(self):
        self.assertEqual(extract_deadline('报名时间：2026年12月4日至2026年12月20日。资格须2027年1月前取得。'), '2026-12-20')
        self.assertIsNone(extract_deadline('2026年12月20日学校开会。'))

    def test_normalization(self):
        self.assertTrue(recruitment_title('2026年福建省某高校公开招聘辅导员公告'))
        self.assertFalse(recruitment_title('福建师范大学2026年公开招聘教辅人员拟聘名单公示'))
        self.assertEqual(normalized_url('https://EXAMPLE.com/a.htm?ad_check=1&utm_source=abc&id=2'), 'https://example.com/a.htm?id=2')
        self.assertEqual(notice_id('福州大学','2026 年福大招聘'),notice_id('福州大学','2026年福大招聘'))

    def test_directory_and_sources(self):
        root=Path(__file__).resolve().parents[1]
        schools=json.loads((root/'data/schools.json').read_text(encoding='utf8'))
        sources=json.loads((root/'data/sources.json').read_text(encoding='utf8'))
        self.assertEqual(len(schools),52)
        self.assertEqual(sum(s['type']=='本科' for s in schools),25)
        self.assertEqual(sum(s['type']=='高职专科' for s in schools),27)
        self.assertGreaterEqual(len(sources),67)
        self.assertEqual(len({s['id'] for s in sources}),len(sources))
        self.assertEqual({s['name'] for s in schools},{s['school'] for s in sources if s['scope']=='school'})
        self.assertEqual(len({s['name'] for s in schools}),52)

    def test_false_positive_regressions(self):
        for title in [
            '博士后科研流动站','福建师范大学教学科研岗位 引进人才申报表',
            '2023年公开招聘工作人员国（境）外研究生主要课程比对表',
            '福建省属单位引进高层次紧缺人才住房补助申领表',
            '我校召开引进外籍优秀博士人才工作会',
            '三明学院召开2026年新引进博士代表座谈会',
            '福建师范大学实验幼儿园2026年秋季公开招聘劳务派遣工作人员方案',
            '福建师范大学离退休工作办公室2026年招聘校内退休人员方案',
            '2026年公开招聘考试安排通知',
            '关于调整2026年公开招聘工作人员部分岗位招聘计划的公告',
            '漳州卫生职业学院关于调整2026年高层次人才引进岗位的公告',
        ]:
            with self.subTest(title=title):
                self.assertFalse(recruitment_title(title))
        self.assertTrue(recruitment_title('2026年公开招聘高层次人才方案（二）'))
        self.assertTrue(recruitment_title('2026年公开考试招聘工作人员公告'))

    def test_recent_alert_and_deadline(self):
        from datetime import date
        from monitor import recent_alert
        today=date(2026,12,4)
        base={'verified':True,'date':'2026-12-04','deadline':'2026-12-20'}
        self.assertTrue(recent_alert(base,today,date(2026,12,1)))
        for patch in [{'date':None},{'date':'2026-10-23'},{'date':'2026-12-05'},
                      {'deadline':'2026-12-03'},{'verified':False}]:
            self.assertFalse(recent_alert({**base,**patch},today,date(2026,12,1)))
        self.assertEqual(extract_deadline('报名时间：2026年12月4日至12月20日。资格审查：2027年1月2日。','2026-12-04'),'2026-12-20')
        self.assertIsNone(extract_deadline('报名自2026年12月4日开始。','2026-12-04'))

    def test_network_error_classification(self):
        import requests
        from monitor import network_error, allowed_source_site
        self.assertEqual(network_error(requests.exceptions.SSLError('handshake failure'))['kind'],'tls')
        self.assertEqual(network_error(requests.exceptions.ConnectionError('NameResolutionError getaddrinfo'))['kind'],'dns')
        self.assertEqual(network_error(requests.exceptions.ConnectTimeout('timed out'))['kind'],'timeout')
        self.assertEqual(network_error(requests.exceptions.ConnectionError('too many 504 error responses'))['kind'],'http_gateway')
        response=requests.Response()
        response.status_code=404
        self.assertEqual(network_error(requests.exceptions.HTTPError('404',response=response))['kind'],'http_missing')
        source={'url':'https://www.mxdx.net/','official_domains':['mxzy.edu.cn','mxdx.net']}
        self.assertTrue(allowed_source_site(source,'https://www.mxzy.edu.cn/'))
        self.assertFalse(allowed_source_site(source,'https://mxzy.edu.cn.example.com/'))

if __name__=='__main__':unittest.main()
