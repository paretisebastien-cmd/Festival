#!/usr/bin/env python3
"""Surveille les sites officiels listés dans data.json.

Pour chaque entrée avec un lien :
  - teste que le lien répond (et note les redirections) ;
  - détecte si les phrases importantes de la page (date limite, candidatures...) ont changé ;
  - repère les dates proches de ces mots et les propose comme SUGGESTIONS.

Le script n'écrit jamais dans "dl", "verified" ni "url" : seules les clés "check" et "sug" sont ajoutées.
Il produit aussi un rapport Markdown, utilisé pour ouvrir un ticket GitHub.
"""
import argparse, datetime as dt, gzip, hashlib, json, os, re, ssl, sys, time, urllib.error, urllib.parse, urllib.request
from concurrent.futures import ThreadPoolExecutor
from html.parser import HTMLParser
from urllib.parse import urlparse

UA = 'Mozilla/5.0 (compatible; VerifFestivalsPhoto/1.0)'
MAX_BYTES = 1_500_000
SOCIAL = ('facebook.com', 'fb.com', 'instagram.com', 'twitter.com', 'x.com', 'linkedin.com', 'tiktok.com')
BLOCKED = (401, 403, 429, 999)
MONTHS = {'janvier': 1, 'janv': 1, 'février': 2, 'fevrier': 2, 'févr': 2, 'mars': 3, 'avril': 4, 'mai': 5, 'juin': 6,
          'juillet': 7, 'juil': 7, 'août': 8, 'aout': 8, 'septembre': 9, 'sept': 9, 'octobre': 10, 'novembre': 11,
          'décembre': 12, 'decembre': 12, 'january': 1, 'february': 2, 'march': 3, 'april': 4, 'may': 5, 'june': 6,
          'july': 7, 'august': 8, 'september': 9, 'october': 10, 'november': 11, 'december': 12}
MON = '|'.join(sorted(MONTHS, key=len, reverse=True))
KW = re.compile(r"date limite|avant le|jusqu.au|cl[oô]ture|deadline|candidatur|d[ée]p[oô]t|inscription|appel [àa]|call for|submission|submit|closing", re.I)
STRONG = re.compile(r"date limite|deadline|avant le|jusqu.au|cl[oô]ture|closing", re.I)
D_FR = re.compile(rf"\b(\d{{1,2}})(?:er)?\s+({MON})\.?(?:\s+(\d{{4}}))?", re.I)
D_EN = re.compile(rf"\b({MON})\.?\s+(\d{{1,2}})(?:st|nd|rd|th)?,?\s+(\d{{4}})", re.I)
D_NUM = re.compile(r"\b(\d{1,2})[/.](\d{1,2})[/.](\d{4})\b")


class Text(HTMLParser):
    BLOCK = {'p', 'div', 'br', 'li', 'tr', 'h1', 'h2', 'h3', 'h4', 'section', 'article', 'td', 'ul', 'ol', 'table'}

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.out, self.skip, self.title, self.in_title = [], 0, '', False

    def handle_starttag(self, tag, attrs):
        if tag in ('script', 'style', 'noscript', 'svg'):
            self.skip += 1
        elif tag == 'title':
            self.in_title = True
        elif tag in self.BLOCK:
            self.out.append('\n')

    def handle_endtag(self, tag):
        if tag in ('script', 'style', 'noscript', 'svg'):
            self.skip = max(0, self.skip - 1)
        elif tag == 'title':
            self.in_title = False
        elif tag in self.BLOCK:
            self.out.append('\n')

    def handle_data(self, data):
        if self.in_title:
            self.title += data
        elif not self.skip:
            self.out.append(data)


def fetch(url):
    """Retourne (statut, url_finale, texte). statut : code HTTP ou None si erreur réseau."""
    req = urllib.request.Request(url, headers={'User-Agent': UA, 'Accept-Language': 'fr,en;q=0.8'})
    try:
        with urllib.request.urlopen(req, timeout=20, context=ssl.create_default_context()) as r:
            raw = r.read(MAX_BYTES)
            ctype = r.headers.get('Content-Type', '')
            enc = re.search(r'charset=([\w-]+)', ctype)
            txt = raw.decode(enc.group(1) if enc else 'utf-8', errors='replace') if ('html' in ctype or 'text' in ctype) else ''
            return r.status, r.geturl(), txt
    except urllib.error.HTTPError as e:
        return e.code, url, ''
    except Exception as e:  # réseau, certificat, délai dépassé...
        return None, url, str(e)[:120]


