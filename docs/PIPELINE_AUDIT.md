# Audit du pipeline backend — 2026-12-12

Document de travail : ce que le backend fait bien, ce qu'il fait mal, et comment le
mesurer pendant le développement. Tous les chiffres sont reproductibles avec les
commandes de la section 6.

---

## 1. Ce qui est mesuré

Jeu d'évaluation : `eval/questions.json` — 20 questions (10 FR / 10 AR), chacune avec
l'`expected_article_id` de l'article qui répond. C'est un jeu **de référence**, pas un
jeu de test statistique : il sert à détecter les régressions, pas à prouver la qualité.

Deux niveaux :

| Niveau | Commande | Ce que ça isole |
|---|---|---|
| Retrieval seul | `python eval.py eval/questions.json` | la recherche (recall@k), sans LLM |
| Bout en bout | `python run.py eval/questions.json answers.json` puis `python eval.py eval/questions.json answers.json` | retrieval + génération + garde-fou + format |

Métriques :

- **recall@k** — l'article attendu est-il dans les k passages fournis au modèle ?
  C'est la seule métrique qui ne dépend pas du LLM.
- **bonne réponse** — le passage attendu est dans le top 6 **ou** la citation désigne
  le bon article.
- **citation exacte** — au moins une citation désigne l'article attendu. Deux formes
  acceptées : couple (`text` = intitulé du texte, `article` = libellé de l'article)
  égal à l'article attendu, ou texte de citation présent dans un passage de cet
  article. C'est volontairement plus strict que « la citation existe » : ça vérifie
  *quel* article est cité.
- **refus** — nombre de `refused: true`. Un refus n'est pas neutre : il faut le
  croiser avec la réponse attendue (refus à tort = perte, refus à raison = qualité).
- **format** — `run.py` vérifie les clés, l'absence de citation quand `refused`, et la
  présence de chaque citation dans le corpus.

---

## 2. Résultats

Mesure du 2026-12-12, même jeu de 20 questions, même configuration LLM.

| Métrique | Avant les correctifs | Après |
|---|---|---|
| recall@5 / @6 / @8 | 90 % / 90 % / 90 % | **90 % / 90 % / 90 %** |
| bonne réponse (total) | 80 % | **90 %** |
| — FR | 90 % | **100 %** |
| — AR | 70 % | **80 %** |
| citation exacte (total) | 80 % | **90 %** |
| refus | 3 / 20 (15 %) | **1 / 20 (5 %)** |
| latence moyenne / question | 6,5 s | **4,9 s** (98,4 s pour 20) |
| format | OK | OK |

Correctifs appliqués pour obtenir ce delta :

1. `src/validate.snap_quote()` — réalignement d'une citation presque exacte sur
   l'extrait source (mot à mot, puis caractère à caractère pour absorber ponctuation,
   retours de ligne et chiffres coupés par le PDF). Branché dans `answer.py`,
   `draft.py` et `check.py`. La citation renvoyée reste **toujours** un extrait du
   corpus, jamais du texte du modèle.
2. `src/answer.py` — règle de prompt : une citation est **un seul extrait contigu**
   (ne pas fusionner des éléments numérotés ou des paragraphes intercalés).
3. `eval.py` — `citation_ok()` accepte le format du sujet (`text` + `article`) au lieu
   de comparer l'intitulé de loi au texte du passage (l'ancienne version mesurait
   10 % de citations « exactes » à cause de ce bug, pas à cause du modèle).
4. `api/main.py` — le CHECK est borné (8 000 caractères, 12 clauses) mais ne le
   disait pas : `stats` expose maintenant `analyzed_chars`, `analyzed_clauses` et
   `truncated`, et `conform` ne compte que les clauses réellement auditées.
5. `tests/test_backend.py` — 18 → 23 tests (snap_quote, budget du CHECK).

**Instabilité à connaître** : à température 0, la sortie du fournisseur varie encore.
Deux passes consécutives ont donné 18/20 avec des échecs différents (q16 puis q19).
Toute comparaison doit donc se faire sur plusieurs passes, jamais sur une seule.

---

## 3. Ce qui est solide

- **Chaîne de provenance unique** : `issue → texte → article → passage`, et
  `v_passage` comme seule source pour l'API, l'UI, les preuves et l'éval. Un article
  cité est toujours rattachable à une page et une URL du Journal officiel.
- **Garde-fou verbatim** : une citation n'est acceptée que si elle existe dans un
  passage fourni au modèle, après normalisation (blancs, apostrophes, harakat). Le
  réalignement ne fabrique jamais de texte : il renvoie la tranche source.
- **Refus explicite** : le contrat (`refused`, `citations: []`, clés fixes,
  `validate.py`) est vérifié mécaniquement à chaque run, pas à l'œil.
