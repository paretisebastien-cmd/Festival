#!/usr/bin/env python3
"""Surveille les sites officiels listés dans data.json.

Pour chaque entrée avec un lien :
  - teste que le lien répond (et note les redirections) ;
  - détecte si les phrases importantes de la page (date limite, candidatures...) ont changé ;
  - repère les dates proches de ces mots et les propose comme SUGGESTIONS.

Le script n'écrit jamais dans "dl", "verified" ni "url" : seules les clés "check" et "sug" sont ajoutées.
Il produit aussi un rapport Markdown, utilisé pour ouvrir un ticket GitHub.
"""
import argparse, datetime as dt, hashlib, json, os, re, ssl, subprocess, sys, tempfile, time, urllib.error, urllib.parse, urllib.request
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
# Vocabulaire volontairement large : les sites emploient souvent des verbes
# (« déposer », « envoyer ») plutôt que le seul nom « dépôt ».
KW = re.compile(
    r"date limite|date butoir|avant le|jusqu.?au|cl[oô]ture|deadline|closing|"
    r"candidatur|d[ée]p[oô]t|d[ée]poser|soumettre|envoi|envoyer|"
    r"inscription|appel [àa]|call for|submission|submit|apply|application|"
    r"photographes pourront|dossier.{0,30}(?:avant|jusqu|31|date)|"
    r"registration|entries close|entry deadline", re.I)
STRONG = re.compile(r"date limite|date butoir|deadline|avant le|jusqu.?au|cl[oô]ture|closing|entries close|entry deadline", re.I)
# Un mot de candidature sur une page ne suffit pas : la date doit être liée
# explicitement à une clôture/dépôt, ou à une période d'ouverture des candidatures.
DEADLINE = re.compile(
    r"dates? limites?|date butoir|au plus tard|avant le|jusqu.?au|cl[oô]ture|deadline|closing|"
    r"entries close|entry deadline|dernier jour|fin des candidatures|"
    r"candidatur.{0,70}(?:jusqu|avant|cl[oô]ture|deadline)|"
    r"(?:jusqu|avant).{0,50}(?:candidatur|dossier|photo|concours|exposant|soumission|submission|entry)|"
    r"(?:candidatures?|applications?)\s+(?:sont\s+)?ouvert(?:e|es)?\s+(?:du|à partir du|from)"
    , re.I)
POST_STAGE = re.compile(
    r"raw|hi.?res|shortlist|shortlisted|judging|jury|results?|selection|selected|"
    r"notification|fichiers?\s+(?:bruts?|haute définition)|sélection|résultats|délibération|vote", re.I)
SUBMISSION_CONTEXT = re.compile(
    r"entries?|candidatur|application|submission|submit|inscription|dossier|"
    r"participation|photograph|photo|concours|exposant|soumission", re.I)
D_FR = re.compile(rf"\b(\d{{1,2}})(?:er)?\s+({MON})\.?(?:\s+(\d{{4}}))?", re.I)
D_EN = re.compile(rf"\b({MON})\.?\s+(\d{{1,2}})(?!\d)(?:st|nd|rd|th)?(?:,?\s+(\d{{4}}))?", re.I)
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
    last_error = ''
    for attempt in range(3):
        try:
            with urllib.request.urlopen(req, timeout=25, context=ssl.create_default_context()) as r:
                raw = r.read(MAX_BYTES)
                ctype = r.headers.get('Content-Type', '')
                enc = re.search(r'charset=([\w-]+)', ctype)
                txt = raw.decode(enc.group(1) if enc else 'utf-8', errors='replace') if ('html' in ctype or 'text' in ctype) else ''
                return r.status, r.geturl(), txt
        except urllib.error.HTTPError as e:
            # Une réponse 404 est définitive pour ce contrôle ; 429/5xx peuvent être transitoires.
            if e.code not in (429, 500, 502, 503, 504) or attempt == 2:
                return e.code, url, ''
            last_error = f'HTTP {e.code}'
        except Exception as e:  # réseau, certificat, délai dépassé...
            last_error = str(e)[:120]
            if attempt == 2:
                return None, url, last_error
        time.sleep(1.5 * (attempt + 1))
    return None, url, last_error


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
        found.append((int(m.group(2)), MONTHS[m.group(1).lower().rstrip('.')], int(m.group(3)) if m.group(3) else None))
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


