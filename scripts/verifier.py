#!/usr/bin/env python3
"""Surveille les sites officiels listés dans data.json.

Pour chaque entrée avec un lien :
  - teste que le lien répond (et note les redirections) ;
  - détecte si les phrases importantes de la page (date limite, candidatures...) ont changé ;
  - repère les dates proches de ces mots et les propose comme SUGGESTIONS.

Le script n'écrit jamais dans "dl", "verified" ni "url" : seules les clés "check" et "sug" sont ajoutées.
Il produit aussi un rapport Markdown, utilisé pour ouvrir un ticket GitHub.
"""
import argparse, datetime as dt, hashlib, ipaddress, json, os, re, socket, ssl, subprocess, sys, tempfile, time, urllib.error, urllib.parse, urllib.request
from concurrent.futures import ThreadPoolExecutor
from html.parser import HTMLParser
from urllib.parse import urlparse, urljoin

UA = 'Mozilla/5.0 (compatible; VerifFestivalsPhoto/1.0)'
MAX_BYTES = 1_500_000
SOCIAL = ('facebook.com', 'fb.com', 'instagram.com', 'twitter.com', 'x.com', 'linkedin.com', 'tiktok.com')
BLOCKED = (401, 403, 429, 999)
ALLOWED_PORTS = {443}

def validate_public_https(url):
    """N'autorise que HTTPS public, sans identifiants ni ports atypiques."""
    u = urlparse(url)
    if u.scheme.lower() != 'https' or not u.hostname or u.username or u.password:
        raise ValueError('URL_NON_HTTPS_OU_MAL_FORMEE')
    if u.port not in (None, 443):
        raise ValueError('PORT_NON_AUTORISE')
    host = u.hostname.rstrip('.').lower()
    if host == 'localhost' or host.endswith(('.localhost', '.local', '.internal')):
        raise ValueError('HOTE_LOCAL_INTERDIT')
    try:
        ips = [ipaddress.ip_address(host)] if re.fullmatch(r'[0-9a-fA-F:.]+', host) else [ipaddress.ip_address(x[4][0]) for x in socket.getaddrinfo(host, 443, type=socket.SOCK_STREAM)]
    except Exception:
        raise ValueError('DNS_IMPOSSIBLE_OU_HOTE_INVALIDE')
    if not ips or any(not ip.is_global for ip in ips):
        raise ValueError('ADRESSE_IP_NON_PUBLIQUE')
    return True

class SafeRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        validate_public_https(newurl)
        return super().redirect_request(req, fp, code, msg, headers, newurl)

SAFE_OPENER = urllib.request.build_opener(SafeRedirect(), urllib.request.HTTPSHandler(context=ssl.create_default_context()))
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
AGE_CONTEXT = re.compile(r'\b(?:jusqu.?à|moins de|âgé(?:e)?s? de|age|ans?\b|under\s+\d{1,2}|up to\s+\d{1,2})', re.I)
EVENT_CONTEXT = re.compile(r'\b(?:aura lieu|se déroulera|se tiendra|festival du|édition du|from .{0,15} to .{0,15} festival)\b', re.I)
POST_STAGE = re.compile(
    r"raw|hi.?res|short.?listed|shortlist|préselection|présélection|présélectionné|"
    r"judging|jury|results?|selection|sélection|selected|notification|"
    r"fichiers?\s+(?:bruts?|originaux|haute définition)|délibération|vote|classement|classification", re.I)
SUBMISSION_CONTEXT = re.compile(
    r"entries?|candidatur|application|submission|submit|inscription|dossier|"
    r"participation|photograph|photo|concours|exposant|soumission", re.I)
SENT_DELIVERABLE = re.compile(r"(?:commentaire|portfolio review|review|frais|payment|paiement).{0,90}(?:envoy[ée]|sent|paid|pay[ée])\s+(?:le|on)|(?:envoy[ée]|sent)\s+(?:le|on).{0,45}(?:commentaire|portfolio|review)", re.I)
D_FR = re.compile(rf"\b(\d{{1,2}})(?:er)?\s+({MON})\.?(?:\s+(\d{{4}}))?", re.I)
D_EN = re.compile(rf"\b({MON})\.?\s+(\d{{1,2}})(?!\d)(?:st|nd|rd|th)?(?:,?\s+(\d{{4}}))?", re.I)
D_NUM = re.compile(r"\b(\d{1,2})[/.](\d{1,2})[/.](\d{4})\b")


