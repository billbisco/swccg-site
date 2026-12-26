"""One-shot source projection: local CrowdSec aggregate and existing Play JDBC owner."""
import argparse
import json
from pathlib import Path
import subprocess
import time
import os
import tempfile
import sqlite3
import re

DAY=86400


def command(args, timeout, stdin=None):
    r=subprocess.run(args,input=stdin,text=True,capture_output=True,timeout=timeout,check=True)
    if len(r.stdout)>256*1024: raise ValueError('output too large')
    return json.loads(r.stdout)


def bouncer_interval(payload):
    d=json.loads(payload); rows=d['metrics']
    if len(rows)!=1:raise ValueError('unexpected interval shape')
    row=rows[0]; end=row['meta']['utc_now_timestamp']; seconds=row['meta']['window_size_seconds']
    if type(end) is not int or type(seconds) is not int or not 0<seconds<=1800:raise ValueError('invalid interval')
    sums={};seen=set()
    for item in row['items']:
        labels=item['labels']; origin=labels.get('origin'); iptype=labels.get('ip_type'); name=item['name'];unit=item['unit'];v=item['value']
        if iptype not in ('ipv4','ipv6') or type(v) is not int or v<0:raise ValueError('invalid aggregate row')
        mapping={'CAPI':'community','crowdsec':'local'}
        if origin in mapping and (name,unit) in (('active_decisions','ip'),('dropped','packet'),('dropped','byte')):
            key=mapping[origin]+{'ip':'_active','packet':'_dropped_packets','byte':'_dropped_bytes'}[unit]
        elif origin is None and (name,unit)==('processed','packet'):key='processed_packets'
        else:continue
        if (key,iptype) in seen:raise ValueError('duplicate aggregate row')
        seen.add((key,iptype));sums[key]=sums.get(key,0)+v
    if not sums:raise ValueError('no known counters')
    return end,seconds,sums


def security(db='/var/lib/crowdsec/data/crowdsec.db'):
    # CrowdSec's already-persisted remediation component intervals, not raw decisions.
    with sqlite3.connect('file:'+str(db)+'?mode=ro',uri=True,timeout=3) as conn:
        conn.execute('PRAGMA query_only=ON')
        raw=[r[0] for r in conn.execute("SELECT payload FROM metrics WHERE generated_type='RC' AND generated_by='cs-firewall-bouncer-gemp' ORDER BY id DESC LIMIT 100")]
    if not raw:raise ValueError('no aggregate receipts')
    rows=[bouncer_interval(x) for x in raw if len(x)<65536]
    if not rows:raise ValueError('no valid aggregate receipts')
    end,seconds,latest=rows[0]; now=int(time.time())
    if not 0<=now-end<=3600:raise ValueError('stale interval')
    result=dict(latest);result['interval_seconds']=seconds
    total={key:0 for key in ('community_dropped_packets','local_dropped_packets','processed_packets')}; coverage=0; boundary=end
    for e,s,metrics in rows:
        if e>boundary or e-s<end-86400:continue
        if any(key not in metrics for key in total):continue
        for key in total:total[key]+=metrics[key]
        coverage+=s;boundary=e-s
    result.update({'daily_'+k:v for k,v in total.items()});result['daily_coverage_seconds']=coverage
    return {'observed_at':end,'metrics':result}


def player(source):
    shell='d=$(mktemp -d); trap \'rm -f "$d/PlayAggregate.java"; rmdir "$d"\' EXIT; cat > "$d/PlayAggregate.java"; java -Xmx32m -XX:MaxMetaspaceSize=96m -XX:ActiveProcessorCount=1 -cp /opt/gemp-swccg/src/gemp-swccg-async/target/web.jar "$d/PlayAggregate.java"'
    return command(['docker','exec','-i','gemp_swccg_app_1','sh','-c',shell],30,source.read_text(encoding='utf-8'))


def parse_wiki_accounts(rows,day):
    """Counts of accounts per UTC day; names never leave the wiki's own query."""
    counts={}
    for row in rows:
        if set(row)!={'d','n'} or not re.fullmatch(r'\d{8}',row['d']) or not re.fullmatch(r'\d{1,9}',str(row['n'])):raise ValueError('unknown wiki count')
        counts[row['d']]=int(row['n'])
    name=lambda t:time.strftime('%Y%m%d',time.gmtime(t))
    return {'day':day,'today':counts.get(name(day),0),'yesterday':counts.get(name(day-DAY),0)}