def deadline_dates(line, today):
    """Dates réellement liées à une clôture de candidature, pas aux dates du festival."""
    if not DEADLINE.search(line):
        return []
    # Les étapes postérieures à la candidature (jury, résultats, fichiers RAW...)
    # ne sont pas la date limite d'inscription, sauf si la phrase parle aussi
    # explicitement d'un dépôt de candidature/participation.
    if POST_STAGE.search(line) and not re.search(
        r"entry|entries|candidatur|application|submission|submit|inscription|dossier|participation", line, re.I
    ):
        return []
    found = dates_in(line, today)
    if len(found) > 1:
        # Pour une période « du ... au ... », seule la borne finale clôt les dépôts.
        range_form = re.search(r"\b(?:du|de|from|à partir du)\b.{0,100}\b(?:au|à|to|jusqu.?au)\b", line, re.I)
        opening_and_closing = re.search(r"ouverture.{0,100}cl[oô]ture|open(?:ing)?.{0,100}clos(?:e|ing)", line, re.I)
        if range_form or opening_and_closing:
            return [found[-1]]
    return found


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


class LLMHTTP(Exception):
    def __init__(self, code, detail):
        super().__init__(f'HTTP {code} : {detail}')
        self.code, self.detail = code, detail


def post_json(url, body, headers):
    """Appel POST via curl (comme dans les exemples officiels de GitHub), avec suivi des redirections."""
    with tempfile.NamedTemporaryFile(suffix='.hdr', delete=False) as t:
        hdr_path = t.name
    cmd = ['curl', '-sS', '-L', '--max-time', '60', '-X', 'POST', url, '--data-binary', '@-', '-D', hdr_path, '-w', '\n%{http_code}']
    for k, val in headers.items():
        cmd += ['-H', f'{k}: {val}']
    try:
        r = subprocess.run(cmd, input=body, capture_output=True, timeout=90)
        hdrs = open(hdr_path, encoding='utf-8', errors='replace').read()
    finally:
        try:
            os.unlink(hdr_path)
        except OSError:
            pass
    if r.returncode != 0:
        raise RuntimeError('curl : ' + r.stderr.decode('utf-8', 'replace')[:200])
    text, _, code = r.stdout.rpartition(b'\n')
    code = int(code or 0)
    if code >= 400:
        raise LLMHTTP(code, text.decode('utf-8', 'replace')[:250].replace('\n', ' '))
    try:
        return json.loads(text.decode('utf-8', 'replace'))
    except ValueError:
        last = hdrs.strip().split('\r\n\r\n')[-1].replace('\r\n', ' | ')[:300]
        raise RuntimeError(f'réponse non JSON (HTTP {code}) : {text[:200]!r} ; en-têtes : {last}')


