#!/usr/bin/env python3
"""Run on a mainland network to compare DNS/TCP/TLS/HTTP without notifications."""
import argparse
import json
from monitor import ROOT,load_json,probe_network,session_with_retry,get_html,network_error

def main():
    parser=argparse.ArgumentParser()
    parser.add_argument('--all',action='store_true',help='Probe every configured source instead of last failed sources')
    args=parser.parse_args()
    sources=load_json(ROOT/'data/sources.json',[])
    last=load_json(ROOT/'docs/data/status.json',{})
    failed={s['id'] for s in last.get('sources',[]) if not s.get('ok')}
    session=session_with_retry()
    for source in sources:
        if not args.all and source['id'] not in failed:
            continue
        result={'id':source['id'],'school':source['school'],'url':source['url'],'probe':probe_network(source['url'])}
        try:
            _,actual=get_html(session,source['url'])
            result.update(http='ok',actual=actual)
        except Exception as exc:
            result.update(http='failed',error=network_error(exc))
        print(json.dumps(result,ensure_ascii=False),flush=True)

if __name__=='__main__':
    main()
