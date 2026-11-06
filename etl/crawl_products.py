"""Single-worker, bounded product collector with robots evidence and raw snapshots."""
import argparse
from datetime import datetime,timezone
import gzip
import hashlib
import html
from html.parser import HTMLParser
import json
from pathlib import Path
import re
import time
import urllib.error
import urllib.request
import urllib.robotparser
from urllib.parse import urlsplit
from uuid import uuid4
from .local_db import dsn

ROOT=Path(__file__).resolve().parents[1]
AGENT='CourseMovieETL/1.0'


class ProductHTML(HTMLParser):
    def __init__(self):
        super().__init__()
        self.title=[]
        self.asins=set()
        self.ld=[]
        self.depth=0
        self.script=False
        self.buffer=[]
    def handle_starttag(self,tag,attrs):
        a=dict(attrs)
        if a.get('id')=='productTitle':
            self.depth=1
        elif self.depth:
            self.depth+=1
        if tag=='input' and a.get('id',a.get('name'))=='ASIN' and a.get('value'):
            self.asins.add(a['value'])
        if tag=='script' and a.get('type')=='application/ld+json':
            self.script=True
            self.buffer=[]
    def handle_endtag(self,tag):
        if self.depth:
            self.depth-=1
        if tag=='script' and self.script:
            try:
                self.ld.append(json.loads(''.join(self.buffer)))
            except ValueError:
                pass
            self.script=False
    def handle_data(self,data):
        if self.depth:
            self.title.append(data)
        if self.script:
            self.buffer.append(data)


def inspect_page(body,asin,http_status):
    text=body.decode('utf-8',errors='replace')
    lower=text.lower()
    if http_status in (401,403,429,503) or any(marker in lower for marker in
        ('validatecaptcha','<title>robot check','<title>amazon captcha',
         'type the characters you see','enter the characters you see below')):
        return 'access_denied',{'reason':'http_restriction_or_verification_page'}
    if http_status in (404,410):
        return 'not_found',{'reason':'http_not_found'}
    if http_status!=200:
        return 'parse_failed',{'reason':f'http_{http_status}'}
    observed_asins=set()
    for marker in ('id="asin"',"id='asin'",'name="asin"',"name='asin'"):
        cursor=0
        while True:
            position=lower.find(marker,cursor)
            if position<0:
                break
            start=lower.rfind('<input',0,position)
            end=lower.find('>',position)
            if start>=0 and end>=0:
                tag=text[start:end+1]
                value=re.search(r'''\bvalue\s*=\s*(["'])(.*?)\1''',tag,re.I|re.S)
                if value:
                    observed_asins.add(html.unescape(value.group(2)))
            cursor=position+len(marker)
    title=''
    title_position=max(lower.find('id="producttitle"'),lower.find("id='producttitle'"))
    if title_position>=0:
        content_start=lower.find('>',title_position)
        content_end=lower.find('</',content_start+1)
        if content_start>=0 and content_end>=0:
            title=' '.join(html.unescape(re.sub(r'<[^>]+>',' ',text[content_start+1:content_end])).split())
    if asin not in observed_asins or not title:
        return 'parse_failed',dict(reason='product_title_or_target_asin_not_verified',observed_asins=sorted(observed_asins))
    jsonld=[]
    cursor=0
    marker='application/ld+json'
    while True:
        position=lower.find(marker,cursor)
        if position<0:
            break
        content_start=lower.find('>',position)
        content_end=lower.find('</script',content_start+1)
        try:
            if content_start>=0 and content_end>=0:
                jsonld.append(json.loads(text[content_start+1:content_end]))
        except ValueError:
            pass
        cursor=position+len(marker)
    def has_movie(value):
        if isinstance(value,list):
            return any(has_movie(v) for v in value)
        if isinstance(value,dict):
            types=value.get('@type',[])
            if types=='Movie' or isinstance(types,list) and 'Movie' in types:
                return True
            return any(has_movie(v) for v in value.values() if isinstance(v,(dict,list)))
        return False
    movie=any(has_movie(v) for v in jsonld)
    return 'success',dict(title=title,classification='movie' if movie else 'pending',
                          classification_basis='jsonld.Movie' if movie else 'insufficient_work_type_evidence',jsonld=jsonld)