def sentences(html):
    p = Text()
    try:
        p.feed(html)
    except Exception:
        pass
    lines = []
    for block in ''.join(p.out).split('\n'):
        for s in re.split(r'(?<=[.!?])\s+(?=[A-ZÀ-Ý])', re.sub(r'\s+', ' ', block).strip()):
            if len(s) > 3:
                lines.append(s)
    return p.title.strip(), lines


def dates_in(line, today):
    found = []
    for m in D_FR.finditer(line):
        d, mo, y = int(m.group(1)), MONTHS[m.group(2).lower().rstrip('.')], m.group(3)
        found.append((d, mo, int(y) if y else None))
    for m in D_EN.finditer(line):
        found.append((int(m.group(2)), MONTHS[m.group(1).lower().rstrip('.')], int(m.group(3))))
    for m in D_NUM.finditer(line):
        found.append((int(m.group(1)), int(m.group(2)), int(m.group(3))))
    out = []
    for d, mo, y in found:
        try:
            if y is None:
                y = today.year
                if dt.date(y, mo, d) < today - dt.timedelta(days=30):
                    y += 1
            out.append(dt.date(y, mo, d))
        except ValueError:
            continue
    return out


# ---------- IA gratuite : GitHub Models (jeton fourni par GitHub Actions, permission "models: read") ----------
LLM_URL = os.environ.get('LLM_ENDPOINT', 'https://models.github.ai/inference/chat/completions')
MODEL = os.environ.get('MODEL', 'openai/gpt-4o-mini')
SYSTEM = ("Tu aides à surveiller des festivals et concours de photographie. Tu reçois des extraits du texte d'une page web. "
          "Réponds UNIQUEMENT par un objet JSON avec les clés : "
          "date_limite (AAAA-MM-JJ ou null) = date limite de dépôt des candidatures ou d'envoi des photos pour la prochaine édition ; "
          "phrase = la phrase EXACTE, copiée telle quelle de l'extrait, qui contient cette date ; "
          "edition = période de l'événement ou de la prochaine édition, en texte court, ou null. "
          "N'invente rien : si l'extrait ne donne pas clairement la date limite, mets null. Ne devine jamais l'année.")


class Quota(Exception):
    pass


def norm(s):
    return re.sub(r'\s+', ' ', s.lower()).strip(" «»\"'")


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *a, **k):
        return None  # on suit les redirections nous-mêmes, en gardant la méthode POST


_OPENER = urllib.request.build_opener(_NoRedirect)


def post_json(url, body, headers):
    for _ in range(4):
        try:
            with _OPENER.open(urllib.request.Request(url, data=body, headers=headers, method='POST'), timeout=60) as r:
                raw = r.read()
                if 'gzip' in r.headers.get('Content-Encoding', ''):
                    raw = gzip.decompress(raw)
                try:
                    return json.loads(raw.decode('utf-8', 'replace'))
                except ValueError:
                    raise RuntimeError(f"réponse non JSON (HTTP {r.status}, {r.headers.get('Content-Type', '')}, {r.geturl()}) : {raw[:200]!r}")
        except urllib.error.HTTPError as e:
            if e.code in (301, 302, 303, 307, 308) and e.headers.get('Location'):
                url = urllib.parse.urljoin(url, e.headers['Location'])
                continue
            raise
    raise RuntimeError('trop de redirections')