- **CHECK** : recherche par clause (pas sur tout le document), deux familles de
  constats (`contraire`, `manquant`), réfutation des manquants déjà présents dans le
  document (`_refute`), `fix` obligatoire, déduplication.
- **DRAFT** : plan → retrieval par point → rédaction → même garde-fou → `[À VÉRIFIER]`
  quand aucun article ne soutient un point.
- **Bornes opérationnelles** : upload 10 Mo, document 200 k caractères, deadline CHECK
  180 s, plafond d'appels LLM.
- **Reproductibilité** : `create_db.py`, manifeste et rapport de collection
  (`docs/collection_report.json`), 1 236 numéros / 122 669 passages.

---

## 4. Faiblesses, par ordre d'impact

### P0 — Le garde-fou prouve l'existence, pas le soutien

`answer.py` vérifie que la citation est dans un passage, pas qu'elle **appuie** la
phrase. Exemple mesuré (q17) : la réponse est juste, la citation est réelle, mais elle
vient d'un autre arrêté que l'article attendu. Rien dans le pipeline ne relie une
phrase à sa citation.

Correctif : vérification phrase → citation (recouvrement lexical fort, embeddings, ou
juge LLM sur des paires courtes), et refus si une phrase juridique n'est pas couverte.
Coût : moyen. C'est le seul point qui transforme « citation vraie » en « réponse
prouvée ».

### P0 — Le jeu d'évaluation est trop petit, et figé

20 questions, une passe, un seul `expected_article_id`. q17 illustre le biais : le
modèle cite `A2023061-T42-A008` (17/09/2023), le gold pointe `A2023043-T29-A007`
(27/06/2023). Le texte cité est **postérieur** — donc probablement plus à jour — et il
est compté faux. Sans dates de remplacement dans le gold, on ne peut pas distinguer
« erreur » de « texte plus récent ».

Correctif : 50 à 100 questions, 3 passes, accepter les textes postérieurs qui
consolident l'article attendu. Coût : faible (écriture), élevé en temps LLM.

### P1 — Qualité du corpus arabe : lignes à l'envers

0,4 % des passages AR (290 / 66 707) contiennent des lignes en ordre visuel inversé,
héritées de l'extraction PDF. Exemple : `A2025078-T05-A007-1` contient
`خيرات نم ءادتبا اموي ( 54 )` au lieu de `يوما ابتداء من تاريخ … ( 45 )`. Le modèle lit
correctement, cite correctement… et le garde-fou refuse, parce que la citation n'existe
pas telle quelle dans le corpus (q19).

Correctif : détection au parsing (vocabulaire + mots inversés), inversion de la ligne
et réparation lam-alef, avec un test de non-régression sur ce passage. Coût : moyen.
En attendant, c'est une source de **faux refus** silencieuse.

### P1 — CHECK borné, désormais annoncé mais toujours borné

`src/check.py` analyse 8 000 caractères et 12 clauses ; l'API accepte 200 000
caractères. Le drapeau `truncated` et le bandeau UI disent maintenant la vérité, mais
un contrat de 15 pages n'est pas audité au-delà de la première page et demie.

