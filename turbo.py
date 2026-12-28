#!/usr/bin/env python3
"""
faithBOT · the backlog on GitHub ("turbo").

Makes the FULL notes of every old morning word and Горница (from the church's Telegram) and every Кафедра of
Bishop Andrey and Pastor Olga (Gemini reads the YouTube video), exactly as faithBOT writes its own: the same
transcription, the same notes prompt (format, example, memory, library), the same analysis. faithBOT then saves
them quietly (Google Doc, members' PDF, library card, long-term memory). Nothing is sent to anyone.

Runs for up to ~5.5 hours, then the next run continues. Uses its own Gemini key (GEMINI_KEY), so faithBOT's
own daily quota stays for new sermons and the Pastor.
v41: also finds the recording of any church note without a transcript and transcribes it (timestamps), and at
night (Dubai 22:00–07:00) studies every message once for the Pastor. After 22 Nov 2026, 18:00 Dubai only these quiet jobs run.
Secrets: TG_API_ID, TG_API_HASH, TG_SESSION, FAITHBOT_URL, FAITHBOT_KEY, GEMINI_KEY
"""
import asyncio, glob, json, os, re, shutil, subprocess, sys, tempfile, time
from datetime import datetime, timezone, timedelta
import requests

URL = os.environ.get('FAITHBOT_URL', '').strip()
KEY = os.environ.get('FAITHBOT_KEY', '').strip()
BACK = {}  # v70: the quiet backlog's state (pending/back.json); 'on' while an old recording is being made
KEYS = [k for k in [os.environ.get(n, '').strip() for n in ('GEMINI_KEY', 'GEMINI_KEY2', 'GEMINI_KEY3', 'GEMINI_KEY4')] if k]
GKEY = KEYS[0] if KEYS else ''
STARTED = time.time()
LIMIT_MIN = float(os.environ.get('TURBO_MINUTES', '330'))
CHUNK = 30 * 60                 # v46: transcription parts of 30 minutes (half the requests)
GAPI = 'https://generativelanguage.googleapis.com'
WRITE_MODELS = ['gemini-3.7-flash', 'gemini-3.6-flash', 'gemini-3.5-flash']  # v48: full Flash, each with its own daily allowance; never the models NewsBOT and SportsBOT use (flash-latest, 3.8), so their morning digests always have quota
#  # v47: the notes and the Russian edition only on Flash (complete, never the lighter model)
FAST_MODELS = ['gemini-3.5-flash-lite', 'gemini-3.1-flash-lite', 'gemini-3.6-flash']  # v48: not the digests' models
TR_MODELS = ['gemini-3.5-flash-lite', 'gemini-3.1-flash-lite', 'gemini-3.5-flash']  # v48: not flash-lite-latest / flash-latest (the digests' models)
#  # v46: transcription on Flash-Lite (its own, larger daily allowance); Flash kept for the notes
TMP = tempfile.mkdtemp(prefix='turbo-')
SPENT = set()                   # models whose daily quota is used up (or that keep timing out) in this run
SLOW = {}                       # timeouts per model
YT_SPENT = False                # Gemini's daily YouTube allowance is used up


def log(*a):
    print(time.strftime('%H:%M:%S'), *a, flush=True)


def left_min():
    return LIMIT_MIN - (time.time() - STARTED) / 60


ONCE = ('turbo_done', 'turbo_med', 'turbo_meta', 'turbo_fix')  # v52: these make files: sent once (a slow answer is not a failure: never twice)


def bot(a, timeout=360, **body):
    body['a'] = a
    once = a in ONCE
    for attempt in range(1 if once else 4):
        try:
            r = requests.post(URL, params={'helper': '1', 'k': KEY}, data=json.dumps(body), timeout=600 if once else timeout,
                              headers={'Content-Type': 'text/plain;charset=utf-8'})
            try:
                return r.json()
            except Exception:
                txt = re.sub(r'<[^>]+>', ' ', r.text or '')
                txt = re.sub(r'\s+', ' ', txt).strip()
                log('faithBOT answered %s to %s, not JSON: %s' % (r.status_code, a, txt[:400]))  # what went wrong, in its own words
                raise
        except Exception as e:
            log('faithBOT not reachable (%s)%s' % (str(e)[:80], '' if once else ', retrying'))
            if not once:
                time.sleep(10 * (attempt + 1))
    return {}


class Daily(Exception):
    pass


def gemini(models, parts, max_tokens=32768, as_json=False):
    """One answer from the first model that has quota; waits on per-minute limits, skips models out of daily quota."""
    global YT_SPENT
    last = ''
    for model in [m for m in models if m not in SPENT]:
        for attempt in range(6):
            body = {'contents': [{'role': 'user', 'parts': parts}],
                    'generationConfig': {'maxOutputTokens': max_tokens, 'temperature': 0.3}}
            if as_json:
                body['generationConfig']['responseMimeType'] = 'application/json'
            if any('file_data' in p and 'youtube' in p['file_data'].get('file_uri', '') for p in parts):
                body['generationConfig']['mediaResolution'] = 'MEDIA_RESOLUTION_LOW'
            try:
                r = requests.post('%s/v1beta/models/%s:generateContent?key=%s' % (GAPI, model, GKEY), json=body, timeout=300)
            except Exception as e:
                last = str(e)[:120]
                SLOW[model] = SLOW.get(model, 0) + 1
                if SLOW[model] >= 1:  # v52: one hang (5 minutes) is enough: the next model for the rest of this run
                    SPENT.add(model)
                    break
                time.sleep(20)
                continue
            if r.status_code == 200:
                j = r.json()
                cand = (j.get('candidates') or [{}])[0]
                text = ''.join(p.get('text', '') for p in (cand.get('content') or {}).get('parts', []) if 'text' in p)
                if text.strip():
                    note_call()  # v55: counted against today's allowance
                    return text, model
                last = 'empty answer (%s)' % cand.get('finishReason', '?')
                break
            last = '%s %s' % (r.status_code, re.sub(r'\s+', ' ', r.text)[:200])  # on one line: the log shows Google's reason too
            if r.status_code == 429:
                if re.search(r'PerDay|per day|daily', r.text, re.I):
                    if re.search(r'video|youtube', r.text, re.I):
                        YT_SPENT = True
                        raise Daily('YouTube allowance for today used up')
                    SPENT.add(model)
                    break
                time.sleep(45)
                continue
            if r.status_code in (500, 502, 503, 504):  # v52: overloaded: two short waits (20 s, 40 s), then the next model (never half an hour on one)
                if attempt >= 2:
                    break
                time.sleep(20 * (attempt + 1))
                continue
            if r.status_code == 404:
                SPENT.add(model)
            break
    if all(m in SPENT for m in models):
        if next_key():  # v45: another Google account's free quota
            return gemini(models, parts, max_tokens, as_json)
        if not BACK.get('on'):
            quota_save(spent=True)  # v55: how much a day holds, learned from today
        raise Daily('Gemini daily quota used up (%s)' % last)
    raise RuntimeError('Gemini: ' + last)


def next_key():
    """The next Gemini key (another account's daily quota); False when there is none left."""
    global GKEY
    if BACK.get('on'):  # v70: an old recording never touches the next key: that one is the church's new messages'
        return False
    i = KEYS.index(GKEY) if GKEY in KEYS else -1
    if i + 1 >= len(KEYS):
        return False
    GKEY = KEYS[i + 1]
    SPENT.clear()
    SLOW.clear()
    log('🔑 Gemini key %d of %d (the previous one used its free daily quota)' % (i + 2, len(KEYS)))
    return True


def upload(path, mime):
    """A file into Gemini (resumable upload); waits until it is ready."""
    size = os.path.getsize(path)
    r = requests.post('%s/upload/v1beta/files?key=%s' % (GAPI, GKEY), timeout=120, json={'file': {'display_name': os.path.basename(path)}},
                      headers={'X-Goog-Upload-Protocol': 'resumable', 'X-Goog-Upload-Command': 'start',
                               'X-Goog-Upload-Header-Content-Length': str(size), 'X-Goog-Upload-Header-Content-Type': mime})
    up = r.headers.get('x-goog-upload-url')
    if not up:
        raise RuntimeError('upload refused: %s' % r.text[:200])
    with open(path, 'rb') as f:
        r = requests.post(up, data=f, timeout=900, headers={'X-Goog-Upload-Offset': '0', 'X-Goog-Upload-Command': 'upload, finalize'})
    info = r.json().get('file', {})
    for _ in range(60):
        if info.get('state') == 'ACTIVE':
            return info
        time.sleep(5)
        info = requests.get('%s/v1beta/%s?key=%s' % (GAPI, info['name'], GKEY), timeout=60).json()
    raise RuntimeError('file not ready')


def forget(info):
    try:
        requests.delete('%s/v1beta/%s?key=%s' % (GAPI, info['name'], GKEY), timeout=60)
    except Exception:
        pass