def ask_llm(token, name, ctx, today):
    title, keylines, _ = ctx
    extrait = (title + '\n' + '\n'.join(s[:300] for s in keylines[:14]))[:2500]
    body = json.dumps({'model': MODEL, 'temperature': 0, 'max_tokens': 300, 'messages': [
        {'role': 'system', 'content': SYSTEM},
        {'role': 'user', 'content': f"Événement : {name}\nDate du jour : {today.isoformat()}\nExtrait de la page :\n{extrait}"}]}).encode()
    headers = {'Content-Type': 'application/json', 'Authorization': 'Bearer ' + token, 'Accept-Encoding': 'identity',
               'Accept': 'application/vnd.github+json', 'X-GitHub-Api-Version': '2022-11-28'}
    for attempt in (1, 2):
        try:
            data = post_json(LLM_URL, body, headers)
            txt = data['choices'][0]['message']['content']
            m = re.search(r'\{.*\}', txt, re.S)
            return json.loads(m.group(0)) if m else {}
        except urllib.error.HTTPError as e:
            try:
                detail = e.read().decode('utf-8', 'replace')[:250].replace('\n', ' ')
            except Exception:
                detail = ''
            if e.code == 429 and attempt == 1:
                time.sleep(min(int(e.headers.get('Retry-After', '20') or 20), 60))
                continue
            if e.code in (429, 401, 403):
                raise Quota(f'HTTP {e.code} : {detail}')
            raise RuntimeError(f'HTTP {e.code} : {detail}')
        except (KeyError, IndexError, TypeError) as e:
            raise RuntimeError(f'réponse inattendue : {repr(e)[:120]}')


def validate(ans, lines, today):
    """Accepte la réponse de l'IA seulement si la phrase citée existe sur la page et contient bien la date annoncée."""
    iso, phrase = ans.get('date_limite'), ans.get('phrase')
    if not iso or not phrase:
        return None, 'aucune date'
    try:
        d = dt.date.fromisoformat(iso)
    except Exception:
        return None, 'date illisible'
    if not (today - dt.timedelta(days=30) <= d <= today + dt.timedelta(days=450)):
        return None, 'date hors période'
    if norm(phrase) not in norm(' '.join(lines)):
        return None, 'phrase absente de la page'
    if d not in dates_in(phrase, today):
        return None, 'la phrase ne contient pas cette date'
    return {'iso': iso, 'line': phrase[:170], 'strong': True, 'ia': True}, 'ok'


