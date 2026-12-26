"""Prepara una guía de TV ligera a partir de guías públicas (XMLTV).

Escribe salida/g/00.json ... ff.json. Cada archivo: {"es:la1": [[inicio, "programa"], ...], "es~la1": "es:la1", ...}
  inicio = minutos desde 1970 (UTC). Un título vacío marca un hueco.
  El archivo que toca se calcula con el nombre del canal, así la app solo descarga un trozo pequeño.
Las funciones words, exact, bare, loose y shard tienen que ser iguales en la app (core.js).
"""
import gzip, io, json, os, re, sys, time, unicodedata, urllib.request
import xml.etree.ElementTree as ET
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone

SOURCES = [  # país, dirección. Si un canal está en varias, manda la primera y las demás rellenan lo que le falte
    ('es', 'https://raw.githubusercontent.com/davidmuma/EPG_dobleM/master/guiatv.xml.gz'),
    ('es', 'https://epgshare01.online/epgshare01/epg_ripper_ES1.xml.gz'),
    ('es', 'https://iptv-epg.org/files/epg-es.xml.gz'),
    ('ro', 'https://epgshare01.online/epgshare01/epg_ripper_RO1.xml.gz'),
    ('ro', 'https://epgshare01.online/epgshare01/epg_ripper_RO2.xml.gz'),
    ('ro', 'https://iptv-epg.org/files/epg-ro.xml.gz'),
    ('md', 'https://iptv-epg.org/files/epg-md.xml.gz'),
    ('md', 'https://www.open-epg.com/files/moldova.xml.gz'),
    ('ru', 'https://cdn.epg.one/epg2.xml.gz'),
    ('ru', 'https://iptvx.one/epg/epg.xml.gz'),
]
BEFORE, AFTER, SHARDS = 4 * 60, 40 * 60, 256   # minutos hacia atrás y hacia delante; número de archivos

QUALITY = {'hd', 'fhd', 'uhd', 'sd', '4k', '8k', 'hevc', 'h265', 'h264', 'raw', 'orig', '50fps', '60fps', 'hdr', 'fullhd', 'ultrahd'}
FILLER = {'tv', 'channel', 'canal', 'romania', 'espana', 'ro', 'es', 'md', 'ru', 'тв', 'канал'}
ALIAS = {'m': 'movistar', 'natgeo': 'nationalgeographic'}
CYR = dict(zip('абвгдеёжзийклмнопрстуфхцчшщъыьэюя', 'a b v g d e e zh z i y k l m n o p r s t u f h ts ch sh sch _ y _ e yu ya'.replace('_', '').split(' ')))


DAYS = 8 * 1440                    # días de atrás que se guardan para la Biblioteca


def words(name):
    n = unicodedata.normalize('NFD', name.lower())
    n = re.sub(r'[\u0300-\u036f]', '', n)
    n = re.sub(r'\(\s*-\s*(\d+)\s*\)', r' minus\1 ', n)
    n = re.sub(r'\(\s*(\+\s*\d+)\s*\)', r' \1 ', n)                               # "(+2)": el mismo canal con otra hora
    n = re.sub(r'\+\s*0(?!\d)', ' ', n)
    n = re.sub(r'\[[^\]]*\]|\([^)]*\)', ' ', n)
    n = re.sub(r'^\s*(es|esp|ro|rou|ru|rus|md)(\s+(4k|8k|uhd|fhd|hd|sd))?\s*[|:\-]+\s*', '', n)
    n = re.sub(r'\bnat(ional)? geo(graphic)?\b', 'nationalgeographic', n)
    n = re.sub(r'\bfactoria de ficcion\b', 'fdf', n)
    n = re.sub(r'\+\s*(\d)', r' plus\1 ', n)
    w = [x for x in re.split(r'[^0-9a-zа-я]+', n) if x and x not in QUALITY]
    if w[:2] == ['movistar', 'plus'] and len(w) > 2:
        w = ['movistar'] + w[2:]
    return [ALIAS.get(x, x) for x in w]


def exact(name):
    return ''.join(words(name))


def bare(name):
    """Sin palabras de relleno: "Favorit TV RO" -> "favorit"."""
    w = words(name)
    s = ''.join(x for x in w if x not in FILLER)
    return s if len(re.sub(r'\d', '', s)) >= 3 and s != 'one' else ''.join(w)


