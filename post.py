"""알까기 택틱스 자동 게시 프로그램

queue.csv 에서 status 가 ready 이고 게시 시간이 지난 줄만 골라
인스타그램 릴스 또는 쓰레드에 올리고, 결과를 queue.csv 에 다시 적습니다.

실행 방법
  python post.py            게시 (GitHub Actions 가 30분마다 실행)
  python post.py check      열쇠가 제대로 작동하는지만 확인 (아무것도 올리지 않음)
  python post.py refresh    열쇠 갱신 (매주 실행, 새 열쇠를 GitHub 비밀 저장소에 다시 저장)
"""
import csv
import os
import re
import subprocess
import sys
import time
from datetime import datetime, timedelta, timezone
from urllib.parse import quote

import requests

KST = timezone(timedelta(hours=9))
# 통합 로그인(Unified Login) 방식: 만료 없는 시스템 사용자 열쇠를 쓰고 graph.facebook.com 으로 접속합니다.
IG_HOST = 'https://graph.facebook.com/v26.0'
IG_USER_ID = os.environ.get('IG_USER_ID') or '17841431535971796'  # @alkkagitactics (비밀 아님)
TH_HOST = 'https://graph.threads.com/v1.0'
QUEUE = 'queue.csv'
FIELDS = ['id', 'publish_at_kst', 'platform', 'kind', 'video', 'text', 'topic_tag', 'status', 'result']
MAX_POSTS_PER_RUN = 3  # 실수로 많이 쌓여도 한 번에 너무 많이 올라가지 않게


def log(*a):
    print(datetime.now(KST).strftime('[%m-%d %H:%M:%S]'), *a, flush=True)


def token(name):
    v = os.environ.get(name, '').strip()
    if not v:
        raise SystemExit(f'비밀 저장소에 {name} 가 없습니다.')
    return v


def redact(text):
    """공개 기록(로그, queue.csv)에 열쇠가 남지 않게 지웁니다."""
    text = str(text)
    for name in ('IG_TOKEN', 'THREADS_TOKEN', 'GH_TOKEN'):
        v = os.environ.get(name, '').strip()
        if v:
            text = text.replace(v, '***').replace(quote(v, safe=''), '***')
    return re.sub(r'(access_token=)[^&\s\'")]+', r'\1***', text)


def api(method, url, **params):
    try:
        r = requests.request(method, url, params=params if method == 'GET' else None,
                             data=params if method != 'GET' else None, timeout=60)
    except requests.RequestException as e:
        raise RuntimeError(f'서버 연결 실패: {redact(e)[:200]}') from None
    try:
        body = r.json()
    except ValueError:
        body = {'raw': r.text[:300]}
    if r.status_code >= 400 or 'error' in body:
        err = body.get('error', body)
        msg = err.get('message', str(err)) if isinstance(err, dict) else str(err)
        raise RuntimeError(redact(f'{r.status_code} {msg}'))
    return body


# ---------- 영상 주소 (GitHub Pages) ----------
def video_url(path):
    repo = os.environ.get('GITHUB_REPOSITORY', 'hyeok1608/alkkagi-promo')
    owner, name = repo.split('/')
    return f'https://{owner.lower()}.github.io/{name}/{path.lstrip("/")}'


def url_ready(url):
    try:
        r = requests.head(url, timeout=30, allow_redirects=True)
        return r.status_code == 200
    except requests.RequestException:
        return False


# ---------- 인스타그램 ----------
def ig_me():
    return api('GET', f'{IG_HOST}/{IG_USER_ID}', fields='id,username', access_token=token('IG_TOKEN'))


def ig_post_reel(item):
    tk = token('IG_TOKEN')
    uid = IG_USER_ID
    c = api('POST', f'{IG_HOST}/{uid}/media', media_type='REELS', video_url=video_url(item['video']),
            caption=item['text'], share_to_feed='true', access_token=tk)
    cid = c['id']
    log('  인스타그램 컨테이너', cid, '처리 대기')
    for _ in range(40):  # 최대 약 10분
        time.sleep(15)
        s = api('GET', f'{IG_HOST}/{cid}', fields='status_code,status', access_token=tk)
        code = s.get('status_code')
        if code == 'FINISHED':
            break
        if code in ('ERROR', 'EXPIRED'):
            raise RuntimeError(f'인스타그램 영상 처리 실패: {s.get("status", code)}')
    else:
        raise RuntimeError('인스타그램 영상 처리가 10분 안에 끝나지 않았습니다')
    p = api('POST', f'{IG_HOST}/{uid}/media_publish', creation_id=cid, access_token=tk)
    return p['id']