class Text(HTMLParser):
    BLOCK = {'p', 'div', 'br', 'li', 'tr', 'h1', 'h2', 'h3', 'h4', 'section', 'article', 'td', 'ul', 'ol', 'table', 'main'}

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.out, self.skip, self.title, self.in_title, self.links = [], 0, '', False, []
        self._link = None

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag in ('script', 'style', 'noscript', 'svg', 'template'):
            self.skip += 1
        elif tag == 'title':
            self.in_title = True
        elif tag == 'a' and not self.skip and attrs.get('href'):
            self._link = {'href': attrs['href'], 'text': ''}
        elif tag in self.BLOCK and not self.skip:
            self.out.append('\n')

    def handle_endtag(self, tag):
        if tag in ('script', 'style', 'noscript', 'svg', 'template'):
            self.skip = max(0, self.skip - 1)
        elif tag == 'title':
            self.in_title = False
        elif tag == 'a' and self._link:
            self._link['text'] = re.sub(r'\s+', ' ', self._link['text']).strip()
            self.links.append(self._link)
            self._link = None
        elif tag in self.BLOCK and not self.skip:
            self.out.append('\n')

    def handle_data(self, data):
        if self.in_title:
            self.title += data
        elif not self.skip:
            self.out.append(data)
            if self._link is not None:
                self._link['text'] += data


def fetch(url):
    """Retourne (statut, url_finale, contenu, erreur). Ne contourne jamais TLS."""
    try:
        validate_public_https(url)
    except ValueError as e:
        return None, url, '', str(e)
    req = urllib.request.Request(url, headers={'User-Agent': UA, 'Accept-Language': 'fr,en;q=0.8'})
    last_error = ''
    for attempt in range(3):
        try:
            with SAFE_OPENER.open(req, timeout=25) as r:
                raw = r.read(MAX_BYTES)
                ctype = r.headers.get('Content-Type', '')
                enc = re.search(r'charset=([\w-]+)', ctype)
                txt = raw.decode(enc.group(1) if enc else 'utf-8', errors='replace') if ('html' in ctype or 'text' in ctype) else ''
                return r.status, r.geturl(), txt, ''
        except urllib.error.HTTPError as e:
            if e.code not in (429, 500, 502, 503, 504) or attempt == 2:
                return e.code, url, '', f'HTTP_{e.code}'
            last_error = f'HTTP_{e.code}'
        except ssl.SSLCertVerificationError as e:
            reason = getattr(e, 'verify_message', '') or str(e)
            kind = 'SSL_CERTIFICATE_EXPIRED' if 'expired' in reason.lower() else 'SSL_CERTIFICATE_INVALID'
            return None, url, '', kind + ': ' + reason[:180]
        except urllib.error.URLError as e:
            reason = getattr(e, 'reason', e)
            if isinstance(reason, ssl.SSLCertVerificationError):
                msg = getattr(reason, 'verify_message', '') or str(reason)
                kind = 'SSL_CERTIFICATE_EXPIRED' if 'expired' in msg.lower() else 'SSL_CERTIFICATE_INVALID'
                return None, url, '', kind + ': ' + msg[:180]
            last_error = 'NETWORK: ' + str(reason)[:150]
            if attempt == 2:
                return None, url, '', last_error
        except Exception as e:
            last_error = 'NETWORK: ' + str(e)[:150]
            if attempt == 2:
                return None, url, '', last_error
        time.sleep(1.5 * (attempt + 1))
    return None, url, '', last_error


def parse_page(html):
    p = Text()
    try:
        p.feed(html)
    except Exception:
        pass
    # Normalisation de tous les espaces, en conservant les frontières de blocs.
    raw_blocks = ''.join(p.out).split('\n')
    lines = []
    for block in raw_blocks:
        block = re.sub(r'\s+', ' ', block).strip()
        if not block:
            continue
        # Garde les phrases voisines d'un même bloc séparées.
        for sentence in re.split(r'(?<=[.!?])\s+(?=[A-ZÀ-Ý0-9])', block):
            sentence = sentence.strip(' |•\t')
            if len(sentence) > 3:
                lines.append(sentence)
    return p.title.strip(), lines, p.links


