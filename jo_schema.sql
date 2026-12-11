-- ============================================================================
--  jo.db — base de données du workbench juridique
--  SQLite >= 3.35 · UTF-8 · un seul fichier
--  Hiérarchie : issue -> texte -> article -> passage
-- ============================================================================

-- Réglages de performance, à chaque connexion
PRAGMA journal_mode = WAL;
PRAGMA synchronous  = NORMAL;
PRAGMA foreign_keys = ON;
PRAGMA temp_store   = MEMORY;
PRAGMA cache_size   = -131072;    -- 128 Mo
PRAGMA mmap_size    = 268435456;  -- 256 Mo

CREATE TABLE meta (
  key   TEXT PRIMARY KEY,
  value TEXT NOT NULL
) WITHOUT ROWID;

CREATE TABLE issue (
  id      TEXT PRIMARY KEY,        -- F2026025
  lang    TEXT NOT NULL CHECK (lang IN ('FR','AR')),
  year    INTEGER NOT NULL CHECK (year BETWEEN 2020 AND 2026),
  number  INTEGER NOT NULL CHECK (number > 0),
  date    TEXT,                    -- 'YYYY-MM-DD'
  url     TEXT NOT NULL,           -- PDF officiel
  pages   INTEGER,
  sha256  TEXT,
  UNIQUE (lang, year, number),
  UNIQUE (sha256)
);

CREATE TABLE texte (
  id         TEXT PRIMARY KEY,     -- F2026025-T01
  issue_id   TEXT NOT NULL REFERENCES issue(id) ON DELETE CASCADE,
  seq        INTEGER NOT NULL,     -- 1, 2, 3... dans le numéro
  type       TEXT NOT NULL,        -- Loi, Ordonnance, Décret...
  number     TEXT,                 -- '26-06' | NULL
  date       TEXT,
  title      TEXT NOT NULL,
  page_start INTEGER,
  UNIQUE (issue_id, seq)           -- sert aussi d'index sur issue_id
);

CREATE INDEX idx_texte_type_num ON texte(type, number);

CREATE TABLE article (
  id       TEXT PRIMARY KEY,       -- F2026025-T01-A007
  texte_id TEXT NOT NULL REFERENCES texte(id) ON DELETE CASCADE,
  ord      INTEGER NOT NULL,       -- position dans le texte
  kind     TEXT NOT NULL DEFAULT 'article'
           CHECK (kind IN ('preambule','article','annexe')),
  label    TEXT NOT NULL,          -- 'Article 1er', 'Art. 7'
  num      INTEGER,                -- 7 ; NULL si préambule
  suffix   TEXT,                   -- 'bis', 'ter' | NULL
  page     INTEGER,
  UNIQUE (texte_id, ord)
);

-- un même numéro d'article ne peut pas apparaître deux fois
CREATE UNIQUE INDEX ux_article_num
  ON article(texte_id, num, COALESCE(suffix, ''))
  WHERE num IS NOT NULL;

CREATE TABLE passage (
  id         TEXT PRIMARY KEY,     -- F2026025-T01-A007-1
  article_id TEXT NOT NULL REFERENCES article(id) ON DELETE CASCADE,
  part       INTEGER NOT NULL CHECK (part >= 1),
  page       INTEGER NOT NULL,     -- page PDF, pour ouvrir au bon endroit
  text       TEXT NOT NULL,        -- original, affiché au jury
  norm       TEXT NOT NULL,        -- normalisé, indexé
  UNIQUE (article_id, part)
  -- pas de WITHOUT ROWID : FTS5 s'appuie sur le rowid
);

CREATE VIRTUAL TABLE passage_fts USING fts5(
  norm,
  content       = 'passage',
  content_rowid = 'rowid',
  tokenize      = "unicode61 remove_diacritics 2"
);

CREATE TRIGGER passage_ai AFTER INSERT ON passage BEGIN
  INSERT INTO passage_fts(rowid, norm) VALUES (new.rowid, new.norm);
END;

CREATE TRIGGER passage_ad AFTER DELETE ON passage BEGIN
  INSERT INTO passage_fts(passage_fts, rowid, norm)
  VALUES ('delete', old.rowid, old.norm);
END;

CREATE TRIGGER passage_au AFTER UPDATE OF norm ON passage BEGIN
  INSERT INTO passage_fts(passage_fts, rowid, norm)
  VALUES ('delete', old.rowid, old.norm);
  INSERT INTO passage_fts(rowid, norm) VALUES (new.rowid, new.norm);
END;

CREATE TABLE passage_emb (
  passage_id TEXT NOT NULL REFERENCES passage(id) ON DELETE CASCADE,
  model      TEXT NOT NULL,        -- ex. 'multilingual-e5-small'
  dim        INTEGER NOT NULL,     -- ex. 384
  vector     BLOB NOT NULL,        -- float32 little-endian
  PRIMARY KEY (passage_id, model)
) WITHOUT ROWID;

CREATE VIEW v_passage AS
SELECT
  p.id                        AS passage_id,
  p.part, p.page, p.text,
  a.id                        AS article_id,
  a.label                     AS article_label,
  a.num                       AS article_num,
  a.suffix,
  t.id                        AS texte_id,
  t.type,
  t.number                    AS texte_number,
  t.title,
  i.id                        AS issue_id,
  i.lang,
  i.date                      AS issue_date,
  i.url || '#page=' || p.page AS url,
  CASE WHEN t.number IS NULL OR t.number = ''
       THEN t.type
       ELSE t.type || ' n° ' || t.number
  END                         AS citation_text
FROM passage p
JOIN article a ON a.id = p.article_id
JOIN texte   t ON t.id = a.texte_id
JOIN issue   i ON i.id = t.issue_id;

-- contrôle qualité : volumes par numéro
CREATE VIEW v_stats AS
SELECT i.id, i.lang, i.year, i.number,
       COUNT(DISTINCT t.id) AS textes,
       COUNT(DISTINCT a.id) AS articles,
       COUNT(p.id)          AS passages
FROM issue i
LEFT JOIN texte   t ON t.issue_id   = i.id
LEFT JOIN article a ON a.texte_id   = t.id
LEFT JOIN passage p ON p.article_id = a.id
GROUP BY i.id;
