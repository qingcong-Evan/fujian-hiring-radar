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
        self.assertEqual(len(sources),67)
        self.assertEqual({s['name'] for s in schools},{s['school'] for s in sources if s['scope']=='school'})
        self.assertEqual(len({s['name'] for s in schools}),52)

if __name__=='__main__':unittest.main()