def ask_llm(token, name, ctx, today):
    title, keylines, _ = ctx
    extrait = (title + '\n' + '\n'.join(s[:300] for s in keylines[:14]))[:2500]
    body = json.dumps({'model': MODEL, 'messages': [
        {'role': 'system', 'content': SYSTEM},
        {'role': 'user', 'content': f"Événement : {name}\nDate du jour : {today.isoformat()}\nExtrait de la page :\n{extrait}"}]}).encode()
    headers = {'Content-Type': 'application/json', 'Authorization': 'Bearer ' + token}
    for attempt in (1, 2):
        try:
            data = post_json(LLM_URL, body, headers)
            txt = data['choices'][0]['message']['content']
            m = re.search(r'\{.*\}', txt, re.S)
            return json.loads(m.group(0)) if m else {}
        except LLMHTTP as e:
            if e.code == 429 and attempt == 1:
                time.sleep(20)
                continue
            if e.code in (429, 401, 403):
                raise Quota(str(e))
            raise RuntimeError(str(e))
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
    # Certains CMS coupent une phrase entre plusieurs blocs HTML. On construit
    # aussi des fenêtres de deux lignes pour ne pas perdre le mot-clé ou la date.
    candidates = []
    for i, line in enumerate(lines):
        if KW.search(line):
            candidates.append(line)
        if i + 1 < len(lines) and (KW.search(line) or KW.search(lines[i + 1])):
            joined = line + ' ' + lines[i + 1]
            if dates_in(joined, today):
                candidates.append(joined)
    # Déduplique en conservant l'ordre.
    candidates = list(dict.fromkeys(re.sub(r'\s+', ' ', x).strip() for x in candidates))
    key = [re.sub(r'\s+', ' ', s.lower()) for s in candidates]
    check['text_chars'] = len(txt)
    check['text_lines'] = len(lines)
    check['candidate_lines'] = len(candidates)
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
    for s in candidates:
        for d in deadline_dates(s, today):
            if not (today - dt.timedelta(days=30) <= d <= today + dt.timedelta(days=450)) or d in seen:
                continue
            seen.add(d)
            sug.append({'iso': d.isoformat(), 'line': s[:170], 'strong': bool(STRONG.search(s))})
    sug.sort(key=lambda x: (not x['strong'], x['iso']))
    return check, sug[:5], (title, candidates, lines)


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
    token = os.environ.get('LLM_API_KEY', '')
    use_llm = bool(token) and os.environ.get('LLM', 'off').lower() == 'on'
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
    rep = {'down': [], 'changed': [], 'moved': [], 'sug': [], 'skip': [], 'empty': [], 'no_candidates': []}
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
        if check.get('ok') and check.get('text_chars', 0) == 0:
            rep['empty'].append(f"- **{x['name']}** : la réponse ne contient pas de texte HTML exploitable ({x['url']})")
        elif check.get('ok') and check.get('candidate_lines', 0) == 0:
            rep['no_candidates'].append(f"- **{x['name']}** : page lue ({check.get('text_chars', 0)} caractères), mais aucun passage avec vocabulaire de candidature/date détecté ({x['url']})")
        if sug:
            lst = '\n'.join(f"  - {s['iso']}{' (IA)' if s.get('ia') else ''} : « {s['line']} »" for s in sug)
            rep['sug'].append(f"- **{x['name']}** (date dans l'app : {x.get('dl') or 'aucune'}, vérifiée : {(ver.get(x['id']) or {}).get('verified') or 'non'})\n{lst}")
    sec = lambda t, l: f"## {t} ({len(l)})\n" + ('\n'.join(l) if l else '_Rien à signaler._') + '\n'
    body = f"# Contrôle des sites du {today.isoformat()}\n\nCe contrôle est automatique. Il ne modifie jamais les dates : confirmez-les sur le site officiel, puis ajoutez une entrée dans `verifications.json`.\n\n"
    body += sec('Liens injoignables', rep['down']) + '\n' + sec('Pages modifiées', rep['changed']) + '\n' + sec('Dates trouvées sur les sites (à valider)', rep['sug']) + '\n' + sec('Pages sans texte exploitable', rep['empty']) + '\n' + sec('Pages lues sans passage candidat détecté', rep['no_candidates']) + '\n' + sec('Adresses redirigées', rep['moved']) + '\n'
    body += f"## Non contrôlables automatiquement ({len(rep['skip'])})\nRéseaux sociaux ou sites qui bloquent les programmes : {', '.join(rep['skip']) or 'aucun'}.\n"
    body += ("\n## Analyse complémentaire par IA (facultative)\n" + (f"Modèle {MODEL} : {stats['analysés']} pages analysées, {stats['validés']} dates validées par le contrôle de la phrase citée, {stats['rejetés']} réponses rejetées, {stats['non analysés']} non analysées (quota ou erreur).\n" + (f"**Première erreur rencontrée :** `{first_err}`\n" if first_err else '') if use_llm else "Désactivée par défaut (aucun appel externe ni quota consommé).\n"))
    open(a.report, 'w', encoding='utf-8').write(body)
    json.dump(data, open(a.data, 'w', encoding='utf-8'), ensure_ascii=False, separators=(',', ':'))
    print(f"{len(items)} sites contrôlés : {len(rep['down'])} injoignables, {len(rep['changed'])} modifiés, {len(rep['sug'])} avec dates proposées. IA : {stats}")


if __name__ == '__main__':
    sys.exit(main())