def snapshot(body,metadata):
    folder=ROOT/'data/snapshots'
    folder.mkdir(parents=True,exist_ok=True)
    digest=hashlib.sha256(body).hexdigest()
    path=folder/(digest+'.gz')
    if not path.exists():
        path.write_bytes(gzip.compress(body,compresslevel=1,mtime=0))
    record=folder/(str(uuid4())+'.json')
    record.write_text(json.dumps(dict(metadata,body_sha256=digest,snapshot_path=str(path)),ensure_ascii=False,indent=2),encoding='utf-8')
    return digest,path,record


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self,req,fp,code,msg,headers,newurl):
        # Keep the original redirect as evidence. No unchecked redirected requests.
        return None


def fetch(url):
    request=urllib.request.Request(url,headers={'User-Agent':AGENT,'Accept-Encoding':'identity'})
    opener=urllib.request.build_opener(NoRedirect)
    try:
        response=opener.open(request,timeout=30)
    except urllib.error.HTTPError as exc:
        response=exc
    with response:
        body=response.read(10*1024*1024+1)
        if len(body)>10*1024*1024:
            raise ValueError('response_size_limit')
        return response.code,body,response.url,dict(response.headers)


def policy():
    url='https://www.amazon.com/robots.txt'
    now=datetime.now(timezone.utc).isoformat()
    try:
        code,body,final,headers=fetch(url)
        digest,path,evidence=snapshot(body,dict(url=url,final_url=final,http_status=code,fetched_at=now,source_type='robots',headers=headers))
        robot=urllib.robotparser.RobotFileParser(url)
        if code==200:
            robot.parse(body.decode('utf-8',errors='replace').splitlines())
        elif code==404:
            robot.parse([])
            robot.allow_all=True
        else:
            return None,dict(reason=f'robots_unavailable_http_{code}',evidence=str(evidence),sha256=digest,path=str(path))
        return robot,dict(evidence=str(evidence),sha256=digest,path=str(path))
    except Exception as exc:
        body=json.dumps(dict(url=url,error=str(exc),fetched_at=now)).encode()
        digest,path,evidence=snapshot(body,dict(source_type='robots_failure'))
        return None,dict(reason='robots_fetch_failed',evidence=str(evidence),sha256=digest,path=str(path))