Correctif : audit par morceaux (fenêtres de clauses avec recouvrement), ou limite
explicite côté produit (« documents jusqu'à N pages »). Coût : moyen.

### P1 — Retrieval : 90 % de recall, sans rerank

Deux questions sur 20 n'ont pas l'article attendu dans le top 6. La requête est un OR
de tokens BM25 : pas de rerank, pas de filtre par numéro de texte ni par date, pas de
désambiguïsation « article 3 » (q20). Un rerank lexical (BM25 + proximité de libellé)
ou un cross-encoder récupérerait une partie des cas. Coût : moyen.

### P2 — Observabilité et non-régression

Aucune métrique par étape n'est persistée (recall, citations rejetées, refus, latence),
et rien n'empêche une régression de passer : pas de CI, `eval.py` n'est pas un test.
Les 23 tests unitaires couvrent les fonctions pures, pas la qualité.

Correctif : `make eval` (ou script) qui écrit un JSON horodaté et compare au baseline ;
échec si recall@6 < 0,85 ou refus > 10 %. Coût : faible.

### P2 — DRAFT : une seule passe

Plan → retrieval → rédaction. Aucune vérification par obligation, aucun contrôle que
chaque point du plan est couvert, `[À VÉRIFIER]` est une heuristique de citation
manquante. Coût d'un second passage (vérification point par point) : moyen, gain réel.

### P2 — Couverture du corpus

1 236 numéros, c'est un échantillon du JO. Une question hors corpus produit un refus
qui ressemble à « le droit ne dit rien » alors qu'il veut dire « je n'ai pas ce
numéro ». Correctif : exposer la couverture (dates, numéros) et formuler le refus
comme « hors du corpus indexé ». Coût : faible.

### P3 — Langue de la réponse

`validate.py` avertit si la langue de la réponse diffère de celle de la question, mais
ne échoue pas. Un avertissement ignoré devient une réponse en français à une question
arabe. Coût : trivial (en faire une erreur, ou un refus).

---

## 5. Évaluer pendant le développement

Trois couches, dans cet ordre de coût.

### 5.1 Unitaire (secondes, à chaque commit)

`python -m unittest discover -s tests`

Ce qui doit y être : découpage des clauses, marqueurs d'article, normalisation,
`snap_quote` (cas exact / faute de copie / paraphrase rejetée), réfutation des
manquants, bornes du CHECK, validation du contrat. Un bug corrigé = un test ajouté.
C'est la règle qui a produit les 23 tests actuels.

### 5.2 Composant (dizaines de secondes, sans génération)

- **Retrieval** : `python eval.py eval/questions.json` → recall@5/6/8, par langue.
  C'est le seul endroit où l'on sait si un échec vient de la recherche ou du modèle.
- **Garde-fou** : petit jeu de paires (citation, passage) en trois classes —
  exacte, presque exacte (faute de copie), paraphrase/invention — et on mesure :
  exactes acceptées = 100 %, presque exactes acceptées ≥ 90 %, paraphrases rejetées
  = 100 %. C'est exactement la métrique qui a validé `snap_quote`.
- **API** : `TestClient` sur les codes 200/413/422, la présence des preuves
  (`passage_id`, `page`, `url`) et le drapeau `truncated`.

### 5.3 Bout en bout (minutes, avant de livrer)

`python run.py eval/questions.json answers.json` puis
`python eval.py eval/questions.json answers.json`.

À lire ensemble : recall (retrieval), bonne réponse et citation exacte (génération),
refus (comportement), latence, format. Toujours **par langue** : FR et AR n'échouent
pas pour les mêmes raisons, et la moyenne cache l'arabe.

### 5.4 Ce qui manque encore comme jeu de référence

- **CHECK** : 8 à 10 contrats (4 conformes, 4 à violations connues), chaque clause
  étiquetée `conforme` / `contraire` / `manquant` avec l'article attendu. Métriques :
  rappel des violations, précision (pas de faux constat), exactitude de l'article
  cité, et 100 % de citations présentes dans l'article. `samples/contrat_fictif.*`
  est le premier élément de ce jeu (10–11 constats attendus).
- **DRAFT** : grille par type de document (rubriques obligatoires, obligations
  couvertes, zéro affirmation juridique non citée, nombre de `[À VÉRIFIER]`), notée
  par checklist puis par un juge LLM, avec relecture humaine sur un échantillon.
- **Refus** : un jeu de questions volontairement hors corpus (actualité, droit
  étranger, question piège) pour mesurer les refus **à raison**, et un jeu de
  questions couvertes pour mesurer les refus **à tort**. Sans les deux, le taux de
  refus ne veut rien dire.

### 5.5 Rythme et seuils

À chaque modification du retrieval, du prompt ou du garde-fou :

1. tests unitaires ;
2. recall sur les 20 questions (pas de LLM, immédiat) ;
3. bout en bout sur 3 passes, résultats par langue ;
4. comparaison au baseline enregistré (`docs/eval_baseline.json` à créer).

Seuils à tenir avant livraison : recall@6 ≥ 0,85 · bonne réponse ≥ 0,85 · citations
100 % présentes dans le corpus (par construction) · refus à tort ≤ 5 % · p95 < 15 s.

---

## 6. Reproduire

```bash
python -m unittest discover -s tests -v
python eval.py eval/questions.json
python run.py eval/questions.json answers.json
python eval.py eval/questions.json answers.json
python api/main.py          # ou : python -m uvicorn api.main:app --port 8000
```

Artefacts : `answers.json` (format du sujet), `answers_proof.json` (citation exacte,
page, URL, points du plan).

---

## 7. Prochaines étapes, par rapport gain / effort

| Priorité | Action | Effort | Gain |
|---|---|---|---|
| 1 | Jeu de refus (hors corpus / couvert) + 3 passes | faible | mesure honnête du refus |
| 2 | Baseline d'éval versionnée + script de comparaison | faible | non-régression |
| 3 | Vérification phrase → citation | moyen | réponses réellement prouvées |
| 4 | Réparation des lignes AR inversées au parsing | moyen | supprime une classe de faux refus |
| 5 | Rerank du retrieval | moyen | recall 90 → ~95 % |
| 6 | Audit CHECK par fenêtres | moyen | contrats longs réellement couverts |
| 7 | Gold CHECK (contrats étiquetés) | moyen | première mesure de CHECK |
| 8 | Gold DRAFT (grille + juge) | moyen | première mesure de DRAFT |
