#!/usr/bin/env python3
"""
parse.py : lit les PDF du JO et remplit la base data/jo.db (schéma de l'équipe).

    PDF  ->  texte brut  ->  textes (lois, décrets...)  ->  articles  ->  passages

A lancer depuis la racine du projet, APRÈS scrape_joradp.py et create_db.py :
    python scraping/parse.py                 # tout (FR puis AR)
    python scraping/parse.py --lang FR       # seulement le français
    python scraping/parse.py --only F2026025 # un seul numéro, pour tester

- Ne crée pas la base (create_db.py le fait) et ne reconstruit pas FTS
  (les triggers de passage s'en chargent).
- Relançable : un numéro déjà en base est effacé puis réinséré (CASCADE).
- Utilise data/pdf/manifest.csv : date (lue sur le PDF FR), sha256, url.

IDs :
    F2026025                 numéro (F = FR, A = AR)
    F2026025-T01             1er texte du numéro
    F2026025-T01-A000        préambule (visas)
    F2026025-T01-A007        article 7      (A007B = 7 bis, A007T = 7 ter)
    F2026025-T01-X01         annexe
    F2026025-T01-A007-1      1er passage de l'article 7
"""
import argparse, csv, os, re, sqlite3, sys, time, unicodedata
import pymupdf  # pip install pymupdf

PARSER_VERSION = "2026-12-11.2"
MAX_PASSAGE = 1500     # au-delà, un article est coupé en plusieurs passages
UNTIL = "2026-11-30"
DUMP_DIR = None   # --dump : écrit le texte extrait dans data/debug/

MONTHS = {m: i for i, m in enumerate(
    "janvier février mars avril mai juin juillet août septembre octobre novembre décembre".split(), 1)}
SUFFIX = {"bis": "B", "ter": "T", "quater": "Q", "quinquies": "C", "sexies": "S", "مكرر": "B"}

# ---------------------------------------------------------------- repérage FR
FR_TEXT = re.compile(
    r"^(?P<type>Loi organique|Loi|Ordonnance|Décret présidentiel|Décret exécutif|Décret législatif|"
    r"Arrêté interministériel|Arrêté|Décision|Instruction|Avis)"
    r"(?:\s+n°\s*(?P<num>\d+\s*[\-/]\s*[\dA-Za-z\.\-/]+))?\s+du\s+[^\n]{0,80}?correspondant\s+au\s+"
    r"(?P<d>\d{1,2})(?:er)?\s+(?P<m>[a-zéû]+)\s+(?P<y>\d{4})", re.M | re.I)
FR_ART = re.compile(
    r"^(?P<label>(?:Article|Art\.)\s*(?P<n>\d+)\s*(?:er)?(?:\s+(?P<suf>bis|ter|quater|quinquies|sexies))?)"
    r"\s*\.\s*[—–\-]", re.M)
FR_ANNEX = re.compile(r"^\s*ANNEXES?\b[^\n]*$", re.M)

# ---------------------------------------------------------------- repérage AR
# (appliqué sur le texte arabe nettoyé par ar_clean : sans harakat ni tatweel)
_AR_TYPES_NUM = r"قانون عضوي|قانون|أمر|مرسوم رئاسي|مرسوم تنفيذي|مرسوم تشريعي|قرار وزاري مشترك|قرار|مقرر"
AR_TEXT = re.compile(
    # avec numéro : "مرسوم تنفيذي رقم 23-123 مؤرخ في" (pas précédé de "ال" => pas un visa)
    r"(?:(?<![-ۿ])(?P<type>" + _AR_TYPES_NUM + r")\s+رقم\s*(?P<num>\d+\s*[\-–/]\s*\d+)\s+مؤر\s?خ\s+في)"
    # sans numéro (arrêtés...) : seulement en début de ligne
    r"|(?:^[ \t]*(?P<type2>" + _AR_TYPES_NUM + r")\s+مؤر\s?خ\s+في)", re.M)
AR_ART = re.compile(
    r"^[ \t]*(?P<label>(?:ال)?مادة\s+(?P<n>\d+|الأولى|الاولى|الأولي|الاولي)(?:\s+(?P<suf>مكرر))?)\s*[:：\-–—.]", re.M)
AR_ANNEX = re.compile(r"^[ \t]*(?:الملحق|ملحق)(?![-ۿ])[^\n]*$", re.M)
TYPE_AR = {"قانون عضوي": "Loi organique", "قانون": "Loi", "أمر": "Ordonnance",
           "مرسوم رئاسي": "Décret présidentiel", "مرسوم تنفيذي": "Décret exécutif",
           "مرسوم تشريعي": "Décret législatif", "قرار وزاري مشترك": "Arrêté interministériel",
           "قرار": "Arrêté", "مقرر": "Décision"}