def crawl(limit=10,delay=3,asins=None,database='etl'):
    import psycopg
    from psycopg.types.json import Jsonb
    if limit<1 or delay<3:
        raise ValueError('limit >= 1 and delay >= 3 required')
    run_id=uuid4()
    with psycopg.connect(dsn(database),autocommit=True) as conn:
        if not conn.execute('SELECT pg_try_advisory_lock(234156891)').fetchone()[0]:
            raise RuntimeError('Another product collector is running')
        conn.execute("INSERT INTO etl_run(run_id,job_name,rule_version,status) VALUES (%s,'crawl_products','crawl-v1','running')",(run_id,))
        try:
            # The exclusive worker lock makes any prior fetching row recoverable.
            conn.execute("UPDATE crawl_manifest SET status='pending',reason='recovered_interrupted_worker' WHERE status='fetching'")
            if asins:
                queue=conn.execute("""SELECT asin,original_url FROM crawl_manifest
                    WHERE status='pending' AND asin::text=ANY(%s) ORDER BY array_position(%s,asin::text) LIMIT %s""",
                    (asins,asins,limit)).fetchall()
            else:
                queue=conn.execute("SELECT asin,original_url FROM crawl_manifest WHERE status='pending' ORDER BY asin LIMIT %s",(limit,)).fetchall()
            if not queue:
                raise ValueError('No pending products; complete the full-source manifest first')
            robot,proof=policy()
            crawl_delay=robot.crawl_delay(AGENT) if robot else None
            interval=max(delay,crawl_delay or 0)
            for asin,url in queue:
                if robot is None or not robot.can_fetch(AGENT,url):
                    conn.execute("UPDATE crawl_manifest SET status='not_crawled',reason=%s,updated_at=now() WHERE asin=%s",
                                 (json.dumps(dict(proof,reason=proof.get('reason','robots_disallowed'))),asin))
                    print(json.dumps(dict(asin=asin,status='not_crawled',reason=proof.get('reason','robots_disallowed'))),flush=True)
                    continue
                conn.execute("UPDATE crawl_manifest SET status='fetching',updated_at=now() WHERE asin=%s",(asin,))
                attempts=conn.execute('SELECT coalesce(max(attempt_no),0) FROM crawl_attempt WHERE asin=%s',(asin,)).fetchone()[0]
                if attempts>=3:
                    conn.execute("UPDATE crawl_manifest SET status='timeout',reason='retry_budget_exhausted',updated_at=now() WHERE asin=%s",(asin,))
                    continue
                for number in range(attempts+1,4):
                    time.sleep(interval)
                    attempt_id=uuid4()
                    fetched=datetime.now(timezone.utc).isoformat()
                    code,body,final,headers=None,b'',url,{}
                    try:
                        code,body,final,headers=fetch(url)
                        if code in (301,302,303,307,308):
                            status,detail='parse_failed',dict(reason='redirect_requires_review',location=headers.get('Location'))
                        else:
                            status,detail=inspect_page(body,asin,code)
                    except (TimeoutError,urllib.error.URLError,OSError) as exc:
                        status,detail='timeout',dict(reason=str(exc))
                        body=json.dumps(detail).encode()
                    except ValueError as exc:
                        status,detail='parse_failed',dict(reason=str(exc))
                        body=json.dumps(detail).encode()
                    digest,path,evidence=snapshot(body,dict(asin=asin,url=url,final_url=final,http_status=code,
                        headers=headers,fetched_at=fetched,detail=detail,robots=proof))
                    with conn.transaction():
                        sid=attempt_id
                        conn.execute('''INSERT INTO source_record
                            (source_record_id,source_type,locator,raw_hash,acquired_at,snapshot_path)
                            VALUES (%s,'product_page',%s,%s,%s,%s)''',
                            (sid,Jsonb(dict(url=url,final_url=final,evidence_path=str(evidence),headers=headers)),digest,fetched,str(path)))
                        conn.execute('''INSERT INTO crawl_attempt(attempt_id,asin,attempt_no,source_record_id,original_url,final_url,status,http_status,requested_at,reason,redirect_chain)
                            VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)''',
                            (attempt_id,asin,number,sid,url,final,status,code,fetched,detail.get('reason'),
                             Jsonb([dict(url=url,status=code,location=headers.get('Location'))] if code in (301,302,303,307,308) else [])))
                        conn.execute('''UPDATE crawl_manifest SET status=%s,reason=%s,final_url=%s,http_status=%s,
                            attempts=%s,fetched_at=%s,snapshot_path=%s,content_hash=%s,crawl_mode='live',updated_at=now()
                            WHERE asin=%s''',(status,detail.get('reason'),final,code,number,fetched,str(path),digest,asin))
                        if status=='success':
                            conn.execute('UPDATE product_edition SET title_raw=%s,classification=%s,classification_evidence=%s WHERE product_id=%s',
                                (detail['title'],detail['classification'],Jsonb(dict(source_record_id=str(sid),extraction=detail,rule_version='page-v1')),asin))
                    print(json.dumps(dict(asin=asin,status=status,http_status=code)),flush=True)
                    if status!='timeout':
                        break  # Never retry verification/access restrictions.
                    interval=max(interval,2**number)
                if status=='access_denied':
                    break  # Pause this run; leave the rest pending instead of hammering the host.
            conn.execute("UPDATE etl_run SET status='success',finished_at=now() WHERE run_id=%s",(run_id,))
        except BaseException:
            conn.execute("UPDATE etl_run SET status='failed',finished_at=now() WHERE run_id=%s",(run_id,))
            raise


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--limit',type=int,default=10)
    parser.add_argument('--delay',type=float,default=3)
    parser.add_argument('--asin-file',help='UTF-8 file with one pilot ASIN per line')
    parser.add_argument('--database',default='etl')
    args=parser.parse_args()
    selected=None
    if args.asin_file:
        selected=[line.strip() for line in Path(args.asin_file).read_text(encoding='utf-8').splitlines()
                  if line.strip() and not line.lstrip().startswith('#')]
    crawl(args.limit,args.delay,selected,args.database)