def sentences(html):
    title, lines, _ = parse_page(html)
    return title, lines


def candidate_links(base_url, links, limit=4, current_year=None):
    """Sélectionne les liens internes les plus susceptibles de contenir une échéance."""
    host = urlparse(base_url).netloc.lower()
    seen = {base_url.rstrip('/')}
    ranked = []
    for a in links:
        href = (a.get('href') or '').strip()
        label = a.get('text') or ''
        if not href or href.startswith(('#', 'mailto:', 'tel:', 'javascript:')):
            continue
        full = urljoin(base_url, href)
        u = urlparse(full)
        if u.scheme != 'https' or u.netloc.lower() != host:
            continue
        canonical = full.rstrip('/')
        if canonical in seen:
            continue
        signal = (label + ' ' + u.path).lower()
        # Les pages de contact et les archives anciennes apportent rarement
        # une date de candidature actuelle : on ne les explore pas par défaut.
        if re.search(r'contact|mentions-legales|politique|plan-du-site|privacy', signal):
            continue
        years = [int(y) for y in re.findall(r'20\d{2}', signal)]
        if current_year and years and max(years) < current_year:
            continue
        priorities = [
            (r'candidatur|application|appel-a-candid|call-for', 6),
            (r'inscription|inscription|registration|submit|soumission', 5),
            (r'reglement|règlement|rules', 4),
            (r'exposant|exhibitor', 3),
            (r'concours|competition|entry|particip', 2),
        ]
        score = max((value for pattern, value in priorities if re.search(pattern, signal)), default=0)
        if score:
            ranked.append((score, full))
            seen.add(canonical)
    ranked.sort(key=lambda x: (-x[0], x[1]))
    return [url for _, url in ranked[:limit]]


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


def _date_clauses(line):
    """Sépare les calendriers qui énumèrent plusieurs étapes avec une date suivie de ':' ."""
    date_start = re.compile(rf'(?<!\w)(?:\d{{1,2}}[/.]\d{{1,2}}[/.]\d{{4}}|\d{{1,2}}(?:er)?\s+(?:{MON})\.?|(?:{MON})\.?\s+\d{{1,2}})(?:\s*,?\s*20\d{{2}})?\s*:', re.I)
    matches = list(date_start.finditer(line))
    if len(matches) < 2:
        return [line]
    return [line[matches[i].start():matches[i+1].start()].strip() for i in range(len(matches)-1)] + [line[matches[-1].start():].strip()]


def _date_spans(line):
    spans = []
    for regex in (D_FR, D_EN, D_NUM):
        spans.extend((m.start(), m.end(), m.group(0)) for m in regex.finditer(line))
    return sorted(spans)