# ---------------------------------------------------------------- normalisation
def norm(s, lang):
    """Minuscules, sans accents ni harakat, espaces simples (pour FTS)."""
    s = unicodedata.normalize("NFKC", s)
    if lang == "AR":
        s = re.sub(r"[ً-ْٰـ]", "", s)          # harakat, tatweel
        s = re.sub(r"[إأآٱ]", "ا", s).replace("ى", "ي").replace("ة", "ه")
    s = "".join(c for c in unicodedata.normalize("NFD", s.lower())
                if unicodedata.category(c) != "Mn")
    return re.sub(r"\s+", " ", s).strip()


# ---------------------------------------------------------------- arabe
AR_CHARS = re.compile(r"[-ۿ]")
AR_DIGITS = str.maketrans("٠١٢٣٤٥٦٧٨٩۰۱۲۳۴۵۶۷۸۹", "01234567890123456789")
AR_KEYWORDS = ("المادة", "مرسوم", "قرار", "الجريدة", "الرسمية", "الجمهورية", "رقم", "مؤرخ", "الوزير", "يتضمن")

AR_VOCAB = set("سنة عام الموافق جانفي يناير فبراير مارس أبريل ماي مايو يونيو جوان يوليو جويلية غشت أوت "
               "سبتمبر أكتوبر نوفمبر ديسمبر محرم صفر ربيع جمادى رجب شعبان رمضان شوال القعدة الحجة "
               "مؤرخ في يتضمن رقم مرسوم قرار المادة".split())
_AI = "٠١٢٣٤٥٦٧٨٩"

def _vocab_hits(line):
    return sum(w in AR_VOCAB for w in re.findall(r"[\u0600-\u06FF]+", line))

def _fix_mixed_line(line):
    """Certains morceaux (dates du sommaire...) sont en ordre visuel, avec des
    chiffres arabes-indiens à l'envers (٧٤٤١ = 1447). On les remet à l'endroit."""
    if not any(c in _AI for c in line):
        return line
    words = re.findall(r"[\u0600-\u06FF]+", line)
    if words and any(not ch in _AI for w in words for ch in w):
        rev = line[::-1]
        if _vocab_hits(rev) > _vocab_hits(line):
            return re.sub(r"[0-9A-Za-z][0-9A-Za-z.,/\-]*", lambda m: m.group(0)[::-1], rev)
    # chiffres seuls : "٧٤٤١" -> "١٤٤٧" si ça donne une année plausible
    def fix_num(m):
        n, r = m.group(0).translate(AR_DIGITS), m.group(0)[::-1].translate(AR_DIGITS)
        ok = lambda x: 1400 <= int(x) <= 1460 or 1960 <= int(x) <= 2030
        return m.group(0)[::-1] if (len(n) == 4 and ok(r) and not ok(n)) else m.group(0)
    return re.sub("[" + _AI + "]{4}", fix_num, line)

def ar_clean(t):
    """Formes de présentation -> lettres normales (NFKC), sans harakat, tatweel,
    marques invisibles ; morceaux à l'envers remis ; chiffres arabes -> 0-9."""
    t = re.sub("[\uFE70-\uFE7F]", "", t)   # harakat "présentation" (sinon NFKC ajoute un espace)
    t = unicodedata.normalize("NFKC", t)
    t = re.sub("[\u064B-\u0652\u0670\u0640\u200B-\u200F\u202A-\u202E\u2066-\u2069\uFEFF]", "", t)
    t = "\n".join(_fix_mixed_line(l) for l in t.split("\n"))
    return t.translate(AR_DIGITS)

def ar_score(text):
    return sum(text.count(w) for w in AR_KEYWORDS)

def fix_arabic_line(line):
    """Retourne la ligne (ordre visuel -> ordre logique), en gardant chiffres et latin à l'endroit."""
    if not AR_CHARS.search(line):
        return line
    r = line[::-1]
    r = re.sub(r"[0-9A-Za-z][0-9A-Za-z.,/\-]*", lambda m: m.group(0)[::-1], r)
    return r.translate(str.maketrans("()[]{}<>«»", ")(][}{><»«"))

def ar_orient(pages):
    """Choisit le sens qui contient le plus de mots-clés. Retourne (pages, retourné?)."""
    sample = "\n".join(pages[:4])
    flipped = "\n".join(fix_arabic_line(l) for l in sample.split("\n"))
    if ar_score(flipped) > ar_score(sample):
        return ["\n".join(fix_arabic_line(l) for l in p.split("\n")) for p in pages], True
    return pages, False


