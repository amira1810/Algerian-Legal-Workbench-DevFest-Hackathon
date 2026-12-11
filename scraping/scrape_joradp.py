#!/usr/bin/env python3
"""
Télécharge le Journal Officiel (joradp.dz) du 1/1/2020 au 30/11/2026, FR + AR.

Pourquoi on ne peut pas "viser" directement les dates :
  l'URL contient l'année et le numéro, PAS la date.
     https://www.joradp.dz/FTP/jo-francais/2026/F2026085.pdf
  Donc : on prend les années 2020 à 2026 en entier, et pour 2026 on lit la date
  sur la page 1 du PDF français. Dès qu'un numéro est daté après le 30/11/2026,
  on s'arrête : on ne télécharge rien de plus.

Ce que fait le script :
  - 2 fils en parallèle : un pour FR, un pour AR. Chaque fil attend 2 s entre
    deux requêtes => 1 requête par seconde au total, poli pour le site.
  - Le fil FR commence par 2026 pour trouver vite le dernier numéro autorisé.
    Le fil AR fait 2020 -> 2025 d'abord, puis 2026 jusqu'à ce numéro-là.
  - S'arrête après 3 numéros absents d'affilée (fin de l'année).
  - Vérifie que chaque PDF s'ouvre (sinon il le retélécharge).
  - Reprise : un PDF déjà là et valide n'est pas retéléchargé.
  - Écrit data/pdf/manifest.csv : 1 ligne par (langue, année, numéro) avec
    statut, date, taille, sha256, url. Et signale les "trous" (numéro absent
    au milieu d'une année) à la fin.

Usage :
  pip install pymupdf
  python scrape_joradp.py                    # tout
  python scrape_joradp.py --years 2020 --max 3   # petit test (3 numéros)
"""
import argparse, csv, hashlib, os, re, sys, threading, time
import urllib.request, urllib.error
import pymupdf  # pip install pymupdf

BASE = os.environ.get("JO_BASE", "https://www.joradp.dz/FTP")
FOLDER = {"FR": ("jo-francais", "F"), "AR": ("jo-arabe", "A")}
UA = "Mozilla/5.0 (DevFest Alger 2026 hackathon; polite JO downloader)"
START, END = "2020-01-01", "2026-11-30"
DELAY = 2.0            # secondes entre deux requêtes, par fil
MISSES_TO_STOP = 3     # numéros absents d'affilée => fin de l'année
RETRIES = 4

MONTHS = {m: i for i, m in enumerate(
    "janvier février mars avril mai juin juillet août septembre octobre novembre décembre".split(), 1)}

lock = threading.Lock()
cutoff_2026 = {}            # {"FR": dernier numéro 2026 autorisé}
cutoff_ready = threading.Event()


def log(msg):
    with lock:
        print(msg, flush=True)


def url_for(lang, year, num):
    folder, letter = FOLDER[lang]
    name = f"{letter}{year}{num:03d}.pdf"
    return f"{BASE}/{folder}/{year}/{name}", name


def pdf_ok(path):
    try:
        with pymupdf.open(path) as d:
            return d.page_count > 0
    except Exception:
        return False


def date_fr(path):
    """Date du numéro, lue en page 1 : '... correspondant au 5 avril 2026'."""
    try:
        with pymupdf.open(path) as d:
            t = d[0].get_text()
    except Exception:
        return None
    m = re.search(r"correspondant\s+au\s+(\d{1,2})(?:er)?\s+([a-zéû]+)\s+(\d{4})", t, re.I)
    if m and m.group(2).lower() in MONTHS:
        return f"{m.group(3)}-{MONTHS[m.group(2).lower()]:02d}-{int(m.group(1)):02d}"
    return None