def deadline_dates(line, today):
    """Ne conserve que les dates proches d'une instruction de dépôt/clôture."""
    results = []
    for clause in _date_clauses(line):
        spans = _date_spans(clause)
        if not spans:
            continue
        # Un calendrier de jury, de présélection, de résultats ou de fichiers
        # originaux n'est jamais la date limite du dépôt initial.
        post = bool(POST_STAGE.search(clause))
        entry_deadline = bool(re.search(
            r'entries?\s+(?:close|deadline)|closing date.{0,45}(?:entries|applications)|'
            r'(?:date limite|cl[oô]ture|deadline).{0,55}(?:candidatur|inscription|entries|applications|dépôt des photos)',
            clause, re.I))
        if post and not entry_deadline:
            continue
        if AGE_CONTEXT.search(clause) and not re.search(r'date limite|deadline|closing|cl[oô]ture', clause, re.I):
            continue
        if EVENT_CONTEXT.search(clause) and not re.search(r'candidatur|dossier|soumission|submission|entries close|date limite|deadline|cl[oô]ture', clause, re.I):
            continue

        for start, end, _ in spans:
            # Le marqueur doit être dans le voisinage de CETTE date, pas ailleurs
            # dans un paragraphe qui parle aussi de candidatures.
            prefix = clause[max(0, start-125):start]
            suffix = clause[end:min(len(clause), end+90)]
            window = prefix + clause[start:end] + suffix
            explicit_before = bool(re.search(r'dates?\s+limites?|date butoir|cl[oô]ture|deadline|closing|entries close|entry deadline|dernier jour', prefix, re.I))
            # Certains calendriers placent la date avant son libellé : « 01/12 : Closing... ».
            explicit_after = bool(re.match(r'\s*[:：-]?\s*(?:closing|cl[oô]ture|date limite|deadline)', suffix, re.I))
            submission = bool(SUBMISSION_CONTEXT.search(window))
            direction_before = bool(re.search(r'avant|jusqu|au plus tard|before|by\s|through|until', prefix, re.I))
            period = bool(re.search(r'(?:candidatures?|applications?)\s+(?:sont\s+)?ouvert(?:e|es)?', prefix, re.I))
            # Une date d'envoi d'un commentaire, d'un paiement ou d'un livrable
            # après dépôt n'est pas la date de candidature.
            if SENT_DELIVERABLE.search(window):
                continue
            if explicit_before or explicit_after or (submission and direction_before) or (submission and period):
                # Une date d'étape postérieure reste exclue même si le paragraphe
                # mentionne aussi une inscription ou un paiement.
                if POST_STAGE.search(window) and not re.search(r'entries?\s+(?:close|deadline)|closing date.{0,45}(?:entries|applications)', window, re.I):
                    continue
                # Parse uniquement l'occurrence concernée : deux dates d'un
                # même paragraphe peuvent décrire deux étapes différentes.
                occurrence = clause[start:end]
                parsed = dates_in(occurrence, today)
                if parsed and parsed[0] not in results:
                    results.append(parsed[0])
    # Pour une période d'ouverture des candidatures, seule la borne de fin
    # constitue la date limite (ex. du 15 octobre au 31 décembre).
    if len(results) > 1 and re.search(r'(?:candidatures?|applications?)\s+(?:sont\s+)?ouvert(?:e|es)?\s+(?:du|from)', line, re.I) and re.search(r'\b(?:au|jusqu.?au|to)\b', line, re.I):
        return [results[-1]]
    # Retire les doublons en conservant l'ordre.
    return list(dict.fromkeys(results))