# ---------------------------------------------------------------- PDF -> texte
def page_text(page, rtl):
    """Texte d'une page à 2 colonnes, dans l'ordre de lecture."""
    mid = page.rect.width / 2
    blocks = [b for b in page.get_text("blocks") if b[6] == 0 and b[4].strip()]
    full = [b for b in blocks if b[0] < mid - 20 and b[2] > mid + 20]
    left = [b for b in blocks if b not in full and b[2] <= mid + 20]
    right = [b for b in blocks if b not in full and b not in left]
    first, second = (right, left) if rtl else (left, right)
    key = lambda b: (b[1], b[0])
    out, y_from = [], -1
    for sep in sorted(full, key=key) + [None]:          # bandes séparées par les titres pleine largeur
        y_to = sep[1] if sep else 1e9
        for col in (first, second):
            out += sorted([b for b in col if y_from <= b[1] < y_to], key=key)
        if sep:
            out.append(sep)
            y_from = sep[1]
    return "\n".join(b[4].strip() for b in out)


def clean(t):
    t = t.replace("", "")                            # tirets conditionnels
    t = re.sub(r"(\w)-\n(\w)", r"\1\2", t)                 # mots coupés en fin de ligne
    t = re.sub(r"^[—\-_ H]{6,}$", "", t, flags=re.M)        # séparateurs "————H————"
    t = re.sub(r"[ \t]+", " ", t)
    return t


# ---------------------------------------------------------------- découpage
def split_passages(body):
    if len(body) <= MAX_PASSAGE:
        return [body]
    parts, cur = [], ""
    for para in re.split(r"\n(?=\s*(?:\d+[\)\.]|[-–•]|[a-z]\)))|\n{2,}|(?<=[\.;:])\n", body):
        if cur and len(cur) + len(para) > MAX_PASSAGE:
            parts.append(cur.strip())
            cur = ""
        while len(para) > MAX_PASSAGE * 1.5:                # paragraphe géant : coupe dure
            cut = para.rfind(" ", 0, MAX_PASSAGE)
            cut = cut if cut > 0 else MAX_PASSAGE
            parts.append(para[:cut].strip())
            para = para[cut:]
        cur += para + "\n"
    if cur.strip():
        parts.append(cur.strip())
    return [p for p in parts if p]


def find_articles(chunk, art_re):
    """Garde seulement les vrais articles (numérotation qui se suit).
    Les 'Art. 3. —' cités à l'intérieur d'une loi qui en modifie une autre
    restent dans l'article qui les cite."""
    cands = list(art_re.finditer(chunk))
    kept, last, seen = [], 0, set()
    for i, m in enumerate(cands):
        n = int(m.group("n")) if m.group("n").isdigit() else 1
        suf = SUFFIX.get((m.group("suf") or "").lower(), "")
        if (n, suf) in seen:
            continue
        # cité dans une loi modificative : "... est modifié comme suit :" puis "Art. 3. —",
        # et le vrai article 3 arrive plus loin => on ignore celui-ci
        before = chunk[:m.start()].rstrip()
        dup_later = any(c.group("n") == m.group("n") and (c.group("suf") or "") == (m.group("suf") or "")
                        for c in cands[i + 1:])
        if dup_later and (before.endswith(":") or before.endswith("«")):
            continue
        ok = (n == last + 1 and not suf) or (n == last and suf != "")
        if not ok and n > last + 1 and not suf:
            # trou dans la numérotation ? on accepte si le numéro attendu n'arrive pas plus loin
            later = [int(c.group("n")) for c in cands[i + 1:] if c.group("n").isdigit()]
            ok = (last + 1) not in later
        if ok:
            kept.append((m, n, suf))
            seen.add((n, suf))
            last = n
    return kept


def fr_date(d, m, y):
    m = m.lower()
    return f"{y}-{MONTHS[m]:02d}-{int(d):02d}" if m in MONTHS else None