def clock(s):
    s = int(round(s))
    return '%d:%02d:%02d' % (s // 3600, s % 3600 // 60, s % 60) if s >= 3600 else '%d:%02d' % (s // 60, s % 60)


def shift(text, off):
    def f(m):
        a, b, c = m.group(1), m.group(2), m.group(3)
        s = (int(a) * 3600 + int(b) * 60 + int(c)) if c is not None else (int(a) * 60 + int(b))
        return '[' + clock(s + off) + ']'
    return re.sub(r'\[(\d{1,2}):(\d{2})(?::(\d{2}))?\]', f, text)


def duration(path):
    r = subprocess.run(['ffprobe', '-v', 'error', '-show_entries', 'format=duration', '-of', 'csv=p=0', path], capture_output=True, text=True)
    try:
        return float(r.stdout.strip())
    except Exception:
        return 0


def transcribe_audio(path, prompt):
    """Verbatim transcript of an audio file, in 15-minute parts, timestamps from the start."""
    total = duration(path)
    parts_dir = os.path.join(TMP, 'parts')
    shutil.rmtree(parts_dir, ignore_errors=True)
    os.makedirs(parts_dir)
    subprocess.run(['ffmpeg', '-nostdin', '-loglevel', 'error', '-i', path, '-f', 'segment', '-segment_time', str(CHUNK), '-c', 'copy', os.path.join(parts_dir, 'p%03d.mp3')], check=True)
    files = sorted(glob.glob(os.path.join(parts_dir, 'p*.mp3')))
    out = []
    for i, p in enumerate(files):
        info = upload(p, 'audio/mpeg')
        try:
            q = prompt.replace('{PART}', str(i + 1)).replace('{PARTS}', str(len(files))).replace('{RANGE}', '')
            text, _ = gemini(TR_MODELS, [{'text': q}, {'file_data': {'file_uri': info['uri'], 'mime_type': 'audio/mpeg'}}], max_tokens=60000)
        finally:
            forget(info)
        text = text.replace('[[END]]', '').strip()
        if text:
            out.append(shift(text, i * CHUNK))
    return '\n\n'.join(out), total


def transcribe_youtube(vid, length, prompt):
    """Verbatim transcript of a YouTube video, read by Gemini in 15-minute windows (sound first, low picture)."""
    total = length or 0
    out, pos, n = [], 0, 0
    parts = max(1, -(-int(total) // CHUNK)) if total else 0
    while True:
        end = pos + CHUNK
        q = prompt.replace('{PART}', str(n + 1)).replace('{PARTS}', str(parts or '?')).replace('{RANGE}', ', covering %s–%s of the recording' % (clock(pos), clock(end)))
        media = {'file_data': {'file_uri': 'https://www.youtube.com/watch?v=' + vid}, 'video_metadata': {'start_offset': '%ds' % max(0, pos - 5), 'end_offset': '%ds' % end, 'fps': 0.2}}
        try:
            text, _ = gemini(TR_MODELS, [{'text': q}, media], max_tokens=60000)
        except RuntimeError as e:
            if n and '400' in str(e):
                break  # past the end of a video of unknown length
            raise
        ended = '[[END]]' in text and len(text.replace('[[END]]', '').strip()) < 40
        if not ended:
            body = text.replace('[[END]]', '').strip()
            m = re.search(r'\[(\d{1,2}):(\d{2})(?::(\d{2}))?\]', body)
            first = (int(m[1]) * 3600 + int(m[2]) * 60 + int(m[3])) if m and m[3] else (int(m[1]) * 60 + int(m[2])) if m else 0
            # Gemini often gives the video's own times for a window: then they are already right
            out.append(body if pos and first >= pos - 90 else shift(body, max(0, pos - 5)))
        if ended:
            break  # the video was over before this window: not counted in its length
        n += 1
        pos = end
        if (total and pos >= total) or pos >= 4 * 3600:
            break
    text = '\n\n'.join(out)
    if total:
        return text, total
    at = [int(h or 0) * 3600 + int(m) * 60 + int(x) for h, m, x in re.findall(r'\[(?:(\d{1,2}):)?(\d{1,2}):(\d{2})\]', text)]
    return text, max((n - 1) * CHUNK, min(max(at) + 120, pos)) if at else pos  # YouTube hid the length: the last time heard (a paragraph is up to 2 minutes), so a Short is not taken for half an hour


HAVE = set()  # what this run already has (the same set the loops use)
MEMO = os.path.join('pending', 'memo.json')  # v45: kept between runs: what was finished, rewrites that keep failing


def memo():
    try:
        return json.load(open(MEMO, encoding='utf-8'))
    except Exception:
        return {'done': [], 'redofail': {}}


def memo_save(m):
    os.makedirs('pending', exist_ok=True)
    json.dump(m, open(MEMO, 'w', encoding='utf-8'), ensure_ascii=False)


# ---------------------------------------------------------------------- v55: the church's own messages first, every day
# Gemini's free allowance renews at midnight Pacific (08:00 UTC, 12:00 Dubai). The morning word comes before that, so the archive,
# the ministries and the films may use only part of each day's allowance: the rest is kept for the day's Кафедра, Горница and
# morning word. How much a day holds is learned from the days it ran out (it changes, so it is averaged).
QUOTA = {}
RESERVE = 0.35  # the share kept for the church's own new messages


def qday():
    return (datetime.now(timezone.utc) - timedelta(hours=8)).strftime('%Y-%m-%d')


def quota_load():
    q = memo().get('quota') or {}
    if q.get('day') != qday():
        q = {'day': qday(), 'used': 0, 'cap': q.get('cap', 0)}
    QUOTA.clear()
    QUOTA.update(q)


def quota_save(spent=False):
    if not QUOTA:
        return
    if spent and QUOTA.get('used'):
        cap = QUOTA.get('cap') or 0
        QUOTA['cap'] = int(round(cap * 0.5 + QUOTA['used'] * 0.5)) if cap else QUOTA['used']
    m = memo()
    m['quota'] = dict(QUOTA)
    memo_save(m)


def note_call():
    if BACK.get('on'):  # v70: counted on its own
        BACK['calls'] = BACK.get('calls', 0) + 1
        return
    if not QUOTA:
        return
    if QUOTA.get('day') != qday():  # the allowance renewed during this run
        QUOTA.update({'day': qday(), 'used': 0})
    QUOTA['used'] = QUOTA.get('used', 0) + 1
    if QUOTA['used'] % 5 == 0:
        quota_save()


def rest_ok():
    """v56: the archive is closed: nothing to hold back for (the church's new messages always run first anyway)."""
    return True
    cap, used = QUOTA.get('cap') or 0, QUOTA.get('used') or 0
    h = datetime.now(timezone.utc).hour
    if not cap or 6 <= h < 8:  # not learned yet, or the last two hours before it renews (the morning word is in by then)
        return True
    return used < cap * (1 - RESERVE)


REST_SAID = []


def rest_gate():
    if rest_ok():
        return True
    if not REST_SAID:
        REST_SAID.append(1)
        log('⏸ the rest waits: today\'s allowance is kept for the church\'s own Кафедра, Горница and morning word (%d of about %d used)' % (QUOTA.get('used', 0), QUOTA.get('cap', 0)))
    return False


def mark_done(meta):
    m = memo()
    for k in ['%s|%s' % (meta.get('kind'), meta.get('date'))] + (['rt:' + meta['rt']] if meta.get('rt') else []) + (['yt:' + meta['yt']] if meta.get('yt') else []):
        if k not in m['done']:
            m['done'].append(k)
        HAVE.add(k)
    if meta.get('kind') == 'youtube' and meta.get('yt'):  # when it was sent, and how many times
        y = m.setdefault('ytmade', {})
        y[meta['yt']] = [time.time(), y.get(meta['yt'], [0, 0])[1] + 1]
        m['ytmade'] = {k: x for k, x in y.items() if time.time() - x[0] < 30 * 86400}
    memo_save(m)


PEND = 'pending'  # transcripts whose notes could not be written yet (kept between runs by the workflow's cache)


def pend_key(meta):
    return re.sub(r'[^\w.-]+', '_', '%s_%s_%s' % (meta.get('kind', ''), meta.get('date', ''), meta.get('rt') or meta.get('yt') or (meta.get('speaker') or '')[:12]))


def save_pending(meta, transcript, total):
    os.makedirs(PEND, exist_ok=True)
    with open(os.path.join(PEND, pend_key(meta) + '.json'), 'w', encoding='utf-8') as f:
        json.dump({'meta': meta, 'transcript': transcript, 'total': total}, f, ensure_ascii=False)
    log('  💾 transcript kept: the notes will be written next time (no second transcription)')
    HAVE.add('%s|%s' % (meta.get('kind'), meta.get('date')))
    if meta.get('rt'):
        HAVE.add('rt:' + meta['rt'])


def is_fresh(m):
    """v55: one of the church's own new messages (Кафедра, Горница, morning word of the last weeks): always first."""
    try:
        return m.get('kind') in ('kafedra', 'gornitsa', 'morning') and (datetime.now() - datetime.strptime(m.get('date', ''), '%d.%m.%Y')).days <= FRESH_DAYS
    except Exception:
        return False


def run_pending(have, fresh_only=False):
    """v44: first the transcripts already made: only the notes are written (minutes, not hours).
    v55: the church's own new messages first (newest first); the archive's only while the day's reserve is untouched."""
    items = []
    for path in glob.glob(os.path.join(PEND, '*.json')):
        try:
            items.append((path, json.load(open(path, encoding='utf-8'))))
        except Exception:
            pass
    def order(x):
        m = x[1].get('meta', {})
        try:
            age = (datetime.now() - datetime.strptime(m.get('date', ''), '%d.%m.%Y')).days
        except Exception:
            age = 99999
        return (0 if is_fresh(m) else 1, age)
    items.sort(key=order)
    if fresh_only:  # v56: the church's last days first, then the ministries' (the archive's are left)
        items = [x for x in items if is_fresh(x[1].get('meta', {})) or (x[1].get('meta', {}).get('kind') == 'youtube' and recent(x[1].get('meta', {}).get('date', ''), 30))]
    if items:
        log('pending: %d transcripts waiting for their notes%s' % (len(items), ' (the church\'s new ones)' if fresh_only else ''))
    for path, d in items:
        if left_min() < 15:
            return
        if not is_fresh(d.get('meta', {})) and not rest_gate():
            return
        try:
            m = d['meta']
            log('📝 (kept) %s %s %s' % (m.get('kind'), m.get('date'), (m.get('title') or '')[:50]))
            res = notes(m, d['transcript'], d['total'], keep=False)
            if res.get('ok') or res.get('have'):
                os.remove(path)
                log('  ✅')
                have.add('%s|%s' % (m.get('kind'), m.get('date')))
                if m.get('rt'):
                    have.add('rt:' + m['rt'])
        except Daily:
            raise
        except Exception as e:
            log('  ⚠️ still waiting:', str(e)[:120])


def notes(meta, transcript, total, keep=True):
    """The full notes with faithBOT's own prompt, then its analysis, then saved by faithBOT (quietly).
    v44: if the AI is overloaded, the transcript is kept and the notes are written on the next run."""
    try:
        return notes_(meta, transcript, total)
    except Exception:
        if keep:
            save_pending(meta, transcript, total)
        raise


def notes_(meta, transcript, total):
    meta, d = dict(meta, transcript=transcript, duration=int(total)), {}
    write_up(d, meta)
    res = bot('turbo_done', **d, **meta)
    if res.get('ok') or res.get('have'):
        mark_done(meta)  # v45: never made twice, even if faithBOT lists it under another date
    return res


def write_up(d, meta, save=lambda: None):
    """The notes, their analysis and the Russian edition into d, each kept as soon as it is ready (what d already has is not made again)."""
    pr = bot('turbo_prompt', **meta)
    if not pr.get('write'):
        raise RuntimeError('no prompt from faithBOT: %s' % str(pr)[:120])
    if not d.get('md'):
        md, model = gemini(WRITE_MODELS, [{'text': pr['write']}], max_tokens=65536)
        md = re.sub(r'^```(?:markdown|md)?\s*\n', '', md.strip())
        md = re.sub(r'\n```\s*$', '', md).strip()
        if len(md) < 300:
            raise RuntimeError('the notes came back empty')
        d.update(md=md, model=model)
        save()
    for k, name in (('analysis', 'analysis'), ('card', 'library card')):  # v70: the card is written here for the old ones (no AI for faithBOT to spend)
        if d.get(k) or not pr.get(k) or (k == 'card' and not BACK.get('on')):
            continue
        try:
            j, _ = gemini(FAST_MODELS, [{'text': pr[k].replace('{WRITEUP}', d['md'][:40000 if k == 'analysis' else 120000])}], max_tokens=8192, as_json=True)
            d[k] = json.loads(re.sub(r'^```(?:json)?\s*|\s*```$', '', j.strip()))
            save()
        except Exception as e:
            if BACK.get('on') and isinstance(e, Daily):
                raise
            log('  · %s skipped:' % name, str(e)[:80])
    d.setdefault('analysis', {})
    if not d.get('ru'):
        d['ru'] = member_edition(pr, d['md'])
        save()


def member_edition(pr, md):
    """v39: the members' notes in Russian (no Форум, no Diana, written to the reader); empty if it fails."""
    if not pr.get('member'):
        return ''
    try:
        ru, _ = gemini(WRITE_MODELS, [{'text': pr['member'].replace('{NOTES}', md)}], max_tokens=65536)  # the Russian edition, complete, on Flash (as the notes)
        ru = re.sub(r'\n```\s*$', '', re.sub(r'^```(?:markdown|md)?\s*\n', '', ru.strip())).strip()
        return ru if len(ru) > 300 else ''
    except Exception as e:
        if BACK.get('on') and isinstance(e, Daily):
            raise
        log('  · members\' edition skipped:', str(e)[:80])
        return ''


def editions(cfg):
    """v51: the Russian edition of every church message that has none yet (newest first), so Russian readers always get Russian."""
    for it in (cfg.get('med') or []):
        if left_min() < 25:
            return
        if not recent(it.get('date', '')):  # v56: only the last ten days (the archive is closed)
            continue
        try:
            src = bot('turbo_md', id=it['id']) or {}
            if not src.get('md') or not src.get('member'):
                continue
            log('🇷🇺 edition: %s %s «%s»' % (it['kind'], it['date'], it['title'][:50]))
            ru = member_edition({'member': src['member']}, src['md'])
            r = bot('turbo_med', id=it['id'], ru=ru)
            log('  ✓ saved' if r.get('ok') else '  · %s' % str(r)[:100])
        except Daily:
            return
        except Exception as e:
            log('  · edition skipped:', str(e)[:100])


def redo(cfg):
    """v39: older church notes rewritten in the new format from their transcripts (the same Google Doc, its link stays)."""
    fails = memo().get('redofail', {})
    for it in (cfg.get('redo') or []):
        if left_min() < 25:
            return
        if fails.get(it['id'], 0) >= 2:  # v45: it failed twice on faithBOT's side: not again
            continue
        try:
            tr = (bot('turbo_tr', id=it['id']) or {}).get('transcript') or ''
            if len(tr) < 200:
                continue
            log('rewrite: %s %s «%s»' % (it['kind'], it['date'], it['title'][:50]))
            pr = bot('turbo_prompt', kind=it['kind'], title=it['title'], date=it['date'], speaker=it.get('speaker', ''), transcript=tr, duration=0)
            md, model = gemini(WRITE_MODELS, [{'text': pr['write']}], max_tokens=65536)
            md = re.sub(r'\n```\s*$', '', re.sub(r'^```(?:markdown|md)?\s*\n', '', md.strip())).strip()
            if len(md) < 300:
                continue
            r = bot('turbo_redo', id=it['id'], md=md, ru=member_edition(pr, md), model=model)
            log('  ✓ rewritten' if r.get('ok') else '  · not saved: %s' % str(r)[:100])
            if not r.get('ok'):
                m = memo()
                m.setdefault('redofail', {})[it['id']] = m.get('redofail', {}).get(it['id'], 0) + 1
                memo_save(m)
        except Daily:
            return
        except Exception as e:
            log('  · rewrite skipped:', str(e)[:100])


# ---------------------------------------------------------------------- Telegram: morning words and Горница
def post_link(msg):
    urls = [getattr(e, 'url', None) for e in (msg.entities or []) if getattr(e, 'url', None)]
    wp = getattr(getattr(msg, 'media', None), 'webpage', None)
    if getattr(wp, 'url', None):
        urls.append(wp.url)
    urls += re.findall(r'https?://\S+', msg.message or '')
    return next((u for u in urls if re.match(r'https?://(?:www\.|m\.)?(?:vk\.com/(?:video|clip)|vkvideo\.ru/(?:video|clip)|vk\.ru/video)', u, re.I)), None)


NOM = [('ским', 'ский'), ('цким', 'цкий'), ('ской', 'ская'), ('цкой', 'цкая'), ('овым', 'ов'), ('евым', 'ев'), ('ёвым', 'ёв'), ('иным', 'ин'), ('ыным', 'ын'),
       ('овой', 'ова'), ('евой', 'ева'), ('ёвой', 'ёва'), ('иной', 'ина'), ('ыной', 'ына'), ('ием', 'ий'), ('ией', 'ия'), ('ьёй', 'ья'), ('ьей', 'ья'),
       ('еем', 'ей'), ('аем', 'ай'), ('уем', 'уй'), ('оем', 'ой')]


def nom_word(w):
    """v52: one Russian name from the instrumental case («Антоном», «Евцихевичем», «Леденевым») to the nominative."""
    lo = w.lower()
    for a, b in NOM:
        if lo.endswith(a):
            return w[:-len(a)] + b
    if re.search(r'[жшчщц]ем$', lo):
        return w[:-2]
    if re.search(r'[жшчщц]ей$', lo):
        return w[:-2] + 'а'
    if lo.endswith('ем'):
        return w[:-2] + 'ь'
    if lo.endswith('ей'):
        return w[:-2] + 'я'
    if lo.endswith('ой'):
        return w[:-2] + 'а'
    if lo.endswith('ом'):
        return w[:-2]
    return w


def post_speaker(text):
    """v52: «Утреннее сосредоточение с Антоном Евцихевичем «…»» → Антон Евцихевич (the bishop keeps his rank, faithBOT adds it)."""
    m = re.search(r'сосредоточени\w*\s+с\s+((?:[А-ЯЁа-яё-]+\s+){0,3}?[А-ЯЁ][а-яё-]+)\s*[«"“]', text or '')
    if not m:
        return ''
    words = [w for w in m[1].split() if not re.match(r'^(епископ|пастор|апостол|брат|сестр)\w*$', w, re.I)]
    if not 1 <= len(words) <= 3 or not all(re.match(r'^[А-ЯЁ]', w) for w in words):
        return ''
    return ' '.join(nom_word(w) for w in words)


def details(text, date):
    title = (re.search(r'«([^»]+)»', text or '') or [None, ''])[1] or (text or '').split('\n')[0]
    title = re.sub(r'\s*\+\s*форум.*$', '', title, flags=re.I).strip()
    part = re.search(r'»\s*\((\d+)\)', text or '')
    if part:
        title += ' (%s)' % part[1]
    m = re.search(r'(?:Запись от|от)\s*(\d{1,2})\.(\d{1,2})\.(\d{4})', text or '')
    d = '%02d.%02d.%s' % (int(m[1]), int(m[2]), m[3]) if m else date.strftime('%d.%m.%Y')
    sp = post_speaker(text)  # v52: the name the church gives in the post (faithBOT adds the rank only for Bishop Andrey and Pastor Olga)
    first = (text or '').split('\n')[0]
    if sp and 'Матюжов' in sp:
        sp = 'Пастор Ольга Матюжова' if re.search(r'Ольг', sp) else 'Епископ Андрей Матюжов'
    elif sp:
        pass
    elif re.search(r'Матюжов(?!а)', first, re.I):
        sp = 'Епископ Андрей Матюжов'
    elif re.search(r'Матюжов', first, re.I):
        sp = 'Пастор Ольга Матюжова'
    return title[:120], d, sp


async def telegram(cfg, have, kinds=None, fresh_days=0):
    from telethon import TelegramClient
    from telethon.sessions import StringSession
    before = datetime.fromisoformat(cfg['before'].replace('Z', '+00:00'))
    totals = {}
    async with TelegramClient(StringSession(os.environ['TG_SESSION']), int(os.environ['TG_API_ID']), os.environ['TG_API_HASH']) as client:
        await client.get_dialogs()
        for src in sorted([x for x in cfg['sources'] if not kinds or x['kind'] in kinds], key=lambda x: 0 if x['kind'] == 'gornitsa' else 1):  # v40: Горница first
            ch = str(src['ch'])
            entity = await client.get_entity(int(ch) if re.match(r'^-?\d+$', ch) else ch)
            need, skip = re.compile(src['need'], re.I), re.compile(r'форум|^\s*Начинаем|zoom\.us', re.I)  # v52: never a forum post (morning word or Горница), never the live-start notice
            todo, meta = [], []
            kw = {'reply_to': src.get('topic') or None}
            if not fresh_days:
                kw['offset_date'] = before
            async for msg in client.iter_messages(entity, **kw):
                if fresh_days and (time.time() - msg.date.timestamp()) > (MORNING_DAYS if src['kind'] == 'morning' else max(fresh_days, carry_days())) * 86400:  # v58
                    break  # v51: the new recordings only (newest first); v57: as far back as a carried-over one
                text = msg.message or ''
                dur = next((a.duration for a in (msg.document.attributes or []) if hasattr(a, 'duration')), 0) if msg.video else 0
                short = bool(dur and dur < src['min'] * 60)  # v60: a short clip (a report, a trailer) is not a lesson: never made, never missed
                if fresh_days and not short and (msg.video or post_link(msg)) and need.search(text) and not skip.search(text) and not re.match(r'^\s*Начинаем', text):
                    SEEN.append((src['kind'], details(text, msg.date)[1], msg.date.timestamp()))  # v56: the QA checks it reached the library
                if fresh_days and (msg.video or post_link(msg)) and need.search(text) and not re.match(r'^\s*Начинаем', text):  # v52: names and forum posts of what the library already has
                    t_, d_, s_ = details(text, msg.date)
                    if '%s|%s' % (src['kind'], d_) in have:
                        meta.append({'kind': src['kind'], 'date': d_, 'title': t_, 'speaker': s_, 'forum': bool(re.search('форум', text, re.I))})
                if short or not (msg.video or post_link(msg)) or not need.search(text) or skip.search(text):
                    continue
                todo.append(msg)
            if fresh_days:
                SCANNED.add(src['kind'])
            if meta:
                r = bot('turbo_meta', items=meta)
                if r.get('fixed') or r.get('removed'):
                    log('%s: %s names fixed, %s forum posts taken out of the library' % (src['kind'], r.get('fixed', 0), r.get('removed', 0)))
            totals[src['kind']] = len(todo)
            if not fresh_days:
                bot('turbo_totals', totals={src['kind']: len(todo)})
            log('%s: %d %s' % (src['kind'], len(todo), 'new (last %d days)' % fresh_days if fresh_days else 'in the archive'))
            todo.sort(key=lambda m: carry_first('%s|%s' % (src['kind'], details(m.message or '', m.date)[1])))  # v57: the carried-over first
            for msg in todo:  # newest first
                if left_min() < 10 or (not fresh_days and not rest_gate()):  # v55: the archive stops at the day's reserve
                    return
                title, date, sp = details(msg.message or '', msg.date)
                if '%s|%s' % (src['kind'], date) in have:
                    continue
                try:
                    path = await fetch_post(client, msg)
                    if not path:
                        continue
                    log('📝', src['kind'], date, title[:60])
                    item_start(src['kind'])  # v57: what it costs
                    tr, total = transcribe_audio(path, cfg['transcribe'])
                    os.remove(path)
                    if len(tr) < 200:
                        log('  · no speech found')
                        continue
                    res = notes({'kind': src['kind'], 'title': title, 'date': date, 'speaker': sp}, tr, total)
                    log('  ✅' if res.get('ok') else '  · %s' % str(res)[:100])
                    item_end(bool(res.get('ok')), total)
                    have.add('%s|%s' % (src['kind'], date))
                except Daily as e:
                    log('⏸', e)
                    FAIL[0] = 'Gemini\'s daily limit'
                    return
                except Exception as e:
                    log('  ⚠️', str(e)[:160])
                    FAIL[0] = 'error: ' + str(e)[:60]


async def fetch_post(client, msg):
    """The post's lesson (the first video of a group, never the forum) as a small MP3."""
    first = msg
    if msg.grouped_id:
        near = await client.get_messages(msg.peer_id, ids=list(range(msg.id - 9, msg.id + 10)))
        vids = sorted([m for m in near if m and m.grouped_id == msg.grouped_id and m.video], key=lambda m: m.id)
        first = vids[0] if vids else msg
    src = None
    if first.video:
        src = await first.download_media(file=TMP + '/')
    else:
        link = post_link(msg)
        if link:
            subprocess.run([sys.executable, '-m', 'yt_dlp', '-q', '-f', 'bestaudio/best', '-o', os.path.join(TMP, 'lk.%(ext)s'), link], capture_output=True)
            got = [f for f in glob.glob(os.path.join(TMP, 'lk.*')) if not f.endswith('.part')]
            src = got[0] if got else None
    if not src:
        return None
    mp3 = os.path.join(TMP, 'rec.mp3')
    subprocess.run(['ffmpeg', '-nostdin', '-loglevel', 'error', '-y', '-i', src, '-vn', '-ac', '1', '-ar', '16000', '-c:a', 'libmp3lame', '-b:a', '32k', mp3], check=True)
    os.remove(src)
    return mp3


# ---------------------------------------------------------------------- YouTube: the Кафедра archive
def kafedra(cfg, have):
    for v in cfg.get('yt') or []:
        if left_min() < 15 or not rest_gate():  # v55
            return
        if v.get('date') and kkey(v['date'], v.get('speaker', '')) in have:
            continue
        log('📝 kafedra', v.get('date'), (v.get('title') or '')[:60])
        try:
            mp3 = yt_audio(v['id'])  # v52: the sound as a small MP3 first (quicker, no YouTube allowance); the video only if YouTube refuses
            if mp3:
                tr, total = transcribe_audio(mp3, cfg['transcribe'])
                os.remove(mp3)
            else:
                tr, total = transcribe_youtube(v['id'], v.get('len') or 0, cfg['transcribe'])
            if len(tr) < 200:
                bot('turbo_skip', yt=v['id'])
                continue
            res = notes({'kind': 'kafedra', 'title': v.get('title', ''), 'date': v.get('date', ''), 'speaker': v.get('speaker', ''), 'yt': v['id']}, tr, total)
            log('  ✅' if res.get('ok') else '  · %s' % str(res)[:100])
        except Daily as e:
            log('⏸', e)
            return
        except Exception as e:
            log('  ⚠️', str(e)[:160])
            bot('turbo_skip', yt=v['id'])


# ---------------------------------------------------------------------- v52: the YouTube ministries
def yt_audio(vid):
    """The sound of a YouTube video as a small MP3 (no YouTube allowance used); None if YouTube refuses."""
    src = os.path.join(TMP, 'yt-' + vid)
    try:
        subprocess.run([sys.executable, '-m', 'yt_dlp', '-q', '--no-warnings', '--no-playlist', '-f', 'worstaudio/bestaudio/worst', '-o', src + '.%(ext)s',
                        'https://www.youtube.com/watch?v=' + vid], capture_output=True, timeout=900)
    except Exception:
        return None
    got = [f for f in glob.glob(src + '.*') if not f.endswith('.part')]
    if not got:
        return None
    mp3 = src + '.mp3'
    if not got[0].endswith('.mp3'):
        subprocess.run(['ffmpeg', '-nostdin', '-loglevel', 'error', '-y', '-i', got[0], '-vn', '-ac', '1', '-ar', '16000', '-c:a', 'libmp3lame', '-b:a', '32k', mp3], check=True)
        os.remove(got[0])
    return mp3


def yt_meta(vid):
    """v54: a video's length and whether it was a live stream (yt-dlp, no download); {} when YouTube does not say."""
    try:
        r = subprocess.run([sys.executable, '-m', 'yt_dlp', '-J', '--skip-download', '--no-warnings', '--no-playlist', 'https://www.youtube.com/watch?v=' + vid],
                           capture_output=True, text=True, timeout=120)
        j = json.loads(r.stdout or '{}')
        if j.get('duration') or j.get('live_status'):
            return {'dur': int(j.get('duration') or 0), 'live': j.get('live_status') or ''}
    except Exception:
        pass
    return {'live': yt_page_live(vid)}


def yt_page_live(vid):
    """YouTube often refuses yt-dlp on GitHub: then the video's own page still says whether it is live now or not out yet; '' when unknown."""
    try:
        t = requests.get('https://www.youtube.com/watch', params={'v': vid, 'hl': 'en'}, headers={'Accept-Language': 'en'}, timeout=30).text
    except Exception:
        return ''
    m = re.search(r'"dateText":\{"simpleText":"([^"]*)"', t)
    d = m[1] if m else ''
    if re.match(r'Started streaming', d) or re.search(r'"videoViewCountRenderer":\{(?:(?!"videoActions").){0,600}?"isLive":true', t):
        return 'is_live'
    return 'is_upcoming' if re.match(r'(Scheduled for|Premieres )', d) else ''


TABS = {}  # channel -> {tab: {id: seconds, 0 when not shown}}: read once a run
AGES = {}  # video -> (when it came out, about; True when known to the hour), as its channel shows it
CHAN = {}  # channel -> its YouTube number
NAMED = {}  # video -> its title


def yt_tab(src, vid):
    """Only videos are made into notes, never live streams or Shorts. The channel itself keeps them apart, in its «Videos», «Live» and
    «Shorts» tabs: ('videos', 'streams' or 'shorts', length in seconds); ('', 0) for an older one, or when YouTube does not answer."""
    if not re.fullmatch(r'@[\w.\-]+', src or ''):
        return '', 0
    if src not in TABS:
        TABS[src] = {}
        for tab in ('streams', 'shorts', 'videos'):
            try:
                t = requests.get('https://www.youtube.com/%s/%s' % (src, tab), params={'hl': 'en'}, headers={'Accept-Language': 'en'}, timeout=30).text
            except Exception:
                continue
            on = re.search(r'"url":"/[^"]*/(\w+)"(?:(?!"tabRenderer").){0,900}?"selected":true', t)  # a channel without streams shows its front page instead
            if on and on[1] == tab:
                num = re.search(r'"externalId":"(UC[\w-]{22})"', t)
                if num:
                    CHAN[src] = num[1]
                ids = TABS[src][tab] = dict.fromkeys(re.findall(r'"(?:videoId|contentId)":"([\w-]{11})"', t), 0)
                for x in re.split(r'"(?:videoRenderer|lockupViewModel)":\{', t)[1:]:  # one card per video, its length on the picture
                    i, d = re.search(r'"(?:videoId|contentId)":"([\w-]{11})"', x), re.search(r'"((?:\d+:)?\d{1,2}:\d\d)"', x)
                    ago = re.search(r'"(?:Streamed )?(\d+) (minute|hour|day|week)s? ago"', x)
                    name = re.search(r'"title":\{(?:"content"|"runs":\[\{"text"):("(?:[^"\\]|\\.)*")', x)
                    if i and name:
                        NAMED[i[1]] = json.loads(name[1])
                    if i and ago:
                        AGES[i[1]] = (time.time() - int(ago[1]) * {'minute': 60, 'hour': 3600, 'day': 86400, 'week': 604800}[ago[2]], ago[2] in ('minute', 'hour'))
                    if i and d:
                        ids[i[1]] = sum(int(a) * 60 ** k for k, a in enumerate(reversed(d[1].split(':'))))
    return next(((tab, ids[vid]) for tab, ids in TABS[src].items() if vid in ids), ('', 0))


def yt_newest(srcs, days=4):
    """The videos of the last days as the channels show them: what the bot gets when YouTube's feed is out."""
    out = []
    for src in srcs:
        yt_tab(src, '')
        for i, sec in (TABS.get(src, {}).get('videos') or {}).items():
            if i in AGES and i in NAMED and time.time() - AGES[i][0] < days * 86400 and not 0 < sec < MIN_VIDEO:
                out.append({'id': i, 'src': src, 'title': NAMED[i], 'pub': int(AGES[i][0] * 1000)})
    return out


# A video that cannot be read now (a premiere not out yet, or YouTube refusing) is only waited for, longer each time;
# after the last wait it leaves the queue quietly. No message: there is nothing for you to do. A refused key is different: that is told.
YT_WAITS = [1, 2, 4, 8, 12, 24]  # hours; about two days in all
MIN_VIDEO = 9 * 60  # the ministries: videos of ten minutes or so and longer
SERVICE_TITLE = re.compile(r'\bservice\b.*\b\d{1,2}(:\d{2})?\s*[ap]\.?m\b|\b\d{1,2}(:\d{2})?\s*[ap]\.?m\b.*\bservice\b|\blive\s*stream', re.I)  # a stream by its title, when YouTube does not say


def yt_later(v, why, step=1):
    """Tried again later; given up quietly after the last wait. step=0: known not to be out yet, not counted (a week at most)."""
    m = memo()
    w = m.setdefault('ytwait', {})
    now = time.time()
    e = w.setdefault(v['id'], {'n': 0, 't': now})
    e['n'] += step
    if e['n'] > len(YT_WAITS) or now - e['t'] > 7 * 86400:
        log('  · given up quietly: %s' % why[:160])
        w.pop(v['id'])
        bot('turbo_ytfail', id=v['id'], why=why[:200], drop=1)
    else:
        h = YT_WAITS[e['n'] - 1] if step else 1
        e['next'] = now + h * 3600 - 900  # the runs are hourly, give or take
        log('  · not ready, again in about %d h: %s' % (h, why[:160]))
    m['ytwait'] = {k: x for k, x in w.items() if now - x['t'] < 14 * 86400}
    memo_save(m)


def yt_drop(v, why):
    """Out of the queue for good, quietly."""
    log('  · %s: %s, left out' % ((v.get('title') or '')[:60], why))
    bot('turbo_ytfail', id=v['id'], why=why, drop=1)


def yt_again(v, have):
    """Made and sent before, yet faithBOT still asks for it (its queue never lists what its library has).
    True: make it again, once: the bot could not finish it."""
    m, k = memo(), 'yt:' + v['id']
    at, n = (m.get('ytmade') or {}).get(v['id'], [0, 1])
    if time.time() - at < 30 * 3600:
        log('  · %s: sent, faithBOT is finishing it' % (v.get('title') or '')[:60])
        return False
    if n > 1:
        yt_drop(v, 'made twice already')
        return False
    log('  · %s: sent before, but it never reached the library: made once more' % (v.get('title') or '')[:60])
    m['done'].remove(k)
    m.setdefault('ytmade', {})[v['id']] = [time.time() - 30 * 3600, 1]
    memo_save(m)
    have.discard(k)
    return True


def ministries(cfg, have):
    """v52: after the church's own recordings, the YouTube ministries from faithBOT's queue, in your order
    (Authentic Church, Vlad Savchuk, David Diga Hernandez, Aaron Burke, Brayden Steckler), newest first.
    A video leaves the queue only when its notes are in; on Gemini's daily limit the next hourly run goes on."""
    q = cfg.get('ministries') or []
    if not q:
        return True
    log('🕊️ ministries: %d waiting' % len(q))
    for v in q:
        if left_min() < 25:
            return True
        if 'yt:' + v['id'] in memo().get('done', []) and not yt_again(v, have):
            continue
        if 'yt:' + v['id'] in have:
            log('  · %s: heard, its notes are still to be written' % (v.get('title') or '')[:60])
            continue
        tab, length = yt_tab(v.get('src'), v['id'])
        log('  · %s · %s' % ((v.get('title') or v['id'])[:60], {'videos': 'video, %d min' % (length // 60), 'streams': 'live stream', 'shorts': 'Short'}.get(tab) or 'not in the tabs (%s read)' % (', '.join(TABS.get(v.get('src'), {})) or 'none')))
        if tab == 'streams' or (not tab and SERVICE_TITLE.search(v.get('title') or '')):
            yt_drop(v, 'a live stream')
            continue
        if tab == 'shorts' or 0 < length < MIN_VIDEO:
            yt_drop(v, 'a Short' if tab == 'shorts' else '%d min' % (length // 60))
            continue
        if ((memo().get('ytwait') or {}).get(v['id']) or {}).get('next', 0) > time.time():
            log('    waits for its next try')
            continue  # not ready the last time: its next try is still to come
        if not church_again(cfg, have):  # v57: the church's new messages first, also in the middle of the ministries
            return False
        if not ministry_ok():  # v57: today's church messages still to come keep their share of the allowance
            return True
        meta = yt_meta(v['id'])  # v54: the real length first (the bot can't see it)
        if meta.get('live') in ('is_live', 'was_live', 'post_live') and not tab:
            yt_drop(v, 'a live stream')
            continue
        if meta.get('live') in ('is_live', 'is_upcoming'):
            yt_later(v, 'a premiere, not out yet', 0)
            continue
        if meta.get('dur') and meta['dur'] < MIN_VIDEO:
            yt_drop(v, '%d min' % (meta['dur'] // 60))
            continue
        log('📝 %s %s «%s»' % (v.get('channel', ''), v.get('date', ''), (v.get('title') or '')[:60]))
        if v.get('pub'):
            yt_seen({v['id']: [v['src'], int(v['pub'] / 1000), 1]})
        item_start('youtube')
        total = 0
        try:
            mp3 = yt_audio(v['id'])
            if mp3:
                tr, total = transcribe_audio(mp3, cfg['transcribe'])
                os.remove(mp3)
            elif not YT_SPENT:
                tr, total = transcribe_youtube(v['id'], v.get('dur') or length, cfg['transcribe'])
            else:
                log('  · YouTube refused the download and Gemini\'s YouTube allowance is used up: next run')
                continue
            if total and total < MIN_VIDEO:  # v54: the length only known now
                yt_drop(v, '%d min' % (total // 60))
                continue
            if len(tr) < 200:
                yt_later(v, 'no speech found', 3)  # it costs allowance: tried twice, not six times
                continue
            res = notes({'kind': 'youtube', 'title': v.get('title', ''), 'date': v.get('date', ''), 'speaker': v.get('speaker', ''), 'channel': v.get('channel', ''), 'yt': v['id']}, tr, total)
            log('  ✅' if res.get('ok') else '  · %s' % str(res)[:100])
            item_end(bool(res.get('ok')), total)
            have.add('yt:' + v['id'])
        except Daily as e:
            log('⏸ Gemini\'s free daily limit: the ministries go on in the next run', e)
            return False
        except Exception as e:
            if re.search(r'API[ _]key|billing|SERVICE_DISABLED', str(e), re.I):  # the key, not the video: the only case that needs you
                log('  ⚠️', str(e)[:200])
                QA.append('⚠️ Google refuses the Gemini key: please check it (new videos wait until then)')
                return True
            yt_later(v, str(e))
    return True


# ---------------------------------------------------------------------- Rutube: the Кафедра as audio (no YouTube limit)
RUTUBE = '30869662'  # the church's Rutube channel: every Кафедра of Bishop Andrey and Pastor Olga since 2023


def recent_date(d, days):
    try:
        return (datetime.now() - datetime.strptime(d, '%d.%m.%Y')).days <= days
    except ValueError:
        return False


FRESH_DAYS = 6  # v58: daily only: the Кафедра and Горница up to 6 days, the morning word a day (MORNING_DAYS); v56: the last ten days (what was missed since 13.11 included); v51: recordings this new are the church's new ones: done first, every hour, and sent to everyone


def recent(date, days=None):
    """v56: within the last FRESH_DAYS days."""
    try:
        return (datetime.now() - datetime.strptime(date, '%d.%m.%Y')).days <= (days or FRESH_DAYS)
    except Exception:
        return False


SEEN = []   # v56: the church's posts seen this run (kind, date): the QA checks each one reached the library
QA = []     # v56: what the QA found this run


# ---------------------------------------------------------------------- v57: the church's timetable, learned; the minutes, counted
# The Кафедра, Горница and morning word are what people depend on: they get the allowance first, every day. The helper learns
# from every post it sees when each one comes out (weekday and time in Dubai; for the Кафедра, when it appears on Rutube),
# counts what each one costs (Gemini calls, minutes of the run, minutes of audio), keeps back what today's still-to-come
# church messages will need, and only then lets the YouTube ministries use the rest. A post is looked for again between
# ministry videos, and when one is due in the next half hour the run waits for it instead of ending.
CHURCH = ('kafedra', 'gornitsa', 'morning')
NAMES = {'kafedra': 'Кафедра', 'gornitsa': 'Горница', 'morning': 'Утреннее слово', 'youtube': 'ministries'}
DUBAI = timezone(timedelta(hours=4))
COST0 = {'morning': 4, 'gornitsa': 6, 'kafedra': 8, 'youtube': 7}  # Gemini calls per item until learned
OLD_BOT = []  # faithBOT without the v56 worker run: re-made church messages would wait in a stopped queue
ITEM = {}
LAST_SCAN = [0.0]
SCANNED = set()  # v60: the kinds whose channel was read in full this run (a carried one no longer there is let go)


def pub_ts(v):
    try:
        return datetime.fromisoformat(str(v.get('pub') or '').replace('Z', '+00:00')).replace(tzinfo=timezone.utc).timestamp() if v.get('pub') else 0
    except Exception:
        return 0


def sched_get(m=None):
    m = m or memo()
    sc = m.get('sched') or {}
    sc.setdefault('ev', {})
    sc.setdefault('cost', {})
    sc.setdefault('ledger', {})
    return sc


def sched_put(fn):
    m = memo()
    sc = sched_get(m)
    fn(sc)
    m['sched'] = sc
    memo_save(m)


def learn_seen():
    """Every church post seen (its sermon date and real publication time) into the timetable."""
    def put(sc):
        for kind, date, ts in SEEN:
            if kind in CHURCH and ts and ts < time.time() + 3600:
                ev = sc['ev'].setdefault(kind, {})
                ev.setdefault(date, ts)  # the first time it was seen is when it came out
        for kind in sc['ev']:
            keep = sorted(sc['ev'][kind].items(), key=lambda x: -x[1])[:80]  # about three months
            sc['ev'][kind] = dict(keep)
    sched_put(put)


def timetable(sc=None):
    """Per church kind: the weekdays it comes out on (share of weeks), and the usual and latest time that day (Dubai)."""
    sc = sc or sched_get()
    out = {}
    for kind in CHURCH:
        ts = sorted((sc['ev'].get(kind) or {}).values())
        if len(ts) < 3:
            continue
        span_weeks = max(1.0, (time.time() - ts[0]) / (7 * 86400))
        days = {}
        for t in ts:
            d = datetime.fromtimestamp(t, DUBAI)
            days.setdefault(d.weekday(), {})[d.strftime('%Y-%m-%d')] = d.hour + d.minute / 60
        wd = {}
        for w, per in days.items():
            hrs = sorted(per.values())
            wd[w] = {'p': round(min(1.0, len(per) / span_weeks), 2), 'usual': hrs[len(hrs) // 2], 'late': hrs[min(len(hrs) - 1, int(len(hrs) * 0.85))], 'n': len(per)}
        covered = sum(x['n'] for x in wd.values() if x['p'] >= 0.5) / float(sum(x['n'] for x in wd.values()))
        if covered < 0.7:  # no fixed weekday (the Кафедра on Rutube, often the Горница): any day, at its usual hour
            allh = sorted(d.hour + d.minute / 60 for d in (datetime.fromtimestamp(t, DUBAI) for t in ts))
            wd['any'] = {'p': round(len(set(datetime.fromtimestamp(t, DUBAI).strftime('%Y-%m-%d') for t in ts)) / span_weeks, 2),
                         'usual': allh[len(allh) // 2], 'late': allh[-1], 'n': len(ts)}
        out[kind] = wd
    return out


def hm(h):
    return '%02d:%02d' % (int(h), int(round((h % 1) * 60)) % 60)


def seen_on(sc, kind, day):
    return any(datetime.fromtimestamp(t, DUBAI).strftime('%Y-%m-%d') == day for t in (sc['ev'].get(kind) or {}).values())


def due(within_h=24.0, sc=None):
    """The church messages still to come in the next hours (not seen yet that day): (kind, when, chance)."""
    sc = sc or sched_get()
    tt = timetable(sc)
    now = datetime.now(DUBAI)
    out = []
    for kind, wd in tt.items():
        for add in (0, 1):
            day = now + timedelta(days=add)
            w = wd.get(day.weekday())
            if (not w or w['p'] < 0.5) and wd.get('any') and wd['any']['p'] >= 0.7:  # about weekly or more, on no fixed day: kept for every day
                w = dict(wd['any'], p=min(1.0, wd['any']['p'] / 7))
                at = max(now, day.replace(hour=int(w['usual']), minute=int((w['usual'] % 1) * 60), second=0, microsecond=0))
                if add == 0 and not seen_on(sc, kind, day.strftime('%Y-%m-%d')) and (at - now).total_seconds() / 3600 <= within_h:
                    out.append((kind, at, w['p']))
                continue
            if not w or w['p'] < 0.5 or seen_on(sc, kind, day.strftime('%Y-%m-%d')):
                continue
            at = day.replace(hour=int(w['usual']), minute=int((w['usual'] % 1) * 60), second=0, microsecond=0)
            late = day.replace(hour=int(w['late']), minute=int((w['late'] % 1) * 60), second=0, microsecond=0)
            if late < now - timedelta(hours=3):
                continue  # not come today (the QA says so once)
            if (at - now).total_seconds() / 3600 <= within_h:
                out.append((kind, at, w['p']))
    return sorted(out, key=lambda x: x[1])


def cost(kind, sc=None):
    sc = sc or sched_get()
    c = sc['cost'].get(kind) or {}
    return c.get('calls') or COST0.get(kind, 6)


def item_start(kind):
    ITEM.clear()
    ITEM.update({'kind': kind, 't0': time.time(), 'calls0': QUOTA.get('used', 0)})


def item_end(ok, audio_sec=0):
    """What one message cost: kept as a running average per kind, and in today's ledger."""
    if not ITEM:
        return
    kind, calls, mins = ITEM['kind'], max(0, QUOTA.get('used', 0) - ITEM['calls0']), (time.time() - ITEM['t0']) / 60
    ITEM.clear()
    def put(sc):
        if ok and calls:
            c = sc['cost'].setdefault(kind, {})
            for k, v in (('calls', calls), ('min', mins), ('audio', audio_sec / 60)):
                c[k] = round(v if not c.get(k) else c[k] * 0.7 + v * 0.3, 1)
            c['n'] = c.get('n', 0) + 1
        day = datetime.now(DUBAI).strftime('%Y-%m-%d')
        L = sc['ledger'].setdefault(day, {}).setdefault(kind, {'n': 0, 'fail': 0, 'calls': 0, 'min': 0, 'audio': 0})
        L['n' if ok else 'fail'] += 1
        L['calls'] += calls
        L['min'] = round(L['min'] + mins, 1)
        L['audio'] = round(L['audio'] + audio_sec / 60, 1)
        for d in sorted(sc['ledger'])[:-14]:
            del sc['ledger'][d]
    sched_put(put)


def reserve_calls(sc=None):
    """The Gemini calls kept for the church messages still to come before the allowance renews (12:00 Dubai)."""
    sc = sc or sched_get()
    now = datetime.now(DUBAI)
    renew = now.replace(hour=12, minute=0, second=0, microsecond=0)
    if renew <= now:
        renew += timedelta(days=1)
    hrs = (renew - now).total_seconds() / 3600
    def margin(k):  # v57: a kind that missed for the daily limit in the last two weeks keeps a larger share
        c = sc['cost'].get(k) or {}
        return 1.3 + (min(3, c.get('qfail', 0)) * .25 if time.time() - c.get('qat', 0) < 14 * 86400 else 0)
    return int(round(sum(cost(k, sc) * margin(k) for k, at, p in due(hrs, sc))))


def ministry_ok():
    """v57: a ministry video only with the church's share kept back: the allowance learned, minus what is used, minus the reserve."""
    sc = sched_get()
    cap, used = QUOTA.get('cap') or 0, QUOTA.get('used') or 0
    if not cap or cap < 20:
        return True  # not learned yet: the church is checked again before every video anyway
    need = reserve_calls(sc)
    if used + need + cost('youtube', sc) <= cap:
        return True
    if 'held' not in ITEM:
        log('⏸ the ministries wait: %d of about %d Gemini calls used, %d kept for %s' % (used, cap, need, ', '.join(sorted(set(NAMES[k] for k, a, p in due(24, sc)))) or 'the church'))
    return False


MINISTRIES = ('@AuthenticChurch', '@vladhungrygen', '@DavidDigaHernandez', '@pastoraaronburke', '@BraydenSteckler')


def yt_seen(new):
    """When each ministry video came out: {video: [channel, time, 1 when known to the hour]}, about three months of them."""
    def put(sc):
        yt = sc.setdefault('yt', {})
        for i, x in new.items():
            if x[2] or not yt.get(i):
                yt[i] = x
        sc['yt'] = {i: x for i, x in yt.items() if time.time() - x[1] < 90 * 86400}
    sched_put(put)


def learn_ministries():
    """Once a week: what the ministries published (videos of ten minutes or so and longer; no Shorts, no live streams), from their own pages."""
    if time.time() - (sched_get().get('ytlearned') or 0) < 7 * 86400:
        return
    new, exact = {}, 0
    for src in MINISTRIES:
        yt_tab(src, '')
        at = {}
        try:  # the feed has the minute; the page only «5 hours ago», «3 days ago»
            t = requests.get('https://www.youtube.com/feeds/videos.xml', params={'channel_id': CHAN[src]}, timeout=30).text
            for x in t.split('<entry>')[1:]:
                at[re.search(r'<yt:videoId>([^<]+)', x)[1]] = datetime.fromisoformat(re.search(r'<published>([^<]+)', x)[1]).timestamp()
        except Exception:
            pass
        exact += bool(at)
        for i, sec in (TABS.get(src, {}).get('videos') or {}).items():
            if (at.get(i) or i in AGES) and sec >= MIN_VIDEO:
                new[i] = [src, int(at.get(i) or AGES[i][0]), int(bool(at.get(i) or AGES[i][1]))]
    if new:
        yt_seen(new)
        wait = 7 if exact == len(MINISTRIES) else 1  # YouTube's feed did not answer: asked again tomorrow
        sched_put(lambda sc: sc.update(ytlearned=time.time() - (7 - wait) * 86400))


def yt_expected(hours, sc=None):
    """How many ministry videos usually come out in the next hours: this same stretch of the week in the last four weeks
    (for a video whose hour is not known, only how often they come)."""
    now, n = time.time(), 0.0
    for src, at, exact in ((sc or sched_get()).get('yt') or {}).values():
        if not 0 <= now - at < 28 * 86400:
            continue
        if exact:
            n += (at - now) % (7 * 86400) < hours * 3600
        else:
            n += hours / 168
    return n / 4


def reserve_ministries(cfg, sc=None):
    """The Gemini calls kept for the ministries until the allowance renews: the videos expected (rounded up) and the ones waiting for their next try."""
    sc = sc or sched_get()
    now = datetime.now(DUBAI)
    hrs = ((now.replace(hour=12, minute=0, second=0, microsecond=0) - now).total_seconds() / 3600) % 24 or 24
    n, done = yt_expected(hrs, sc), memo().get('done', [])
    wait = sum(1 for v in cfg.get('ministries') or [] if 'yt:' + v['id'] not in done)
    return int(round((-(-n // 1) + wait) * cost('youtube', sc) * 1.3))


def church_again(cfg, have, every_min=20):
    """v57: between ministry videos: anything new from the church goes first."""
    if time.time() - LAST_SCAN[0] < every_min * 60:
        return True
    return fresh(cfg, have)


async def learn_history(cfg, days=63):
    """Once a week (or until enough is known): when the Горница and morning words came out, from the channel's history (no downloads)."""
    from telethon import TelegramClient
    from telethon.sessions import StringSession
    async with TelegramClient(StringSession(os.environ['TG_SESSION']), int(os.environ['TG_API_ID']), os.environ['TG_API_HASH']) as client:
        await client.get_dialogs()
        for src in [x for x in cfg['sources'] if x['kind'] in CHURCH]:
            ch = str(src['ch'])
            entity = await client.get_entity(int(ch) if re.match(r'^-?\d+$', ch) else ch)
            need, skip = re.compile(src['need'], re.I), re.compile(r'форум|^\s*Начинаем|zoom\.us', re.I)
            async for msg in client.iter_messages(entity, reply_to=src.get('topic') or None):
                if time.time() - msg.date.timestamp() > days * 86400:
                    break
                text = msg.message or ''
                if (msg.video or post_link(msg)) and need.search(text) and not skip.search(text):
                    SEEN.append((src['kind'], details(text, msg.date)[1], msg.date.timestamp()))
    for v in rutube_list():
        if pub_ts(v) > time.time() - days * 86400:
            SEEN.append(('kafedra', v['date'], pub_ts(v)))


def learn(cfg):
    sc = sched_get()
    few = any(len(sc['ev'].get(k) or {}) < 6 for k in CHURCH)
    if few or time.time() - (sc.get('learned') or 0) > 7 * 86400:
        try:
            asyncio.run(learn_history(cfg))
            sched_put(lambda s: s.update(learned=time.time()))
            log('📅 timetable learned from the last 9 weeks')
        except Exception as e:
            log('📅 timetable: history not read (%s)' % str(e)[:100])
    learn_seen()


def linger(cfg, have, max_min=35):
    """v57: a church message due in the next half hour: the run waits for it (a look every 5 minutes) and makes it at once."""
    soon = [d for d in due(0.6) if d[2] >= 0.5 and d[1] > datetime.now(DUBAI) + timedelta(minutes=2)]  # v57: only a message that comes on a set day and time, still ahead
    if not soon or left_min() < max_min + 40:
        return
    kind, at, p = soon[0]
    log('⏳ %s usually comes out about %s: waiting for it' % (NAMES[kind], at.strftime('%H:%M')))
    t0 = time.time()
    while time.time() - t0 < max_min * 60:
        time.sleep(300)
        n = len(SEEN)
        fresh(cfg, have)
        learn_seen()
        if not [d for d in due(0.6) if d[0] == kind]:
            log('  · %s is in' % NAMES[kind])
            return
        del SEEN[n:]


def sched_report():
    """The timetable and today's minutes to faithBOT (for /status), and to the log."""
    sc = sched_get()
    tt = timetable(sc)
    wdn = ['Mon', 'Tue', 'Wed', 'Thu', 'Fri', 'Sat', 'Sun']
    lines = []
    for kind in CHURCH:
        wd = tt.get(kind) or {}
        days = [(w, x) for w, x in sorted((k, v) for k, v in wd.items() if k != 'any') if x['p'] >= 0.5]
        if wd.get('any'):
            lines.append('%s: any day, about %.1f a week, usually ~%s · its share is kept every day' % (NAMES[kind], wd['any']['p'], hm(wd['any']['usual'])))
        elif days:
            lines.append('%s: %s' % (NAMES[kind], ', '.join('%s ~%s' % (wdn[w], hm(x['usual'])) for w, x in days)))
        else:
            lines.append('%s: still learning (%d seen)' % (NAMES[kind], len(sc['ev'].get(kind) or {})))
    days = sorted(at for src, at, x in (sc.get('yt') or {}).values() if time.time() - at < 28 * 86400)
    if days:
        lines.append('%s: about %.1f videos a day, %.1f expected in the next 24 hours' % (NAMES['youtube'], len(days) / 28, yt_expected(24, sc)))
    day = datetime.now(DUBAI).strftime('%Y-%m-%d')
    L = sc['ledger'].get(day) or {}
    spent = ['%s %d (%d calls, %.0f min)' % (NAMES.get(k, k), v['n'], v['calls'], v['min']) for k, v in L.items() if isinstance(v, dict)]
    if L.get('recovered'):
        spent.append('recovered: ' + '; '.join(L['recovered']))
    up = ['%s ~%s' % (NAMES[k], at.strftime('%a %H:%M')) for k, at, p in due(24, sc)]
    for l in lines:
        log('📅 ' + l)
    log('⏱ today: %s · Gemini %d of about %s · kept for the church: %d' % ('; '.join(spent) or 'nothing yet', QUOTA.get('used', 0), QUOTA.get('cap') or '?', reserve_calls(sc)))
    bot('turbo_sched', carry=['%s %s · %s · %d run(s)' % (k.split('|')[0], k.split('|')[1], v.get('why', ''), v.get('runs', 0)) for k, v in CARRY.items()], table=lines, today=L, used=QUOTA.get('used', 0), cap=QUOTA.get('cap') or 0, reserve=reserve_calls(sc), next=up[:4],
        cost={k: v for k, v in sc['cost'].items()}, week={d: sc['ledger'][d] for d in sorted(sc['ledger'])[-7:]})
    # the QA: a message that always comes on this weekday and is now well past its latest time
    now = datetime.now(DUBAI)
    for kind, wd in tt.items():
        w = wd.get(now.weekday())
        if w and 'any' not in wd and w['p'] >= 0.8 and w['n'] >= 3 and now.hour + now.minute / 60 > w['late'] + 4 and not seen_on(sc, kind, now.strftime('%Y-%m-%d')):
            QA.append('ℹ️ %s has not been posted today (it usually is by %s): nothing to make yet' % (NAMES[kind], hm(w['late'])))


def tick(where):
    """v56: faithBOT's worker run by the helper (nothing waits on Google's triggers); the queue reported in the log."""
    t = bot('turbo_tick', timeout=420)
    if t.get('error') == 'unknown':  # v57: faithBOT older than v56: its queue only moves on Google's triggers
        if not OLD_BOT:
            OLD_BOT.append(1)
            QA.append('⚠️ faithBOT is still the old version: its queue does not move. Install the newest Code.gs and run setup once.')
        return {}
    if not t:
        QA.append('⚠️ faithBOT did not answer the helper (%s)' % where)
        return t
    after = t.get('after') or []
    log('⚙️ worker (%s): %d → %d jobs · triggers %s · minutes %s%s' % (where, t.get('before', 0), len(after), ','.join(sorted(set(t.get('triggers') or []))),
        t.get('minutes'), (' · error ' + t['error']) if t.get('error') else ''))
    for j in after[:12]:
        log('    · %s %s %s «%s» tries %s %s' % (j.get('stage'), j.get('kind'), j.get('date'), j.get('t'), j.get('tries'), j.get('err', '')))
    if t.get('error'):
        QA.append('⚠️ the worker stopped with an error: %s' % t['error'][:120])
    stuck = [j for j in after if j.get('stage') == 'failed' or (j.get('tries') or 0) >= 3]
    if stuck:
        for j in stuck[:4]:  # v60: one stable line per job (no counts or tries), so the admin is told once a day at most
            QA.append('⚠️ not going through: %s %s «%s» (%s)' % (j.get('kind'), j.get('date'), (j.get('t') or '')[:40], j.get('stage')))
    trig = set(t.get('triggers') or [])
    if 'morningPrayer' not in trig:
        QA.append('⚠️ the hourly trigger is missing: run setup once')
    # v60.1: no warnings about Google's daily minutes (the bot paces itself)
    return t


def qa_report(cfg):
    """v56: the QA, on GitHub (no faithBOT minutes): every church post seen in the last days must be in the library; the ministries must move."""
    try:
        now = bot('turbo_cfg') or {}
        have = set(now.get('have') or [])
        carry_update(have)  # v57: what is missing is carried over (first in the next run), what arrived is logged
        wait = memo().get('ytwait') or {}  # these are waited for on purpose
        old = [m for m in (now.get('ministries') or []) if m['id'] not in wait and m.get('pub') and time.time() - m['pub'] / 1000 > 3 * 86400]
        if old:
            log('ministries waiting more than 3 days: %d' % len(old))
            QA.append('⚠️ ministry videos waiting more than 3 days (oldest: %s %s)' % (old[0].get('channel', ''), old[0].get('date', '')))
    except Exception as e:
        QA.append('⚠️ QA could not run: %s' % str(e)[:100])
    QA[:] = list(dict.fromkeys(QA))  # v57: each finding once (the worker is looked at three times a run)
    if QA:
        log('🩺 QA:\n  ' + '\n  '.join(QA))
        bot('turbo_alert', lines=QA[:15])
    else:
        log('🩺 QA: all well')


# ---------------------------------------------------------------------- v57: the carry-over rule
# A Кафедра, Горница or morning word seen but not in the library after a run is carried over: logged with why (Gemini's daily
# limit, an error, stuck in faithBOT) and how many runs it has waited. Every next run (the next day too) makes the carried ones
# first, oldest first, then the day's new ones, then the ministries; a recovered one is logged with how late it came. A kind that
# missed for the daily limit has its share of the allowance kept larger from then on (it learns how much the church really needs).
CARRY = {}
FAIL = ['']  # why this run could not make one (the last reason seen)


def carry_load():
    CARRY.clear()
    CARRY.update(memo().get('carry') or {})
    for k in list(CARRY):  # v58: daily only: a carried message older than its window is let go
        try:
            kind, date = k.split('|')[:2]
            age = (datetime.now() - datetime.strptime(date, '%d.%m.%Y')).days
            if age > (MORNING_DAYS if kind == 'morning' else FRESH_DAYS):
                del CARRY[k]
        except Exception:
            pass


def carry_save():
    m = memo()
    m['carry'] = CARRY
    memo_save(m)


MORNING_DAYS = 2  # v58: the morning word: its day or the day after


def carry_days():
    """How far back the church is looked at: the usual ten days, or as far as the oldest carried message (21 at most)."""
    old = [datetime.strptime(k.split('|')[1], '%d.%m.%Y') for k in CARRY if re.match(r'^\w+\|\d\d\.\d\d\.\d{4}', k)]
    return min(FRESH_DAYS, max([FRESH_DAYS] + [(datetime.now() - d).days + 2 for d in old]))  # v58: never beyond the daily window


def carry_first(key):
    """Sort key: carried messages first (oldest first), then the rest in their own order."""
    c = CARRY.get(key)
    return (0, c.get('since', 0)) if c else (1, 0)


def carry_update(have):
    """After the run: what is still missing is carried (why, since when, how many runs); what arrived is logged as recovered."""
    names = {'kafedra': 'Кафедра', 'gornitsa': 'Горница', 'morning': 'Утреннее слово'}
    missing, told = [], set()
    for kind, date, posted in sorted(SEEN, key=lambda x: x[2] or 0):
        if (kind, date) in told or not posted or (time.time() - posted) / 3600 < 6:
            continue
        if (time.time() - posted) > (MORNING_DAYS if kind == 'morning' else FRESH_DAYS) * 86400:
            continue  # v59: older than the daily window (the timetable learner reads 9 weeks of history): not the QA's business
        told.add((kind, date))
        if not any(h.startswith('%s|%s' % (kind, date)) for h in have):
            missing.append((kind, date, posted))
    now_keys = set('%s|%s' % (k, d) for k, d, _ in missing)
    seen_keys = set('%s|%s' % (k, d) for k, d, _ in SEEN)
    scanned = SCANNED  # only the kinds whose channel was read to the end this run
    for key in list(CARRY):  # v60: carried but no longer seen as a lesson (a short clip, a deleted post): let go, quietly
        if key.split('|')[0] in scanned and key.split('|')[0] != 'kafedra' and not any(key.startswith(sk) for sk in seen_keys) and not any(h.startswith(key) for h in have):
            log('🧹 let go (not a lesson after all):', key)
            del CARRY[key]
    day = datetime.now(DUBAI).strftime('%Y-%m-%d')
    rec = []
    for key in list(CARRY):
        if key not in now_keys and any(h.startswith(key) for h in have):
            c = CARRY.pop(key)
            rec.append('%s %s (%d runs late, %s)' % (names.get(key.split('|')[0], key), key.split('|')[1], c.get('runs', 0), c.get('why', '')))
    for kind, date, posted in missing:
        key = '%s|%s' % (kind, date)
        c = CARRY.setdefault(key, {'since': time.time(), 'runs': 0, 'why': ''})
        c['runs'] += 1
        c['why'] = FAIL[0] or c.get('why') or 'not made yet'
        c['posted'] = posted
        if 'Gemini' in c['why'] or 'limit' in c['why']:
            sched_put(lambda sc, k=kind: sc['cost'].setdefault(k, {}).update(qfail=sc['cost'].get(k, {}).get('qfail', 0) + 1, qat=time.time()))
    for key in list(CARRY):  # older than three weeks: given up on, and said so
        if time.time() - CARRY[key].get('since', time.time()) > 21 * 86400:
            QA.append('⚠️ %s %s could not be made in three weeks (%s): please look at it' % (names.get(key.split('|')[0], key), key.split('|')[1], CARRY[key].get('why', '')))
            del CARRY[key]
    carry_save()
    if rec:
        log('✅ recovered: ' + '; '.join(rec))
        sched_put(lambda sc: sc['ledger'].setdefault(day, {}).setdefault('recovered', []).extend(rec))
    for kind, date, posted in missing:
        c = CARRY['%s|%s' % (kind, date)]
        log('↪️ %s %s missing (posted %d h ago) · %s · %d run(s)' % (names.get(kind, kind), date, (time.time() - posted) / 3600, c['why'], c['runs']))
        if c['runs'] >= 2:  # v60: one missed run is normal (it is made first in the next); the line never changes, so faithBOT tells the admin once a day at most
            QA.append('⚠️ %s %s not in the library yet · carried over: first in the next run · %s' % (names.get(kind, kind), date, c['why']))
    return missing


def fresh(cfg, have):
    """v51: the newest Кафедра, Горница and morning words first, before any archive work."""
    LAST_SCAN[0] = time.time()  # v57
    try:
        if cfg.get('end'):
            rutube_kafedra(cfg, have, FRESH_DAYS)
        asyncio.run(telegram(cfg, have, ['gornitsa', 'morning'], FRESH_DAYS))
    except Daily as e:
        log('⏸ Gemini\'s free daily limit: the next run continues', e)
        FAIL[0] = 'Gemini\'s daily limit'
        return False
    return True


def kkey(date, speaker):
    """A Кафедра is known by its date and preacher (both preach on some Sundays)."""
    return 'kafedra|%s|%s' % (date, 'o' if re.search(r'Ольг|Olga', speaker or '', re.I) else 'a')


MONTHS = {'январ': 1, 'феврал': 2, 'март': 3, 'апрел': 4, 'ма': 5, 'июн': 6, 'июл': 7, 'август': 8, 'сентябр': 9, 'октябр': 10, 'ноябр': 11, 'декабр': 12}


def title_date(t):
    """The preached date written in the title: 01.11.2026 · 16.09.18 · 3 февраля 2019 · 23/апреля/2017; else ''."""
    m = re.search(r'(\d{1,2})\.(\d{1,2})\.(\d{4}|\d{2})\b', t)
    if m:
        y = m[3] if len(m[3]) == 4 else '20' + m[3]
        return '%02d.%02d.%s' % (int(m[1]), int(m[2]), y)
    m = re.search(r'(\d{1,2})\s*[/ ]\s*([а-яё]+)\s*[/ ]\s*(\d{4})', t.lower())
    if m:
        mon = next((n for k, n in sorted(MONTHS.items(), key=lambda x: -len(x[0])) if m[2].startswith(k)), 0)
        if mon:
            return '%02d.%02d.%s' % (int(m[1]), mon, m[3])
    return ''


def rutube_list():
    out, page = [], 1
    while page < 60:
        r = requests.get('https://rutube.ru/api/video/person/%s/?page=%d&page_size=20' % (RUTUBE, page), timeout=30, headers={'User-Agent': 'Mozilla/5.0'}).json()
        for v in r.get('results') or []:
            t = v.get('title') or ''
            up = t.upper()
            if not ('АНДРЕЙ' in up or 'ОЛЬГА' in up) or 'ПОЗДРАВ' in up or (v.get('duration') or 0) < 15 * 60:
                continue
            date = title_date(t)
            title = re.sub(r'^\s*(пастор|епископ)\s+(ольга|андрей)\s+матюжов\w*\s*[-–:]\s*', '', t, flags=re.I)
            title = re.sub(r'\s*(\||//|-)?\s*(пастор|епископ)\s+(ольга|андрей)\s+#?матюжов\w*.*$', '', title, flags=re.I)
            title = re.split(r'\s+\d{1,2}\.\d{1,2}\.\d{2,4}|\s+//', title)[0].strip(' |«»"-').strip()
            title = title[:1].upper() + title[1:].lower() if title.isupper() else title
            out.append({'id': v['id'], 'title': title or t[:80], 'date': date or datetime.fromisoformat(v['created_ts']).strftime('%d.%m.%Y'), 'dated': bool(date),
                        'len': v.get('duration') or 0, 'pub': v.get('publication_ts') or v.get('created_ts') or '', 'speaker': 'Пастор Ольга Матюжова' if 'ОЛЬГА' in up else 'Епископ Андрей Матюжов'})
        if not r.get('has_next'):
            break
        page += 1
    return out  # newest first


def rutube_audio(vid):
    """A Rutube video as a small MP3 (mono, 32 kbit/s: about 8 MB an hour), or None."""
    src = os.path.join(TMP, 'rt')
    for f in glob.glob(src + '*'):
        os.remove(f)
    r = subprocess.run([sys.executable, '-m', 'yt_dlp', '-q', '--no-warnings', '-f', 'worstaudio/worst', '-o', src + '.%(ext)s',
                        'https://rutube.ru/video/%s/' % vid], capture_output=True, text=True, timeout=1500)
    got = [f for f in glob.glob(src + '.*') if not f.endswith('.part')]
    if r.returncode != 0 or not got:
        log('  · Rutube download failed:', (r.stderr or '').strip()[-120:])
        return None
    mp3 = src + '-a.mp3'
    subprocess.run(['ffmpeg', '-nostdin', '-loglevel', 'error', '-y', '-i', got[0], '-vn', '-ac', '1', '-ar', '16000', '-b:a', '32k', mp3], check=True)
    os.remove(got[0])
    return mp3


def rutube_kafedra(cfg, have, fresh_days=0):
    """v40: every Кафедра from Rutube as small audio (about 8 MB an hour): fast, and no daily YouTube limit."""
    try:
        todo = [v for v in rutube_list() if 'rt:' + v['id'] not in have and not (v['dated'] and kkey(v['date'], v['speaker']) in have)]
        if fresh_days:  # v51: the new Кафедра only
            fd = max(fresh_days, carry_days())
            todo = [v for v in todo if recent_date(v['date'], fd) or pub_ts(v) > time.time() - fd * 86400]  # v57: by when it came out on Rutube too (a late upload, or no date in its title)
            todo.sort(key=lambda v: carry_first('kafedra|' + v['date']))  # v57: the carried-over first
            try:  # v56: the QA checks each new Кафедра reached the library; v57: from its real publication time (the learner too)
                for v in rutube_list():
                    if recent_date(v['date'], fresh_days) or pub_ts(v) > time.time() - fresh_days * 86400:
                        SEEN.append(('kafedra', v['date'], pub_ts(v) or datetime.strptime(v['date'], '%d.%m.%Y').timestamp() + 36 * 3600))
            except Exception:
                pass
    except Exception as e:
        log('Rutube: list failed:', str(e)[:120])
        return
    if not fresh_days:
        bot('turbo_totals', totals={'kafedra': len(todo) + sum(1 for h in have if h.startswith('kafedra|'))})
    log('kafedra (Rutube): %d to do%s' % (len(todo), ' (new)' if fresh_days else ''))
    for v in todo:
        if left_min() < 25 or (not fresh_days and not rest_gate()):  # v55: the archive stops at the day's reserve
            return
        log('📝 kafedra', v['date'], v['speaker'].split()[-1], v['title'][:60])
        try:
            mp3 = rutube_audio(v['id'])
            if not mp3:
                continue
            item_start('kafedra')  # v57
            tr, total = transcribe_audio(mp3, cfg['transcribe'])
            os.remove(mp3)
            if len(tr) < 200:
                log('  · no speech found')
                continue
            res = notes({'kind': 'kafedra', 'title': v['title'], 'date': v['date'], 'speaker': v['speaker'], 'rt': v['id']}, tr, total)
            log('  ✅' if res.get('ok') else '  · %s' % str(res)[:100])
            item_end(bool(res.get('ok')), total)
            have.add('rt:' + v['id'])
            if v['dated']:
                have.add(kkey(v['date'], v['speaker']))
        except Daily as e:
            log('⏸', e)
            FAIL[0] = 'Gemini\'s daily limit'
            raise
        except Exception as e:
            log('  ⚠️', str(e)[:160])
            FAIL[0] = 'error: ' + str(e)[:60]


# ---------------------------------------------------------------------- v70: older Кафедра and Горница, quietly into the library
# Newest first, everything missing before these dates, until the day faithBOT gives (cfg['back']); then nothing is left of it.
# Only after everything new, only on the first Gemini key (the second stays whole for what is new), and one is started only if it can be
# finished: in this run's time and in the day's calls, less what the church's messages and the ministries' videos still to come will need. What is ready of it is kept, so the next day goes on where it stopped.
BACK_FILE = os.path.join(PEND, 'back.json')
BACK_FROM = {'kafedra': '25.05.2026', 'gornitsa': '28.06.2025'}  # the Кафедра of January to May 2026 that were missed come first
BACK_RUN = 40  # minutes of a run in which old ones are started: the next hourly run looks for everything new on time


def dmy(d):
    return datetime.strptime(d, '%d.%m.%Y')


def back_save():
    os.makedirs(PEND, exist_ok=True)
    json.dump({k: v for k, v in BACK.items() if k != 'on'}, open(BACK_FILE, 'w', encoding='utf-8'), ensure_ascii=False)


async def old_gornitsa(cfg, mid=0):
    """The old Горница posts; or, with a post's number, its sound."""
    from telethon import TelegramClient
    from telethon.sessions import StringSession
    out = []
    async with TelegramClient(StringSession(os.environ['TG_SESSION']), int(os.environ['TG_API_ID']), os.environ['TG_API_HASH']) as client:
        await client.get_dialogs()
        for src in [x for x in cfg['sources'] if x['kind'] == 'gornitsa']:
            ch = str(src['ch'])
            entity = await client.get_entity(int(ch) if re.match(r'^-?\d+$', ch) else ch)
            if mid:
                return await fetch_post(client, await client.get_messages(entity, ids=mid))
            async for msg in client.iter_messages(entity, reply_to=src.get('topic') or None, offset_date=dmy(BACK_FROM['gornitsa'])):
                v = old_post(src, msg)
                if v:
                    out.append(v)
    return out


def old_post(src, msg):
    text = msg.message or ''
    sec = next((a.duration for a in (msg.document.attributes or []) if hasattr(a, 'duration')), 0) if msg.video else 0
    if not (msg.video or post_link(msg)) or (sec and sec < src['min'] * 60) or not re.search(src['need'], text, re.I) or re.search(r'форум|^\s*Начинаем|zoom\.us', text, re.I):
        return None
    title, date, sp = details(text, msg.date)
    m = re.search(r'\sот\s+(\d{1,2}\s+[а-яё]+\s+\d{4})', text.lower())  # «обучение от 15 февраля 2025»: the day it was held
    said = title_date(m[1]) if m else ''
    if said and abs((dmy(said) - msg.date.replace(tzinfo=None)).days) <= 14:
        date = said
    return {'k': 'gornitsa', 'id': msg.id, 'title': title, 'date': date, 'speaker': sp, 'len': sec}


def back_list(cfg, have):
    """Every old one still missing, newest first (made once: the past does not change)."""
    out = [{'k': 'kafedra', 'id': v['id'], 'title': v['title'], 'date': v['date'], 'speaker': v['speaker'], 'len': v['len']} for v in rutube_list()
           if not (v['dated'] and kkey(v['date'], v['speaker']) in have)] + asyncio.run(old_gornitsa(cfg))
    return sorted([v for v in out if dmy(v['date']) < dmy(BACK_FROM[v['k']])], key=lambda v: dmy(v['date']), reverse=True)


def back_path(v):
    return os.path.join(PEND, 'back-%s-%s.json' % (v['k'], v['id']))


def back_wait(v, d, t0, cfg):
    """Why this one is not started now ('' = it can be finished)."""
    mins = (v['len'] or 5400) / 60
    calls = 4 + (0 if d.get('transcript') else int(mins * 60 // CHUNK) + 1) - sum(1 for k in ('md', 'analysis', 'card', 'ru') if d.get(k))
    if time.time() - t0 > BACK_RUN * 60 or left_min() < 30 + mins * BACK.get('rate', 0.4) * 2:
        return 'run'
    if [x for x in due(0.7) if x[2] >= 0.5]:
        return 'church'
    if yt_expected(0.7) >= 0.5:
        return 'ministry'
    if BACK.get('cap') and QUOTA.get('used', 0) + BACK['calls'] + calls + reserve_calls() + reserve_ministries(cfg) > BACK['cap']:
        return 'day'
    return ''


def back_make(cfg, v, d):
    """One old recording: its sound, transcript, notes and card, then saved by faithBOT in short steps. True = it is in the library."""
    def save():
        json.dump(d, open(back_path(v), 'w', encoding='utf-8'), ensure_ascii=False)
    if not d.get('transcript'):
        path = rutube_audio(v['id']) if v['k'] == 'kafedra' else asyncio.run(old_gornitsa(cfg, v['id']))
        if not path:
            raise RuntimeError('no sound')
        try:
            tr, total = transcribe_audio(path, cfg['transcribe'])
        finally:
            os.remove(path)
        if len(tr) < 200:
            raise RuntimeError('no speech')
        d.update(transcript=tr, duration=int(total))
        save()
    meta = {'kind': v['k'], 'title': v['title'], 'date': v['date'], 'speaker': v['speaker'], 'transcript': d['transcript'], 'duration': d['duration']}
    if v['k'] == 'kafedra':
        meta['rt'] = v['id']
    write_up(d, meta, save)
    res = {}
    for _ in range(8):
        res = bot('turbo_done', **dict(d, **meta))
        if not res.get('more'):
            break
    if not (res.get('ok') or res.get('have')) and not res.get('busy') and res:
        raise RuntimeError('faithBOT: %s' % str(res)[:100])
    return bool(res.get('ok') or res.get('have'))


def backlog(cfg, have):
    until = cfg.get('back')
    if not until or datetime.now(DUBAI).date() > dmy(until).date():
        old = glob.glob(os.path.join(PEND, 'back*.json'))
        for f in old:
            os.remove(f)
        if old:
            log('📚 old recordings: finished, switched off')
        return
    if len(KEYS) < 2 or GKEY != KEYS[0]:
        return  # the first key is used up today: the rest is the church's
    BACK.clear()
    try:
        BACK.update(json.load(open(BACK_FILE, encoding='utf-8')))
    except Exception:
        BACK.update(done=[], fail={}, day='', calls=0, n=0, stop='')
    if not BACK.get('list'):
        BACK['list'] = back_list(cfg, have)
    t0, bad, why = time.time(), 0, ''
    todo = [v for v in BACK['list'] if v['id'] not in BACK['done'] and BACK['fail'].get(str(v['id']), 0) < 3 and ('rt:%s' % v['id'] if v['k'] == 'kafedra' else 'gornitsa|' + v['date']) not in have]
    left = len(todo)
    for v in todo:
        if BACK['day'] != qday():
            if BACK['stop'] == 'day' and BACK.get('cap'):
                BACK['cap'] += 10  # yesterday ended with room to spare: a little more today
            BACK.update(day=qday(), calls=0, n=0, stop='')
        if BACK['stop'] == 'limit' or bad >= 2 or not church_again(cfg, have) or GKEY != KEYS[0]:
            break
        try:
            d = json.load(open(back_path(v), encoding='utf-8'))
        except Exception:
            d = {}
        why = back_wait(v, d, t0, cfg)
        if why:
            BACK['stop'] = 'day' if why == 'day' else BACK['stop']  # less is still to come later in the day: every run looks again
            break
        log('📚 %s %s %s (%d min)' % (NAMES[v['k']], v['date'], v['title'][:60], v['len'] / 60))
        t1, whole = time.time(), not d
        BACK['on'] = True
        try:
            if not back_make(cfg, v, d):
                bad = 2  # faithBOT is not answering: all is kept, the next run saves it
                continue
            bad = 0
            left -= 1
            BACK['n'] += 1
            BACK['done'].append(v['id'])
            os.remove(back_path(v))
            log('  ✅')
            if whole and v['len']:
                BACK['rate'] = round(BACK.get('rate', 0.4) * 0.6 + (time.time() - t1) / v['len'] * 0.4, 3)
        except Daily as e:
            if SLOW:  # Google was only busy: the next run tries again
                bad = 2
            else:
                used = QUOTA.get('used', 0) + BACK['calls']
                BACK.update(stop='limit', cap=int((BACK['cap'] + used) / 2) if BACK.get('cap') else used)
        except Exception as e:
            bad += 1
            BACK['fail'][str(v['id'])] = BACK['fail'].get(str(v['id']), 0) + 1
            log('  · not now:', str(e)[:140])
        finally:
            BACK['on'] = False
            back_save()
    back_save()
    log('📚 old recordings: %d today, %d in all, %d to go%s · kept: %d for the church, %d for the ministries · Gemini %d of about %s on the first key' % (BACK['n'], len(BACK['done']), left,
        ' · the rest after 12:00' if BACK['stop'] == 'limit' else {'church': ' · a church message is due', 'ministry': ' · a ministry video is due', 'day': ' · the rest of the day is kept'}.get(why, ''),
        reserve_calls(), reserve_ministries(cfg), QUOTA.get('used', 0) + BACK['calls'], BACK.get('cap') or '?'))


# ---------------------------------------------------------------------- v43: a picture and a link for every Кафедра
def rt_links(cfg):
    """Кафедра notes with no video: found on Rutube by date and preacher (a picture and a link in the app)."""
    items = cfg.get('nort') or []
    if not items:
        return
    try:
        vids = rutube_list()
    except Exception as e:
        log('Rutube links: list failed:', str(e)[:100])
        return
    by = {kkey(v['date'], v['speaker']): v['id'] for v in vids if v['dated']}
    day = {}
    for v in vids:
        day.setdefault(v['date'], []).append(v)

    def near(d, k):  # the same preacher a few days before or after (a late upload)
        try:
            t = datetime.strptime(d, '%d.%m.%Y')
        except ValueError:
            return ''
        for off in (1, -1, 2, -2, 3, -3):  # v50: an upload up to three days late or early
            dd = (t + __import__('datetime').timedelta(days=off)).strftime('%d.%m.%Y')
            for v in day.get(dd, []):
                if kkey(dd, v['speaker']).endswith(k):
                    return v['id']
        return ''
    n = 0
    for it in items:
        sp = it.get('speaker', '') or ''
        known = bool(re.search(r'Андре|Andre|Ольг|Olga', sp, re.I))
        k = kkey(it['date'], sp)
        rt = by.get(k, '') if known else ''
        if not rt and not known and len(day.get(it['date'], [])) == 1:  # preacher unknown: the only video of that day
            rt = day[it['date']][0]['id']
        if not rt and known:
            rt = near(it['date'], k[-2:])
        bot('turbo_rtlink', id=it['id'], rt=rt)
        n += 1 if rt else 0
    log('Rutube links: %d of %d Кафедра linked' % (n, len(items)))


# ---------------------------------------------------------------------- v41: every church message gets its transcript
async def transcripts(cfg):
    """Notes without a transcript (often older ones): the recording is found (Rutube, the church's Telegram, YouTube),
    transcribed word for word with timestamps, and faithBOT saves it as a Google Doc next to the notes."""
    items = cfg.get('notr') or []
    if not items:
        return
    log('transcripts: %d messages have none yet' % len(items))
    rt, posts, client = None, None, None
    try:
        for it in items:
            if left_min() < 20:
                return
            path, total, tr = None, 0, ''
            try:
                if it['kind'] == 'kafedra':
                    vid = it.get('rt')
                    if not vid:
                        if rt is None:
                            rt = rutube_list()
                        m = next((v for v in rt if v['dated'] and kkey(v['date'], v['speaker']) == kkey(it['date'], it.get('speaker', ''))), None)
                        vid = m['id'] if m else None
                    if vid:
                        path = rutube_audio(vid)
                elif it['kind'] in ('gornitsa', 'morning'):
                    if posts is None:
                        client, posts = await post_index(cfg)
                    msg = posts.get('%s|%s' % (it['kind'], it['date']))
                    if msg:
                        path = await fetch_post(client, msg)
                if path:
                    log('🗒', it['kind'], it['date'], it['title'][:60])
                    tr, total = transcribe_audio(path, cfg['transcribe'])
                    os.remove(path)
                elif it.get('yt') and not YT_SPENT:
                    log('🗒 (YouTube)', it['kind'], it['date'], it['title'][:60])
                    tr, total = transcribe_youtube(it['yt'], 0, cfg['transcribe'])
                if len(tr) >= 200:
                    r = bot('turbo_trsave', id=it['id'], transcript=tr, duration=int(total))
                    log('  ✓ transcript saved' if r.get('ok') else '  · %s' % str(r)[:100])
                else:
                    bot('turbo_trmiss', id=it['id'])
                    log('  · recording not found:', it['kind'], it['date'])
            except Daily:
                if YT_SPENT and not all(m in SPENT for m in WRITE_MODELS):
                    continue  # only YouTube's daily allowance: the next one may be on Rutube or Telegram
                raise
            except Exception as e:
                log('  ⚠️', str(e)[:160])
                bot('turbo_trmiss', id=it['id'])
    finally:
        if client:
            await client.disconnect()


async def post_index(cfg):
    """Every Горница and morning word post of the church's Telegram, by kind and date (the newest post of a day wins)."""
    from telethon import TelegramClient
    from telethon.sessions import StringSession
    client = TelegramClient(StringSession(os.environ['TG_SESSION']), int(os.environ['TG_API_ID']), os.environ['TG_API_HASH'])
    await client.connect()
    await client.get_dialogs()
    out = {}
    for src in [x for x in cfg.get('sources') or [] if x['kind'] in ('gornitsa', 'morning')]:
        ch = str(src['ch'])
        entity = await client.get_entity(int(ch) if re.match(r'^-?\d+$', ch) else ch)
        need, skip = re.compile(src['need'], re.I), re.compile(r'форум|^\s*Начинаем|zoom\.us', re.I)  # v51: never a forum post
        async for msg in client.iter_messages(entity, reply_to=src.get('topic') or None):
            text = msg.message or ''
            if not (msg.video or post_link(msg)) or not need.search(text) or skip.search(text):
                continue
            _, date, _ = details(text, msg.date)
            out.setdefault('%s|%s' % (src['kind'], date), msg)
    return client, out


# ---------------------------------------------------------------------- v41: the mentor's night study
def night(cfg):
    """Dubai night (22:00–07:00): nobody is waiting for the bot."""
    a, b = cfg.get('night') or [22, 7]
    h = (datetime.now(timezone.utc).hour + int(cfg.get("tz", 4))) % 24
    return h >= a or h < b


WIKI_IMG = {}


def loads_loose(text):
    """v53: JSON from a model, mended when it has stray backslashes or text around it."""
    body = text[text.find('{'):text.rfind('}') + 1]
    try:
        return json.loads(body, strict=False)
    except Exception:
        return json.loads(re.sub(r'\\(?!["\\/bfnrtu])', r'\\\\', body), strict=False)


def wiki_film(title, year, kind):
    """v49: the English Wikipedia summary of a film or series (the best match among the usual page names)."""
    names = ['%s (%s %s)' % (title, year, 'TV series' if kind == 'series' else 'film')] if year else []
    names += ['%s (%s)' % (title, 'TV series' if kind == 'series' else 'film'), title]
    for n in names:
        try:
            r = requests.get('https://en.wikipedia.org/api/rest_v1/page/summary/' + requests.utils.quote(n.replace(' ', '_')), timeout=20,
                             headers={'User-Agent': 'faithBOT-helper/1.0 (church film library)'})
            if r.status_code == 200:
                j = r.json()
                ex = j.get('extract') or ''
                if j.get('type') != 'disambiguation' and re.search(r'\b(film|movie|series|documentary|animated|television)\b', ex, re.I):
                    WIKI_IMG[title] = (j.get('originalimage') or j.get('thumbnail') or {}).get('source', '')  # v53: its poster
                    return j.get('title') or n, ex
        except Exception:
            pass
        time.sleep(1)
    return '', ''


def films(cfg):
    """v49: describes the films waiting in the library (Wikipedia + a light model), so faithBOT spends no minutes on them."""
    todo, base = cfg.get('films') or [], cfg.get('filmprompt') or ''
    if not todo or not base:
        return
    n, t0 = 0, time.time()
    for f in todo[:60]:
        if time.time() - t0 > 900 or left_min() < 30:
            break
        title, intro = wiki_film(f['en'], f.get('year'), f.get('kind'))
        prompt = (base.replace('{KIND}', 'series' if f.get('kind') == 'series' else 'film').replace('{TITLE}', f['en'])
                  .replace('{YEAR}', str(f.get('year') or '?')).replace('{EN}', intro or '(not found)').replace('{REC}', '(none)').replace('{RU}', '(not found)'))
        try:
            text, _ = gemini(FAST_MODELS, [{'text': prompt}], max_tokens=6144, as_json=True)
            r = loads_loose(text)
        except Daily:
            break
        except Exception as e:
            log('  · film %s: %s' % (f['en'], str(e)[:80]))
            continue
        out = bot('turbo_film', id=f['id'], r=r, wiki=title, img=WIKI_IMG.get(f['en'], ''))
        n += 1 if out.get('ok') else 0
    log('🎬 films described: %d of %d waiting' % (n, len(todo)))


def film_pics(cfg):
    """v53: a poster for every film that has none (from its Wikipedia page; no AI needed)."""
    todo = cfg.get('filmpics') or []
    if not todo:
        return
    got = []
    for f in todo:
        if left_min() < 20:
            break
        wiki_film(f['en'], f.get('year'), f.get('kind'))
        if WIKI_IMG.get(f['en']):
            got.append({'id': f['id'], 'img': WIKI_IMG[f['en']]})
    if got:
        r = bot('turbo_filmpics', items=got)
        log('🖼 film posters: %d found of %d (%s)' % (len(got), len(todo), 'saved' if r.get('ok') else r))


def study(cfg):
    if cfg.get('key2busy'):  # v45: the live bot is on the second key: leave its quota to the members
        log('study: the bot is using the second key, waiting'); return
    """Each Кафедра, Горница, morning word and YouTube ministry read in full once, written up for the Pastor (quietly)."""
    n = 0
    for it in cfg.get('study') or []:
        if left_min() < 10 or not night(cfg):
            break
        src = bot('turbo_src', id=it['id'])
        if src.get('gone'):
            continue
        if src.get('empty') or not src.get('prompt'):
            bot('turbo_stskip', id=it['id'])
            continue
        try:
            text, _ = gemini(WRITE_MODELS, [{'text': src['prompt']}], max_tokens=12288)
            text = re.sub(r'\n```\s*$', '', re.sub(r'^```(?:markdown|md)?\s*\n', '', text.strip())).strip()
            r = bot('turbo_study', id=it['id'], text=text)
            if r.get('ok'):
                n += 1
                log('🌙 studied:', it['kind'], it['date'], it['title'][:50])
        except Daily:
            raise
        except Exception as e:
            log('  · study skipped:', str(e)[:100])
            bot('turbo_stskip', id=it['id'])
    return n


def quiet(cfg):
    """v41: missing transcripts, older notes in the new format, and at night the study. After 21 Nov this is all that runs."""
    try:
        rt_links(cfg)  # v43
        redo(cfg)
        asyncio.run(transcripts(cfg))
        rounds = 0
        while night(cfg) and left_min() > 10 and rounds < 30:
            rounds += 1
            if not study(cfg):
                break
            cfg = bot('turbo_cfg')
    except Daily as e:
        log('⏸ Gemini\'s free daily limit: the next run continues', e)


def main():
    if not (URL and KEY and GKEY):
        sys.exit('FAITHBOT_URL, FAITHBOT_KEY and GEMINI_KEY are needed (GitHub → Settings → Secrets).')
    global LIMIT_MIN
    os.makedirs(PEND, exist_ok=True)
    quota_load()  # v55: today's allowance so far, and the share kept for the church's own new messages
    try:  # v52: the ministries' new videos into faithBOT's queue first (never waiting on faithBOT's own hourly check)
        q = bot('turbo_ytscan', timeout=330)
        if q.get('down'):  # v71: YouTube's feed is out: the newest videos from the channels' own pages
            vids = yt_newest(q['down'])
            log('🕊️ YouTube\'s feed does not answer for %d ministries: %d recent videos read on their pages' % (len(q['down']), len(vids)))
            q = bot('turbo_ytscan', timeout=330, vids=vids) if vids else q
        if q.get('added'):
            log('🕊️ %d new ministry videos queued' % q['added'])
    except Exception:
        pass
    for _ in range(3):  # v52: the library put right (names «Title - date - speaker», no duplicates), a few minutes a run until done
        r = bot('turbo_fix', timeout=330)
        if r.get('renamed'):
            log('📇 %d messages renamed and tidied' % r['renamed'])
        if not r.get('ok') or r.get('done'):
            break
    try:  # v55: the quality check every run: copies, transcripts filed as notes, own files read back in, titles, speakers
        q = bot('turbo_qc', timeout=330)
        if q.get('restored'):
            log('📇 library restored: %s' % q['restored'])
        if q.get('fixed'):
            log('🧪 quality check: %d fixed, %d to watch' % (q['fixed'], q.get('warn', 0)))
    except Exception:
        pass
    cfg = bot('turbo_cfg')
    if cfg.get('transcribe') and not cfg.get('pause') or cfg.get('after'):  # v56: always daily mode now (the archive is closed, even before faithBOT v56 says so)
        cfg['after'] = cfg['daily'] = True
    if cfg.get('after') and cfg.get('daily'):  # v56: the archive is closed: the church's daily messages, then the ministries, nothing else
        log('Daily mode: the church\'s new Кафедра, Горница and morning words (last %d days), then the ministries.' % FRESH_DAYS)
        log('🔑 %d Gemini key(s) ready (each with its own free daily allowance)' % len(KEYS))
        carry_load()  # v57: the carried-over church messages, first in this run
        if CARRY:
            log('↪️ carried over from earlier runs (made first): ' + ', '.join('%s (%s, %d runs)' % (k, v.get('why', ''), v.get('runs', 0)) for k, v in sorted(CARRY.items(), key=lambda x: x[1].get('since', 0))))
        tick('start')  # anything already waiting in faithBOT's queue is finished first
        cfg = bot('turbo_cfg') or cfg
        have = HAVE
        have.update(cfg.get('have') or [])
        # v56: the helper's own memory counts only for older things: a recent church message is had only when faithBOT really has it
        church = ('kafedra|', 'gornitsa|', 'morning|')
        have.update(k for k in memo().get('done', []) if OLD_BOT or not (k.startswith(church) and recent(k.split('|')[1])) and not k.startswith('rt:'))  # v57: a Rutube id is had only when faithBOT has it (its list carries every one)  # v57: with an old faithBOT, nothing is re-made into its stopped queue
        try:
            run_pending(have, fresh_only=True)  # transcripts already made of the last days: their notes first
        except Daily as e:
            log('⏸', e)
        ok = fresh(cfg, have)
        learn(cfg)  # v57: when each church message comes out, from what was just seen (and the channels' history once a week)
        try:
            learn_ministries()  # and the ministries' videos
        except Exception as e:
            log('📅 ministries: not learned (%s)' % str(e)[:100])
        tick('after the church')
        if OLD_BOT:
            log('⏸ faithBOT is the old version: nothing more is made until the newest Code.gs is installed (its queue does not move)')
            ok = False
        if ok and ministries(cfg, have):
            try:
                run_pending(have, fresh_only=True)
            except Daily as e:
                log('⏸', e)
            editions(cfg)
        if ok:
            try:
                backlog(cfg, have)  # v70: older Кафедра and Горница, quietly, with what the day has left
            except Exception as e:
                log('📚 old recordings: stopped for this run (%s)' % str(e)[:120])
        film_pics(cfg)  # no AI
        if ok:
            linger(cfg, have)  # v57: one due in the next half hour: waited for and made at once
        learn_seen()
        tick('end')
        qa_report(cfg)  # v57: first, so the carried-over list is current in the report
        sched_report()
        quota_save()
        shutil.rmtree(TMP, ignore_errors=True)
        return
    if cfg.get('after'):  # v41: the archive is closed (21 Nov 2026); transcripts, rewrites and the night study go on
        log('The archive is closed: missing transcripts, rewrites and the night study only.')
        quiet(cfg)
        shutil.rmtree(TMP, ignore_errors=True)
        return
    if cfg.get('ended'):
        print('The archive is closed (22 Nov 2026, 18:00 Dubai): faithBOT now makes notes only of new recordings. Nothing to do.')
        return
    if cfg.get('pause'):
        sys.exit('Paused by faithBOT.')
    LIMIT_MIN = min(LIMIT_MIN, float(cfg.get('minutes') or LIMIT_MIN))
    if cfg.get('light'):
        log('light pace: %d minutes today' % LIMIT_MIN)
    if not cfg.get('transcribe'):
        sys.exit('faithBOT did not answer (is v39 installed?): %s' % str(cfg)[:200])
    have = HAVE
    have.update(cfg.get('have') or [])
    have.update(memo().get('done', []))  # v45
    for path in glob.glob(os.path.join(PEND, '*.json')):  # still waiting: never transcribed again in this run
        try:
            m = json.load(open(path, encoding='utf-8'))['meta']
            have.add('%s|%s' % (m.get('kind'), m.get('date')))
            if m.get('rt'):
                have.add('rt:' + m['rt'])
            if m.get('yt'):
                have.add('yt:' + m['yt'])  # v52: a ministry video waiting for its notes is not transcribed again
        except Exception:
            pass
    try:  # v55: the church's own new messages whose notes are still to write: before anything else
        run_pending(have, fresh_only=True)
    except Daily as e:
        log('⏸', e)
    if not cfg.get('pause') and not fresh(cfg, have):  # v51: the new recordings, before anything else
        quota_save()
        shutil.rmtree(TMP, ignore_errors=True)
        return
    rt_links(cfg)  # v43: pictures and links for the Кафедра (a few seconds, no AI)
    film_pics(cfg)  # v53: posters for every film (no AI)
    # v55: everything below uses the AI allowance: only while the day's reserve for the church's own new messages is untouched
    if rest_gate() and not ministries(cfg, have):  # v52: then the YouTube ministries, in your order, newest first
        quota_save()
        shutil.rmtree(TMP, ignore_errors=True)
        return
    if rest_gate():
        try:
            run_pending(have)  # v44: transcripts already made (only their notes to write); v52: after the new recordings
        except Daily as e:
            log('⏸', e)
    if rest_gate():
        editions(cfg)  # v51: Russian editions for every message
    if rest_gate():
        redo(cfg)  # v39: the notes you already have, in the new format (no transcription needed: quick)
    if rest_gate():
        films(cfg)  # v49: the film library's descriptions: last, they matter least
    rounds = 0
    while left_min() > 10 and rounds < 50 and rest_gate():
        rounds += 1
        try:  # v50 order: Кафедра first (Rutube audio, then any only on YouTube), then Горница, then the morning words
            if cfg.get('end'):  # faithBOT v40 or newer (it knows Rutube ids and the two preachers of one day)
                rutube_kafedra(cfg, have)
            kafedra(cfg, have)
            asyncio.run(telegram(cfg, have, ['gornitsa']))
            asyncio.run(telegram(cfg, have, ['morning']))
        except Daily as e:
            log('⏸ Gemini\'s free daily limit: the next run continues', e)
            break
        cfg = bot('turbo_cfg')
        if cfg.get('pause') or not (cfg.get('yt') and not YT_SPENT) or left_min() < 40:
            break
    if left_min() > 20 and not cfg.get('pause') and not all(m in SPENT for m in WRITE_MODELS) and rest_gate():
        quiet(cfg)  # v41: time left in this run: missing transcripts, then the night study
    quota_save()
    shutil.rmtree(TMP, ignore_errors=True)


if __name__ == '__main__':
    main()