def festival_dates(line, today):
    """Extrait les dates de manifestation, sans les confondre avec un dépôt."""
    if not EVENT_CONTEXT.search(line) or DEADLINE.search(line) or re.search(r'candidatur|application|inscription|submission|date limite|deadline', line, re.I):
        return []
    # Forme fréquente : « du 17 au 25 septembre 2027 ».
    m = re.search(rf'\bdu\s+(\d{{1,2}})(?:er)?\s+au\s+(\d{{1,2}})\s+({MON})\.?\s*(20\d{{2}})?', line, re.I)
    if m:
        a, b, mo, yr = int(m.group(1)), int(m.group(2)), MONTHS[m.group(3).lower().rstrip('.')], int(m.group(4)) if m.group(4) else today.year
        try:
            return [dt.date(yr, mo, a), dt.date(yr, mo, b)]
        except ValueError:
            return []
    return dates_in(line, today)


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
    if urlparse(url).scheme != 'https':
        check.update(ok=None, insecure=True, error='HTTPS_REQUIRED', changed=False)
        return check, [], None, []
    if any(host == s or host.endswith('.' + s) for s in SOCIAL):
        check.update(ok=None, social=True, status=None, changed=False)
        return check, [], None, []

    pages = []
    status, final, txt, error = fetch(url)
    check['status'] = status
    if error:
        check['error'] = error
    if status is None:
        check.update(ok=False, changed=False)
        return check, [], None, []
    if status in BLOCKED:
        check.update(ok=None, blocked=True, changed=False)
        return check, [], None, []
    check['ok'] = status < 400
    if final.rstrip('/') != url.rstrip('/'):
        check['final'] = final
    if not check['ok']:
        return check, [], None, []

    title, lines, links = parse_page(txt)
    pages.append((final, title, lines, txt))
    # Si la page principale ne donne aucune échéance, examiner un petit nombre
    # de liens internes dont le libellé/URL indique candidatures ou règlement.
    primary_has_deadline = any(deadline_dates(x, today) for x in lines)
    followed = []
    if not primary_has_deadline:
        for link in candidate_links(final, links, limit=4, current_year=today.year):
            st, f_url, body, err = fetch(link)
            if st is not None and st < 400 and body:
                t2, l2, _ = parse_page(body)
                pages.append((f_url, t2, l2, body))
                followed.append(f_url)
    check['followed_links'] = followed
    all_lines = []
    candidates = []
    for page_url, page_title, page_lines, body in pages:
        all_lines.extend(page_lines)
        for line in page_lines:
            if KW.search(line) or DEADLINE.search(line):
                candidates.append(line)
        # Fenêtres adjacentes uniquement lorsque la date et l'indice de dépôt
        # sont séparés par un bloc HTML.
        for i in range(len(page_lines) - 1):
            left, right = page_lines[i], page_lines[i + 1]
            # Ne recolle que si la première partie annonce clairement une
            # échéance incomplète (« avant le », « jusqu'au ») et la suivante
            # apporte la date, ou si la seconde complète une plage « du ... au ... ».
            incomplete_deadline = bool(re.search(r'(?:avant le|jusqu.?au|au plus tard le|deadline(?: is)?|closing date is)\s*$', left, re.I))
            range_continuation = bool(re.match(r'^(?:au|jusqu.?au|to)\b', right, re.I)) and bool(re.search(r'(?:candidatur|application|dossier|entries|submission).{0,80}\bdu\b', left, re.I))
            if (incomplete_deadline and dates_in(right, today)) or (range_continuation and dates_in(right, today)):
                candidates.append(left + ' ' + right)
    candidates = list(dict.fromkeys(re.sub(r'\s+', ' ', x).strip() for x in candidates))
    key = [re.sub(r'\s+', ' ', s.lower()) for s in candidates]
    check['text_chars'] = sum(len(p[3]) for p in pages)
    check['text_lines'] = len(all_lines)
    check['candidate_lines'] = len(candidates)
    check['pages_checked'] = len(pages)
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
    for line in candidates:
        for d in deadline_dates(line, today):
            if not (today - dt.timedelta(days=30) <= d <= today + dt.timedelta(days=450)) or d in seen:
                continue
            seen.add(d)
            sug.append({'iso': d.isoformat(), 'line': line[:220], 'strong': bool(STRONG.search(line)), 'confidence': 'élevée' if STRONG.search(line) else 'à vérifier'})
    sug.sort(key=lambda x: (not x['strong'], x['iso']))
    # Les dates de manifestation sont collectées séparément des échéances de dépôt.
    event_sug, event_seen = [], set()
    for page_url, page_title, page_lines, body in pages:
        for line in page_lines:
            ds = festival_dates(line, today)
            if not ds:
                continue
            key_event = tuple(d.isoformat() for d in ds)
            if key_event in event_seen:
                continue
            event_seen.add(key_event)
            event_sug.append({'dates': list(key_event), 'line': line[:220], 'source': page_url})
    context = (title, candidates, all_lines) if candidates else None
    return check, sug[:8], context, event_sug[:8]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--data', default='data.json')
    ap.add_argument('--report', default='rapport.md')
    ap.add_argument('--proposals', default='propositions-dates.json', help='fichier séparé des dates candidates à valider')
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
    for x, (check, sug, ctx, event_sug) in zip(items, results):
        x['check'], x['sug'], x['event_sug'] = check, sug, event_sug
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
    rep = {'down': [], 'changed': [], 'moved': [], 'sug': [], 'skip': [], 'empty': [], 'no_candidates': [], 'followed': []}
    for x in items:
        check, sug = x['check'], x['sug']
        if check.get('social') or check.get('blocked') or check.get('insecure'):
            rep['skip'].append(x['name'])
        elif check.get('ok') is False:
            rep['down'].append(f"- **{x['name']}** : {check.get('error') or ('HTTP ' + str(check.get('status')) if check.get('status') else 'erreur réseau')} ({x['url']})")
        if check.get('changed') and check.get('since') == today.isoformat():
            rep['changed'].append(f"- **{x['name']}** : phrases clés modifiées ({x['url']})")
        if check.get('final') and check.get('ok'):
            rep['moved'].append(f"- **{x['name']}** : redirigé vers {check['final']}")
        if check.get('followed_links'):
            rep['followed'].append(f"- **{x['name']}** : {', '.join(check['followed_links'])}")
        if check.get('ok') and check.get('text_chars', 0) == 0:
            rep['empty'].append(f"- **{x['name']}** : la réponse ne contient pas de texte HTML exploitable ({x['url']})")
        elif check.get('ok') and check.get('candidate_lines', 0) == 0:
            rep['no_candidates'].append(f"- **{x['name']}** : page lue ({check.get('text_chars', 0)} caractères), mais aucun passage avec vocabulaire de candidature/date détecté ({x['url']})")
        if sug:
            lst = '\n'.join(f"  - {s['iso']} — confiance {s.get('confidence', 'à vérifier')}{' (IA)' if s.get('ia') else ''} : « {s['line']} »" for s in sug)
            rep['sug'].append(f"- **{x['name']}** (date dans l'app : {x.get('dl') or 'aucune'}, vérifiée : {(ver.get(x['id']) or {}).get('verified') or 'non'})\n{lst}")
    sec = lambda t, l: f"## {t} ({len(l)})\n" + ('\n'.join(l) if l else '_Rien à signaler._') + '\n'
    body = f"# Contrôle des sites du {today.isoformat()}\n\nCe contrôle est automatique. Il ne modifie jamais les dates : confirmez-les sur le site officiel, puis ajoutez une entrée dans `verifications.json`. Les liens internes pertinents (candidatures, exposants, règlement) sont également examinés lorsque la page d'accueil ne contient pas de date limite. La vérification SSL n'est jamais désactivée.\n\n"
    body += sec('Dates du festival trouvées séparément (à valider)', [f"- **{x['name']}** : {' ; '.join(' / '.join(v) for v in [s['dates'] for s in x.get('event_sug',[])])} — {x['url']}" for x in items if x.get('event_sug')]) + '\n'
    body += sec('Liens injoignables', rep['down']) + '\n' + sec('Pages complémentaires consultées', rep['followed']) + '\n' + sec('Pages modifiées', rep['changed']) + '\n' + sec('Dates trouvées sur les sites (à valider)', rep['sug']) + '\n' + sec('Pages sans texte exploitable', rep['empty']) + '\n' + sec('Pages lues sans passage candidat détecté', rep['no_candidates']) + '\n' + sec('Adresses redirigées', rep['moved']) + '\n'
    body += f"## Non contrôlables automatiquement ({len(rep['skip'])})\nRéseaux sociaux, sites bloqués ou liens sans HTTPS : {', '.join(rep['skip']) or 'aucun'}.\n"
    body += ("\n## Analyse complémentaire par IA (facultative)\n" + (f"Modèle {MODEL} : {stats['analysés']} pages analysées, {stats['validés']} dates validées par le contrôle de la phrase citée, {stats['rejetés']} réponses rejetées, {stats['non analysés']} non analysées (quota ou erreur).\n" + (f"**Première erreur rencontrée :** `{first_err}`\n" if first_err else '') if use_llm else "Désactivée par défaut (aucun appel externe ni quota consommé).\n"))
    open(a.report, 'w', encoding='utf-8').write(body)

    # Fichier de propositions séparé : il ne modifie jamais dl, when ou verifications.json.
    proposals = {
        'generated_at': today.isoformat(),
        'status': 'A_VALIDER_MANUELLEMENT',
        'instructions': 'Vérifier chaque date sur la page source avant toute modification de verifications.json, data.json ou Supabase.',
        'items': []
    }
    for x in items:
        candidate_dates = [{
            'date': s.get('iso'),
            'confidence': s.get('confidence', 'à vérifier'),
            'evidence': s.get('line', ''),
            'ai_assisted': bool(s.get('ia'))
        } for s in x.get('sug', [])]
        if candidate_dates or x.get('event_sug'):
            proposals['items'].append({
                'id': x.get('id'),
                'name': x.get('name'),
                'official_page': x.get('url'),
                'current_deadline': x.get('dl'),
                'verified_entry': ver.get(x.get('id')),
                'deadline_candidates': candidate_dates,
                'festival_date_candidates': x.get('event_sug', [])
            })
    with open(a.proposals, 'w', encoding='utf-8') as f:
        json.dump(proposals, f, ensure_ascii=False, indent=2)

    json.dump(data, open(a.data, 'w', encoding='utf-8'), ensure_ascii=False, separators=(',', ':'))
    print(f"{len(items)} sites contrôlés : {len(rep['down'])} injoignables, {len(rep['changed'])} modifiés, {len(rep['sug'])} avec dates proposées. Propositions exportées : {len(proposals['items'])}. IA : {stats}")


if __name__ == '__main__':
    sys.exit(main())