# ---------------------------------------------------------------- un numéro
def parse_issue(db, path, lang, year, num, url, sha, date):
    issue_id = f"{'F' if lang == 'FR' else 'A'}{year}{num:03d}"
    rtl = lang == "AR"
    with pymupdf.open(path) as doc:
        pages = [clean(page_text(p, rtl)) for p in doc]
        n_pages = len(doc)
    reversed_ar = False
    if rtl:
        pages, reversed_ar = ar_orient([ar_clean(p) for p in pages])
    if DUMP_DIR:
        os.makedirs(DUMP_DIR, exist_ok=True)
        with open(os.path.join(DUMP_DIR, issue_id + ".txt"), "w", encoding="utf-8") as f:
            f.write("\n\n=== PAGE ===\n".join(pages))

    db.execute("DELETE FROM issue WHERE id=?", (issue_id,))        # CASCADE => relançable
    db.execute("INSERT INTO issue(id,lang,year,number,date,url,pages,sha256) VALUES(?,?,?,?,?,?,?,?)",
               (issue_id, lang, year, num, date, url, n_pages, sha or None))

    stream, starts_at = "", []
    for t in pages:
        starts_at.append(len(stream))
        stream += t + "\n"
    def page_at(pos):
        p = 1
        for i, s in enumerate(starts_at, 1):
            if s > pos:
                break
            p = i
        return p

    text_re, art_re, annex_re = (AR_TEXT, AR_ART, AR_ANNEX) if rtl else (FR_TEXT, FR_ART, FR_ANNEX)
    heads = list(text_re.finditer(stream))
    # pages de sommaire : "SOMMAIRE" / "فهرس" en haut de page => on ignore leurs intitulés
    toc_pages = {i for i, t in enumerate(pages, 1)
                 if re.search(r"^\s*(SOMMAIRE|فهرس)\b", "\n".join(t.split("\n")[:15]), re.M)}
    def is_toc_entry(i, h):
        nxt = heads[i + 1].start() if i + 1 < len(heads) else len(stream)
        return page_at(h.start()) in toc_pages and re.search(r"\.{5,}|…{3,}", stream[h.start():min(nxt, h.start() + 800)])
    heads = [h for i, h in enumerate(heads) if not is_toc_entry(i, h)]
    # Le sommaire (début du numéro) répète les intitulés : on garde la DERNIÈRE
    # occurrence d'un même intitulé (le vrai texte), on jette celle du sommaire.
    def head_key(h):
        line = re.split(r"\.{4,}|…{2,}|(?:\. ){3,}", stream[h.start():h.start() + 400])[0]
        return re.sub(r"[\W_]+", "", norm(line, lang))[:300]
    keys = [head_key(h) for h in heads]
    heads = [h for i, h in enumerate(heads)
             if not any(k.startswith(keys[i]) for k in keys[i + 1:])]
    counts = [0, 0, 0]
    for ti, m in enumerate(heads, 1):
        end = heads[ti].start() if ti < len(heads) else len(stream)
        chunk = stream[m.start():end]
        texte_id = f"{issue_id}-T{ti:02d}"
        raw_type = m.group("type") or (m.groupdict().get("type2") or "")
        ttype = TYPE_AR.get(raw_type, raw_type) if rtl else raw_type[0].upper() + raw_type[1:]
        tnum = re.sub(r"\s+", "", m.group("num")).replace("–", "-").rstrip(".") if m.group("num") else None
        tdate = None if rtl else fr_date(m.group("d"), m.group("m"), m.group("y"))
        arts = find_articles(chunk, art_re)
        title_end = arts[0][0].start() if arts else len(chunk)
        title = re.split(r"\n\s*\n|\n(?=Le Président|Le Premier ministre|Le ministre|Le Gouvernement|إن رئيس|إن الوزير)",
                         chunk[:title_end])[0]
        title = re.sub(r"\s+", " ", title).strip()[:600]
        db.execute("INSERT INTO texte(id,issue_id,seq,type,number,date,title,page_start) VALUES(?,?,?,?,?,?,?,?)",
                   (texte_id, issue_id, ti, ttype, tnum, tdate, title, page_at(m.start())))
        counts[0] += 1

        # morceaux : préambule, articles, annexe
        pre_end = arts[0][0].start() if arts else len(chunk)
        pieces = [("preambule", "Préambule" if not rtl else "الديباجة", None, None, f"{texte_id}-A000", 0, pre_end)]
        annex = None
        if arts:
            am = annex_re.search(chunk, arts[-1][0].end())
            annex = am.start() if am else None
        for k, (a, n, suf) in enumerate(arts):
            e = arts[k + 1][0].start() if k + 1 < len(arts) else (annex or len(chunk))
            pieces.append(("article", re.sub(r"\s+", " ", a.group("label")).strip(), n, suf or None,
                           f"{texte_id}-A{n:03d}{suf}", a.start(), e))
        if annex is not None:
            pieces.append(("annexe", "Annexe" if not rtl else "ملحق", None, None, f"{texte_id}-X01", annex, len(chunk)))

        for ord_, (kind, label, n, suf, art_id, s, e) in enumerate(pieces):
            body = chunk[s:e].strip()
            if not body:
                continue
            page = page_at(m.start() + s)
            db.execute("INSERT INTO article(id,texte_id,ord,kind,label,num,suffix,page) VALUES(?,?,?,?,?,?,?,?)",
                       (art_id, texte_id, ord_, kind, label, n, suf, page))
            counts[1] += 1
            for pi, ptxt in enumerate(split_passages(body), 1):
                pos = chunk.find(ptxt[:60], s)
                ppage = page_at(m.start() + pos) if pos >= 0 else page
                db.execute("INSERT INTO passage(id,article_id,part,page,text,norm) VALUES(?,?,?,?,?,?)",
                           (f"{art_id}-{pi}", art_id, pi, ppage, ptxt, norm(ptxt, lang)))
                counts[2] += 1
    return counts, reversed_ar


