"""Create a 2026 Fujian public higher-education institution directory.

Institutions compiled from the published June 2026 lists; official employment
entrypoints are populated only when a recruitment channel was checked.
"""
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
universities = [
 ('厦门大学','厦门'),('华侨大学','泉州'),('福州大学','福州'),('福建理工大学','福州'),
 ('福建农林大学','福州'),('集美大学','厦门'),('福建医科大学','福州'),
 ('福建中医药大学','福州'),('福建师范大学','福州'),('闽江大学','福州'),
 ('武夷学院','南平'),('宁德师范学院','宁德'),('泉州师范学院','泉州'),
 ('闽南师范大学','漳州'),('厦门理工学院','厦门'),('三明学院','三明'),
 ('龙岩学院','龙岩'),('福建商学院','福州'),('福建警察学院','福州'),
 ('莆田学院','莆田'),('厦门医学院','厦门'),('福建江夏学院','福州'),
 ('福建技术师范学院','福州'),('黎明职业大学','泉州'),('福州职业技术大学','福州')]
colleges = [
 ('福建船政交通职业学院','福州'),('漳州职业技术学院','漳州'),('闽西职业技术学院','龙岩'),
 ('福建林业职业技术学院','南平'),('福建信息职业技术学院','福州'),
 ('福建水利电力职业技术学院','三明'),('福建电力职业技术学院','泉州'),
 ('厦门海洋职业技术学院','厦门'),('福建农业职业技术学院','福州'),
 ('福建卫生职业技术学院','福州'),('泉州医学高等专科学校','泉州'),
 ('闽北职业技术学院','南平'),('泉州经贸职业技术学院','泉州'),
 ('湄洲湾职业技术学院','莆田'),('福建生物工程职业技术学院','福州'),
 ('福建艺术职业学院','福州'),('福建幼儿师范高等专科学校','福州'),
 ('厦门城市职业学院','厦门'),('泉州工艺美术职业学院','泉州'),
 ('三明医学科技职业学院','三明'),('宁德职业技术学院','宁德'),
 ('福建体育职业技术学院','福州'),('漳州城市职业学院','漳州'),
 ('漳州卫生职业学院','漳州'),('泉州幼儿师范高等专科学校','泉州'),
 ('闽江师范高等专科学校','福州'),('集美工业职业学院','厦门')]
links={
 '厦门大学':'https://jobs.xmu.edu.cn/',
 '华侨大学':'https://jobs.hqu.edu.cn/zpgw.htm',
 '福州大学':'https://rsc.fzu.edu.cn/xiaowai/zxzp.htm',
 '福建理工大学':'https://www.fjut.edu.cn/570/list.htm',
 '福建农林大学':'https://www.fafu.edu.cn/5280/list.htm',
 '集美大学':'https://rsc.jmu.edu.cn/zpxx/gccrczp.htm',
 '福建师范大学':'https://rsc.fjnu.edu.cn/main.htm',
 '闽南师范大学':'https://rsc.mnnu.edu.cn/tzgg.htm',
 '福建江夏学院':'https://rsc.fjjxu.edu.cn/493/list.psp',
 '福建技术师范学院':'https://rsc.fpnu.edu.cn/',
 '福建船政交通职业学院':'https://www.fjcpc.edu.cn/rsc/1257/list.htm',
 '福建信息职业技术学院':'https://www.fjpit.edu.cn/rczp_4483/list.htm',
 '福建卫生职业技术学院':'https://www.fjwzy.cn/xygg/rszp.htm',
}
results=[]
for typ, entries in [('本科',universities),('高职专科',colleges)]:
    for name,city in entries:
        results.append({'id':f's{len(results)+1:02d}', 'name':name,'city':city,
                        'type':typ,'ownership':'公办', 'recruitment_url':links.get(name),
                        'monitoring':'direct' if name in links else 'hub'})
assert len(results)==52 and len(set(x['name'] for x in results))==52
(ROOT/'data/schools.json').write_text(json.dumps(results,ensure_ascii=False,indent=2)+'\n',encoding='utf8')
print(f'{len(results)} institutions; {len(links)} verified direct recruitment links')