# ---------- 쓰레드 ----------
def th_me():
    return api('GET', f'{TH_HOST}/me', fields='id,username', access_token=token('THREADS_TOKEN'))


def th_post(item):
    tk = token('THREADS_TOKEN')
    uid = th_me()['id']
    params = {'access_token': tk}
    if item['text']:
        params['text'] = item['text']
    if item.get('topic_tag'):
        params['topic_tag'] = item['topic_tag'].lstrip('#')
    if item['kind'] == 'video':
        params.update(media_type='VIDEO', video_url=video_url(item['video']))
    else:
        if not item['text']:
            raise RuntimeError('쓰레드 글 내용(text)이 비어 있습니다')
        if len(item['text'].encode('utf-8')) > 1500 or len(item['text']) > 500:
            raise RuntimeError('쓰레드 글은 500자까지입니다')
        params['media_type'] = 'TEXT'
    c = api('POST', f'{TH_HOST}/{uid}/threads', **params)
    cid = c['id']
    log('  쓰레드 컨테이너', cid, '처리 대기')
    for _ in range(40):
        time.sleep(15 if item['kind'] == 'video' else 5)
        s = api('GET', f'{TH_HOST}/{cid}', fields='status,error_message', access_token=tk)
        st = s.get('status')
        if st == 'FINISHED':
            break
        if st in ('ERROR', 'EXPIRED'):
            raise RuntimeError(f'쓰레드 처리 실패: {s.get("error_message", st)}')
        if item['kind'] != 'video' and st is None:
            break
    p = api('POST', f'{TH_HOST}/{uid}/threads_publish', creation_id=cid, access_token=tk)
    return p['id']


# ---------- 게시 목록 ----------
def load():
    with open(QUEUE, encoding='utf-8-sig', newline='') as f:
        rows = list(csv.DictReader(f))
    for r in rows:
        for k in FIELDS:
            r[k] = (r.get(k) or '').strip() if k != 'text' else (r.get(k) or '').strip('\n ')
    return rows


def save(rows):
    with open(QUEUE, 'w', encoding='utf-8-sig', newline='') as f:
        w = csv.DictWriter(f, fieldnames=FIELDS, extrasaction='ignore')
        w.writeheader(); w.writerows(rows)


def commit(msg):
    """결과를 바로 저장소에 기록해서, 다음 실행 때 같은 글을 두 번 올리지 않게 합니다."""
    if not os.environ.get('GITHUB_ACTIONS'):
        return
    subprocess.run(['git', 'add', QUEUE], check=True)
    if subprocess.run(['git', 'diff', '--cached', '--quiet']).returncode == 0:
        return
    subprocess.run(['git', 'commit', '-m', msg], check=True)
    for _ in range(3):
        if subprocess.run(['git', 'push']).returncode == 0:
            return
        subprocess.run(['git', 'pull', '--rebase'], check=False)
    raise RuntimeError('게시 결과를 저장소에 기록하지 못했습니다')


def parse_time(s):
    for fmt in ('%Y-%m-%d %H:%M', '%Y-%m-%d %H:%M:%S', '%Y/%m/%d %H:%M', '%Y. %m. %d %H:%M'):
        try:
            return datetime.strptime(s, fmt).replace(tzinfo=KST)
        except ValueError:
            pass
    raise ValueError(f'게시 시간 형식이 틀렸습니다: "{s}" (예: 2026-12-07 19:00)')