# ---------------------------------------------------------------- main
def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--pdf", default=os.path.join("data", "pdf"))
    ap.add_argument("--db", default=os.path.join("data", "jo.db"))
    ap.add_argument("--lang", choices=["FR", "AR", "both"], default="both")
    ap.add_argument("--only", help="un seul numéro, ex. F2026025")
    ap.add_argument("--until", default=UNTIL)
    ap.add_argument("--dump", action="store_true", help="écrit le texte extrait dans data/debug/<id>.txt")
    a = ap.parse_args()
    global DUMP_DIR
    if a.dump:
        DUMP_DIR = os.path.join(os.path.dirname(a.db) or ".", "debug")

    if not os.path.exists(a.db):
        sys.exit(f"{a.db} n'existe pas : lancez d'abord create_db.py")
    db = sqlite3.connect(a.db)
    db.execute("PRAGMA foreign_keys = ON")
    db.execute("PRAGMA journal_mode = WAL")

    rows = [r for r in csv.DictReader(open(os.path.join(a.pdf, "manifest.csv"), encoding="utf-8"))
            if r.get("status", "ok") == "ok"]
    fr_date_of = {(int(r["year"]), int(r["number"])): r.get("date") or None for r in rows if r["lang"] == "FR"}
    langs = ["FR", "AR"] if a.lang == "both" else [a.lang]
    rows = [r for r in rows if r["lang"] in langs]
    rows.sort(key=lambda r: (r["lang"] != "FR", int(r["year"]), int(r["number"])))
    if a.only:
        rows = [r for r in rows if f"{'F' if r['lang'] == 'FR' else 'A'}{int(r['year'])}{int(r['number']):03d}" == a.only]

    t0, done, problems = time.time(), 0, []
    for r in rows:
        lang, year, num = r["lang"], int(r["year"]), int(r["number"])
        date = fr_date_of.get((year, num))          # l'AR a la même date que le FR
        if date and not ("2020-01-01" <= date <= a.until):
            continue
        path = os.path.join(a.pdf, r["file"]) if r.get("file") else None
        if not path or not os.path.exists(path):
            problems.append(f"{lang} {year} n°{num} : PDF manquant")
            continue
        try:
            (nt, na, npas), rev = parse_issue(db, path, lang, year, num, r["url"], r.get("sha256"), date)
            db.commit()
        except Exception as e:
            db.rollback()
            problems.append(f"{os.path.basename(path)} : {e}")
            continue
        done += 1
        if nt == 0:
            problems.append(f"{os.path.basename(path)} : 0 texte trouvé")
        flag = "  (arabe remis à l'endroit)" if rev else ""
        print(f"{os.path.basename(path)} : {nt} textes, {na} articles, {npas} passages{flag}", flush=True)

    for k, v in (("parser_version", PARSER_VERSION), ("parsed_at", time.strftime("%Y-%m-%dT%H:%M:%S")),
                 ("period", f"2020-01-01..{a.until}")):
        db.execute("INSERT OR REPLACE INTO meta(key,value) VALUES(?,?)", (k, v))
    db.commit()

    tot = db.execute("SELECT COUNT(*), SUM(textes), SUM(articles), SUM(passages) FROM v_stats").fetchone()
    print(f"\n=== Bilan : {done} PDF traités en {(time.time() - t0) / 60:.1f} min ===")
    print(f"Base : {tot[0]} numéros, {tot[1]} textes, {tot[2]} articles, {tot[3]} passages")
    if problems:
        print(f"{len(problems)} problème(s) :")
        for p in problems[:50]:
            print("  -", p)


if __name__ == "__main__":
    main()