def loose(name):
    """Igual aunque cambie el orden, los espacios o i/y/j: "ID INVESTIGATION" = "Investigation ID"."""
    s = bare(name)
    a = re.sub(r'i+', 'i', re.sub(r'[yj]', 'i', re.sub(r'\d', '', s)))
    return ''.join(sorted(a)) + re.sub(r'\D', '', s)


def shard(key):
    h = 0
    for c in key:
        h = (h * 31 + ord(c)) % 1000003
    return h % SHARDS


def latin(name):
    return ''.join(CYR.get(c, c) for c in name.lower())


def minutes(s):
    m = re.match(r'(\d{14})\s*([+-]\d{4})?', s or '')
    if not m:
        return None
    d = datetime.strptime(m.group(1), '%Y%m%d%H%M%S').replace(tzinfo=timezone.utc)
    z = m.group(2)
    if z:
        d -= timedelta(minutes=(1 if z[0] == '+' else -1) * (int(z[1:3]) * 60 + int(z[3:5])))
    return int(d.timestamp() // 60)


def download(url):
    for n in range(3):
        try:
            with urllib.request.urlopen(urllib.request.Request(url, headers={'User-Agent': 'Mozilla/5.0 (guia-tv)'}), timeout=60) as r:
                return r.read()
        except Exception as e:
            print('  fallo', url, e, flush=True)
            time.sleep(3 * (n + 1))
    return None


def read(raw, lo, hi):
    """Devuelve [(nombres, [[inicio, título], ...])]"""
    f = gzip.GzipFile(fileobj=io.BytesIO(raw)) if raw[:2] == b'\x1f\x8b' else io.BytesIO(raw)
    names, progs, root = {}, {}, None
    for ev, e in ET.iterparse(f, events=('start', 'end')):
        if root is None:
            root = e
        if ev == 'start':
            continue
        if e.tag == 'channel':
            names[e.get('id')] = [d.text.strip() for d in e.findall('display-name') if d.text and d.text.strip()] or [e.get('id')]
            root.clear()
        elif e.tag == 'programme':
            a, b = minutes(e.get('start')), minutes(e.get('stop'))
            if a is not None and a < hi and (b or a + 60) > lo:
                t = re.sub(r'\s+', ' ', e.findtext('title') or '').strip()[:70]
                if t:
                    progs.setdefault(e.get('channel'), []).append((a, b, t))
            root.clear()
    out = []
    for c, l in progs.items():
        l.sort(key=lambda x: x[0])
        r = []
        for i, (a, b, t) in enumerate(l):
            if r and r[-1][0] == a:
                continue
            r.append([a, t])
            nxt = l[i + 1][0] if i + 1 < len(l) else None
            if b and b > a and (nxt is None or nxt - b > 5):
                r.append([b, ''])
        out.append((names.get(c, [c]), r))
    return out


def join(a, b):
    """La programación «a» y, por delante y por detrás, lo que le falte de «b»."""
    ini, fin = a[0][0], a[-1][0]
    antes = [x for x in b if x[0] < ini]
    if a[-1][1]:                   # el último no dice cuándo acaba: hasta que empiece el siguiente de «b»
        return antes + a + [x for x in b if x[0] > fin]
    corte = [x for x in b if x[0] <= fin][-1:]                                   # lo que «b» está echando cuando «a» se acaba
    return antes + a[:-1] + ([[fin, corte[0][1]]] if corte else [a[-1]]) + [x for x in b if x[0] > fin]


def rellena(n, w):
    """Lo nuevo «n»; y de lo guardado antes «w», lo anterior a lo nuevo y lo que caiga en un hueco de más de 5 horas (a veces una fuente pierde días que antes daba)."""
    if not n:
        return w
    out = [y for y in w if y[0] < n[0][0]]
    for i, x in enumerate(n):
        out.append(x)
        fin = n[i + 1][0] if i + 1 < len(n) else None
        if fin and fin - x[0] > 300:
            out += [y for y in w if x[0] < y[0] < fin]
    return out


def past(files, old, now):
    """Los días de atrás, para la Biblioteca: lo que traen las fuentes más lo que ya había guardado de antes."""
    out, lo = [{} for _ in range(SHARDS)], now - DAYS
    for i in range(SHARDS):
        new, was = files[i], old[i] if i < len(old) else {}
        for k in set(new) | set(was):
            n, w = new.get(k), was.get(k)
            if isinstance(n, str) or (n is None and isinstance(w, str)):
                out[i][k] = n or w
                continue
            n, w = [x for x in n or [] if x[0] <= now], w if isinstance(w, list) else []
            l = [x for x in rellena(n, w) if x[0] >= lo]
            if l:
                out[i][k] = l
    return [{k: v for k, v in f.items() if not isinstance(v, str) or v in f} for f in out]


def build(sources, load, now, before=None):
    lo, hi = now - (before or BEFORE), now + AFTER
    chans, near, ok = {}, {}, set()
    with ThreadPoolExecutor(4) as ex:
        raws = list(ex.map(load, [u for _, u in sources]))
    for turno, ((cc, url), raw) in enumerate(zip(sources, raws)):
        try:
            got = read(raw, lo, hi) if raw else []
        except Exception as e:
            print('  no se puede leer', url, e)
            got = []
        same = {}                  # una fuente que repite la misma programación en muchos canales distintos se equivoca
        for names, l in got:
            same.setdefault(str(l[:6]), set()).add(re.sub(r'plus\d+|50$', '', bare(names[0])))
        good = [(n, l) for n, l in got if len(same[str(l[:6])]) <= 8]
        print(f'{cc} {len(got):5d} canales, {len(got) - len(good)} descartados por repetidos  {url}', flush=True)
        got = [([re.sub(r'\[([A-Z]{2})\]', r' \1 ', n) for n in names], l) for names, l in good]      # "TV8 [LT]" y "TV8 [MD]" no son el mismo
        if len(got) > 20:
            ok.add(cc)
        for names, l in got:
            if cc == 'ru':
                names = names + [latin(n) for n in names if re.search('[а-яё]', n.lower())]
            for n in names:
                x = exact(n)
                k = f'{cc}:{x}'
                if x and k not in chans:
                    chans[k] = (loose(n), l, bare(n), turno)
                elif x and chans[k][1] is not l:
                    chans[k] = (chans[k][0], join(chans[k][1], l), *chans[k][2:])
    for k, (lo_, *_) in chans.items():
        near.setdefault(f'{k[:2]}~{lo_}', []).append(k)
    files = [{} for _ in range(SHARDS)]
    for k, (l_, l, *_) in chans.items():
        files[shard(l_)][k] = l
    for k, ks in near.items():     # parecido: solo si no hay duda (mirando primero la fuente que manda)
        ks = [x for x in ks if chans[x][3] == min(chans[y][3] for y in ks)]
        if len({chans[x][2] for x in ks}) == 1 or all(chans[x][1] == chans[ks[0]][1] for x in ks):
            files[shard(k[3:])][k] = ks[0]
    return files, ok


if __name__ == '__main__':
    now = int(time.time() // 60)
    raws = {}

    def once(url):                 # cada fuente se baja una sola vez
        if url not in raws:
            raws[url] = download(url)
        return raws[url]

    files, ok = build(SOURCES, once, now)
    missing = {cc for cc, _ in SOURCES if cc != 'md'} - ok
    if missing:                    # mejor conservar la guía anterior que publicar una a medias
        sys.exit(f'Sin guía para: {", ".join(sorted(missing))}. No se publica nada')
    old = []                       # la guía publicada antes, si el paso anterior la ha bajado
    for i in range(SHARDS):
        try:
            old.append(json.load(open(f'antes/a/{i:02x}.json', encoding='utf-8')))
        except (OSError, ValueError):
            old.append({})
    full, _ = build(SOURCES, once, now, DAYS)                  # aparte, para que la guía de siempre salga igual
    os.makedirs('salida/a', exist_ok=True)
    psize = 0
    for i, f in enumerate(past(full, old, now)):
        s = json.dumps(f, ensure_ascii=False, separators=(',', ':'))
        psize += len(s.encode())
        open(f'salida/a/{i:02x}.json', 'w', encoding='utf-8').write(s)
    print('días de atrás', psize // 1024, 'KB · por archivo', psize // 1024 // SHARDS, 'KB')
    os.makedirs('salida/g', exist_ok=True)
    size = 0
    for i, f in enumerate(files):
        s = json.dumps(f, ensure_ascii=False, separators=(',', ':'))
        size += len(s.encode())
        open(f'salida/g/{i:02x}.json', 'w', encoding='utf-8').write(s)
    json.dump({'hecha': now, 'canales': sum(':' in k for f in files for k in f)}, open('salida/info.json', 'w'))
    print('canales', sum(':' in k for f in files for k in f), '· total', size // 1024, 'KB · por archivo', size // 1024 // SHARDS, 'KB')