def wiki_accounts(now):
    day=now//DAY*DAY
    query="SELECT LEFT(user_registration,8) AS d, COUNT(*) AS n FROM user WHERE user_registration>='%s' GROUP BY d;"%time.strftime('%Y%m%d000000',time.gmtime(day-DAY))
    return parse_wiki_accounts(command(['docker','exec','-i','-u','www-data','swccg_wiki','php','maintenance/run.php','sql','--json'],20,query),day)


def usable(old,now):
    """A result is kept for half an hour, but never into the next UTC day, or its day would be mixed up."""
    return isinstance(old,dict) and type(old.get('observed_at')) is int and 0<=now-old['observed_at']<1800 and old['observed_at']//DAY==now//DAY


def parse_play_status(text):
    if len(text)>8192:raise ValueError('status response budget')
    active=re.search(r'Active players:</b>&nbsp;&nbsp;(\d+) \(in last 24 hours\),&nbsp;&nbsp;(\d+) \(in last week\),&nbsp;&nbsp;(\d+) \(all time\)',text)
    games=re.search(r'Games played:</b>&nbsp;&nbsp;(\d+) \(in last 24 hours\),&nbsp;&nbsp;(\d+) \(in last week\),&nbsp;&nbsp;(\d+) \(all time\)',text)
    live=re.search(r'Tables count: (\d+)&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;Players in hall count: (\d+)',text)
    if not active or not games or not live:raise ValueError('unknown status contract')
    return dict(zip(('active_1d','active_7d','active_all','played_1d','played_7d','played_all','tables','hall'),map(int,(*active.groups(),*games.groups(),*live.groups()))))


def player_status():
    r=subprocess.run(['docker','exec','gemp_swccg_app_1','curl','-fsS','--max-time','5','http://127.0.0.1/gemp-swccg-server/'],capture_output=True,text=True,timeout=10,check=True)
    return {'observed_at':int(time.time()),'metrics':parse_play_status(r.stdout)}


RESPONSE_DIR='/var/lib/swccg-surface-downcheck'
RESPONSE_SITES=('site','wiki','play','forum')


def response(folder,now):
    """How long each site took to answer, as written by swccg-surface-downcheck every 2 minutes. No request is made here."""
    result={}
    for name in RESPONSE_SITES:
        try:row=json.loads((Path(folder)/(name+'.time')).read_text(encoding='ascii')[:200])
        except (OSError,ValueError):continue
        if not isinstance(row,dict) or set(row)!={'at','ms','ok'} or any(type(v) is not int or v<0 for v in row.values()):continue
        if row['ok']>1 or not 0<=now-row['at']<=600:continue
        result[name]=row
    if not result:raise ValueError('no recent response times')
    return {'observed_at':max(r['at'] for r in result.values()),'sites':result}


def main():
    p=argparse.ArgumentParser();p.add_argument('--output',type=Path,required=True);p.add_argument('--java-source',type=Path,required=True);p.add_argument('--response-dir',type=Path,default=Path(RESPONSE_DIR));args=p.parse_args()
    try: old=json.loads(args.output.read_text(encoding='utf-8'))
    except (OSError,ValueError):old={}
    now=int(time.time()); result={'schema':1,'security':None,'player':None,'player_status':None,'wiki':None,'response':None}
    try:result['security']=security()
    except (OSError,ValueError,KeyError,TypeError,sqlite3.Error,subprocess.SubprocessError):pass
    oldplayer=old.get('player')
    if usable(oldplayer,now):result['player']=oldplayer
    else:
        try:result['player']=player(args.java_source)
        except (OSError,ValueError,KeyError,TypeError,subprocess.SubprocessError):pass
    if usable(old.get('wiki'),now):result['wiki']=old['wiki']
    else:
        try:result['wiki']={'observed_at':now,**wiki_accounts(now)}
        except (OSError,ValueError,KeyError,TypeError,subprocess.SubprocessError):pass
    try:result['player_status']=player_status()
    except (OSError,ValueError,KeyError,TypeError,subprocess.SubprocessError):pass
    try:result['response']=response(args.response_dir,int(time.time()))
    except (OSError,ValueError):pass
    with tempfile.NamedTemporaryFile(mode='w',dir=args.output.parent,delete=False,encoding='utf-8') as f:
        json.dump(result,f); f.flush(); os.fsync(f.fileno()); tmp=f.name
    os.chmod(tmp,0o600); os.replace(tmp,args.output)


if __name__=='__main__':main()