def analyse(item, today, prev):
    url = item['url']
    host = urlparse(url).netloc.lower()
    check = {'at': today.isoformat()}
    if any(host == s or host.endswith('.' + s) for s in SOCIAL):
        check.update(ok=None, social=True, status=None, changed=False)
        return check, [], None
    status, final, txt = fetch(url)
    check['status'] = status
    if status is None:
        check.update(ok=False, error=txt)
        return check, [], None
    if status in BLOCKED:
        check.update(ok=None, blocked=True)
        return check, [], None
    check['ok'] = status < 400
    if final.rstrip('/') != url.rstrip('/'):
        check['final'] = final
    if not check['ok']:
        return check, [], None
    title, lines = sentences(txt)
    key = [re.sub(r'\s+', ' ', s.lower()) for s in lines if KW.search(s)]
    digest = hashlib.sha1(('|'.join(key) if key else title.lower()).encode()).hexdigest()[:12]
    check['digest'] = digest
    pc = prev or {}
    changed, since = False, pc.get('since')
    if pc.get('digest') and pc['digest'] != digest:
        changed, since = True, today.isoformat()
    elif pc.get('changed') and since and (today - dt.date.fromisoformat(since)).days < 30:
        changed = True
    check['changed'], check['since'] = changed, since
    sug, seen = [], set()
    for s in lines:
        if not KW.search(s):
            continue
        for d in dates_in(s, today):
            if not (today - dt.timedelta(days=30) <= d <= today + dt.timedelta(days=450)) or d in seen:
                continue
            seen.add(d)
            sug.append({'iso': d.isoformat(), 'line': s[:170], 'strong': bool(STRONG.search(s))})
    sug.sort(key=lambda x: (not x['strong'], x['iso']))
    return check, sug[:3], (title, [s for s in lines if KW.search(s)], lines)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--data', default='data.json')
    ap.add_argument('--report', default='rapport.md')
    ap.add_argument('--today', default=None)
    ap.add_argument('--llm-delay', type=float, default=5.0, help="pause entre deux appels à l'IA (secondes)")
    a = ap.parse_args()
    today = dt.date.fromisoformat(a.today) if a.today else dt.date.today()
    data = json.load(open(a.data, encoding='utf-8'))
    vp = os.path.join(os.path.dirname(os.path.abspath(a.data)), 'verifications.json')
    ver = json.load(open(vp, encoding='utf-8')) if os.path.exists(vp) else {}
    items = [x for x in data['items'] if x.get('url')]
    with ThreadPoolExecutor(6) as ex:
        results = list(ex.map(lambda x: analyse(x, today, x.get('check')), items))
    token = os.environ.get('GITHUB_TOKEN', '')
    use_llm = bool(token) and os.environ.get('LLM', 'on') != 'off'
    stats = {'analysés': 0, 'validés': 0, 'rejetés': 0, 'non analysés': 0}
    fails, limit, first_err = 0, int(os.environ.get('MAX_LLM', '70')), ''
    for x, (check, sug, ctx) in zip(items, results):
        x['check'], x['sug'] = check, sug
        if not use_llm or not ctx or not ctx[1]:
            continue
        if fails >= 2 or stats['analysés'] >= limit:
            stats['non analysés'] += 1
            continue
        try:
            time.sleep(a.llm_delay if stats['analysés'] else 0)
            stats['analysés'] += 1
            ans = ask_llm(token, x['name'], ctx, today)
        except Quota as err:
            fails += 2
            first_err = first_err or str(err)
            stats['non analysés'] += 1
            continue
        except Exception as err:
            fails += 1
            first_err = first_err or repr(err)[:250]
            check['ia'] = 'erreur'
            continue
        s, why = validate(ans, ctx[2], today)
        if s:
            stats['validés'] += 1
            check['ia'] = 'ok'
            x['sug'] = [s] + [o for o in sug if o['iso'] != s['iso']][:2]
        else:
            stats['rejetés'] += 1
            check['ia'] = 'rejeté : ' + why
    rep = {'down': [], 'changed': [], 'moved': [], 'sug': [], 'skip': []}
    for x in items:
        check, sug = x['check'], x['sug']
        if check.get('social') or check.get('blocked'):
            rep['skip'].append(x['name'])
        elif check.get('ok') is False:
            rep['down'].append(f"- **{x['name']}** : {check.get('status') or check.get('error')} ({x['url']})")
        if check.get('changed') and check.get('since') == today.isoformat():
            rep['changed'].append(f"- **{x['name']}** : phrases clés modifiées ({x['url']})")
        if check.get('final') and check.get('ok'):
            rep['moved'].append(f"- **{x['name']}** : redirigé vers {check['final']}")
        if sug:
            lst = '\n'.join(f"  - {s['iso']}{' (IA)' if s.get('ia') else ''} : « {s['line']} »" for s in sug)
            rep['sug'].append(f"- **{x['name']}** (date dans l'app : {x.get('dl') or 'aucune'}, vérifiée : {(ver.get(x['id']) or {}).get('verified') or 'non'})\n{lst}")
    sec = lambda t, l: f"## {t} ({len(l)})\n" + ('\n'.join(l) if l else '_Rien à signaler._') + '\n'
    body = f"# Contrôle des sites du {today.isoformat()}\n\nCe contrôle est automatique. Il ne modifie jamais les dates : confirmez-les sur le site officiel, puis ajoutez une entrée dans `verifications.json`.\n\n"
    body += sec('Liens injoignables', rep['down']) + '\n' + sec('Pages modifiées', rep['changed']) + '\n' + sec('Dates trouvées sur les sites (à valider)', rep['sug']) + '\n' + sec('Adresses redirigées', rep['moved']) + '\n'
    body += f"## Non contrôlables automatiquement ({len(rep['skip'])})\nRéseaux sociaux ou sites qui bloquent les programmes : {', '.join(rep['skip']) or 'aucun'}.\n"
    body += ("\n## Analyse par IA (GitHub Models)\n" + (f"Modèle {MODEL} : {stats['analysés']} pages analysées, {stats['validés']} dates validées par le contrôle de la phrase citée, {stats['rejetés']} réponses rejetées, {stats['non analysés']} non analysées (quota ou erreur).\n" + (f"**Première erreur rencontrée :** `{first_err}`\n" if first_err else '') if use_llm else "Désactivée (pas de jeton `models: read`).\n"))
    open(a.report, 'w', encoding='utf-8').write(body)
    json.dump(data, open(a.data, 'w', encoding='utf-8'), ensure_ascii=False, separators=(',', ':'))
    print(f"{len(items)} sites contrôlés : {len(rep['down'])} injoignables, {len(rep['changed'])} modifiés, {len(rep['sug'])} avec dates proposées. IA : {stats}")


if __name__ == '__main__':
    sys.exit(main())