def sha256(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def download(url, dest):
    """True = PDF téléchargé, False = absent (404 ou pas un PDF)."""
    for attempt in range(1, RETRIES + 1):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": UA})
            with urllib.request.urlopen(req, timeout=120) as r:
                data = r.read()
            if not data.startswith(b"%PDF"):
                return False
            tmp = dest + ".part"
            with open(tmp, "wb") as f:
                f.write(data)
            if not pdf_ok(tmp):
                raise ValueError("PDF illisible (coupé ?)")
            os.replace(tmp, dest)
            return True
        except urllib.error.HTTPError as e:
            if e.code == 404:
                return False
            err = f"HTTP {e.code}"
        except Exception as e:
            err = str(e)
        wait = 15 * attempt
        log(f"  {os.path.basename(dest)} : {err}, nouvel essai dans {wait}s ({attempt}/{RETRIES})")
        time.sleep(wait)
    raise RuntimeError(f"échec après {RETRIES} essais : {url}")


class Manifest:
    COLS = ["lang", "year", "number", "status", "date", "bytes", "sha256", "file", "url"]

    def __init__(self, path):
        self.path = path
        self.rows = {}
        if os.path.exists(path):
            for r in csv.DictReader(open(path, encoding="utf-8")):
                self.rows[(r["lang"], int(r["year"]), int(r["number"]))] = r

    def put(self, **r):
        with lock:
            self.rows[(r["lang"], r["year"], r["number"])] = {k: r.get(k, "") for k in self.COLS}
            self.save()

    def save(self):
        tmp = self.path + ".tmp"
        with open(tmp, "w", newline="", encoding="utf-8") as f:
            w = csv.DictWriter(f, fieldnames=self.COLS)
            w.writeheader()
            for k in sorted(self.rows):
                w.writerow(self.rows[k])
        os.replace(tmp, self.path)


def do_year(lang, year, out, man, max_num):
    """Télécharge une année pour une langue. Retourne le dernier numéro gardé."""
    d = os.path.join(out, lang, str(year))
    os.makedirs(d, exist_ok=True)
    last_kept, misses = 0, 0
    limit = max_num
    if lang == "AR" and year == 2026:
        cutoff_ready.wait()                       # attend que FR ait trouvé la limite
        limit = min(limit, cutoff_2026.get("FR", max_num))
    for num in range(1, limit + 1):
        url, name = url_for(lang, year, num)
        dest = os.path.join(d, name)
        rel = f"{lang}/{year}/{name}"
        fetched = False
        if not (os.path.exists(dest) and pdf_ok(dest)):
            found = download(url, dest)
            fetched = True
            time.sleep(DELAY)
            if not found:
                misses += 1
                man.put(lang=lang, year=year, number=num, status="absent", url=url)
                log(f"{name} absent ({misses}/{MISSES_TO_STOP})")
                if misses >= MISSES_TO_STOP:
                    break
                continue
        misses = 0
        date = date_fr(dest) if lang == "FR" else ""
        # Filtre de période (seul 2026 peut dépasser : les années sont dans l'URL)
        if lang == "FR" and year == 2026 and date and date > END:
            os.remove(dest)
            man.put(lang=lang, year=year, number=num, status="hors_periode", date=date, url=url)
            log(f"{name} daté {date} > {END} : écarté, fin de 2026")
            break
        man.put(lang=lang, year=year, number=num, status="ok", date=date or "",
                bytes=os.path.getsize(dest), sha256=sha256(dest), file=rel, url=url)
        last_kept = num
        if fetched:
            log(f"{name} ok {os.path.getsize(dest)/1e6:.1f} Mo {date or ''}")
        if lang == "FR" and not date:
            log(f"  ATTENTION {name} : date illisible en page 1, à vérifier")
    return last_kept


def worker(lang, years, out, man, max_num):
    # FR : 2026 d'abord (pour fixer la limite), AR : 2026 en dernier.
    order = sorted(years)
    if lang == "FR" and 2026 in years:
        order = [2026] + [y for y in sorted(years) if y != 2026]
    for year in order:
        try:
            last = do_year(lang, year, out, man, max_num)
        except Exception as e:
            log(f"ERREUR {lang} {year} : {e}")
            last = None
        if lang == "FR" and year == 2026:
            cutoff_2026["FR"] = last if last else max_num
            cutoff_ready.set()
    if lang == "FR":
        cutoff_ready.set()


def report_gaps(man):
    """Signale les numéros absents AVANT le dernier numéro trouvé d'une année."""
    by = {}
    for (lang, year, num), r in man.rows.items():
        by.setdefault((lang, int(year)), []).append((int(num), r["status"]))
    print("\n=== Bilan ===")
    total = 0
    for (lang, year) in sorted(by):
        rows = sorted(by[(lang, year)])
        ok = [n for n, s in rows if s == "ok"]
        total += len(ok)
        last = max(ok) if ok else 0
        holes = [n for n, s in rows if s == "absent" and n < last]
        line = f"{lang} {year} : {len(ok)} numéros (1 à {last})"
        if holes:
            line += f"  TROUS : {holes}"
        print(line)
    fr = {(y, n) for (l, y, n), r in man.rows.items() if l == "FR" and r["status"] == "ok"}
    ar = {(y, n) for (l, y, n), r in man.rows.items() if l == "AR" and r["status"] == "ok"}
    if fr - ar: print(f"FR sans AR : {sorted(fr - ar)}")
    if ar - fr: print(f"AR sans FR : {sorted(ar - fr)}")
    print(f"Total : {total} PDF")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default="data/pdf")
    ap.add_argument("--years", nargs="*", type=int, default=list(range(2020, 2027)))
    ap.add_argument("--lang", choices=["FR", "AR", "both"], default="both")
    ap.add_argument("--max", type=int, default=150, help="numéro max essayé par an")
    a = ap.parse_args()

    os.makedirs(a.out, exist_ok=True)
    man = Manifest(os.path.join(a.out, "manifest.csv"))
    langs = ["FR", "AR"] if a.lang == "both" else [a.lang]
    if "FR" not in langs or 2026 not in a.years:
        cutoff_ready.set()  # pas de limite à attendre
        known = [int(r["number"]) for (l, y, n), r in man.rows.items()
                 if l == "FR" and int(y) == 2026 and r["status"] == "ok"]
        if known:
            cutoff_2026["FR"] = max(known)  # réutilise la limite d'un run FR précédent
        elif "AR" in langs and 2026 in a.years:
            print("ATTENTION : AR 2026 sans FR 2026 => pas de limite au 30/11. Lancez FR d'abord.")
    threads = [threading.Thread(target=worker, args=(l, a.years, a.out, man, a.max)) for l in langs]
    t0 = time.time()
    for t in threads: t.start()
    for t in threads: t.join()
    report_gaps(man)
    print(f"Durée : {(time.time() - t0) / 60:.0f} min")


if __name__ == "__main__":
    main()