def run_posts():
    rows = load()
    now = datetime.now(KST)
    due = []
    for r in rows:
        if r['status'].lower() != 'ready':
            continue
        try:
            if parse_time(r['publish_at_kst']) <= now:
                due.append(r)
        except ValueError as e:
            r['status'] = 'failed'; r['result'] = str(e)
    due.sort(key=lambda r: parse_time(r['publish_at_kst']))
    if not due:
        log('지금 올릴 글이 없습니다.')
        save(rows); commit('게시 목록 점검')
        return 0
    failures = 0
    for r in due[:MAX_POSTS_PER_RUN]:
        log(f"게시 시작: {r['id']} ({r['platform']} {r['kind']})")
        try:
            if r['kind'] in ('reel', 'video'):
                if not r['video'] or not os.path.exists(r['video']):
                    raise RuntimeError(f"영상 파일이 저장소에 없습니다: {r['video']}")
                if not url_ready(video_url(r['video'])):
                    log('  영상 주소가 아직 준비되지 않아 다음 실행 때 다시 시도합니다:', video_url(r['video']))
                    continue
            if r['platform'] == 'instagram':
                if r['kind'] != 'reel':
                    raise RuntimeError('인스타그램은 kind 를 reel 로 적어 주세요')
                pid = ig_post_reel(r)
            elif r['platform'] == 'threads':
                if r['kind'] not in ('text', 'video'):
                    raise RuntimeError('쓰레드는 kind 를 text 또는 video 로 적어 주세요')
                pid = th_post(r)
            else:
                raise RuntimeError('platform 은 instagram 또는 threads 로 적어 주세요')
            r['status'] = 'posted'
            r['result'] = f"{datetime.now(KST):%Y-%m-%d %H:%M} 게시 완료 (id {pid})"
            log('  완료', pid)
        except Exception as e:  # 하나가 실패해도 나머지는 계속 진행
            failures += 1
            r['status'] = 'failed'
            r['result'] = f"{datetime.now(KST):%Y-%m-%d %H:%M} 실패: {redact(e)}"[:400]
            log('  실패:', redact(e))
        save(rows)
        commit(f"게시 결과: {r['id']} {r['status']}")
    return 1 if failures else 0


def run_check():
    ok = True
    for name, fn in (('인스타그램', ig_me), ('쓰레드', th_me)):
        try:
            me = fn()
            log(f'{name} 연결 성공: @{me.get("username")}')
        except BaseException as e:
            ok = False
            log(f'{name} 연결 실패: {redact(e)}')
    rows = load()
    log(f'게시 목록 {len(rows)}줄, 대기 중(ready) {sum(r["status"] == "ready" for r in rows)}줄')
    return 0 if ok else 1


def run_refresh():
    """쓰레드 열쇠는 60일 뒤 만료되므로 매주 새로 받아 비밀 저장소에 다시 저장합니다.
    인스타그램 열쇠는 만료되지 않아 갱신하지 않습니다."""
    results = []
    jobs = [
        ('THREADS_TOKEN', 'https://graph.threads.com/refresh_access_token', 'th_refresh_token'),
    ]
    for name, url, grant in jobs:
        try:
            body = api('GET', url, grant_type=grant, access_token=token(name))
            new = body['access_token']
            days = int(body.get('expires_in', 0)) // 86400
            if not os.environ.get('GH_TOKEN'):
                raise RuntimeError('비밀 저장소에 SECRETS_PAT 가 없어 새 열쇠를 저장하지 못했습니다')
            # 새 열쇠는 명령줄이 아니라 표준 입력으로 넘깁니다 (오류 문구에 찍히지 않게)
            p = subprocess.run(['gh', 'secret', 'set', name, '--repo', os.environ.get('GITHUB_REPOSITORY', '')],
                               input=new, text=True, capture_output=True)
            if p.returncode:
                raise RuntimeError('GitHub 비밀 저장소 저장 실패: ' + p.stderr.replace(new, '***')[:200])
            log(f'{name} 갱신 완료 (앞으로 약 {days}일 유효)')
            results.append(True)
        except BaseException as e:
            log(f'{name} 갱신 실패: {redact(e)}')
            results.append(False)
    return 0 if all(results) else 1


if __name__ == '__main__':
    mode = sys.argv[1] if len(sys.argv) > 1 else 'post'
    sys.exit({'post': run_posts, 'check': run_check, 'refresh': run_refresh}[mode]())
